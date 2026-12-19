"""Scoped, journaled 3D model reuse and device metadata updates.

The public API exposes model metadata, not mesh export. Verification therefore
covers saved association/transform and unchanged circuit geometry, not mesh QA.
"""
import asyncio
from copy import deepcopy
import hashlib
import json
import math
import re

from .library_identity import matches_schema
from .library_export import _identity, _json, _members, _raw
from .store import fingerprint, now
from .updates import version
from .model_fit import fit_transform

SCHEMA = 'exiaor-eda-mcp-library-device-update-v1'
PROPERTY_KEYS = {'manufacturer', 'manufacturerId', 'supplier', 'supplierId', 'Datasheet'}
NATIVE_KEYS = {'manufacturer': 'Manufacturer', 'manufacturerId': 'Manufacturer Part',
               'supplier': 'Supplier', 'supplierId': 'Supplier Part', 'Datasheet': 'Datasheet'}
MODEL_KEYS = {'3D Model', '3D Model Title', '3D Model Transform'}


def validate(p):
    for key in ('library_uuid', 'uuid'):
        _identity(p.get(key), key)
    source = p.get('source')
    if not isinstance(source, str) or not source.strip() or len(source) > 2000:
        raise ValueError('A bounded source explaining model fit and property provenance is required')
    if not isinstance(p.get('copy_model', True), bool):
        raise ValueError('copy_model must be boolean')
    props = p.get('properties') or {}
    if not isinstance(props, dict) or set(props) - PROPERTY_KEYS:
        raise ValueError('Only manufacturer, manufacturerId, supplier, supplierId and Datasheet may be updated')
    if any(not isinstance(v, str) or len(v.encode('utf-16-le')) > 510 or any(ord(c) < 32 for c in v) for v in props.values()):
        raise ValueError('Property values must be printable strings of at most 255 UTF-16 units')
    model = p.get('model_ref')
    if model is not None:
        if not isinstance(model, dict) or set(model) != {'uuid', 'libraryUuid'}:
            raise ValueError('model_ref requires exact uuid and libraryUuid')
        for key, value in model.items():
            _identity(value, key)
        transform = p.get('transform')
        if (not isinstance(transform, list) or len(transform) != 9
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e6 for v in transform)
                or transform[0] <= 0 or transform[1] <= 0 or transform[2] < 0):
            raise ValueError('transform requires 9 finite native values: size X/Y/Z, rotation Z/X/Y, offset X/Y/Z; positive X/Y and nonnegative Z')
    elif p.get('transform') is not None:
        raise ValueError('A transform requires model_ref')
    if not props and model is None:
        raise ValueError('No requested device change')
    categories = p.get('classification', ['exiaor-eda-mcp', 'Custom'])
    if not isinstance(categories, list) or len(categories) > 2 or any(not isinstance(s, str) or not s.strip() or len(s) > 80 for s in categories):
        raise ValueError('Model classification requires up to two bounded names')
    name = p.get('model_name')
    if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 80):
        raise ValueError('Invalid model copy name')
    return {k: deepcopy(p[k]) for k in ('library_uuid', 'uuid', 'source', 'model_ref', 'transform', 'properties', 'classification', 'model_name', 'copy_model') if k in p}


def export_state(export, uuid):
    members = _members(_raw(export))
    root = _json(members['device.json'].decode('utf-8-sig'))
    device = root.get('devices', {}).get(uuid)
    if not isinstance(device, dict) or device.get('uuid') != uuid:
        raise ValueError('Independent device export has a different identity')
    attrs, symbols = device.get('attributes', {}), root.get('symbols', {})
    symbol_uuid = attrs.get('Symbol') if isinstance(attrs, dict) else None
    symbol_asset = symbols.get(symbol_uuid) if isinstance(symbols, dict) and isinstance(symbol_uuid, str) else None
    return {'attributes': attrs, 'device_library_uuid': device.get('path'),
            'symbol_asset': deepcopy(symbol_asset),
            'geometry': {n: hashlib.sha256(v).hexdigest() for n, v in members.items() if n != 'device.json'}}


def verify_export_update(before, after, patch):
    """Verify exact attributes/geometry, retaining proven V4 display-cache refreshes.

    V4 refreshes localized association display caches during device updates.
    SymbolName must resolve to the exact unchanged saved symbol/library/name;
    the existing FootprintName exception remains limited to ASCII case changes.
    Cache UUID/source, all other attributes and every source byte stay exact.
    """
    expected = {**before['attributes'], **patch}
    actual = after['attributes']
    refreshes = []
    for cache_key, identity_key in (('FootprintName', 'Footprint'), ('SymbolName', 'Symbol')):
        if before['geometry'] != after['geometry'] or expected.get(cache_key) == actual.get(cache_key):
            continue
        old, new = expected.get(cache_key), actual.get(cache_key)
        try:
            old_cache = json.loads(old) if isinstance(old, str) else None
            new_cache = json.loads(new) if isinstance(new, str) else None
        except (ValueError, TypeError):
            old_cache = new_cache = None
        identity = expected.get(identity_key)
        derived = cache_key == 'FootprintName'
        if cache_key == 'SymbolName':
            symbol = after.get('symbol_asset')
            library = after.get('device_library_uuid')
            saved_name = (symbol.get('display_title') or symbol.get('title')) if isinstance(symbol, dict) else None
            derived = (isinstance(symbol, dict) and symbol == before.get('symbol_asset')
                       and isinstance(library, str) and re.fullmatch(r'[a-f0-9]{32}', library)
                       and library == before.get('device_library_uuid') == symbol.get('path')
                       and identity == symbol.get('uuid')
                       and isinstance(identity, str) and f'SYMBOL/{identity}.esym' in before['geometry']
                       and isinstance(saved_name, str) and bool(saved_name)
                       and isinstance(new_cache, dict) and new_cache.get('name') == saved_name)
        if (isinstance(old_cache, dict) and isinstance(new_cache, dict)
                and derived
                and set(old_cache) == set(new_cache) == {'name', 'uuid', 'source'}
                and isinstance(identity, str) and re.fullmatch(r'[a-f0-9]{32}', identity)
                and identity == actual.get(identity_key) == old_cache['uuid'] == new_cache['uuid']
                and old_cache['source'] == new_cache['source'] == ''
                and isinstance(old_cache['name'], str) and isinstance(new_cache['name'], str)
                and old_cache['name'] and old_cache['name'].isascii() and new_cache['name'].isascii()
                and old_cache['name'].lower() == new_cache['name'].lower()):
            expected[cache_key] = new
            refreshes.append({'attribute': cache_key, 'uuid': identity,
                              'before_name': old_cache['name'], 'after_name': new_cache['name']})
    if actual != expected or before['geometry'] != after['geometry']:
        raise ValueError('Independent export changed outside the requested attributes or failed to persist them')
    return refreshes


async def ready(w, p):
    if version(w.service.extensions.get(p['session'], {}).get('version', '0.0.0')) < (0, 1, 53):
        raise ValueError('3D library workflows require EDA runtime 0.1.53 or newer')
    if p.get('copy_model') is False and version(w.service.extensions.get(p['session'], {}).get('version', '0.0.0')) < (0, 1, 55):
        raise ValueError('Cross-library model references require EDA runtime 0.1.55 or newer')
    libraries = await w.library_api(p, 'libraries')
    if libraries.get('personal_library') != p['library_uuid']:
        raise ValueError('Device updates are restricted to the current personal library')


async def capture(w, p):
    args = {'kind': 'device', 'uuid': p['uuid'], 'libraryUuid': p['library_uuid']}
    meta = await w.library_api(p, 'get', **args)
    export = await w.library_api(p, 'export', **args)
    if meta.get('uuid') != p['uuid'] or meta.get('libraryUuid') != p['library_uuid']:
        raise ValueError('Target device identity mismatch')
    return meta, export, export_state(export, p['uuid'])


async def model_get(w, p, ref):
    result = await w.library_api(p, 'get', kind='model3d', **ref)
    if result.get('uuid') != ref['uuid'] or result.get('libraryUuid') != ref['libraryUuid']:
        raise ValueError('3D model identity mismatch')
    return result


def stable_meta(meta):
    result = deepcopy(meta)
    result.pop('ordinal', None)
    return result


def snapshot_hash(meta, state):
    return fingerprint({'metadata': stable_meta(meta), 'export': state})


async def inspect(w, p):
    ref = {'uuid': _identity(p['uuid'], 'model UUID'), 'libraryUuid': _identity(p['library_uuid'], 'library UUID')}
    meta = await model_get(w, p, ref)
    return {'state': 'inspected', 'metadata': meta, 'artifact_id': w.store.save('library-model-metadata', meta),
            'limitations': ['Public API exposes model metadata only; mesh bytes and 3D appearance are not verified']}


async def search(w, p):
    from .model_selection import search as bounded_search
    return await bounded_search(w, p)


async def search_more(w, p):
    from .model_selection import search_more as bounded_more
    return await bounded_more(w, p)


async def plan(w, p):
    values = validate(p)
    await ready(w, p)
    meta, export, state = await capture(w, p)
    model = await model_get(w, p, p['model_ref']) if p.get('model_ref') else None
    if model and not (meta.get('association') or {}).get('footprintUuid'):
        raise ValueError('A 3D association requires a device footprint')
    copy_name = values.get('model_name') or (model or {}).get('name')
    if model and (not isinstance(copy_name, str) or not copy_name.strip() or len(copy_name) > 80):
        raise ValueError('Provide a bounded model copy name')
    values['model_name'] = copy_name
    record = {'schema': SCHEMA, 'created_at': now(), 'values': values, 'metadata': meta,
              'export_state': state, 'before_export': w.store.save('library-device-update-backup', export),
              'fingerprint': snapshot_hash(meta, state), 'model_metadata': model}
    record['plan_hash'] = fingerprint(record)
    key = w.store.save('library-device-update-plan', record)
    return {'plan_id': key, 'state': 'planned', 'library_uuid': p['library_uuid'], 'uuid': p['uuid'],
            'changes': values, 'copy_model': bool(model and p.get('copy_model', True) and p['model_ref']['libraryUuid'] != p['library_uuid']),
            'limitations': ['Model fit is supplied by the plan; native mesh appearance is not certified']}


def saved(w, key):
    record = w.store.get(key)
    if not matches_schema(record.get('schema'), SCHEMA) or record.get('plan_hash') != fingerprint({k: v for k, v in record.items() if k != 'plan_hash'}):
        raise ValueError('Invalid saved device update plan')
    validate(record['values'])
    return record


async def apply(w, p):
    key = p['plan_id']
    record = saved(w, key)
    previous = w.store.library_run(key)
    if previous:
        return {**previous, 'replayed': False, 'current_state_verified': False}
    p = {**p, **record['values']}
    await ready(w, p)
    meta, export, state = await capture(w, p)
    if snapshot_hash(meta, state) != record['fingerprint']:
        raise ValueError('Device changed since preview; replan without writing')
    model = await model_get(w, p, p['model_ref']) if p.get('model_ref') else None
    if model != record['model_metadata']:
        raise ValueError('Model changed since preview; replan without writing')
    receipt = {'plan_id': key, 'state': 'incomplete', 'warnings': [], 'steps': [],
               'before_export_artifact_id': w.store.save('library-device-update-backup', export),
               'before_metadata_artifact_id': w.store.save('library-device-update-metadata', meta)}
    w.store.library_run(key, receipt)

    async def mutate(mode, **values):
        step = {'mode': mode, 'state': 'intent'}
        receipt['steps'].append(step)
        w.store.library_run(key, receipt)
        result = await w.library_api(p, mode, plan_id=key, **values)
        step['state'] = 'accepted'
        w.store.library_run(key, receipt)
        return result

    try:
        ref = deepcopy(p.get('model_ref'))
        if model and p.get('copy_model', True) and ref['libraryUuid'] != p['library_uuid']:
            copied = await mutate('model_copy', kind='model3d', libraryUuid=p['library_uuid'],
                                  copy_from=ref, expected=model, name=p['model_name'],
                                  classification=p.get('classification', ['exiaor-eda-mcp', 'Custom']))
            ref = {'uuid': copied['uuid'], 'libraryUuid': copied['libraryUuid']}
            receipt['model_copy'] = ref
            w.store.library_run(key, receipt)
            copied_meta = await model_get(w, p, ref)
            if copied_meta.get('name') != p['model_name']:
                raise ValueError('Copied model name was not preserved')
            receipt['model_metadata_artifact_id'] = w.store.save('library-model-metadata', copied_meta)
            if await model_get(w, p, p['model_ref']) != model:
                raise ValueError('Original model metadata changed during copy')
        patch = {NATIVE_KEYS[k]: v for k, v in (p.get('properties') or {}).items()}
        if model:
            # Native V3 otherwise resolves an unqualified UUID in the device's library.
            model_key = ref['uuid'] if ref['libraryUuid'] == p['library_uuid'] else ref['uuid'] + '|' + ref['libraryUuid']
            patch.update({'3D Model': model_key, '3D Model Title': p['model_name'] if receipt.get('model_copy') else model['name'],
                          '3D Model Transform': ','.join(format(float(v), '.12g') for v in p['transform'])})
        # Recheck target immediately before its only mutation, after any model copy.
        fresh, _, fresh_state = await capture(w, p)
        if snapshot_hash(fresh, fresh_state) != record['fingerprint']:
            raise ValueError('Device changed while copying model; model copy retained, device not modified')
        await mutate('device_update', kind='device', libraryUuid=p['library_uuid'], uuid=p['uuid'],
                     expected=fresh, properties=patch, model_ref=ref)
        after, after_export, after_state = await capture(w, p)
        receipt['after_export_artifact_id'] = w.store.save('library-device-update-export', after_export)
        receipt['after_metadata_artifact_id'] = w.store.save('library-device-update-metadata', after)
        display_cache_refreshes = verify_export_update(state, after_state, patch)
        for field in ('uuid', 'libraryUuid', 'name', 'classification', 'description', 'subPartNames'):
            if after.get(field) != meta.get(field):
                raise ValueError('Unrequested device metadata changed: ' + field)
        for field in ('symbol', 'symbolUuid', 'symbolType', 'footprint', 'footprintUuid', 'images'):
            if (after.get('association') or {}).get(field) != (meta.get('association') or {}).get(field):
                raise ValueError('Unrequested association changed: ' + field)
        attrs = (after.get('property') or {}).get('otherProperty') or {}
        if any(attrs.get(k) != v for k, v in patch.items()):
            raise ValueError('Native metadata did not preserve requested attributes')
        if model:
            await model_get(w, p, ref)
        receipt.update(state='updated', current_state_verified=True, uuid=p['uuid'], library_uuid=p['library_uuid'],
                       model_ref=ref, properties=patch, verification={'export_attributes': True, 'circuit_geometry_unchanged': True,
                       'display_cache_refreshes': display_cache_refreshes,
                       'model_metadata_resolves': bool(model), 'mesh_verified': False},
                       limitations=['Model mesh/3D appearance is outside public metadata/export verification'])
    except (Exception, asyncio.CancelledError) as error:
        receipt.update(state='partial', current_state_verified=False, warnings=[str(error) or type(error).__name__])
    finally:
        w.store.library_run(key, receipt)
    return receipt

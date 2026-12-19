"""Backed-up, one-dispatch personal-device footprint and description updates."""
import asyncio
from copy import deepcopy
import hashlib
import json

from .library_identity import matches_schema
from .library_export import _identity, _json, _members, _raw, inspect_library_export
from .library_models import stable_meta
from .library_workflows import device_association_refs, utf16_length
from .store import fingerprint, now
from .text_patch import source_records
from .updates import version


SCHEMA = 'exiaor-eda-mcp-library-device-footprint-v1'
MIN_RUNTIME = (0, 1, 144)


def validate(p):
    for field in ('library_uuid', 'uuid'):
        _identity(p.get(field), field)
    ref = p.get('footprint_ref')
    if not isinstance(ref, dict) or set(ref) != {'uuid', 'libraryUuid'}:
        raise ValueError('footprint_ref requires exact uuid and libraryUuid')
    for field, value in ref.items():
        _identity(value, field)
    if ref['libraryUuid'] != p['library_uuid']:
        raise ValueError('The footprint must be in the same personal library as the device')
    source = p.get('source')
    if not isinstance(source, str) or not source.strip() or len(source) > 2000:
        raise ValueError('A bounded source explaining footprint and dimension provenance is required')
    for field in ('description', 'footprint_description'):
        if field in p and (not isinstance(p[field], str) or utf16_length(p[field]) > 255
                           or any(ord(c) < 32 or ord(c) == 127 for c in p[field])):
            raise ValueError('Descriptions must be printable strings of at most 255 UTF-16 units')
    return {field: deepcopy(p[field]) for field in ('library_uuid', 'uuid', 'footprint_ref', 'source',
                                                  'description', 'footprint_description') if field in p}


async def ready(w, p):
    if version(w.service.extensions.get(p['session'], {}).get('version', '0.0.0')) < MIN_RUNTIME:
        raise ValueError('Device footprint workflows require EDA runtime 0.1.144 or newer')
    if (await w.library_api(p, 'libraries')).get('personal_library') != p['library_uuid']:
        raise ValueError('Device footprint updates are restricted to the current personal library')


def _source_state(source, kind, uuid):
    records = source_records(source)
    heads = [row for row in records if row['key'][0] == 'DOCHEAD']
    if (len(heads) != 1 or heads[0]['properties'].get('uuid') != uuid
            or heads[0]['properties'].get('docType') not in ({'SYMBOL'} if kind == 'symbol' else {'FOOTPRINT', 'PCB'})):
        raise ValueError('Native source identity or document type differs')
    if not any(row['key'][0] == ('PIN' if kind == 'symbol' else 'PAD') for row in records):
        raise ValueError('Native source has no complete pin/pad records')
    return [{'header': row['header'], 'properties': row['properties']} for row in records]


def _export_state(export, kind, ref):
    inspection = inspect_library_export(export, kind, ref['uuid'], ref['libraryUuid'])
    members = _members(_raw(export))
    root = _json(members[kind + '.json'].decode('utf-8-sig'))
    return {'root': root, 'members': {name: hashlib.sha256(data).hexdigest() for name, data in members.items()
                                    if name != kind + '.json'}, 'inspection': inspection}


def _snapshot(asset):
    export = asset['export_state']
    return {'reference': asset['reference'], 'metadata': stable_meta(asset['metadata']),
            'source_state': asset.get('source_state'),
            'export': {'root': export['root'], 'members': export['members']}}


async def _capture_asset(w, p, kind, ref):
    evidence = {'reference': {'kind': kind, **ref}}
    try:
        return await _read_asset(w, p, kind, ref, evidence)
    except (Exception, asyncio.CancelledError) as error:
        # Keep exactly the native responses already received, even when their
        # format/identity cannot establish a safe after-state. Never retry reads
        # or dispatch a subsequent mutation to manufacture better evidence.
        evidence['error'] = str(error) or type(error).__name__
        artifact = w.store.save('library-footprint-capture-failure', evidence)
        failure = ValueError(f'{evidence["error"]}; raw capture evidence artifact {artifact}')
        failure.capture_artifact_id = artifact
        raise failure from error


async def _read_asset(w, p, kind, ref, evidence):
    values = {'kind': kind, **ref}
    meta = await w.library_api(p, 'get', **values)
    evidence['metadata'] = meta
    if meta.get('uuid') != ref['uuid'] or meta.get('libraryUuid') != ref['libraryUuid']:
        raise ValueError('Native asset identity differs from the exact planned reference')
    source = await w.library_api(p, 'source', **values) if kind != 'device' else None
    evidence['source'] = source
    source_state = _source_state(source, kind, ref['uuid']) if source is not None else None
    export = await w.library_api(p, 'export', **values)
    evidence['export'] = export
    state = _export_state(export, kind, ref)
    if stable_meta(await w.library_api(p, 'get', **values)) != stable_meta(meta):
        raise ValueError('Asset changed while its backup was being read')
    if source is not None and await w.library_api(p, 'source', **values) != source:
        raise ValueError('Asset source changed while its backup was being read')
    return {'reference': {'kind': kind, **ref}, 'metadata': meta, 'source': source,
            'source_state': source_state, 'export': export, 'export_state': state}


def _root_asset(asset):
    ref = asset['reference']
    return asset['export_state']['root'][ref['kind'] + 's'][ref['uuid']]


def _source_members(asset):
    kind = asset['reference']['kind']
    suffix = '.esym' if kind == 'symbol' else '.efoo'
    return {path: digest for path, digest in asset['export_state']['members'].items() if path.lower().endswith(suffix)}


def _canonical_attributes(attributes):
    """Canonicalize native device attributes for comparison with exported .elibz device.json.

    Normalizes SymbolName/FootprintName caches between JSON strings and objects, and
    strips JLCEDA 4.1.x null placeholder keys ('Symbols': None, 'Footprints': None)
    retained by lib_Device.get after 3D/device modifications while omitted on export.
    Non-null values remain strictly compared.
    """
    if not isinstance(attributes, dict):
        raise ValueError('Native device attributes must be a complete object')
    result = deepcopy(attributes)
    for field in ('SymbolName', 'FootprintName'):
        if field in result:
            value = _json(result[field]) if isinstance(result[field], str) else result[field]
            if not isinstance(value, dict):
                raise ValueError('Library display cache must be a JSON object')
            result[field] = value
    for field in ('Symbols', 'Footprints'):
        if field in result and result[field] is None:
            result.pop(field)
    return result


def _verify_device_bundle(assets, ref):
    device = assets['device']
    root = _root_asset(device)
    attrs = root.get('attributes')
    native = (device['metadata'].get('property') or {}).get('otherProperty')
    if _canonical_attributes(attrs) != _canonical_attributes(native):
        raise ValueError('Independent device export attributes differ from native metadata')
    if attrs.get('Symbol') != assets['symbol']['reference']['uuid'] or attrs.get('Footprint') != ref['uuid']:
        raise ValueError('Independent device export does not resolve the exact symbol/footprint reference')
    if root.get('display_title') != device['metadata'].get('name'):
        raise ValueError('Independent device export name differs from native metadata')
    exported_refs = device['export_state']['inspection']['associations']
    if exported_refs['symbol']['uuid'] != assets['symbol']['reference']['uuid'] or exported_refs.get('footprint', {}).get('uuid') != ref['uuid']:
        raise ValueError('Independent device export associated source identity differs')
    target = assets['footprint'] if ref == {k: assets['footprint']['reference'][k] for k in ('uuid', 'libraryUuid')} else assets['old_footprint']
    for asset in (assets['symbol'], target):
        for path, digest in _source_members(asset).items():
            if device['export_state']['members'].get(path) != digest:
                raise ValueError('Device export associated source differs from independent library source')


async def capture(w, p, references=None):
    device = await _capture_asset(w, p, 'device', {'uuid': p['uuid'], 'libraryUuid': p['library_uuid']})
    refs = device_association_refs(device['metadata'], p['library_uuid'])
    if not refs.get('symbol') or not refs.get('footprint'):
        raise ValueError('An existing saved symbol and footprint are required')
    if references is None:
        references = {'symbol': refs['symbol'], 'old_footprint': refs['footprint'], 'footprint': p['footprint_ref']}
    assets = {'device': device}
    for label, ref in references.items():
        if ref['libraryUuid'] != p['library_uuid']:
            raise ValueError('All symbol/footprint references must belong to the same personal library')
        kind = 'symbol' if label == 'symbol' else 'footprint'
        assets[label] = await _capture_asset(w, p, kind, ref)
    _verify_device_bundle(assets, refs['footprint'])
    return assets


def _mapping(assets):
    symbol = assets['symbol']['export_state']['inspection']
    footprint = assets['footprint']['export_state']['inspection']
    # Keep all physical PADs. Repeated numbers represent electrically common
    # contacts; set comparison is only coverage, never a geometry representation.
    if not symbol['pin_numbers'] or set(symbol['pin_numbers']) != set(footprint['pad_numbers']):
        raise ValueError('Complete symbol pin numbers must match the target electrical pad numbers')
    return {'pin_numbers': symbol['pin_numbers'], 'pin_count': symbol['pin_count'],
            'pad_numbers': footprint['pad_numbers'], 'pad_count': footprint['pad_count'],
            'electrical_pad_count': footprint['electrical_pad_count'],
            'shared_pad_numbers': footprint['shared_pad_numbers'],
            'scope': 'Exact electrical number coverage; every duplicate physical PAD is retained'}


def _store_assets(w, assets, phase):
    result = {}
    for label, asset in assets.items():
        saved_asset = {key: deepcopy(value) for key, value in asset.items() if key not in ('source', 'export')}
        saved_asset['metadata_artifact_id'] = w.store.save('library-footprint-' + phase + '-metadata', asset['metadata'])
        saved_asset['export_artifact_id'] = w.store.save('library-footprint-' + phase + '-export', asset['export'])
        if asset['source'] is not None:
            saved_asset['source_artifact_id'] = w.store.save('library-footprint-' + phase + '-source', {'source': asset['source']})
        result[label] = saved_asset
    return result


async def plan(w, p):
    values = validate(p)
    await ready(w, p)
    assets = await capture(w, p)
    record = {'schema': SCHEMA, 'created_at': now(), 'values': values,
              'assets': _store_assets(w, assets, 'before'), 'mapping': _mapping(assets),
              'fingerprint': fingerprint({label: _snapshot(asset) for label, asset in assets.items()})}
    record['plan_hash'] = fingerprint(record)
    key = w.store.save('library-device-footprint-plan', record)
    return {'state': 'planned', 'plan_id': key, 'library_uuid': p['library_uuid'], 'uuid': p['uuid'],
            'footprint_ref': values['footprint_ref'], 'changes': values, 'mapping': record['mapping'],
            'backup_artifacts': {label: {k: v for k, v in asset.items() if k.endswith('_artifact_id')}
                                 for label, asset in record['assets'].items()},
            'scope': 'Personal library default association/descriptions only; saved geometry and placed instances are not modified'}


def saved(w, key):
    record = w.store.get(key)
    if (not matches_schema(record.get('schema'), SCHEMA)
            or record.get('plan_hash') != fingerprint({k: v for k, v in record.items() if k != 'plan_hash'})):
        raise ValueError('Invalid saved device footprint plan')
    validate(record['values'])
    return record


def _verify_source(before, after, description=None):
    if len(before) != len(after):
        raise ValueError('Native source record count changed outside the requested description')
    for old, new in zip(before, after):
        if old == new:
            continue
        expected = deepcopy(old)
        props = expected['properties']
        if description is not None:
            if old['header'].get('type') in ('META', 'DOCHEAD'):
                if 'description' in props:
                    props['description'] = description
                if isinstance(props.get('attributes'), dict) and 'Description' in props['attributes']:
                    props['attributes']['Description'] = description
            if old['header'].get('type') == 'ATTR' and props.get('key') == 'Description' and 'value' in props:
                props['value'] = description
        if expected != new:
            raise ValueError('Native source changed outside the requested description; geometry is unverified')


def _footprint_cache(value, ref, name):
    try:
        cache = _json(value) if isinstance(value, str) else value
    except ValueError as error:
        raise ValueError('Invalid saved FootprintName display cache') from error
    if (not isinstance(cache, dict) or set(cache) != {'uuid', 'name', 'source'} or cache['uuid'] != ref['uuid']
            or cache['source'] != '' or cache['name'] not in (name, name.lower())):
        raise ValueError('Saved FootprintName cache does not match the exact target footprint')


def _verify_after(record, current, footprint_ref, device_description=None, footprint_description=None):
    before = record['assets']
    same_old = before['old_footprint']['reference']['uuid'] == before['footprint']['reference']['uuid']
    for label in ('symbol', 'old_footprint', 'footprint'):
        old, new = before[label], current[label]
        desc = footprint_description if label == 'footprint' or label == 'old_footprint' and same_old else None
        expected = stable_meta(old['metadata'])
        if desc is not None:
            expected['description'] = desc
        if stable_meta(new['metadata']) != expected:
            raise ValueError('Unrequested library metadata changed: ' + label)
        _verify_source(old['source_state'], new['source_state'], desc)
        expected_root = deepcopy(old['export_state']['root'])
        root_asset = expected_root[old['reference']['kind'] + 's'][old['reference']['uuid']]
        if desc is not None and 'description' in root_asset:
            root_asset['description'] = desc
        if new['export_state']['root'] != expected_root or new['export_state']['members'] != old['export_state']['members']:
            raise ValueError('Independent library export changed geometry or unrequested metadata: ' + label)
    old_meta, new_meta = before['device']['metadata'], current['device']['metadata']
    actual_refs = device_association_refs(new_meta, record['values']['library_uuid'])
    if actual_refs.get('symbol') != {k: before['symbol']['reference'][k] for k in ('uuid', 'libraryUuid')} or actual_refs.get('footprint') != footprint_ref:
        raise ValueError('Saved device association does not match the requested exact footprint')
    old, new = stable_meta(old_meta), stable_meta(new_meta)
    for item in (old, new):
        for field in ('footprint', 'footprintUuid', 'footprintLibraryUuid'):
            item['association'].pop(field, None)
    attrs = new.get('property', {}).get('otherProperty', {})
    target = current['footprint'] if footprint_ref['uuid'] == current['footprint']['reference']['uuid'] else current['old_footprint']
    _footprint_cache(attrs.get('FootprintName'), footprint_ref, target['metadata']['name'])
    patch = {'Footprint': footprint_ref['uuid'], 'FootprintName': attrs['FootprintName']}
    if device_description is not None:
        old['description'] = device_description
        patch['Description'] = device_description
    old.setdefault('property', {}).setdefault('otherProperty', {}).update(patch)
    for value in (old, new):
        value['property']['otherProperty'] = _canonical_attributes(value['property']['otherProperty'])
    if old != new:
        raise ValueError('Unrequested device metadata changed or requested description failed to persist')
    old_root = deepcopy(before['device']['export_state']['root'])
    device = old_root['devices'][record['values']['uuid']]
    export_patch = {**patch, 'FootprintName': _root_asset(current['device'])['attributes']['FootprintName']}
    device['attributes'].update(export_patch)
    if device_description is not None and 'description' in device:
        device['description'] = device_description
    old_uuid = before['old_footprint']['reference']['uuid']
    if footprint_ref['uuid'] != old_uuid:
        old_root['footprints'].pop(old_uuid)
    old_root['footprints'][footprint_ref['uuid']] = deepcopy(_root_asset(target))
    after_root = deepcopy(current['device']['export_state']['root'])
    for value in (old_root, after_root):
        target_device = value['devices'][record['values']['uuid']]
        target_device['attributes'] = _canonical_attributes(target_device['attributes'])
    expected_device = old_root['devices'][record['values']['uuid']]
    actual_device = after_root['devices'][record['values']['uuid']]
    # Native DEVICE.UPDATE owns these root revision fields; attributes and
    # associated assets with the same key names remain part of the exact diff.
    for field in ('ticket', 'updateTime'):
        if (field in expected_device) != (field in actual_device):
            raise ValueError('Device export revision field presence changed: ' + field)
        if field in expected_device:
            old_revision, new_revision = expected_device[field], actual_device[field]
            if (type(old_revision) is not int or type(new_revision) is not int
                    or old_revision < 0 or new_revision < old_revision):
                raise ValueError('Invalid device export revision: ' + field)
            expected_device[field] = new_revision
    if after_root != old_root:
        raise ValueError('Independent device export changed unrequested metadata')
    expected_members = deepcopy(before['device']['export_state']['members'])
    if footprint_ref['uuid'] != old_uuid:
        for path in _source_members(before['old_footprint']):
            expected_members.pop(path, None)
        for path, digest in target['export_state']['members'].items():
            if path in expected_members and expected_members[path] != digest:
                raise ValueError('Target footprint export resources collide with existing device resources')
            expected_members[path] = digest
    if current['device']['export_state']['members'] != expected_members:
        raise ValueError('Device export contains changed or unexpected symbol/footprint/resource bytes')


async def _apply_locked(w, request, record):
    key = request['plan_id']
    previous = w.store.library_run(key)
    if previous:
        return {**previous, 'replayed': False, 'current_state_verified': False}
    p = {**request, **record['values']}
    await ready(w, p)
    refs = {label: {k: asset['reference'][k] for k in ('uuid', 'libraryUuid')}
            for label, asset in record['assets'].items() if label != 'device'}
    current = await capture(w, p, refs)
    if fingerprint({label: _snapshot(asset) for label, asset in current.items()}) != record['fingerprint']:
        raise ValueError('Device or associated asset changed since preview; replan without writing')
    receipt = {'plan_id': key, 'state': 'incomplete', 'current_state_verified': False,
               'library_uuid': p['library_uuid'], 'uuid': p['uuid'], 'footprint_ref': p['footprint_ref'],
               'before_assets': _store_assets(w, current, 'apply-before'), 'steps': [], 'warnings': []}
    w.store.library_run(key, receipt)

    async def mutate(mode, **values):
        step = {'mode': mode, 'state': 'intent', 'at': now()}
        receipt['steps'].append(step)
        w.store.library_run(key, receipt)
        result = await w.library_api(p, mode, plan_id=key, **values)
        if not isinstance(result, dict) or result.get('accepted') is not True:
            raise ValueError('Native library update was not acknowledged; do not replay')
        step['state'] = 'accepted'
        w.store.library_run(key, receipt)

    try:
        fp = current['footprint']
        fp_desc = p.get('footprint_description')
        old_ref = refs['old_footprint']
        if fp_desc is not None and fp_desc != fp['metadata'].get('description'):
            await mutate('footprint_description_update', **fp['reference'], expected=fp['metadata'], description=fp_desc)
            current = await capture(w, p, refs)
            receipt['after_assets'] = _store_assets(w, current, 'after-footprint-description')
            w.store.library_run(key, receipt)
            _verify_after(record, current, old_ref, footprint_description=fp_desc)
        device = current['device']
        if old_ref != p['footprint_ref'] or 'description' in p and p['description'] != device['metadata'].get('description'):
            optional = {'description': p['description']} if 'description' in p else {}
            await mutate('device_footprint_update', **device['reference'], expected=device['metadata'],
                         footprint_ref=p['footprint_ref'], expected_footprint=current['footprint']['metadata'], **optional)
        current = await capture(w, p, refs)
        receipt['after_assets'] = _store_assets(w, current, 'after')
        _verify_after(record, current, p['footprint_ref'], p.get('description'), fp_desc)
        receipt.update(state='updated', current_state_verified=True, finished_at=now(), mapping=_mapping(current),
                       verification={'exact_footprint_reference': True, 'independent_device_export': True,
                                     'symbol_geometry_unchanged': True, 'old_footprint_geometry_unchanged': True,
                                     'target_footprint_geometry_unchanged': True, 'all_physical_pads_retained': True},
                       limitations=['Library defaults only; placed project instances are not updated'])
    except (Exception, asyncio.CancelledError) as error:
        receipt.update(state='partial', current_state_verified=False, warnings=[str(error) or type(error).__name__])
        if getattr(error, 'capture_artifact_id', None):
            receipt['diagnostic_artifact_id'] = error.capture_artifact_id
    finally:
        w.store.library_run(key, receipt)
    return receipt


async def apply(w, p):
    record = saved(w, p['plan_id'])
    # Production service holds a whole-library workflow lease. The plan lock
    # also prevents two direct callers passing the receipt check concurrently.
    locks = w.service.mutation_locks
    async with locks.setdefault(('library-device-footprint', p['plan_id']), asyncio.Lock()):
        return await _apply_locked(w, p, record)

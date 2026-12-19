"""Backed-up, exact deletion of one locally recorded EXIAOR EDA personal device."""
import asyncio
from copy import deepcopy
import re

from .library_identity import APP_ID, LEGACY_OWNER, matches_schema, plan_owner
from .library_export import _identity, _json, _members, _raw, inspect_library_export
from .library_models import capture, snapshot_hash, stable_meta
from .store import fingerprint, now
from .updates import version

SCHEMA = 'exiaor-eda-mcp-library-device-delete-v1'


def validate(p):
    for key in ('library_uuid', 'uuid'):
        _identity(p.get(key), key)
    name = p.get('name')
    if not isinstance(name, str) or not name.strip() or len(name) > 255 or any(ord(c) < 32 for c in name):
        raise ValueError('An exact printable device name is required')
    return {key: p[key] for key in ('library_uuid', 'uuid', 'name')}


async def ready(w, p):
    if version(w.service.extensions.get(p['session'], {}).get('version', '0.0.0')) < (0, 1, 85):
        raise ValueError('Exact device deletion requires EDA runtime 0.1.85 or newer')
    if (await w.library_api(p, 'libraries')).get('personal_library') != p['library_uuid']:
        raise ValueError('Device deletion is restricted to the current personal library')


def ownership(w, p, meta):
    if meta.get('name') != p['name']:
        raise ValueError('Exact device name does not match')
    props = (meta.get('property') or {}).get('otherProperty') or {}
    owner = APP_ID if f'{APP_ID} Plan' in props else LEGACY_OWNER
    key = props.get(f'{owner} Plan')
    if (props.get(f'{owner} Origin') != 'custom-library' or not isinstance(key, str)
            or not re.fullmatch('[a-f0-9]{32}', key)
            or f'{owner} plan {key}; source:' not in (meta.get('description') or '')):
        raise ValueError('Device must carry its original library creation marker')
    plan = w.library_saved_plan(key)
    receipt = w.store.library_run(key)
    asset = ((receipt or {}).get('assets') or {}).get('device') or {}
    if (owner != plan_owner(plan) or plan['library_uuid'] != p['library_uuid'] or plan['spec'].get('name') != p['name']
            or plan['spec'].get('kind') != 'device' or not receipt
            or receipt.get('plan_id') != key or receipt.get('library_uuid') != p['library_uuid']
            or receipt.get('spec_hash') != plan['spec_hash'] or receipt.get('state') != 'created'
            or asset.get('uuid') != p['uuid'] or asset.get('libraryUuid') != p['library_uuid']
            or asset.get('kind') != 'device'):
        raise ValueError('No matching completed local device creation receipt')
    return key


async def dependencies(w, p, meta):
    refs = []
    association = meta.get('association') or {}
    for kind in ('symbol', 'footprint'):
        ref = association.get(kind)
        if not ref and association.get(kind + 'Uuid'):
            ref = {'uuid': association[kind + 'Uuid'], 'libraryUuid': p['library_uuid']}
        if ref:
            refs.append({'kind': kind, 'uuid': ref.get('uuid'), 'libraryUuid': ref.get('libraryUuid')})
    model = ((meta.get('property') or {}).get('otherProperty') or {}).get('3D Model')
    if model:
        parts = model.split('|')
        if len(parts) > 2:
            raise ValueError('Invalid associated model identity')
        refs.append({'kind': 'model3d', 'uuid': parts[0], 'libraryUuid': parts[1] if len(parts) == 2 else p['library_uuid']})
    records = []
    for ref in refs:
        _identity(ref['uuid'], 'dependency uuid')
        _identity(ref['libraryUuid'], 'dependency library UUID')
        value = await w.library_api(p, 'get', **ref)
        if value.get('uuid') != ref['uuid'] or value.get('libraryUuid') != ref['libraryUuid']:
            raise ValueError('Associated dependency identity does not match')
        records.append({'reference': ref, 'metadata': stable_meta(value)})
    return records


async def capture_backup(w, p):
    meta, export, state = await capture(w, p)
    # A UUID-only JSON record is not a restorable backup. Validate the observed
    # native archive and its associated symbol/footprint sources before removal.
    verified = inspect_library_export(export, 'device', p['uuid'], p['library_uuid'])
    root = _json(_members(_raw(export))['device.json'].decode('utf-8-sig'))
    asset = root['devices'][p['uuid']]
    props = (meta.get('property') or {}).get('otherProperty') or {}
    if asset.get('display_title') != meta.get('name') or asset.get('attributes') != props:
        raise ValueError('Deletion backup device name or attributes do not match native metadata')
    for kind, field in (('symbol', 'Symbol'), ('footprint', 'Footprint')):
        association = meta.get('association') or {}
        uuid = (association.get(kind) or {}).get('uuid') or association.get(kind + 'Uuid')
        if (asset['attributes'].get(field) or None) != (uuid or None):
            raise ValueError('Deletion backup association does not match native metadata')
    return meta, export, state, verified


async def plan(w, p):
    values = validate(p)
    await ready(w, p)
    meta, export, state, backup_verification = await capture_backup(w, p)
    creation = ownership(w, p, meta)
    protected = await dependencies(w, p, meta)
    record = {'schema': SCHEMA, 'created_at': now(), 'values': values, 'metadata': meta,
              'creation_plan_id': creation, 'dependencies': protected,
              'before_export': w.store.save('library-device-delete-backup', export),
              'fingerprint': snapshot_hash(meta, state), 'backup_verification': backup_verification}
    record['plan_hash'] = fingerprint(record)
    key = w.store.save('library-device-delete-plan', record)
    return {'state': 'planned', 'plan_id': key, **values, 'creation_plan_id': creation,
            'before_export_artifact_id': record['before_export'],
            'preserved_dependencies': [r['reference'] for r in protected],
            'scope': 'Delete only this device; keep symbol, footprint, model and project copies'}


def saved(w, key):
    record = w.store.get(key)
    if (not matches_schema(record.get('schema'), SCHEMA)
            or record.get('plan_hash') != fingerprint({k: v for k, v in record.items() if k != 'plan_hash'})):
        raise ValueError('Invalid saved device deletion plan')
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
    meta, export, state, backup_verification = await capture_backup(w, p)
    creation = ownership(w, p, meta)
    if creation != record['creation_plan_id'] or snapshot_hash(meta, state) != record['fingerprint']:
        raise ValueError('Device changed since preview; replan without deleting')
    if await dependencies(w, p, meta) != record['dependencies']:
        raise ValueError('Associated dependency changed since preview; replan without deleting')
    receipt = {'plan_id': key, 'state': 'incomplete', **record['values'], 'creation_plan_id': creation,
               'before_export_artifact_id': w.store.save('library-device-delete-backup', export),
               'before_metadata_artifact_id': w.store.save('library-device-delete-metadata', meta),
               'backup_verification': backup_verification,
               'preserved_dependencies': deepcopy(record['dependencies']),
               'steps': [{'mode': 'device_delete', 'state': 'intent'}], 'warnings': []}
    w.store.library_run(key, receipt)
    try:
        result = await w.library_api(p, 'device_delete', kind='device', libraryUuid=p['library_uuid'],
                                    uuid=p['uuid'], name=p['name'], plan_id=key,
                                    creation_plan_id=creation, expected=meta)
        if not isinstance(result, dict) or result.get('accepted') is not True:
            raise ValueError('Host did not acknowledge device deletion; do not retry')
        receipt['steps'][0]['state'] = 'accepted'
        w.store.library_run(key, receipt)
        absent = False
        for delay in (0, .15, .35):
            if delay:
                await asyncio.sleep(delay)
            check = await w.library_api(p, 'exists', kind='device', libraryUuid=p['library_uuid'], uuid=p['uuid'])
            if check.get('exists') is False:
                absent = True
                break
        if not absent:
            raise ValueError('Device absence is unverified after deletion')
        if await dependencies(w, p, meta) != record['dependencies']:
            raise ValueError('Associated dependency changed after device deletion')
        receipt.update(state='deleted', current_state_verified=True,
                       verification={'absence': True, 'dependencies_unchanged': True}, finished_at=now())
    except (Exception, asyncio.CancelledError) as error:
        receipt.update(state='delete_partial', current_state_verified=False, warnings=[str(error) or type(error).__name__])
    finally:
        w.store.library_run(key, receipt)
    return receipt

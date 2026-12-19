"""Journaled import of one local STEP file or STEP archive into the personal 3D library."""
import asyncio
import base64
import hashlib
from pathlib import Path
import re
from zipfile import ZipFile

from .library_identity import matches_schema
from .store import fingerprint, now
from .updates import version
from .library_file import file_spec, file_plan

SCHEMA = 'exiaor-eda-mcp-library-model-import-v1'
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_STEP_BYTES = 24 * 1024 * 1024


def _file(path, expected_sha256):
    candidate = Path(path)
    if not candidate.is_absolute() or candidate.is_symlink() or candidate.suffix.lower() not in {'.zip', '.step', '.stp'}:
        raise ValueError('Import requires an explicit local STEP or ZIP path')
    data = candidate.read_bytes()
    if not 100 <= len(data) <= MAX_ARCHIVE_BYTES:
        raise ValueError('Model archive size is outside the bounded import range')
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise ValueError('Model archive changed since the plan')
    if candidate.suffix.lower() in {'.step', '.stp'}:
        if not data[:64].lstrip().startswith(b'ISO-10303-21;'):
            raise ValueError('File is not a STEP exchange file')
        return data, candidate.name
    with ZipFile(candidate) as archive:
        entries = [item for item in archive.infolist() if not item.is_dir()]
        if len(entries) != 1 or not re.fullmatch(r'[A-Za-z0-9_.-]+\.(step|stp)', entries[0].filename, re.I):
            raise ValueError('Archive must contain exactly one flat STEP file')
        if entries[0].file_size > MAX_STEP_BYTES or entries[0].file_size < 100:
            raise ValueError('STEP member size is outside the bounded import range')
        head = archive.open(entries[0]).read(64)
        if not head.lstrip().startswith(b'ISO-10303-21;'):
            raise ValueError('Archive member is not a STEP exchange file')
    return data, entries[0].filename


def _values(p):
    for key in ('session', 'library_uuid', 'path', 'name', 'source', 'sha256'):
        if not isinstance(p.get(key), str) or not p[key].strip():
            raise ValueError(f'{key} is required')
    if not re.fullmatch(r'[a-f0-9]{32}', p['library_uuid']):
        raise ValueError('Explicit personal library UUID required')
    if not re.fullmatch(r'[a-f0-9]{64}', p['sha256']):
        raise ValueError('Expected SHA-256 is required')
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', p['name']):
        raise ValueError('Use a bounded model name')
    if len(p['source']) > 2000:
        raise ValueError('Model provenance is too long')
    return {key: p[key] for key in ('library_uuid', 'path', 'name', 'source', 'sha256')}


async def plan(w, p):
    values = _values(p)
    if version(w.service.extensions.get(p['session'], {}).get('version', '0.0.0')) < (0, 1, 71):
        raise ValueError('3D import requires EDA runtime 0.1.71 or newer')
    libraries = await w.library_api(p, 'libraries')
    if libraries.get('personal_library') != values['library_uuid']:
        raise ValueError('3D import is restricted to the current personal library')
    data, member = _file(values['path'], values['sha256'])
    existing = await w.library_api(p, 'search', kind='model3d', libraryUuid=values['library_uuid'], query=values['name'], page=1)
    if any(str(item.get('name', '')).lower() == values['name'].lower() for item in existing):
        raise ValueError('Model name already exists; inspect before importing')
    record = {'schema': SCHEMA, 'values': values, 'member': member, 'bytes': len(data), 'created_at': now()}
    record['plan_hash'] = fingerprint(record)
    key = w.store.save('library-model-import-plan', record)
    return {'state': 'planned', 'plan_id': key, 'library_uuid': values['library_uuid'], 'name': values['name'],
            'archive_bytes': len(data), 'member': member, 'sha256': values['sha256'], 'source': values['source']}


def saved(w, key):
    record = w.store.get(key)
    if not matches_schema(record.get('schema'), SCHEMA) or record.get('plan_hash') != fingerprint({k: v for k, v in record.items() if k != 'plan_hash'}):
        raise ValueError('Invalid saved model import plan')
    return record


async def apply(w, p):
    key = p['plan_id']
    record = saved(w, key)
    previous = w.store.library_run(key)
    if previous:
        return {**previous, 'replayed': False, 'current_state_verified': False}
    values = record['values']
    p = {**p, 'library_uuid': values['library_uuid']}
    if version(w.service.extensions.get(p['session'], {}).get('version', '0.0.0')) < (0, 1, 71):
        raise ValueError('3D import requires EDA runtime 0.1.71 or newer')
    libraries = await w.library_api(p, 'libraries')
    if libraries.get('personal_library') != values['library_uuid']:
        raise ValueError('Personal library identity changed')
    data, member = _file(values['path'], values['sha256'])
    if member != record['member'] or len(data) != record['bytes']:
        raise ValueError('Model archive changed since the plan')
    existing = await w.library_api(p, 'search', kind='model3d', libraryUuid=values['library_uuid'], query=values['name'], page=1)
    if any(str(item.get('name', '')).lower() == values['name'].lower() for item in existing):
        raise ValueError('Model name already exists; inspect before importing')
    receipt = {'state': 'incomplete', 'plan_id': key, 'warnings': [], 'steps': [], 'current_state_verified': False}
    w.store.library_run(key, receipt)
    try:
        receipt['steps'].append({'mode': 'model_import', 'state': 'intent'})
        w.store.library_run(key, receipt)
        imported = await w.library_api(p, 'model_import', kind='model3d', libraryUuid=values['library_uuid'],
                                       plan_id=key, name=values['name'], filename=Path(values['path']).name,
                                       base64=base64.b64encode(data).decode('ascii'), _timeout=180)
        receipt['steps'][-1]['state'] = 'accepted'
        receipt['model_ref'] = {'uuid': imported['uuid'], 'libraryUuid': imported['libraryUuid']}
        w.store.library_run(key, receipt)
        model = await w.library_api(p, 'get', kind='model3d', **receipt['model_ref'])
        if model.get('uuid') != imported['uuid'] or model.get('libraryUuid') != values['library_uuid']:
            raise ValueError('Imported model identity did not resolve')
        receipt['metadata_artifact_id'] = w.store.save('library-model-metadata', model)
        receipt.update(state='created', current_state_verified=True, name=model.get('name'),
                       verification={'model_metadata_resolves': True, 'mesh_verified': False},
                       limitations=['Model appearance and footprint alignment require 3D inspection'])
    except (Exception, asyncio.CancelledError) as error:
        receipt.update(state='partial', warnings=[str(error) or type(error).__name__])
    finally:
        w.store.library_run(key, receipt)
    return receipt

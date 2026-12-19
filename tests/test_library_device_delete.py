"""Exercise the public guarded workflow with an isolated native host and real store."""
import base64
from copy import deepcopy
import io
import json
import zipfile

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


P = {'session': 's', 'library_uuid': 'personal', 'uuid': 'device', 'name': 'Old socket'}


class Host:
    def __init__(self, path):
        self.service = Service(Settings(path, 18799, 'fixture-only'))
        self.service.extensions['s'] = {'version': '0.1.85', 'instance_id': 'fixture-host'}
        self.w = self.service.workflows
        self.store = self.service.store
        self.creation = self.w.library_plan({'library_uuid': 'personal', 'spec': {
            'kind': 'device', 'name': P['name'], 'source': 'Fixture dimensions',
            'symbol': {'pins': [{'number': '1'}]},
            'footprint': {'pads': [{'number': '1', 'x': 0, 'y': 0, 'width': 2, 'height': 2, 'drill': 1}]},
        }})['plan_id']
        self.store.library_run(self.creation, {'plan_id': self.creation, 'state': 'created',
            'library_uuid': 'personal', 'spec_hash': self.store.get(self.creation)['spec_hash'],
            'assets': {'device': {'uuid': 'device', 'libraryUuid': 'personal', 'kind': 'device'}}})
        self.meta = {'uuid': 'device', 'libraryUuid': 'personal', 'name': P['name'],
            'description': f'exiaor-eda-mcp plan {self.creation}; source: Fixture dimensions',
            'association': {'symbol': {'uuid': 'symbol', 'libraryUuid': 'personal'},
                            'footprint': {'uuid': 'footprint', 'libraryUuid': 'personal'}},
            'property': {'otherProperty': {'exiaor-eda-mcp Origin': 'custom-library', 'exiaor-eda-mcp Plan': self.creation,
                                          'Symbol': 'symbol', 'Footprint': 'footprint',
                                          '3D Model': 'model'}}}
        self.assets = {('symbol', 'symbol'): {'uuid': 'symbol', 'libraryUuid': 'personal', 'name': 'symbol'},
            ('footprint', 'footprint'): {'uuid': 'footprint', 'libraryUuid': 'personal', 'name': 'footprint'},
            ('model3d', 'model'): {'uuid': 'model', 'libraryUuid': 'personal', 'name': 'shared model'}}
        self.deleted = False
        self.calls = []
        self.failure = None
        self.bad_backup = False
        self.w.library_api = self.api

    async def api(self, p, mode, **v):
        self.calls.append((mode, deepcopy(v)))
        if mode == 'libraries':
            return {'personal_library': 'personal'}
        if mode == 'get':
            return deepcopy(self.meta if v['kind'] == 'device' else self.assets[(v['kind'], v['uuid'])])
        if mode == 'export':
            if self.bad_backup:
                out = io.BytesIO()
                with zipfile.ZipFile(out, 'w') as archive:
                    archive.writestr('device.json', json.dumps({'devices': {'device': {'uuid': 'device'}}}))
                return {'kind': 'file', 'base64': base64.b64encode(out.getvalue()).decode()}
            out = io.BytesIO()
            with zipfile.ZipFile(out, 'w') as archive:
                archive.writestr('device.json', json.dumps({'devices': {'device': {
                    'uuid': 'device', 'path': 'personal', 'display_title': self.meta['name'],
                    'attributes': self.meta['property']['otherProperty']}},
                    'symbols': {'symbol': {'uuid': 'symbol', 'path': 'personal'}},
                    'footprints': {'footprint': {'uuid': 'footprint', 'path': 'personal'}}}))
                symbol = [['DOCTYPE', 'SYMBOL', '1.1'], ['PART', 'Socket.1', {}],
                    ['PIN', 'p1', 0, None, -30, 0, 20, 0], ['ATTR', 'a1', 'p1', 'NUMBER', '1']]
                footprint = [['DOCTYPE', 'FOOTPRINT', '1.8'], ['PAD', 'e1', 0, '', 12, '1', 0, 0, 0,
                    ['ROUND', 39.37, 39.37], ['ELLIPSE', 70.866, 70.866], [], 0, 0, 0, 1, 0, None, None, None, None, 0]]
                archive.writestr('SYMBOL/symbol.esym', '\n'.join(json.dumps(r) for r in symbol))
                archive.writestr('FOOTPRINT/footprint.efoo', '\n'.join(json.dumps(r) for r in footprint))
            return {'kind': 'file', 'base64': base64.b64encode(out.getvalue()).decode()}
        if mode == 'device_delete':
            assert v['expected'] == self.meta
            if self.failure == 'timeout':
                raise TimeoutError('Uncertain delete')
            if self.failure == 'refused':
                return {'accepted': False}
            if self.failure != 'still_exists':
                self.deleted = True
            if self.failure == 'dependency_changed':
                self.assets[('model3d', 'model')]['name'] = 'unexpected change'
            return {'accepted': True}
        if mode == 'exists':
            if self.failure == 'unavailable':
                raise OSError('Cannot establish library access')
            return {'exists': not self.deleted}
        raise AssertionError(mode)

    async def plan(self, **patch):
        return await self.service.dispatch('library.device_delete_plan', {**P, **patch})

    async def apply(self, key):
        return await self.service.dispatch('library.device_delete_apply', {'session': 's', 'plan_id': key})


@pytest.mark.asyncio
async def test_delete_exact_owned_device_preserves_dependencies_and_backup(tmp_path):
    h = Host(tmp_path)
    dependencies = deepcopy(h.assets)
    plan = await h.plan()
    assert not h.deleted
    result = await h.apply(plan['plan_id'])
    assert result['state'] == 'deleted' and result['verification']['absence'] is True
    assert h.assets == dependencies
    archive = h.store.get(result['before_export_artifact_id'])
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(archive['base64']))) as backup:
        assert 'device' in json.loads(backup.read('device.json'))['devices']
    deletes = [(mode, v) for mode, v in h.calls if mode == 'device_delete']
    assert len(deletes) == 1
    assert deletes[0][1]['kind'] == 'device' and deletes[0][1]['uuid'] == 'device'
    assert deletes[0][1]['creation_plan_id'] == h.creation
    await h.apply(plan['plan_id'])
    assert len([mode for mode, _ in h.calls if mode == 'device_delete']) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['name', 'foreign', 'marker', 'receipt', 'receipt_identity', 'receipt_hash'])
async def test_reject_unowned_or_inexact_target_before_delete(tmp_path, case):
    h = Host(tmp_path)
    p = {}
    if case == 'name': p['name'] = 'Other socket'
    if case == 'foreign': p['library_uuid'] = 'foreign'
    if case == 'marker': h.meta['description'] = 'unmarked'
    if case == 'receipt': h.store.db.execute('DELETE FROM library_runs')
    if case in {'receipt_identity', 'receipt_hash'}:
        receipt = h.store.library_run(h.creation)
        if case == 'receipt_identity': receipt['assets']['device']['uuid'] = 'other'
        else: receipt['spec_hash'] = 'wrong'
        h.store.library_run(h.creation, receipt)
    with pytest.raises(ValueError):
        await h.plan(**p)
    assert not h.deleted and not any(mode == 'device_delete' for mode, _ in h.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['device', 'dependency'])
async def test_stale_preview_blocks_delete(tmp_path, case):
    h = Host(tmp_path)
    p = await h.plan()
    (h.meta if case == 'device' else h.assets[('model3d', 'model')])['name'] = 'changed'
    with pytest.raises(ValueError, match='changed|name'):
        await h.apply(p['plan_id'])
    assert not any(mode == 'device_delete' for mode, _ in h.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['timeout', 'refused', 'still_exists', 'unavailable', 'dependency_changed'])
async def test_uncertain_delete_never_replays_and_is_not_reported_success(tmp_path, case):
    h = Host(tmp_path)
    p = await h.plan()
    h.failure = case
    result = await h.apply(p['plan_id'])
    assert result['state'] == 'delete_partial' and result['warnings']
    before = len(h.calls)
    again = await h.apply(p['plan_id'])
    assert again['current_state_verified'] is False and len(h.calls) == before


@pytest.mark.asyncio
async def test_old_runtime_rejected_before_delete(tmp_path):
    h = Host(tmp_path)
    h.service.extensions['s']['version'] = '0.1.84'
    with pytest.raises(ValueError, match='0.1.85'):
        await h.plan()
    assert not h.calls


@pytest.mark.asyncio
async def test_tampered_saved_plan_cannot_redirect_delete(tmp_path):
    h = Host(tmp_path)
    p = await h.plan()
    get = h.store.get
    def altered(key):
        value = get(key)
        if key == p['plan_id']:
            value['values']['uuid'] = 'other-device'
        return value
    h.store.get = altered
    with pytest.raises(ValueError, match='Invalid saved'):
        await h.apply(p['plan_id'])
    assert not any(mode == 'device_delete' for mode, _ in h.calls)


@pytest.mark.asyncio
async def test_delete_job_derives_scope_from_saved_plan(tmp_path):
    h = Host(tmp_path)
    p = await h.plan()
    submitted = h.service.jobs.submit('library.device_delete_apply', {'session': 's', 'plan_id': p['plan_id']})
    import asyncio
    await asyncio.gather(*list(h.service.jobs.tasks.values()))
    result = h.service.jobs.status(submitted['job_id'])
    assert result['project_id'] == 'library:personal'
    assert result['result']['state'] == 'deleted'


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['plan', 'apply'])
async def test_incomplete_export_cannot_be_used_as_deletion_backup(tmp_path, stage):
    h = Host(tmp_path)
    plan = await h.plan() if stage == 'apply' else None
    h.bad_backup = True
    with pytest.raises(ValueError):
        if stage == 'plan':
            await h.plan()
        else:
            await h.apply(plan['plan_id'])
    assert not any(mode == 'device_delete' for mode, _ in h.calls)

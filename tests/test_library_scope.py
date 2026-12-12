"""Library ownership, persisted-reference preflight, and retry boundaries.

All native calls are isolated fakes; these tests never connect to EDA or touch
the user's library, open documents, processes, or canonical service profile.
"""
import base64
from copy import deepcopy
import io
import json
import zipfile

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.fixture
def service(tmp_path):
    value = Service(Settings(tmp_path, 18799, 'fixture-only'))
    yield value
    value.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('document_type, path', [
    (2, 'sch_PrimitivePin.create'),
    (2, 'sys_FileManager.setDocumentSource'),
    (4, 'pcb_PrimitivePad.create'),
    (4, 'sys_FileManager.setDocumentSource'),
])
async def test_external_raw_writes_reject_active_existing_library_before_host_calls(
        service, document_type, path):
    service.extensions['session'] = {
        'version': '0.1.21',
        'document': {'id': 'existing-library-object', 'project_id': None, 'type': document_type},
    }
    calls = []

    async def host(session, action, parameters, timeout=40):
        calls.append((action, parameters))
        return {'unexpected': 'native call'}

    service.call = host
    with pytest.raises(ValueError, match='cannot modify library editor'):
        await service.dispatch('api.call', {
            'session': 'session', 'document_id': 'existing-library-object',
            'path': path, 'args': [], 'allow_write': True,
        })
    assert calls == []
    assert not service.active_operations
    assert service.coordinator.snapshot()['active'] == []


@pytest.mark.asyncio
async def test_external_schematic_write_retains_target_and_runtime_type_guard(service):
    service.extensions['session'] = {
        'version': '0.1.21',
        'document': {'id': 'page-1', 'project_id': 'project-1', 'type': 1},
    }
    calls = []

    async def host(session, action, parameters, timeout=40):
        calls.append((action, parameters))
        return {'accepted': True}

    service.call = host
    result = await service.dispatch('api.call', {
        'session': 'session', 'document_id': 'page-1', 'project_id': 'project-1',
        'path': 'eda.sch_PrimitiveWire.create', 'args': [[[0, 0], [10, 0]]],
        'allow_write': True,
    })
    assert result == {'accepted': True}
    assert len(calls) == 1
    action, parameters = calls[0]
    assert action == 'api.call'
    assert parameters['path'] == 'sch_PrimitiveWire.create'
    assert parameters['document_id'] == 'page-1'
    assert parameters['project_id'] == 'project-1'
    assert parameters['document_write_only'] is True


def symbol_export(numbers, uuid='existing-symbol'):
    """Small independent native archive, parsed by the real export verifier."""
    rows = [['DOCTYPE', 'SYMBOL', '1.1'], ['PART', 'Part1', {}]]
    for index, number in enumerate(numbers):
        pin = f'pin-{index}'
        rows.extend([
            ['PIN', pin, None, None, 0, -10*index, 20, 0],
            ['ATTR', f'number-{index}', pin, 'NUMBER', number],
            ['ATTR', f'name-{index}', pin, 'NAME', number],
        ])
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('symbol.json', json.dumps({
            'symbols': {uuid: {'uuid': uuid, 'path': 'personal'}},
        }))
        archive.writestr(f'SYMBOL/{uuid}.esym', '\n'.join(json.dumps(row) for row in rows))
    return {'kind': 'file', 'base64': base64.b64encode(stream.getvalue()).decode('ascii')}


def referenced_spec(with_footprint=True):
    raw = {
        'kind': 'device', 'name': 'Scope fixture', 'source': 'Isolated scope test',
        'symbol_ref': {'uuid': 'existing-symbol', 'libraryUuid': 'personal'},
    }
    if with_footprint:
        raw['footprint'] = {'pads': [
            {'number': '1', 'x': 0, 'y': 0, 'width': 2, 'height': 2, 'drill': 1},
            {'number': '2', 'x': 3, 'y': 0, 'width': 2, 'height': 2, 'drill': 1},
        ]}
    return raw


@pytest.mark.asyncio
async def test_reference_mismatch_uses_persisted_export_before_any_create_or_editor_change(service):
    workflow = service.workflows
    plan = workflow.library_plan({'spec': referenced_spec(), 'library_uuid': 'personal'})
    calls = []

    async def host(p, mode, **args):
        calls.append((mode, deepcopy(args)))
        if mode == 'current':
            return {'tabId': 'already-open-unsaved-reference'}
        if mode == 'libraries':
            return {'personal_library': 'personal', 'libraries': []}
        if mode == 'search':
            return []
        if mode == 'get':
            assert args['uuid'] == 'existing-symbol'
            return {'uuid': 'existing-symbol', 'libraryUuid': 'personal'}
        if mode == 'export':
            assert args['uuid'] == 'existing-symbol'
            return symbol_export(['1', '3'])
        raise AssertionError(f'Unexpected native operation before failed preflight: {mode}')

    workflow.library_api = host
    with pytest.raises(ValueError, match='pins and footprint pads do not match'):
        await workflow.library_apply({'session': 'session', 'plan_id': plan['plan_id']})
    assert [mode for mode, _ in calls].count('export') == 1
    assert not {'create', 'classification', 'open', 'inspect', 'draw', 'save', 'close'} & {
        mode for mode, _ in calls}
    assert service.store.library_run(plan['plan_id']) is None


@pytest.mark.asyncio
async def test_valid_existing_reference_is_never_opened_or_closed_during_creation(service):
    workflow = service.workflows
    plan = workflow.library_plan({'spec': referenced_spec(False), 'library_uuid': 'personal'})
    calls = []

    async def host(p, mode, **args):
        calls.append((mode, deepcopy(args)))
        if mode == 'current':
            return {'tabId': 'already-open-unsaved-reference'}
        if mode == 'libraries':
            return {'personal_library': 'personal', 'libraries': []}
        if mode == 'search':
            return []
        if mode == 'get':
            return {'uuid': 'existing-symbol', 'libraryUuid': 'personal'}
        if mode == 'export':
            return symbol_export(['1', '2'])
        if mode == 'classification':
            return []
        if mode == 'create':
            assert args['kind'] == 'device'
            assert args['association']['symbol'] == referenced_spec(False)['symbol_ref']
            raise TimeoutError('Fixture device create outcome is unknown')
        if mode == 'restore':
            assert args['tab_id'] == 'already-open-unsaved-reference'
            return {'accepted': True}
        raise AssertionError(f'Unexpected operation on the existing reference: {mode}')

    workflow.library_api = host
    result = await workflow.library_apply({'session': 'session', 'plan_id': plan['plan_id']})
    modes = [mode for mode, _ in calls]
    assert result['state'] == 'partial'
    assert modes.index('export') < modes.index('create')
    assert modes.count('create') == 1
    assert not {'open', 'inspect', 'draw', 'save', 'close'} & set(modes)


@pytest.mark.asyncio
async def test_unknown_create_default_reapply_and_explicit_resume_never_create_again(service):
    workflow = service.workflows
    plan = workflow.library_plan({
        'library_uuid': 'personal',
        'spec': {
            'kind': 'symbol', 'name': 'Unknown create fixture', 'source': 'Isolated scope test',
            'symbol': {'pins': [{'number': '1'}]},
        },
    })
    calls = []

    async def host(p, mode, **args):
        calls.append((mode, deepcopy(args)))
        if mode == 'current':
            return {'tabId': 'original-tab'}
        if mode == 'libraries':
            return {'personal_library': 'personal', 'libraries': []}
        if mode == 'search':
            return []  # Explicit resume finds no object with the attempted name.
        if mode == 'classification':
            return []
        if mode == 'create':
            raise TimeoutError('Fixture create was dispatched but returned no UUID')
        if mode == 'restore':
            return {'accepted': True}
        raise AssertionError(f'Unsafe continuation after unknown creation: {mode}')

    workflow.library_api = host
    parameters = {'session': 'session', 'plan_id': plan['plan_id']}
    failed = await workflow.library_apply(parameters)
    assert failed['state'] == 'partial'
    assert failed['assets'] == {}
    assert 'symbol' in failed['attempted_creates']
    assert sum(mode == 'create' for mode, _ in calls) == 1
    before = len(calls)
    default_retry = await workflow.library_apply(parameters)
    assert default_retry['reused'] is True
    assert default_retry['current_state_verified'] is False
    assert len(calls) == before

    resumed = await workflow.library_apply({**parameters, 'resume': True})
    assert resumed['state'] == 'partial'
    assert 'Previous create outcome is unknown' in resumed['error']
    assert 'no create retry was made' in resumed['error']
    assert sum(mode == 'create' for mode, _ in calls) == 1
    assert not {'adopt', 'open', 'draw', 'save', 'close'} & {mode for mode, _ in calls}
    assert service.store.library_run(plan['plan_id'])['state'] == 'partial'

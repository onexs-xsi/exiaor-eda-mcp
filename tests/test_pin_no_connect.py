from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.workflows import Workflows


PARAMS = {'session': 'session', 'project_id': 'project', 'document_id': 'page',
          'primitive_id': 'component', 'pin_number': '10', 'enabled': True}


class MemoryStore:
    def __init__(self):
        self.values = {}

    def save(self, kind, value):
        key = f'artifact-{len(self.values)}'
        self.values[key] = (kind, deepcopy(value))
        return key


def workflow():
    component = {'PrimitiveId': 'component', 'ComponentType': 'part', 'Designator': 'CN19',
                 'X': 10.0, 'Y': 20.0, 'Mirror': False, 'ManufacturerId': 'Connector',
                 'OtherProperty': {'keep': 'same', '$handle': 'ephemeral'}, '$handle': 'component-handle'}
    pins = [
        {'PrimitiveId': 'component-pin9', 'PinNumber': '9', 'PinName': 'TMS', 'X': 10.0, 'Y': 20.0,
         'PinLength': 10, 'Rotation': 0, 'NoConnected': False, 'OtherProperty': None, '$handle': 'pin9'},
        {'PrimitiveId': 'component-pin10', 'PinNumber': '10', 'PinName': 'NC', 'X': 30.0, 'Y': 20.0,
         'PinLength': 10, 'Rotation': 180, 'NoConnected': False, 'OtherProperty': None, '$handle': 'pin10'},
    ]
    state = {'component': component, 'pins': pins, 'writes': 0, 'mutate': None, 'read_count': 0}
    service = SimpleNamespace(store=MemoryStore(), mutation_locks={}, call=AsyncMock())
    wf = Workflows(service)
    wf.check_target = AsyncMock(return_value={'uuid': 'page', 'parentProjectUuid': 'project', 'documentType': 1})
    wf.backup = AsyncMock(return_value={'backup_id': 'backup', 'fingerprint': 'original'})

    async def read(_p, path, args):
        assert args == ['component']
        state['read_count'] += 1
        if path == 'sch_PrimitiveComponent.get':
            return deepcopy(state['component'])
        assert path == 'sch_PrimitiveComponent.getAllPinsByPrimitiveId'
        result = deepcopy(state['pins'])
        for pin in result:
            pin['$handle'] = f"fresh-{state['read_count']}-{pin['PinNumber']}"
        return result

    async def write(session, action, params):
        assert session == 'session' and action == 'pin.no_connect'
        assert params == {'document_id': 'page', 'project_id': 'project', 'component_id': 'component',
                          'pin_number': '10', 'x': 30.0, 'y': 20.0, 'value': PARAMS['enabled']}
        state['writes'] += 1
        target = next(pin for pin in state['pins'] if pin['PinNumber'] == '10')
        target['NoConnected'] = params['value']
        if state['mutate']:
            state['mutate'](state)
        return deepcopy(target)

    wf.api = AsyncMock(side_effect=read)
    service.call.side_effect = write
    return wf, state, service


@pytest.mark.asyncio
async def test_dispatch_sets_only_requested_pin_with_backup_and_full_readback():
    wf, state, service = workflow()
    result = await wf.dispatch('component.pin_no_connect', PARAMS)
    assert result['state'] == 'updated' and result['needs_review'] is False
    assert result['backup_id'] == 'backup' and result['verified_pin_count'] == 2
    assert state['writes'] == 1 and state['pins'][0]['NoConnected'] is False
    wf.backup.assert_awaited_once()
    assert all('$handle' not in pin for pin in result['after']['pins'])
    assert not any('save' in call.args[1].lower() for call in wf.api.await_args_list)
    assert ('project', 'project') in service.mutation_locks


@pytest.mark.asyncio
async def test_already_nc_is_read_only_without_backup_or_artifact():
    wf, state, service = workflow()
    state['pins'][1]['NoConnected'] = True
    result = await wf.component_pin_no_connect(PARAMS)
    assert result['state'] == 'unchanged' and result['changed'] is False
    service.call.assert_not_awaited()
    wf.backup.assert_not_awaited()
    assert not service.store.values


@pytest.mark.asyncio
async def test_clear_flag_uses_false_not_truthiness():
    wf, state, service = workflow()
    state['pins'][1]['NoConnected'] = True

    async def clear(session, action, parameters):
        assert parameters['value'] is False
        state['writes'] += 1
        state['pins'][1]['NoConnected'] = False
        return deepcopy(state['pins'][1])

    service.call.side_effect = clear
    result = await wf.component_pin_no_connect({**PARAMS, 'enabled': False})
    assert result['state'] == 'updated' and state['writes'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('mutate', [
    lambda s: s['pins'][0].update(NoConnected=True),
    lambda s: s['pins'][0].update(X=12),
    lambda s: s['pins'][0].update(PinName='changed'),
    lambda s: s['pins'][0].update(PinNumber='11'),
    lambda s: s['pins'].pop(0),
    lambda s: s['component'].update(ManufacturerId='changed'),
    lambda s: s['component'].update(Mirror=0),
])
async def test_unrequested_changes_return_review_and_never_rollback_or_retry(mutate):
    wf, state, service = workflow()
    state['mutate'] = mutate
    result = await wf.component_pin_no_connect(PARAMS)
    assert result['state'] == 'needs_review' and result['needs_review'] is True
    assert result['backup_id'] == 'backup' and result['artifact_id'] in service.store.values
    assert state['writes'] == 1 and service.call.await_count == 1


@pytest.mark.asyncio
async def test_reordered_pins_and_sub_tolerance_coordinates_are_preserved():
    wf, state, _service = workflow()
    def mutate(s):
        s['pins'][0]['X'] += 1e-8
        s['pins'].reverse()
    state['mutate'] = mutate
    result = await wf.component_pin_no_connect(PARAMS)
    assert result['state'] == 'updated'


@pytest.mark.asyncio
async def test_uncertain_native_call_preserves_backup_without_replay():
    wf, _state, service = workflow()
    service.call.side_effect = TimeoutError('Native outcome unknown')
    result = await wf.component_pin_no_connect(PARAMS)
    assert result['state'] == 'needs_review' and result['write_attempted'] is True
    assert result['backup_id'] == 'backup'
    service.call.assert_awaited_once()


@pytest.mark.asyncio
async def test_race_during_backup_stops_before_any_native_write():
    wf, state, service = workflow()
    async def backup(_p):
        state['pins'][0]['X'] += 10
        return {'backup_id': 'backup', 'fingerprint': 'captured'}
    wf.backup.side_effect = backup
    result = await wf.component_pin_no_connect(PARAMS)
    assert result['state'] == 'needs_review' and result['write_attempted'] is False
    assert result['backup_id'] == 'backup'
    service.call.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('mutate', [
    lambda s: s['component'].update(ComponentType='netport'),
    lambda s: s['pins'][0].update(PinNumber='10'),
    lambda s: s['pins'][0].update(PrimitiveId='component-pin10'),
    lambda s: s['pins'][1].update(X=float('nan')),
    lambda s: s['pins'][1].update(NoConnected=None),
])
async def test_invalid_component_or_pin_preflight_never_backs_up_or_writes(mutate):
    wf, state, service = workflow()
    mutate(state)
    with pytest.raises(ValueError):
        await wf.component_pin_no_connect(PARAMS)
    service.call.assert_not_awaited()
    wf.backup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [{'pin_number': 'missing'}, {'pin_number': ''}, {'enabled': 'false'}, {'enabled': 1}])
async def test_invalid_requested_pin_or_flag_is_rejected(change):
    wf, _state, service = workflow()
    with pytest.raises(ValueError):
        await wf.component_pin_no_connect({**PARAMS, **change})
    service.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_schematic_target_is_rejected():
    wf, _state, service = workflow()
    wf.check_target.return_value = {'documentType': 3}
    with pytest.raises(ValueError, match='schematic'):
        await wf.component_pin_no_connect(PARAMS)
    wf.api.assert_not_awaited()
    service.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_mcp_tool_has_explicit_target_default_and_write_annotations(monkeypatch, tmp_path):
    from exiaor_eda_mcp import mcp_server
    from exiaor_eda_mcp.config import Settings
    monkeypatch.setattr(mcp_server, 'settings', lambda: Settings(tmp_path, 18799, 'fixture-only'))
    tool = next(item for item in await mcp_server.create_server().list_tools() if item.name == 'component_pin_no_connect')
    assert tool.annotations.read_only_hint is False
    assert tool.annotations.destructive_hint is False
    assert set(tool.input_schema['required']) == {'session', 'project_id', 'document_id', 'primitive_id', 'pin_number'}
    assert tool.input_schema['properties']['enabled']['default'] is True


@pytest.mark.asyncio
async def test_false_ack_is_not_success_even_if_the_host_may_have_changed():
    wf, _state, service = workflow()
    service.call.return_value = None
    service.call.side_effect = None
    result = await wf.component_pin_no_connect(PARAMS)
    assert result['state'] == 'needs_review' and result['backup_id'] == 'backup'
    service.call.assert_awaited_once()

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.capabilities import validate_calls, validate_paths
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.workflows import Workflows


def workflow(runtime='0.1.13'):
    service = SimpleNamespace(store=None, extensions={'s': {'version': runtime}}, call=AsyncMock())
    return Workflows(service), service


@pytest.mark.asyncio
async def test_batches_preserve_order_and_reduce_host_round_trips():
    wf, service = workflow()
    calls = [('sch_Primitive.getPrimitivesBBox', [[str(i)]]) for i in range(130)]

    async def respond(session, action, p):
        assert session == 's' and action == 'api.read_batch' and p['document_id'] == 'doc'
        assert len(p['calls']) <= 64
        return {'results': [{'ok': True, 'result': c['args'][0][0]} for c in p['calls']]}

    service.call.side_effect = respond
    assert await wf.api_reads({'session': 's', 'document_id': 'doc'}, calls) == list(map(str, range(130)))
    assert service.call.await_count == 3


@pytest.mark.asyncio
async def test_legacy_runtime_keeps_individual_reads():
    wf, service = workflow('0.1.12')
    service.call.return_value = {'minX': 1}
    calls = [('pcb_Primitive.getPrimitivesBBox', [['a']]), ('pcb_Primitive.getPrimitivesBBox', [['b']])]
    assert await wf.api_reads({'session': 's', 'document_id': 'doc'}, calls) == [{'minX': 1}] * 2
    assert all(c.args[1] == 'api.call' for c in service.call.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize('response', [
    {'results': []}, {'results': [{'ok': False, 'error': 'document changed'}]},
    {'results': [{'ok': True}]}, None,
])
async def test_incomplete_or_failed_batch_is_never_replayed(response):
    wf, service = workflow()
    service.call.return_value = response
    with pytest.raises(RuntimeError):
        await wf.api_reads({'session': 's', 'document_id': 'doc'}, [('sch_Primitive.getPrimitivesBBox', [['a']])])
    assert service.call.await_count == 1


@pytest.mark.asyncio
async def test_semantic_snapshot_uses_batch_and_still_checks_source():
    wf, service = workflow()
    source = {'fingerprint': 'stable', 'warnings': []}
    wf.capture = AsyncMock(side_effect=[copy.deepcopy(source), copy.deepcopy(source)])
    wf.api = AsyncMock(return_value=[{'ComponentType': 'part', 'PrimitiveId': str(i), 'Designator': f'R{i}', 'UniqueId': str(i)} for i in range(2)])
    wf.netlist = AsyncMock(return_value={'components': {str(i): {'props': {'Designator': f'R{i}'}, 'pinInfoMap': {}} for i in range(2)}})
    service.call.return_value = {'results': [{'ok': True, 'result': x} for x in [[{'PinNumber': '1'}], {'minX': 2}, [], {'minX': 4}]]}
    result = await wf.semantic_snapshot({'session': 's', 'document_id': 'doc', 'semantic': True, 'include_pins': True})
    assert result['devices'][0]['pins'] == [{'PinNumber': '1'}]
    assert result['devices'][1]['bbox'] == {'minX': 4}
    assert wf.capture.await_count == 2
    assert service.call.await_count == 1
    wf.capture.side_effect = [copy.deepcopy(source), {'fingerprint': 'changed'}]
    with pytest.raises(ValueError, match='Document changed'):
        await wf.semantic_snapshot({'session': 's', 'document_id': 'doc', 'semantic': True, 'include_pins': True})


def test_only_explicit_geometry_reads_are_accepted():
    with pytest.raises(ValueError):
        validate_calls([{'path': 'sch_PrimitiveComponent.delete', 'args': ['a']}])
    with pytest.raises(ValueError):
        validate_calls([{'path': 'sys_FileManager.getDocumentSource', 'args': []}])
    with pytest.raises(ValueError):
        validate_calls([{'path': 'sch_Primitive.getPrimitivesBBox', 'args': []}] * 65)
    with pytest.raises(ValueError):
        validate_paths(['sys_Storage.__proto__'])
    assert validate_paths(['eda.sch_Drc.check', 'sch_Drc.check']) == ['sch_Drc.check']


@pytest.mark.asyncio
async def test_visual_batch_preserves_each_text_owner_and_source_guard():
    wf, service = workflow()
    records = [
        {'type': 'COMPONENT', 'id': 'U1', 'properties': {}},
        {'type': 'ATTR', 'id': 'label', 'properties': {'parentId': 'U1-pin', 'valueVisible': True,
         'value': '1', 'key': 'NUMBER', 'x': 5, 'y': 5}},
        {'type': 'ATTR', 'id': 'standalone', 'properties': {'parentId': 'elsewhere', 'valueVisible': True,
         'value': 'note', 'key': 'TEXT', 'x': 50, 'y': 50}},
    ]
    source = {'fingerprint': 'stable', 'document': {'id': 'doc'}, 'warnings': [], 'records': records}
    wf.capture = AsyncMock(side_effect=[copy.deepcopy(source), copy.deepcopy(source)])
    wf.api = AsyncMock(return_value=[{'PrimitiveId': 'U1', 'ComponentType': 'part'}])
    wf.api_reads = AsyncMock(side_effect=[[
        {'minX': 0, 'minY': 0, 'maxX': 10, 'maxY': 10},
        {'minX': 4, 'minY': 4, 'maxX': 6, 'maxY': 6},
        {'minX': 49, 'minY': 49, 'maxX': 51, 'maxY': 51}], [[]]])
    scene = await wf.visual_scene({'session': 's', 'document_id': 'doc'})
    labels = {o['id']: o for o in scene['objects']}
    assert labels['label']['embedded_in'] == 'U1' and labels['label']['movable'] is False
    assert labels['standalone']['movable'] is True
    assert wf.capture.await_count == 2 and wf.api_reads.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('probe_params', [{}, {'paths': ['sch_Drc.check']}], ids=['default-current-index', 'explicit'])
async def test_capability_service_does_not_invoke_probed_methods(tmp_path, probe_params):
    service = Service(Settings(tmp_path, 0, 'test-token'))
    try:
        service.extensions['s'] = {'version': '0.1.13'}
        service.call = AsyncMock(return_value={'runtime_version': '0.1.13', 'methods': []})
        result = await service.dispatch('api.capabilities', {'session': 's', **probe_params})
        assert 'Function presence only' in result['scope']
        assert service.call.await_args.args[1] == 'api.capabilities'
        assert not service.active_operations
        with pytest.raises(ValueError, match='document_id'):
            await service.dispatch('api.read_batch', {'session': 's', 'calls': []})
        service.extensions['s']['version'] = '0.1.12'
        with pytest.raises(ValueError, match='0.1.13'):
            await service.dispatch('api.capabilities', {'session': 's'})
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_inherited_visible_port_name_is_measured_and_keeps_its_owner():
    wf,_=workflow()
    rows=[{'type':'COMPONENT','id':'p','properties':{}},
          {'type':'ATTR','id':'name','properties':{'parentId':'p','key':'Name','value':'ALERT','valueVisible':None,'keyVisible':None,'x':45,'y':-2}}]
    source={'fingerprint':'stable','document':{'id':'doc'},'warnings':[],'records':rows}
    wf.capture=AsyncMock(side_effect=[copy.deepcopy(source),copy.deepcopy(source)])
    wf.api=AsyncMock(side_effect=[[{'PrimitiveId':'p','ComponentType':'netport'}],
        [{'PrimitiveId':'name','ValueVisible':True,'KeyVisible':False,'Value':'ALERT'}]])
    wf.api_reads=AsyncMock(side_effect=[[
        {'minX':-40.5,'maxX':-9.5,'minY':-5.5,'maxY':5.5},
        {'minX':45,'maxX':75,'minY':2,'maxY':8}],
        [[{'X':0,'Y':0,'Rotation':0,'PinLength':10,'PinNumber':'1'}]]])
    scene=await wf.visual_scene({'session':'s','document_id':'doc'})
    name=next(o for o in scene['objects'] if o['id']=='name')
    assert name['port_name'] and name['text']=='ALERT'
    assert any(c['type']=='detached_port_name' for c in scene['conflicts'])
    assert rows[1]['properties']['valueVisible'] is None
    assert wf.api.await_args_list[1].args[2]==['p']

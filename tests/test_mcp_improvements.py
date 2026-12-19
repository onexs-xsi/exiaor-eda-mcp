"""User-visible MCP contracts: bounded navigation and rejecting ambiguous writes early."""
import json
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from exiaor_eda_mcp import mcp_server
from exiaor_eda_mcp.config import Settings

@pytest.fixture
def server(tmp_path, monkeypatch):
    calls=[]
    async def request(*args, **kwargs):
        calls.append((args[1], args[2]))
        return {'state':'received', 'parameters':args[2]}
    monkeypatch.setattr(mcp_server, 'transport_request', request)
    return mcp_server.create_server(Settings(tmp_path, 12345, 'offline')), calls

async def test_every_tool_declares_side_effects_and_generic_writes_stay_conservative(server):
    app,_=server
    catalog={t.name:t for t in await app.list_tools()}
    for name,tool in catalog.items():
        hints=tool.annotations
        assert hints is not None, name
        assert isinstance(hints.read_only_hint,bool), name
        assert isinstance(hints.destructive_hint,bool), name
        assert isinstance(hints.idempotent_hint,bool), name
    for name in ('engineering_job_submit','engineering_workflow_submit','eda_api_call','document_restore','schematic_text_patch','library_apply'):
        assert catalog[name].annotations.read_only_hint is False
        assert catalog[name].annotations.destructive_hint is True
        assert catalog[name].annotations.idempotent_hint is False
    assert catalog['component_place'].annotations.read_only_hint is False
    assert catalog['component_place'].annotations.destructive_hint is False
    assert catalog['component_place'].annotations.idempotent_hint is False

async def test_domain_catalog_is_small_complete_and_paginated(server):
    from exiaor_eda_mcp.features import save_flags
    app,calls=server
    # Default: experimental board_lab is OFF, so pcb domain exposes 18 core tools
    off_page=(await app.call_tool('exiaor_eda_mcp_tool_catalog',{'domain':'pcb'})).structured_content
    assert len(off_page['items'])==10 and off_page['total']==18
    assert not any(item['name'].startswith('board_lab_') for item in off_page['items'])
    # Enable experimental board_lab -> all 24 board_lab_* tools appear (42 total in pcb domain)
    save_flags(app._feature_directory, {'board_lab': True})
    first=(await app.call_tool('exiaor_eda_mcp_tool_catalog',{'domain':'pcb'})).structured_content
    assert len(first['items'])==10 and first['total']==42
    assert len(json.dumps(first))<10000
    assert all('inputSchema' not in item for item in first['items'])
    second=(await app.call_tool('exiaor_eda_mcp_tool_catalog',{'domain':'pcb','offset':first['next_offset']})).structured_content
    assert len(second['items'])==10 and second['next_offset']==20
    third=(await app.call_tool('exiaor_eda_mcp_tool_catalog',{'domain':'pcb','offset':second['next_offset']})).structured_content
    assert len(third['items'])==10 and third['next_offset']==30
    fourth=(await app.call_tool('exiaor_eda_mcp_tool_catalog',{'domain':'pcb','offset':third['next_offset']})).structured_content
    assert len(fourth['items'])==10 and fourth['next_offset']==40
    fifth=(await app.call_tool('exiaor_eda_mcp_tool_catalog',{'domain':'pcb','offset':fourth['next_offset']})).structured_content
    assert len(fifth['items'])==2 and fifth['next_offset'] is None
    assert {'board_lab_mirror','board_lab_rules','board_lab_place','board_lab_route','board_lab_drc',
            'board_lab_score','board_lab_compare','board_lab_pours','board_lab_repour','board_lab_clearance','board_lab_explore',
            'board_lab_branches','board_lab_merge','board_lab_apply_plan','board_lab_exchange','board_lab_routing_experiment',
            'board_lab_library','board_lab_annotate','board_lab_metrics','board_lab_layer_overlay','board_lab_diff',
            'board_lab_edit_geometry','board_lab_resources','board_lab_writeback'} <= {
                item['name'] for item in first['items']+second['items']+third['items']+fourth['items']+fifth['items']}
    assert not {t['name'] for t in first['items']} & {t['name'] for t in second['items']}
    all_names=set(); offset=0
    while offset is not None:
        page=(await app.call_tool('exiaor_eda_mcp_tool_catalog',{'offset':offset})).structured_content
        all_names.update(t['name'] for t in page['items']); offset=page['next_offset']
    assert all_names=={t.name for t in await app.list_tools()}
    assert not calls

async def test_catalog_keyword_and_unknown_domain(server):
    app,_=server
    result=(await app.call_tool('exiaor_eda_mcp_tool_catalog',{'query':'component_search_more'})).structured_content
    assert [item['name'] for item in result['items']]==['component_search_more']
    with pytest.raises(ToolError):
        await app.call_tool('exiaor_eda_mcp_tool_catalog',{'domain':'invented'})
    with pytest.raises(ToolError):
        await app.call_tool('exiaor_eda_mcp_tool_catalog',{'limit':11})

@pytest.mark.parametrize('name,args',[
    ('component_place',{'session':'s','project_id':'p','document_id':'d','components':[{'uuid':'x','libraryUuid':'lib','x':False,'y':0}]}),
    ('component_place',{'session':'s','project_id':'p','document_id':'d','components':[{'uuid':'x','libraryUuid':'lib','x':0,'y':0,'miror':True}]}),
    ('schematic_component_transform_plan',{'session':'s','project_id':'p','document_id':'d','changes':[{'primitive_id':'x','x':float('nan')}]}),
    ('schematic_component_transform_plan',{'session':'s','project_id':'p','document_id':'d','changes':[{'primitive_id':'x','name':'oops'}]}),
    ('engineering_workflow_submit',{'session':'s','project_id':'p','document_id':'d','steps':[{'id':'a','operation':'api.call','parameters':{}}]}),
    ('engineering_workflow_submit',{'session':'s','project_id':'p','document_id':'d','steps':[{'id':'a','operation':'snapshot','parameters':{'document_id':'other'}}]}),
    ('library_device_update_plan',{'session':'s','library_uuid':'lib','uuid':'x','source':'datasheet','model_ref':{'uuid':'m','libraryUuid':'lib','other':'bad'}}),
    ('library_device_update_plan',{'session':'s','library_uuid':'lib','uuid':'x','source':'datasheet','properties':{'Price':'1'}}),
])
async def test_invalid_nested_inputs_rejected_before_backend(server,name,args):
    app,calls=server
    with pytest.raises(ToolError): await app.call_tool(name,args)
    assert not calls

async def test_nested_models_preserve_zero_false_and_omitted_fields(server):
    app,calls=server
    await app.call_tool('component_place',{'session':'s','project_id':'p','document_id':'d',
        'components':[{'uuid':'x','libraryUuid':'lib','x':0,'y':0,'addIntoBom':False,'sub_part':'A','supplierId':'C1'}]})
    component=calls[-1][1]['parameters']['components'][0]
    assert component=={'uuid':'x','libraryUuid':'lib','x':0,'y':0,'addIntoBom':False,'sub_part':'A','supplierId':'C1'}
    await app.call_tool('schematic_component_transform_plan',{'session':'s','project_id':'p','document_id':'d',
        'changes':[{'primitive_id':'x','rotation':0,'mirror':False}]})
    assert calls[-1][1]['changes']==[{'primitive_id':'x','rotation':0,'mirror':False}]
    await app.call_tool('library_device_update_plan',{'session':'s','library_uuid':'lib','uuid':'x','source':'datasheet',
        'properties':{'supplierId':''}})
    assert calls[-1][1]['properties']=={'supplierId':''}
    assert 'manufacturer' not in calls[-1][1]['properties']

async def test_workflow_step_reference_survives_structured_schema(server):
    app,calls=server
    steps=[{'id':'p','operation':'circuit.plan','parameters':{'spec':{}}},
           {'id':'apply','operation':'circuit.apply','parameters':{'plan_id':{'$step':'p','field':'plan_id'}}}]
    await app.call_tool('engineering_workflow_submit',{'session':'s','project_id':'p','document_id':'d','steps':steps})
    assert calls[-1][1]['parameters']['steps']==steps

async def test_model_search_tool_uses_new_continuation_route(server):
    app,calls=server
    await app.call_tool('library_model_search',{'session':'s','library_uuid':'lib'})
    assert calls[-1][1]['limit']==10
    await app.call_tool('library_model_search_more',{'session':'s','cursor':'cursor','reason':'All models have incorrect pin spacing'})
    assert calls[-1][0]=='library.model_search_more'

async def test_explicit_null_geometry_and_boolean_transform_rejected(server):
    app,calls=server
    with pytest.raises(ToolError):
        await app.call_tool('schematic_component_transform_plan',{'session':'s','project_id':'p','document_id':'d',
            'changes':[{'primitive_id':'x','x':None}]})
    with pytest.raises(ToolError):
        await app.call_tool('library_device_update_plan',{'session':'s','library_uuid':'lib','uuid':'x','source':'datasheet',
            'model_ref':{'uuid':'m','libraryUuid':'lib'},'transform':[True,1,0,0,0,0,0,0,0]})
    assert not calls

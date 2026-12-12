from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import visual
from exiaor_eda_mcp.label_layout import plan_label_pose, plan_network_labels
from exiaor_eda_mcp.circuit_workflows import CircuitWorkflows


def test_centered_pose_tracks_axis_and_explicit_overrides():
    assert plan_label_pose([[0,0],[0,100]]) == {'x':-9,'y':50,'rotation':90,'alignMode':5}
    assert plan_label_pose([[0,0],[100,0]]) == {'x':50,'y':9,'rotation':0,'alignMode':5}
    explicit={'x':7,'y':8,'rotation':270,'alignMode':3,'fontSize':20}
    assert plan_label_pose([[0,0],[0,100]],explicit)==explicit


def test_existing_vertical_label_rotates_and_avoids_obstacle_without_moving_wire():
    label={'id':'n','kind':'text','parent_id':'w','net_label':True,'movable':True,'rotation':0,
           'x':0,'y':45,'bbox':{'minX':0,'maxX':50,'minY':40,'maxY':50}}
    wire={'id':'w:s','kind':'wire','points':[[0,0],[0,100]]}
    obstacle={'id':'o','kind':'body','bbox':{'minX':-20,'maxX':-5,'minY':40,'maxY':60}}
    objects=[label,wire,obstacle];original=deepcopy(objects)
    result=plan_network_labels({'objects':objects,'conflicts':visual.conflicts(objects)},['n'])
    assert not result['unresolved'] and not result['remaining_conflicts']
    assert result['changes'][0]['after']['rotation']==90
    assert result['changes'][0]['after']['alignMode']==5
    assert objects==original and result['objects'][1:]==original[1:]


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value,readback',[('rotation',90,0),('alignMode',5,3)])
async def test_ignored_pose_is_reported_without_retry(field,value,readback):
    w=CircuitWorkflows();w.api=AsyncMock(return_value={('Rotation' if field=='rotation' else 'AlignMode'):readback})
    with pytest.raises(RuntimeError,match='readback'):
        await w.circuit_attribute_style({},'n',{field:value})
    assert w.api.await_count==2


@pytest.mark.asyncio
async def test_native_worker_gets_long_bounded_timeout_and_no_retry():
    from exiaor_eda_mcp.workflows import Workflows
    service=SimpleNamespace(store=None,call=AsyncMock(return_value=None))
    w=Workflows(service)
    await w.api({'session':'s'},'sch_Document.autoLayout',[{'uuids':['p']}])
    assert service.call.await_count==1 and service.call.call_args.kwargs=={'timeout':600}


def test_connected_normalizes_native_residue_but_rejects_real_diagonal():
    from test_connected_workflows import geometry
    from exiaor_eda_mcp.connected_workflows import build_connected_geometry
    s,c,p=geometry();s['records'][1]['properties']['endY']=1e-12
    result=build_connected_geometry(s,c,p,[{'primitive_id':'a','x':0,'y':10}],routing='chains')
    assert result['wires'] and len(result['wires'][0]['line'])==2
    s['records'][1]['properties']['endY']=.01
    with pytest.raises(ValueError,match='orthogonal'):
        build_connected_geometry(s,c,p,[{'primitive_id':'a','x':0,'y':10}],routing='chains')


def test_center_source_spelling_matches_current_host_and_verifies_exact_changes():
    from exiaor_eda_mcp.port_layout import SOURCE_ALIGN_MODES
    from exiaor_eda_mcp.local_cleanup_workflows import _verify_source
    assert SOURCE_ALIGN_MODES['CENTER_MIDDLE']==5
    original={'records':[{'type':'ATTR','id':'n','properties':{'x':0,'y':0,'align':'LEFT_BOTTOM','rotation':0}}]}
    saved={'source':original,'changes':[{'type':'ATTR','primitive_id':'n','after':{'x':20,'y':30,'alignMode':5,'rotation':90}}],'attributes':{}}
    after={'records':[{'type':'ATTR','id':'n','properties':{'x':20,'y':-30,'align':'CENTER_MIDDLE','rotation':90}}]}
    assert _verify_source(None,saved,after)['source_changes_bounded']
    after['records'][0]['properties']['value']='changed-net'
    with pytest.raises(ValueError):_verify_source(None,saved,after)


def test_connected_native_reindex_cannot_hide_net_or_foreign_attribute_change():
    from exiaor_eda_mcp.layout_workflows import normalize_wire_attribute_order
    expected={('ATTR','a'):{'parentId':'w','key':'NET','value':'CLK','zIndex':4},
              ('ATTR','b'):{'parentId':'w','key':'Relevance','value':'[]','zIndex':0},
              ('ATTR','foreign'):{'parentId':'other','value':'DATA','zIndex':0}}
    actual=deepcopy(expected);actual['ATTR','a']['zIndex']=5;actual['ATTR','b']['zIndex']=4
    actual['ATTR','foreign']['zIndex']=9
    normalize_wire_attribute_order(expected,actual,['w'])
    assert actual['ATTR','a']==expected['ATTR','a'] and actual['ATTR','foreign']['zIndex']==9
    actual['ATTR','a'].update(value='WRONG',zIndex=7)
    normalize_wire_attribute_order(expected,actual,['w'])
    assert actual['ATTR','a']['value']=='WRONG' and actual['ATTR','a']['zIndex']==7


def test_inherited_identity_uses_captured_manufacturing_values_only():
    from exiaor_eda_mcp.layout_workflows import resolved_identity,resolved_values
    original={'ManufacturerId':None,'SupplierId':None,'Designator':'U3','UniqueId':'keep'}
    props={'Manufacturer Part':'W25Q128JVSIQ','Supplier Part':'C97521'}
    resolved=resolved_identity(original,props)
    assert resolved['ManufacturerId']=='W25Q128JVSIQ' and resolved['UniqueId']=='keep'
    assert resolved_identity({**original,'SupplierId':'DIFFERENT'},props)['SupplierId']=='DIFFERENT'
    assert resolved_values(original,props)['Supplier Part']=='C97521'
    assert original['SupplierId'] is None


def test_new_null_identity_slot_is_hidden_and_cannot_change_known_value():
    from exiaor_eda_mcp.layout_workflows import translation_values
    from exiaor_eda_mcp.source_verify import materialization_overrides
    component={'PrimitiveId':'c','SupplierId':None}
    reference={'Supplier Part':'C97521'}
    actual={('ATTR','a'):{'parentId':'c','key':'Supplier Part','value':None,'valueVisible':False}}
    values=translation_values(component,reference,{},actual)
    assert materialization_overrides({},actual,{'c':values},{})
    actual['ATTR','a']['value']='WRONG'
    values=translation_values(component,reference,{},actual)
    with pytest.raises(ValueError):materialization_overrides({},actual,{'c':values},{})

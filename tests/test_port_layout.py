from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from exiaor_eda_mcp.port_layout import port_identity
from exiaor_eda_mcp import visual
from exiaor_eda_mcp.port_layout import plan_geometry, rotate, apply, name_patch, verify_source
from exiaor_eda_mcp.store import Store


def fixture():
    body={'id':'p','kind':'body','component_type':'netport','bbox':{'minX':-40.5,'maxX':-9.5,'minY':-5.5,'maxY':5.5}}
    pin={'id':'p:pin:1','kind':'pin','parent_id':'p','points':[[0,0],[-10,0]]}
    text={'id':'name','kind':'text','attribute_key':'Name','parent_id':'p','movable':True,'text':'ADJ_ALERT_N','x':45,'y':2,'bbox':{'minX':45,'maxX':80,'minY':2,'maxY':8}}
    wire={'id':'w','kind':'wire','points':[[-40,0],[0,0]],'width':1}
    objects=[body,pin,text,wire];visual.attach_port_names(objects)
    details={'p':{'runtime':{'X':0,'Y':0,'Rotation':0}}}
    return {'objects':objects},details


def test_native_alignment_name_is_used_instead_of_incompatible_runtime_getter_enum():
    assert name_patch({'x':45,'y':-3},{'Rotation':0,'AlignMode':6},{'align':'LEFT_BOTTOM'})=={'x':45,'y':-3,'rotation':0,'alignMode':3}


def test_only_proven_hidden_marker_defaults_may_materialize():
    saved={'source':{'records':[]},'details':{'p':{'runtime':{'ManufacturerId':None,'AddIntoBom':True},'attributes':[]}}}
    row={'type':'ATTR','id':'new','properties':{'parentId':'p','key':'Manufacturer Part','value':None,'x':None,'valueVisible':None,'zIndex':20}}
    after={'records':[row]};assert len(verify_source(saved,after))==1
    row['properties']['value']='different'
    with pytest.raises(ValueError):verify_source(saved,after)
    row['properties'].update(key='Add into BOM',value='yes');assert len(verify_source(saved,after))==1
    row['properties']['valueVisible']=True
    with pytest.raises(ValueError):verify_source(saved,after)


@pytest.mark.parametrize('case',['accepted','no_netlist_check','visible','different_net','other_endpoint','changed_line'])
def test_removed_wire_net_requires_exact_endpoint_net_and_unchanged_geometry(case):
    line={'type':'LINE','id':'line','properties':{'lineGroup':'wire','startX':0,'startY':0,'endX':-40,'endY':0}}
    attr={'type':'ATTR','id':'net','properties':{'parentId':'wire','key':'NET','value':'ALERT','keyVisible':False,'valueVisible':False}}
    saved={'source':{'records':[line,attr]},'details':{'p':{'runtime':{'Net':'ALERT'},'attributes':[]}},'changes':[{'primitive_id':'p','rotate':True,'anchor':[0,0]}]}
    after={'records':[deepcopy(line)]}
    if case=='visible':attr['properties']['valueVisible']=True
    if case=='different_net':attr['properties']['value']='OTHER'
    if case=='other_endpoint':saved['changes'][0]['anchor']=[0,10]
    if case=='changed_line':after['records'][0]['properties']['endX']=-80
    if case=='accepted':assert verify_source(saved,after,netlist_verified=True)[0]['native_removed_redundant_hidden_net']
    else:
        with pytest.raises(ValueError):verify_source(saved,after,netlist_verified=case!='no_netlist_check')


def test_screenshot_reproduces_both_defects_and_repairs_without_changing_anchor_or_wire():
    scene,details=fixture();before=deepcopy(scene)
    assert {c['type'] for c in visual.conflicts(scene['objects'])}=={'wire_through_port','detached_port_name','marker_name_off_axis','marker_name_wrong_side'}
    result=plan_geometry(scene,details)
    assert not result['remaining_conflicts'] and not result['unresolved']
    change=result['changes'][0];assert change['pose']=={'x':0,'y':0,'rotation':180}
    assert result['objects'][1]['points'][0]==[0,0]
    assert result['objects'][3]==before['objects'][3] and scene==before
    assert result['objects'][2]['text']=='ADJ_ALERT_N'
    assert result['objects'][2]['bbox']['minX']==45.5


@pytest.mark.parametrize('angle',[0,90,180,270])
def test_real_geometry_handles_all_cardinal_orientations_without_in_out_tables(angle):
    scene,details=fixture()
    for o in scene['objects']:
        if 'points' in o:o['points']=[rotate(p,[0,0],angle) for p in o['points']]
        else:
            b=o['bbox'];pts=[rotate([x,y],[0,0],angle) for x in (b['minX'],b['maxX']) for y in (b['minY'],b['maxY'])]
            o['bbox']={'minX':min(p[0] for p in pts),'maxX':max(p[0] for p in pts),'minY':min(p[1] for p in pts),'maxY':max(p[1] for p in pts)}
            if 'x' in o:o['x'],o['y']=rotate([o['x'],o['y']],[0,0],angle)
    details['p']['runtime']['Rotation']=angle
    result=plan_geometry(scene,details)
    assert not result['unresolved'] and not result['remaining_conflicts']
    assert result['changes'][0]['pose']['rotation']==(angle+180)%360


def test_legitimate_entry_and_body_stroke_contact_are_not_crossings():
    scene,_=fixture();scene['objects'][-1]['points']=[[40,0],[0,0]]
    assert not any(c['type']=='wire_through_port' for c in visual.conflicts(scene['objects']))
    scene['objects'][-1]['points']=[[-40,5.5],[0,5.5]]
    assert not any(c['type']=='wire_through_port' for c in visual.conflicts(scene['objects']))


def test_text_only_planner_retains_name_ownership_and_reports_port_crossing():
    scene,_=fixture();result=visual.text_plan(scene)
    assert any(c['type']=='wire_through_port' for c in result['remaining_conflicts'])
    for obj in result['objects']:
        if obj.get('port_name') and obj['id'] not in result['unresolved']:
            assert visual.shape(obj).distance(visual.shape(result['objects'][0]))<=obj['attachment_limit']


@pytest.mark.parametrize('mutate',[
    lambda s:s['objects'][0].update(locked=True),
    lambda s:s['objects'][2].update(locked=True),
    lambda s:s['objects'].extend({'id':f'other{i}','kind':'wire','points':[[0,0],p]} for i,p in enumerate([[40,0],[0,40],[0,-40]])),
    lambda s:s['objects'].pop(2),
])
def test_ambiguous_or_locked_geometry_is_unresolved(mutate):
    scene,details=fixture();mutate(scene)
    result=plan_geometry(scene,details);assert result['unresolved'] and not result['changes']


def test_disconnected_override_is_optional_and_connected_override_cannot_point_into_wire():
    scene,details=fixture()
    assert plan_geometry(scene,details,body_sides={'p':'left'})['unresolved']
    scene['objects'].pop()
    assert plan_geometry(scene,details)['changes'][0]['rotate'] is False
    assert plan_geometry(scene,details,body_sides={'p':'right'})['changes'][0]['rotate'] is True


def test_junction_can_choose_free_perpendicular_side_without_moving_anchor():
    scene,details=fixture();scene['objects'].append({'id':'right','kind':'wire','points':[[0,0],[40,0]]})
    result=plan_geometry(scene,details)
    assert not result['unresolved'] and not result['remaining_conflicts']
    assert result['changes'][0]['pose']['rotation'] in (90,270)


@pytest.mark.parametrize('gap',[None,True,-1,0,11,float('nan')])
def test_invalid_gap(gap):
    scene,details=fixture()
    with pytest.raises(ValueError):plan_geometry(scene,details,gap=gap)


def test_current_host_empty_marker_metadata_is_semantic_empty_but_nonempty_ids_remain_strict():
    port={'ComponentType':'netport','Net':'SD_VPU','Name':'SD_VPU','UniqueId':None,'Designator':None,
          'Manufacturer':None,'ManufacturerId':None,'Supplier':None,'SupplierId':None}
    materialized={**port,**{key:'' for key in ('UniqueId','Designator','Manufacturer','ManufacturerId','Supplier','SupplierId')}}
    assert port_identity(port)==port_identity(materialized)
    for key in ('UniqueId','Designator','Net','Name','SupplierId'):
        assert port_identity({**port,key:'nonempty'})!=port_identity(materialized)
    assert port_identity({**port,'ComponentType':'part'})!=port_identity({**materialized,'ComponentType':'part'})


@pytest.mark.parametrize('component_type,value,accepted',[('netport',None,True),('part',None,False),('netport','existing-id',False)])
def test_source_verification_preserves_identity_while_accepting_absent_port_metadata(component_type,value,accepted):
    from copy import deepcopy
    from exiaor_eda_mcp.port_layout import verify_source
    record={'type':'ATTR','id':'uid','properties':{'parentId':'p','key':'Unique ID','value':value}}
    saved={'details':{'p':{'runtime':{'ComponentType':component_type,'UniqueId':value},
                           'attributes':[{'PrimitiveId':'uid','Key':'Unique ID','Value':value}]}},
           'source':{'records':[record]},'changes':[]}
    after={'records':[deepcopy(record)]};after['records'][0]['properties']['value']=''
    if accepted:verify_source(saved,after)
    else:
        with pytest.raises(ValueError):verify_source(saved,after)


@pytest.mark.parametrize('case',['captured_empty','nonempty','different_id','visible'])
def test_v4_materializes_exact_captured_empty_relevance_attribute(case):
    from exiaor_eda_mcp.port_layout import verify_source
    native={'PrimitiveId':'virtual','Key':'Relevance','Value':'','KeyVisible':False}
    saved={'details':{'p':{'runtime':{'ComponentType':'netport','OtherProperty':{'Relevance':''}},'attributes':[native]}},
           'source':{'records':[]},'changes':[]}
    prop={'parentId':'p','key':'Relevance','value':'','x':1620,'y':-440,'rotation':0,
          'align':'LEFT_MIDDLE','keyVisible':None,'valueVisible':None}
    record={'type':'ATTR','id':'virtual','properties':prop}
    if case=='nonempty':prop['value']='meaningful-reference'
    if case=='different_id':record['id']='uncaptured'
    if case=='visible':prop['keyVisible']=True
    if case=='captured_empty':
        assert verify_source(saved,{'records':[record]})[0]['native_inherited_empty_attribute']
    else:
        with pytest.raises(ValueError):verify_source(saved,{'records':[record]})


@pytest.mark.parametrize('case',['native','no_netlist_proof','text_changed','wrong_reindex'])
def test_v4_hidden_net_dedup_and_exact_sibling_reindex_are_bounded(case):
    from copy import deepcopy
    from exiaor_eda_mcp.port_layout import verify_source
    records=[{'type':'LINE','id':'line','properties':{'lineGroup':'w','startX':0,'startY':0,'endX':100,'endY':0}},
             {'type':'ATTR','id':'duplicate','properties':{'parentId':'w','key':'NET','value':'GND','keyVisible':False,'valueVisible':False,'zIndex':1}},
             {'type':'ATTR','id':'keeper','properties':{'parentId':'w','key':'NET','value':'GND','keyVisible':False,'valueVisible':True,'zIndex':2}}]
    saved={'source':{'records':records},'details':{'p':{'runtime':{'ComponentType':'netport','Net':'GND'},'attributes':[]}},
           'changes':[{'primitive_id':'p','rotate':False,'anchor':[50,0]}]}
    after={'records':[deepcopy(records[0]),deepcopy(records[2])]};after['records'][1]['properties']['zIndex']=1
    if case=='text_changed':after['records'][1]['properties']['value']='CHANGED'
    if case=='wrong_reindex':after['records'][1]['properties']['zIndex']=4
    if case=='native':
        effects=verify_source(saved,after,netlist_verified=True)
        assert len(effects)==2
    else:
        with pytest.raises(ValueError):verify_source(saved,after,netlist_verified=case!='no_netlist_proof')


@pytest.mark.asyncio
async def test_stale_plan_does_not_write(tmp_path):
    store=Store(tmp_path);key=store.save('netport-layout-plan',{'document':{'id':'d'},'fingerprint':'old'})
    wf=SimpleNamespace(store=store,check_target=AsyncMock(),capture=AsyncMock(return_value={'document':{'id':'d'},'fingerprint':'new'}),backup=AsyncMock())
    wf.service=SimpleNamespace(extensions={'s':{'version':'0.1.62'}})
    with pytest.raises(ValueError,match='stale'):await apply(wf,{'plan_id':key,'session':'s'})
    wf.backup.assert_not_called();store.db.close()


@pytest.mark.asyncio
async def test_unknown_write_has_durable_receipt_and_is_never_replayed(tmp_path):
    store=Store(tmp_path);scene,details=fixture();geo=plan_geometry(scene,details)
    saved={**geo,'document':{'id':'d'},'fingerprint':'same','details':details,'introduced_conflicts':[],'source':{'records':[]}}
    details['p']['attributes']=[{'PrimitiveId':'name','Rotation':0,'AlignMode':6}]
    key=store.save('netport-layout-plan',saved)
    wf=SimpleNamespace(store=store,check_target=AsyncMock(),capture=AsyncMock(return_value={'document':{'id':'d'},'fingerprint':'same'}),backup=AsyncMock(return_value={'backup_id':'b'}),api=AsyncMock(side_effect=TimeoutError('uncertain')))
    wf.service=SimpleNamespace(extensions={'s':{'version':'0.1.62'}},call=AsyncMock(side_effect=TimeoutError('uncertain')))
    args={'plan_id':key,'session':'s','project_id':'p','document_id':'d'}
    result=await apply(wf,args);assert result['state']=='partial'
    assert store.operation_receipt('netport-layout:'+key)['steps'][0]['state']=='attempting'
    await apply(wf,args);assert wf.service.call.await_count==1 and wf.backup.await_count==1
    store.db.close()

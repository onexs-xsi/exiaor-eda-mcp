from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from exiaor_eda_mcp import visual
from exiaor_eda_mcp.marker_layout import marker_geometry,move_leaf_anchors,prepare_source,verify_source,apply
from exiaor_eda_mcp.label_layout import plan_network_labels
from exiaor_eda_mcp.local_cleanup_workflows import local_cleanup_plan


def fixture(kind='netflag'):
    objects=[{'id':'p','kind':'body','component_type':kind,'bbox':{'minX':4.5,'maxX':10.5,'minY':-5.5,'maxY':5.5}},
             {'id':'p:pin:1','kind':'pin','parent_id':'p','points':[[0,0],[5,0]]},
             {'id':'n','kind':'text','attribute_key':'Name','parent_id':'p','text':'VCC','x':30,'y':20,'rotation':0,'alignMode':5,'font_size':10,'movable':True,'bbox':{'minX':20,'maxX':40,'minY':15,'maxY':25}},
             {'id':'w:l','kind':'wire','points':[[0,0],[60,0]]}]
    return {'objects':objects,'conflicts':visual.conflicts(objects)},[{'PrimitiveId':'p','ComponentType':kind,'X':0,'Y':0,'Rotation':270}]


@pytest.mark.parametrize('kind',['netflag','netport'])
@pytest.mark.parametrize('side',['left','right','up','down'])
def test_marker_names_horizontal_centered_for_every_direction(kind,side):
    scene,parts=fixture(kind);scene['objects'].pop() # explicit standalone direction
    before=deepcopy(scene);r=marker_geometry(scene,parts,['p'],{'p':side},gap=4)
    assert not r['unresolved'];assert not visual.marker_name_findings(r['objects']);assert scene==before
    assert r['changes'][0]['name_pose']['rotation']==0
    assert r['objects'][1]['points'][0]==[0,0]


def test_reverse_inward_flag_and_refuse_off_axis_escape():
    s,c=fixture();r=marker_geometry(s,c,['p']);assert r['changes'][0]['body_side']=='left'
    assert r['changes'][0]['pose']['rotation']==90 and not r['unresolved']
    # A collision-free elevated label is still a defect, never a successful fallback.
    assert any(x['type']=='marker_name_off_axis' for x in s['conflicts'])
    s['objects'].append({'id':'obstacle','kind':'body','bbox':{'minX':-50,'maxX':-10,'minY':-8,'maxY':8}})
    assert marker_geometry(s,c,['p'])['unresolved']
    assert plan_network_labels(s,['p'])['unresolved']


def test_leaf_move_preserves_topology_and_rejects_junction_or_new_contact():
    s,c=fixture();m=[{'primitive_id':'p','x':-20,'y':0}]
    out,parts,changes=move_leaf_anchors(s,c,['p'],m)
    assert parts[0]['X']==-20 and out['objects'][-1]['points']==[[-20,0],[60,0]] and changes[0]['line_id']=='l'
    s['objects'].append({'id':'foreign:x','kind':'wire','points':[[-10,-20],[-10,20]]})
    with pytest.raises(ValueError,match='topology'):move_leaf_anchors(s,c,['p'],m)
    s,c=fixture();s['objects'].append({'id':'branch:b','kind':'wire','points':[[0,0],[0,20]]})
    with pytest.raises(ValueError,match='single straight leaf'):move_leaf_anchors(s,c,['p'],m)


@pytest.mark.parametrize('xy',[(0,10),(60,0),(80,0),(float('nan'),0)])
def test_leaf_move_refuses_turn_collapse_crossing_and_invalid_numbers(xy):
    s,c=fixture()
    with pytest.raises(ValueError):move_leaf_anchors(s,c,['p'],[{'primitive_id':'p','x':xy[0],'y':xy[1]}])


def test_native_patch_changes_only_selected_pose_and_catches_identity_or_wire_damage():
    s,c=fixture();g=marker_geometry(s,c,['p'])
    def source(rows):return '|\n'.join(json.dumps({'type':t,'id':i})+'||'+json.dumps(p) for t,i,p in rows)+'|\n'
    old=source([('COMPONENT','p',{'x':0,'y':0,'rotation':270,'uuid':'keep'}),('ATTR','n',{'parentId':'p','key':'Name','value':'VCC','fontSize':10}),('LINE','l',{'startX':0,'startY':0,'endX':60,'endY':0})])
    wanted,changed=prepare_source({'source':old},g)
    assert len(changed)==2;verify_source(wanted,wanted)
    with pytest.raises(ValueError):verify_source(wanted,wanted.replace('keep','lost'))
    with pytest.raises(ValueError):verify_source(wanted,wanted.replace('"endX": 60','"endX": 61'))


@pytest.mark.asyncio
@pytest.mark.parametrize(('option', 'value'), [('body_sides', {'p': 'left'}), ('network_expression', 'ports_only')])
async def test_labels_reject_marker_options_before_any_host_calls(option, value):
    w = SimpleNamespace(check_target=AsyncMock())
    with pytest.raises(ValueError, match=option):
        await local_cleanup_plan(w, {'primitive_ids': ['p'], 'mode': 'labels', option: value})
    w.check_target.assert_not_awaited()


@pytest.mark.asyncio
async def test_blocked_marker_plan_and_prior_uncertain_receipt_never_write():
    store=SimpleNamespace(operation_receipt=lambda key:None)
    w=SimpleNamespace(check_target=AsyncMock(),store=store,api=AsyncMock())
    saved={'document':{'id':'d','project_id':'p'},'geometry':{'unresolved':['collision']}}
    args={'document_id':'d','project_id':'p','plan_id':'x'}
    with pytest.raises(ValueError,match='Resolve'):await apply(w,args,saved)
    store.operation_receipt=lambda key:{'state':'partial','write_attempted':True}
    result=await apply(w,args,saved)
    assert result['replayed'] is False and result['current_state_verified'] is False
    w.api.assert_not_awaited()

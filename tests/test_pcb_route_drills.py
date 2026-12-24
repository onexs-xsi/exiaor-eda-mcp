"""Physical pad, non-plated drill and quantized route safety regressions."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.pcb_route_checks import audit_copper, review_plan, verify_measurements
from exiaor_eda_mcp.pcb_router import Router, scene_objects
from exiaor_eda_mcp.pcb_routing_workflows import PCBRoutingWorkflows

GAP=.165
MM=.0254
BOARD=dict(width_mm=25,height_mm=25)


def fixture(*, angle=90, npth=False, measured=False, **changes):
    raw=2 if npth else 1.7
    pad=dict(Pad=['ELLIPSE',raw,round(raw/MM,1)],Hole=['ROUND',round(2/MM,4) if npth else 40],
             PrimitiveId='pin',PrimitiveType='ComponentPad',ParentComponentPrimitiveId='p',
             X=400,Y=400,Rotation=angle,Layer=12,Net='' if npth else 'A',PadNumber='' if npth else '1',
             HoleOffsetX=0,HoleOffsetY=0,HoleRotation=0,Metallization=not npth,PrimitiveLock=False)
    pad.update(changes)
    comp=dict(PrimitiveId='p',Designator='P',Pads=[dict(primitiveId='in',net=pad['Net'],padNumber=pad['PadNumber'])],
              bbox=dict(minX=300,maxX=500,minY=300,maxY=500),pad_geometry=[pad])
    scene=dict(kind='pcb',document=dict(id='document'),fingerprint='same',devices=[comp])
    if measured:
        radius=raw/MM/2
        scene['pad_bounds']=dict(pin=dict(minX=400-radius,maxX=400+radius,minY=400-radius,maxY=400+radius))
    return scene


def line(offset=.4,layer=1,net='B'):
    return dict(start_mm=(6,400*MM+offset),end_mm=(14,400*MM+offset),width_mm=.2,net=net,layer=layer)


def via(offset=.6,net='B'):
    return dict(x_mm=400*MM+offset,y_mm=400*MM,net=net,diameter_mm=.6,hole_mm=.3)


@pytest.mark.parametrize('angle',[0,90,-90.00000000000001,180])
@pytest.mark.parametrize('measured',[False,True])
def test_round_diameter_survives_rotation_in_both_search_and_postcheck(angle,measured):
    pads,obs,warnings=scene_objects(fixture(angle=angle,measured=measured),GAP)
    assert bool(warnings)==(not measured)
    assert pads[0]['round_mm']==pytest.approx(1.7)
    r=Router(pads,obs,BOARD,clearance=GAP)
    for layer in (1,2):
        t=line(layer=layer)
        assert not r._line_clear(t['start_mm'],t['end_mm'],'B',layer,.2)
        with pytest.raises(ValueError,match='clearance'):
            audit_copper(obs,[t],[],GAP)
    assert not r.via_clear(400*MM+.6,400*MM,'B')
    assert not r.via_clear(400*MM+.6,400*MM,'A')
    for net in ('A','B'):
        with pytest.raises(ValueError,match='clearance'):
            audit_copper(obs,[],[via(net=net)],GAP)
    assert audit_copper(obs,[line(1.2)],[via(1.4)],GAP)['drilled_pads']==1


@pytest.mark.parametrize('measured',[True,False])
def test_unassigned_nonplated_hole_is_true_all_layer_obstacle(measured):
    pads,obs,_=scene_objects(fixture(npth=True,measured=measured),GAP)
    assert not pads and obs[0]['net'] is None and obs[0]['layer']==12 and obs[0]['npth']
    r=Router(pads,obs,BOARD,clearance=GAP)
    mask,holes=r.masks('A',.2,[1,2])
    x,y=r.cell(400*MM,400*MM+.7)
    assert mask[:,y,x].all() and holes[y,x]
    for layer in (1,2):
        with pytest.raises(ValueError,match='NPTH'):
            audit_copper(obs,[line(.7,layer)],[],GAP)
    with pytest.raises(ValueError,match='NPTH'):
        audit_copper(obs,[],[via()],GAP)


@pytest.mark.parametrize('change',[dict(Hole=['ROUND',75]),dict(HoleOffsetX=22),
    dict(Pad=['ELLIPSE',1.7,58]),dict(Metallization=False),dict(Layer=1),
    dict(ParentComponentPrimitiveId='other'),dict(SpecialPad=[[1,2,[]]])])
def test_contradictions_do_not_fall_back_to_a_narrow_land(change):
    for measured in [True,False]:
        with pytest.raises(ValueError):
            scene_objects(fixture(measured=measured,**change),GAP)


def test_measured_first_axis_can_be_mil_or_mm_and_oval_preserves_axes():
    observed=[]
    for raw in (1.27,50):
        s=fixture(Pad=['OVAL',raw,100],Hole=['ROUND',30])
        s['pad_bounds']=dict(pin=dict(minX=350,maxX=450,minY=375,maxY=425))
        pads,_,_=scene_objects(s,GAP)
        observed.append(pads[0]['shape'].bounds)
    assert observed[0]==observed[1]==pytest.approx(tuple(v*MM for v in (350,375,450,425)))
    s['pad_bounds']={}
    with pytest.raises(ValueError):
        scene_objects(s,GAP)


def test_board_net_mismatch_blocks_geometry_exemption():
    s=fixture()
    s['pad_net']=[dict(id='["PAD_NET","p","1","in"]',properties=dict(padNet='B'))]
    with pytest.raises(ValueError,match='PAD_NET'):
        scene_objects(s,GAP)


def test_roundoff_and_new_copper_pairs_are_checked_without_search_masks():
    pads,obs,_=scene_objects(fixture(),GAP)
    with pytest.raises(ValueError):
        audit_copper(obs,[line(.85+.1+GAP+.0005)],[],GAP)
    with pytest.raises(ValueError):
        audit_copper([], [line(),line(.55,net='C')],[],GAP)
    with pytest.raises(ValueError):
        audit_copper([], [line(.1,net='C')],[via()],GAP)
    with pytest.raises(ValueError):
        audit_copper([], [],[via(),via(.9)],GAP)
    assert audit_copper([], [line(),line(.4,layer=2,net='C')],[],GAP)['state']=='verified'


@pytest.mark.asyncio
async def test_legacy_and_substituted_plan_refused_and_fresh_measurement_required_before_backup():
    scene=fixture(measured=True)
    original=dict(snapshot_id='snap',document=scene['document'],fingerprint='same',nets=['B'],
                  clearance_mm=GAP,lines=[line(2)],vias=[],failures=[])
    class Gate(PCBRoutingWorkflows):
        async def pcb_plan_target(self,p,kind):
            return self.plan,scene
        async def api(self,p,path,*args):
            assert path=='pcb_Layer.getTheNumberOfCopperLayers'
            return 2
        async def pcb_scene(self,p):
            assert p['include_pads'] is True
            return dict(snapshot_id='fresh')
        async def backup(self,p):
            raise AssertionError('must not reach backup or edits')
    h=Gate()
    live=deepcopy(scene)
    h.store=SimpleNamespace(get=lambda key:scene if key=='snap' else live)
    h.plan=original
    with pytest.raises(ValueError,match='Old routing plan'):
        await h.pcb_routing_apply({})
    h.plan=dict(original,copper_proof=review_plan(scene,original),lines=[line()])
    with pytest.raises(ValueError,match='clearance'):
        await h.pcb_routing_apply({})
    h.plan['lines']=original['lines']
    live['pad_bounds']['pin']['minX']-=.1
    with pytest.raises(ValueError,match='boundary changed'):
        await h.pcb_routing_apply({})
    live['devices'][0]['pad_geometry'][0]['Net']='B'
    with pytest.raises(ValueError,match='inventory changed'):
        verify_measurements(scene,live)

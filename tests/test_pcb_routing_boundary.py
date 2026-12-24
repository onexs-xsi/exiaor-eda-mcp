"""Independent regressions for physical boundaries, clearance and slot measurements."""
from types import SimpleNamespace

import pytest
from shapely.geometry import Point

from exiaor_eda_mcp import pcb_tools
from exiaor_eda_mcp.pcb_router import Router, scene_objects
from exiaor_eda_mcp.pcb_routing_geometry import routing_domain, validate_edges
from exiaor_eda_mcp.pcb_routing_workflows import PCBRoutingWorkflows

BOARD = dict(width_mm=25.4, height_mm=12.7)
PATH = [0,0,'L',1000,0,1000,500,100,500,'ARC',-90,0,400,'L',0,0]


def row(kind, layer, **kw):
    return dict(type=kind, id=kind, properties=dict(layerId=layer, **kw))


def scene(path=PATH, extra=()):
    layer = row('LAYER',11,layerType='OUTLINE',use=True)
    rows = [layer,row('POLY',11,path=path,polyType='NORMAL'),*extra]
    return dict(records=rows, **{k.lower():[r for r in rows if r['type']==k] for k in ('LINE','POLY','FILL')})


def test_closed_arc_is_a_physical_edge_for_tracks_and_holes():
    face, proof = routing_domain(scene(extra=[row('POLY',3,path=[1,2,'ARC',90,3,4])]),BOARD)
    assert proof['closed'] and not face.covers(Point(.6,12.1)) and face.covers(Point(3,12))
    trace = dict(start_mm=(.6,12.1),end_mm=(4,12.1),width_mm=.2)
    via = dict(x_mm=.7,y_mm=12,diameter_mm=.6)
    for lines,vias in (([trace],[]),([],[via])):
        with pytest.raises(ValueError,match='physical board edge'):
            validate_edges(face,lines,vias)
    validate_edges(face,[dict(trace,start_mm=(3.5,12.1))],[])
    engine = Router([],[],BOARD,outline=face,standard_pcb=True)
    assert not engine.via_clear(.7,12,'N')
    assert not engine._direct_route(dict(x=.7,y=12,layer=1),dict(x=4,y=12,layer=1),'N',.2,[1])
    masks,holes=engine.masks('N',.2,[1])
    assert masks[0,120,7] and holes[120,7] and not holes[60,60]


@pytest.mark.parametrize('path', [PATH[:-3],PATH[:-1]+[.001], [0,0,'L',1000,500,0,500,1000,0,0,0],
                                  [0,0,'L',1000,0,1000,500,0,500,'CARC',180,0,0]])
def test_reject_bad_geometry(path):
    with pytest.raises(ValueError):
        routing_domain(scene(path),BOARD)


def test_never_substitute_user_envelope_or_ignore_extra_edges():
    for item in (row('LINE',11),row('POLY',11,path=PATH),row('POLY',1),row('HOLE',12)):
        with pytest.raises(ValueError):
            routing_domain(scene(extra=[item]),BOARD)
    for item in (dict(x_mm=.005),dict(width_mm=26),dict(clearance_mm=.3)):
        with pytest.raises(ValueError):
            routing_domain(scene(),{**BOARD,**item})


def test_existing_line_rectangle_and_fill_protection():
    pts=[(0,0),(1000,0),(1000,500),(0,500),(0,0)]
    rows=[row('LINE',11,startX=a,startY=b,endX=c,endY=d) for (a,b),(c,d) in zip(pts,pts[1:])]
    assert routing_domain(dict(line=rows[::-1]),BOARD)[1]['kind']=='line_rectangle'
    rows[-1]['properties']['endX']=.00001
    with pytest.raises(ValueError):
        routing_domain(dict(line=rows),BOARD)
    fill=row('FILL',12,width=2,fillStyle='SOLID',path=[['R',100,250,200,100,0,0]])
    source=dict(devices=[],fill=[fill])
    _,items,_=scene_objects(source,selected_nets=['N'])
    assert items[0]['layer']==12 and items[0]['shape'].contains(Point(3,5))
    fill['properties']['netName']='N'
    with pytest.raises(ValueError):
        scene_objects(source,selected_nets=['N'])


def test_unmeasured_slots_never_shrink_copper_or_connect_to_guessed_pads():
    p=dict(PrimitiveId='P1',PrimitiveType='ComponentPad',ParentComponentPrimitiveId='P',
           Pad=['OVAL',1.27,100],Hole=['SLOT',30,80],HoleRotation=90,HoleOffsetX=0,HoleOffsetY=0,
           PrimitiveLock=False,Metallization=True,Layer=12,Rotation=0,X=100,Y=100,Net='N',PadNumber='4')
    comp=dict(PrimitiveId='P',Designator='X',Pads=[{}],bbox=dict(minX=40,minY=40,maxX=160,maxY=160),
              pad_geometry=[p])
    source=dict(devices=[comp])
    pads,obstacles,warnings=scene_objects(source,selected_nets=['DATA'])
    assert not pads and warnings and obstacles[0]['layer']==12 and obstacles[0]['net'] is None
    with pytest.raises(ValueError,match='Re-capture'):
        scene_objects(source,selected_nets=['N'])
    source['slot_bounds']={'P1':dict(minX=75,minY=50,maxX=125,maxY=150)}
    pads,_,warnings=scene_objects(source,selected_nets=['N'])
    assert not warnings and pads[0]['shape'].bounds[2]-pads[0]['shape'].bounds[0]==pytest.approx(1.27)
    source['slot_bounds']['P1'].update(minX=76,maxX=124)
    with pytest.raises(ValueError):
        scene_objects(source,selected_nets=['N'])


@pytest.mark.asyncio
async def test_mcp_routes_with_separate_clearance_and_preserves_outline_proof():
    tools={}
    def tool(**kw):
        def bind(fn):
            tools[fn.__name__]=fn
            return fn
        return bind
    source=scene()
    source.update(kind='pcb',document={'id':'doc'},fingerprint='before',devices=[])
    for x in (130,690):
        pad=dict(Pad=['RECT',20,20,0],Rotation=0,Layer=1,Net='A',PadNumber='1',X=x,Y=160,PrimitiveId=str(x))
        source['devices'].append(dict(Pads=[{}],pad_geometry=[pad],Designator=str(x)))
    wf=PCBRoutingWorkflows()
    saved=[]
    wf.store=SimpleNamespace(get=lambda _:source,save=lambda k,v:saved.append(v) or 'key')
    async def request(settings,op,params):
        assert op=='job.submit' and params['operation']=='pcb.routing_plan'
        return await wf.pcb_routing_plan(params['parameters'])
    pcb_tools.register(SimpleNamespace(tool=tool),None,request)
    result=await tools['pcb_routing_plan']('session','doc','snapshot',BOARD,['A'],clearance_mm=.23)
    assert result['clearance_mm']==saved[0]['clearance_mm']==.23
    assert result['outline_proof']['closed'] and result['line_count']==1 and not result['failures']
    with pytest.raises(ValueError,match='top level'):
        await tools['pcb_routing_plan']('session','doc','snapshot',dict(BOARD,clearance_mm=.23),['A'])
    with pytest.raises(ValueError,match='clearance'):
        await tools['pcb_routing_plan']('session','doc','snapshot',BOARD,['A'],clearance_mm=0)
    assert len(saved)==1


@pytest.mark.asyncio
async def test_independent_slot_box_captured_before_final_fingerprint():
    from exiaor_eda_mcp.pcb_workflows import PCBWorkflows
    calls=[]
    bounds=dict(minX=10,minY=0,maxX=30,maxY=40)
    class Host(PCBWorkflows):
        async def pcb_capture(self,p):
            calls.append('capture')
            return dict(fingerprint='stable',records=[],document={},record_counts={},warnings=[])
        async def api(self,p,path,args=None):
            return [dict(PrimitiveId='c',Pads=[dict(primitiveId='p')])]
        async def api_reads(self,p,probes):
            for path,args in probes:
                calls.append(args)
            if len(probes)==2:
                return [bounds,[dict(PrimitiveId='cp',Hole=['SLOT',10,30])]]
            return [bounds] if probes else []
    host=Host()
    host.store=SimpleNamespace(save=lambda kind,value:value)
    snap=(await host.pcb_scene(dict(include_pads=True)))['snapshot_id']
    assert snap['slot_bounds']=={'cp':bounds}
    assert calls[-2:]==[[['cp']],'capture']

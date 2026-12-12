from shapely.geometry import Point, box, LineString
from exiaor_eda_mcp.pcb_router import Router
from exiaor_eda_mcp.pcb_routing_workflows import drc_rows


def pad(x,y,net='A'):
    return dict(id=str((x,y)),x=x,y=y,layer=1,net=net,shape=Point(x,y).buffer(.25))


def test_routes_around_foreign_copper_with_connected_endpoints():
    a,b=pad(1,3),pad(8,3)
    wall=dict(net='OTHER',layer=12,shape=box(4,1,5,5))
    router=Router([a,b],[a,b,wall],dict(width_mm=10,height_mm=8),step=.1)
    result,reason=router.route_pair(a,b,'A',.2,[1],False)
    assert result,reason
    lines,vias=result
    assert not vias
    assert lines[0]['start_mm']==[1,3] and lines[-1]['end_mm']==[8,3]
    for left,right in zip(lines,lines[1:]):assert left['end_mm']==right['start_mm']
    for line in lines:
        assert LineString([line['start_mm'],line['end_mm']]).buffer(.1).distance(wall['shape'])>=router.clearance-1e-7
    assert len(lines)<=8


def test_drc_tree_preserves_objects_without_counting_groups():
    row={'errorType':'Connection Error','objs':['p1'],'net':'N','explanation':{'str':'disconnected'}}
    rows=drc_rows([{'name':'Errors','count':1,'list':[{'name':'Connection','list':[row]}]}])
    assert len(rows)==1 and rows[0]['objs']==['p1']
    assert rows[0]['groups']==['Errors','Connection']


def test_fanout_keeps_pin_connected_when_tree_terminal_moves_to_via():
    a={**pad(2,2),'ref':'U1','number':'1'}
    b={**pad(8,6),'ref':'R1','number':'1'}
    router=Router([a,b],[a,b],dict(width_mm=10,height_mm=8),step=.1)
    router.fanout([dict(ref='U1',pad=1,x_mm=2,y_mm=3)])
    result=router.route_nets(['A'])
    assert not result['failures']
    assert result['lines'][0]['start_mm']==[2,2]
    assert result['lines'][0]['end_mm']==[2,3]
    assert router.pads[0]['layer']==12
    assert result['vias'][0]['net']=='A'


def test_same_net_smt_lands_are_blocked_for_via_drilling():
    a={**pad(2,2),'ref':'U1','number':'1'}
    b={**pad(7,2),'ref':'U2','number':'1','layer':2}
    router=Router([a,b],[a,b],dict(width_mm=10,height_mm=8),step=.1)
    result,reason=router.route_pair(a,b,'A',.2)
    assert result,reason
    lines,vias=result
    assert vias
    for via in vias:
        copper=Point(via['x_mm'],via['y_mm']).buffer(via['diameter_mm']/2)
        assert all(copper.distance(p['shape'])>=.1-1e-7 for p in (a,b))


def test_host_merged_line_ids_are_verified_by_copper_geometry():
    from exiaor_eda_mcp.pcb_routing_workflows import verify_tracks,host_mm
    before={'line':[]}
    planned=[dict(net='A',layer=1,start_mm=[1,2],end_mm=[2,2],width_mm=.127),
             dict(net='A',layer=1,start_mm=[2,2],end_mm=[3,2],width_mm=.127)]
    after={'line':[{'id':'host-merged','properties':dict(netName='A',layerId=1,
        startX=host_mm(1),startY=host_mm(2),endX=host_mm(3),endY=host_mm(2),width=5)}]}
    verify_tracks(before,after,planned)
    after['line'][0]['properties']['endX']=host_mm(2.8)
    import pytest
    with pytest.raises(ValueError,match='copper does not match'):
        verify_tracks(before,after,planned)


def test_ground_fanout_reuses_through_pad_instead_of_drilling_next_to_it(monkeypatch):
    from exiaor_eda_mcp import pcb_ground
    a={**pad(2,2,'GND'),'ref':'C1','number':'2'}
    b={**pad(2.8,2,'GND'),'ref':'J1','number':'1','layer':12,'shape':Point(2.8,2).buffer(.4)}
    monkeypatch.setattr(pcb_ground,'scene_objects',lambda snapshot:([a,b],[a,b],[]))
    result=pcb_ground.plan_ground({},dict(width_mm=6,height_mm=6))
    assert not result['failures'] and not result['vias']
    assert result['lines'][0]['start_mm']==[2,2]
    assert result['lines'][-1]['end_mm']==[2.8,2]

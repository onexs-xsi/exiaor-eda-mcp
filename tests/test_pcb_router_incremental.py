"""Regressions for incremental routing, layer isolation and analytic fast paths."""
import math

import pytest
from shapely.geometry import LineString, Point, box

from exiaor_eda_mcp.pcb_router import Router, scene_objects


def pad(name,x,y,layer=1,net='SIGNAL'):
    return dict(id=name,ref=name,number='1',x=x,y=y,net=net,layer=layer,
                shape=Point(x,y).buffer(.25))


def track(name,start,end,layer=1,net='SIGNAL',width=.2):
    return dict(id=name,net=net,layer=layer,anchors=[start,end],
                shape=LineString([start,end]).buffer(width/2))


def router(pads,copper=(),**kwargs):
    return Router(pads,[*pads,*copper],dict(width_mm=12,height_mm=10),step=.1,**kwargs)


def length(result):
    return sum(math.dist(line['start_mm'],line['end_mm']) for line in result['lines'])


def test_preconnected_three_terminal_net_adds_only_missing_branch():
    pads=[pad('A',2,3),pad('B',8,3),pad('C',8,7)]
    copper=track('existing',(2,3),(8,3))
    routed=router(pads,[copper])
    result=routed.route_nets(['SIGNAL'],{'SIGNAL':.2},['SIGNAL'])
    assert not result['failures'] and not result['vias']
    assert len(result['lines'])==1 and length(result)==pytest.approx(4)
    assert result['lines'][0]['start_mm']==[8,3]
    assert result['lines'][0]['end_mm']==[8,7]
    assert result['nets'][0]==dict(net='SIGNAL',connected_terminals=3,total_terminals=3,
                                   initial_components=2,remaining_components=1,added_connections=1)
    # Capturing the now-routed board and planning again adds no duplicate copper.
    again=router(pads,routed.obstacles[len(pads):]).route_nets(['SIGNAL'])
    assert not again['lines'] and not again['vias'] and not again['failures']
    assert again['nets'][0]['initial_components']==1


def test_incremental_branch_reuses_existing_dangling_track_endpoint():
    pads=[pad('A',2,2),pad('B',9,7)]
    existing=track('stub',(2,2),(9,6))
    result=router(pads,[existing]).route_nets(['SIGNAL'],{'SIGNAL':.2},['SIGNAL'])
    assert not result['failures']
    assert length(result)==pytest.approx(1)
    assert result['lines'][0]['start_mm']==[9,6]


def test_same_xy_on_opposite_layers_is_not_connected_without_via():
    a,b=pad('A',2,3),pad('B',8,3,layer=2)
    top=track('top',(2,3),(5,3))
    bottom=track('bottom',(5,3),(8,3),layer=2)
    assert len(router([a,b],[top,bottom]).copper_components('SIGNAL'))==2
    via=dict(id='via',net='SIGNAL',layer=12,x=5,y=3,hole_mm=.3,shape=Point(5,3).buffer(.3))
    routed=router([a,b],[top,bottom,via]).route_nets(['SIGNAL'])
    assert not routed['lines'] and not routed['vias']
    assert routed['nets'][0]['connected_terminals']==2


def test_through_pad_connects_layers_but_other_net_copper_never_does():
    a,b=pad('A',2,3),pad('B',8,3,layer=2)
    top=track('top',(2,3),(5,3))
    bottom=track('bottom',(5,3),(8,3),layer=2)
    through=pad('PTH',5,3,layer=12)
    assert len(router([a,b,through],[top,bottom]).copper_components('SIGNAL'))==1
    foreign=track('foreign',(2,3),(8,3),net='OTHER')
    assert len(router([a,pad('C',8,3)],[foreign]).copper_components('SIGNAL'))==2


def test_copper_connection_uses_pad_shape_instead_of_center_distance():
    # A long, thin pad must not acquire a false horizontal connection by radius.
    a={**pad('A',2,3),'shape':box(1.9,2,2.1,4)}
    b=pad('B',8,3)
    near=track('gap', (2.3,3),(8,3),width=.2)
    assert len(router([a,b],[near]).copper_components('SIGNAL'))==2
    touching=track('touching',(2.05,3),(8,3),width=.2)
    assert len(router([a,b],[touching]).copper_components('SIGNAL'))==1


def test_untouched_net_and_orphan_copper_are_not_added_as_terminals():
    a,b=pad('A',2,3),pad('B',8,3)
    already=track('already',(2,3),(8,3))
    orphan=track('orphan',(2,8),(3,8))
    result=router([a,b,pad('Other',5,8,net='OTHER')],[already,orphan]).route_nets(['SIGNAL'])
    assert not result['lines'] and not result['vias']
    assert result['nets'][0]['total_terminals']==2


def test_unobstructed_off_grid_endpoints_use_exact_fast_path():
    a,b=pad('A',1.037,2.013),pad('B',9.047,7.051)
    routed=router([a,b])
    result,reason=routed.route_pair(a,b,'SIGNAL',.2,[1],False)
    assert result,reason
    lines,vias=result
    assert not vias and len(lines)<=2
    assert lines[0]['start_mm']==[a['x'],a['y']]
    assert lines[-1]['end_mm']==[b['x'],b['y']]
    for line in lines:
        dx,dy=[abs(y-x) for x,y in zip(line['start_mm'],line['end_mm'])]
        assert min(dx,dy)<1e-8 or dx==pytest.approx(dy)
    assert routed.stats==dict(direct_routes=1,grid_searches=0,expanded_cells=0,mask_builds=0)


def test_fast_path_falls_back_when_both_elbows_cross_foreign_copper():
    a,b=pad('A',2,3),pad('B',9,3)
    wall=dict(net='OTHER',layer=12,shape=box(5,1,6,5))
    routed=router([a,b],[wall])
    result,reason=routed.route_pair(a,b,'SIGNAL',.2,[1],False)
    assert result,reason
    assert routed.stats['grid_searches']==1 and routed.stats['direct_routes']==0
    assert all(LineString([line['start_mm'],line['end_mm']]).buffer(.1).distance(wall['shape'])
               >=routed.clearance-1e-7 for line in result[0])


def test_obstacle_index_refreshes_after_accepting_foreign_copper():
    a,b=pad('A',2,3),pad('B',9,3)
    routed=router([a,b])
    assert routed.route_pair(a,b,'SIGNAL',.2,[1],False)[0]
    routed.accept([dict(net='OTHER',layer=1,start_mm=[5,1],end_mm=[5,5],width_mm=.2)],[])
    result,reason=routed.route_pair(a,b,'SIGNAL',.2,[1],False)
    assert result,reason
    assert routed.stats['grid_searches']==1


def test_board_edge_and_nonfinite_width_are_checked_before_fast_path():
    a,b=pad('A',.1,3),pad('B',9,3)
    routed=router([a,b])
    assert routed.route_pair(a,b,'SIGNAL',.2,[1],False)[0] is None
    for width in (float('nan'),float('inf'),.01):
        with pytest.raises(ValueError,match='Trace width'):
            routed.route_pair(a,b,'SIGNAL',width)


def test_blocked_requested_layer_reports_remaining_copper_components():
    a,b=pad('A',2,3),pad('B',8,3,layer=2)
    result=router([a,b]).route_nets(['SIGNAL'],top_only=['SIGNAL'])
    assert result['failures'][0]['reason']=='No accessible copper anchors on requested layers'
    assert result['nets'][0]['remaining_components']==2


def test_native_scene_preserves_reusable_track_and_via_anchors():
    to_mil=lambda value:value/.0254
    snapshot=dict(devices=[],line=[dict(id='L',properties=dict(layerId=1,netName='SIGNAL',
        startX=to_mil(2),startY=to_mil(3),endX=to_mil(8),endY=to_mil(3),width=to_mil(.2)))],
        via=[dict(id='V',properties=dict(netName='SIGNAL',centerX=to_mil(8),centerY=to_mil(3),
                                       viaDiameter=to_mil(.6),holeDiameter=to_mil(.3)))])
    _,obstacles,_=scene_objects(snapshot)
    assert obstacles[0]['anchors']==[(2,3),(8,3)]
    assert (obstacles[1]['x'],obstacles[1]['y'])==(8,3)


@pytest.mark.parametrize('properties',[dict(viaType='BLIND'),dict(viaType='SUTURE'),dict(unusedInnerLayers=[15])])
def test_incomplete_physical_via_layers_cannot_join_unrelated_copper(properties):
    snapshot=dict(devices=[],via=[dict(id='V',properties=dict(netName='SIGNAL',centerX=80,
        centerY=120,viaDiameter=24,holeDiameter=12,**properties))])
    with pytest.raises(ValueError,match='physical-layer geometry'):
        scene_objects(snapshot)

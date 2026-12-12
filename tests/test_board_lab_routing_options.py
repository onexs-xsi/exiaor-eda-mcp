"""Routing styles, pad engagement, and shared via settings."""
from collections import Counter
from dataclasses import replace
from math import isclose

import pytest
from shapely.geometry import Point

from exiaor_eda_mcp.board_lab.ir import Network
from exiaor_eda_mcp.board_lab.manufacturing import PROFILE
from exiaor_eda_mcp.board_lab.mirror import read_mirror
from exiaor_eda_mcp.board_lab.route_experiment import iterate, measure, parse_profile
from exiaor_eda_mcp.board_lab.routing import route
from exiaor_eda_mcp.board_lab.routing_landings import inspect_pad_contacts
from exiaor_eda_mcp.board_lab.routing_options import ROUTING_MODES
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.board_lab.spatial import BoardGeometry, LOCAL_ROUTING
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_board_iterations import RoutingSettings
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service


@pytest.fixture(autouse=True)
def _enable_board_lab(tmp_path):
    save_flags(tmp_path, {'board_lab': True})
from test_board_lab_m3 import board, line, pad
from test_board_lab_through_repour import BOTTOM, TOP, crossing, rectangle


@pytest.mark.parametrize('mode', ROUTING_MODES)
def test_routing_mode_has_real_geometry_and_centred_endpoints(board, mode):
    pads = pad('from', (-1.25, -.36), TOP), pad('to', (1.25, .50), TOP)
    features = (*board.features, *pads)
    if mode == 'arc_free':
        features += (rectangle('block', 'keepout', (-.25, -.18, .25, .22), constraints=('track',)),)
    board = replace(board, features=features, nets=(Network('SIGNAL', ('from', 'to')),))
    routed, result = route(board, ['SIGNAL'], mode=mode, layers=(TOP,), allow_vias=False, step_mm=.05)
    assert result['nets'][0]['remaining_islands'] == 1 and result['routing_mode'] == mode
    spatial = BoardGeometry(routed)
    contacts = tuple(inspect_pad_contacts(spatial))
    assert {row['pad_id'] for row in contacts if row['centered']} == {'from', 'to'}
    assert all(row['inside_mm'] > .1 and not row['weak'] for row in contacts)
    tracks = [spatial.features[uid].geometry[0].contours[0] for uid in result['added_ids']]
    arcs = [t.segments[0][2] for t in tracks if len(t.segments[0]) == 3]
    assert result['new_arcs'] == len(arcs)
    if mode.startswith('arc_'):
        assert arcs
    elif mode.startswith('line_'):
        assert not arcs
    if mode == 'arc_45':
        assert all(isclose(abs(angle),45) for angle in arcs)
    elif mode == 'arc_90':
        assert all(isclose(abs(angle),90) for angle in arcs)
    if mode == 'line_free':
        assert len(tracks) == 1
    for path in tracks:
        if len(path.segments[0]) == 3:
            continue
        dx, dy = (abs(a-b) for a,b in zip(path.start,path.segments[0]))
        if mode.endswith('_90'):
            assert min(dx, dy) <= .000005
        elif mode.endswith('_45'):
            assert min(dx, dy) <= .000005 or abs(dx-dy) <= .000005


def test_iteration_repairs_cap_only_contact_in_already_connected_net(board):
    pads = pad('from', (-1., 0.), TOP), pad('to', (1., 0.), TOP)
    edge_track = replace(line('weak', 'SIGNAL', (-.72, 0.), (.72, 0.)), provenance=LOCAL_ROUTING)
    board = replace(board, features=(*board.features, *pads, edge_track),
                    nets=(Network('SIGNAL', ('from', 'to')),))
    targets = ('SIGNAL',)
    baseline = measure(board, targets)
    assert baseline.metrics['electrically_connected_nets'] == 1
    assert baseline.metrics['connected_nets'] == 0 and baseline.metrics['weak_pad_contacts'] == 2
    repaired, row = iterate(board, baseline, parse_profile(board), targets, 1, Counter(),
                            progress=lambda _:None, cancelled=lambda:False)
    assert row['state'] == 'accepted' and row['strategy']['mode'] == 'center_contacts'
    assert repaired.metrics['weak_pad_contacts'] == 0 and repaired.metrics['centered_pads'] == 2


async def test_saved_dimensions_used_by_manual_and_automatic_vias(tmp_path, crossing):
    service = Service(Settings(tmp_path, 18767, 'fixture'))
    try:
        mid = service.store.save_serialized('board-lab-mirror',BoardLabService.serialize(crossing))
        stamped = {'routing_mode':'arc_free', 'via_diameter_mm':.405, 'via_hole_mm':.305,
                   'manufacturing_profile':PROFILE}
        settings = await service.dispatch('board_lab.experiment.configure', {'mirror_id':mid,'profile':stamped})
        assert settings['profile']['routing_mode'] == 'arc_free'
        args = {'mirror_id':mid,'nets':['SIGNAL'],'rebuild_pours':True}
        manual = await service.dispatch('board_lab.route', {**args,'action':'via','at_mm':[0.,0.]})
        assert manual['result']['diameter_mm'] == .405 and manual['result']['hole_mm'] == .305
        automatic = await service.dispatch('board_lab.route',args)
        assert automatic['state'] == 'completed' and automatic['result']['routing_mode'] == 'arc_free'
        after = read_mirror(service.store.get(automatic['branch_id']))
        via, = (f for f in after.features if f.kind=='via')
        assert via.geometry[0].oval.width_mm == .405 and via.hole.oval.width_mm == .305
        assert via.layers == (TOP, BOTTOM)
        assert BoardGeometry(after).holes[via.id].covers(Point(via.anchor_mm))
        report = await service.dispatch('board_lab.drc', {**args,'branch_id':automatic['branch_id'],'pad_contacts':True})
        assert report['pad_contacts']['weak_contacts'] == 0 and report['pad_contacts']['centered_pads'] == 2
        with pytest.raises(ValueError,match='同时填写'):
            await service.dispatch('board_lab.route',{**args,'action':'via','at_mm':[0.,0.],'via_hole_mm':.305})
        assert not service.extensions and not service.active_operations
    finally:
        service.store.db.close()


def test_settings_preserve_three_decimal_dimensions_and_mode(qapp, crossing):
    page = BoardLabPage(lambda:None,lambda:None,lambda:{})
    form = RoutingSettings(page.routing, {
        'roles':{TOP:'signal',BOTTOM:'signal'},'reference_nets':['GND'],'power_nets':[],'nets':[],
        'corners':45,'iterations':10,'seconds':12,'allow_vias':True,'quality':'shorter','pour_preview':False,
    }, [{'id':TOP,'name':'顶层'},{'id':BOTTOM,'name':'底层'}])
    try:
        assert form.mode.count() == len(ROUTING_MODES) and form.mode.currentData() == 'line_45'
        assert form.mode.findData('mixed_45') >= 0
        assert form.values()['via_diameter_mm'] is None
        form.mode.setCurrentIndex(form.mode.findData('arc_90'))
        form.custom_via.setChecked(True)
        form.diameter.setValue(.405)
        form.hole.setValue(.305)
        profile = parse_profile(crossing,form.values())
        assert profile.routing_mode == 'arc_90' and profile.corners == 90
        assert profile.via_diameter_mm == .405 and profile.via_hole_mm == .305
    finally:
        form.close()
        page.close()

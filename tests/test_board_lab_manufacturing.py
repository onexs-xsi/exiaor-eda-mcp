"""Factory geometry and separate physical reference layers, exercised offline."""
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt

from exiaor_eda_mcp.board_lab.ir import CopperPour, Feature, Geometry, Layer, Network, Oval, StackEntry
from exiaor_eda_mcp.board_lab.manufacturing import PROFILE, audit_manufacturing
from exiaor_eda_mcp.board_lab.planes import audit_return_paths
from exiaor_eda_mcp.board_lab.repour import repour
from exiaor_eda_mcp.board_lab.route_experiment import parse_profile
from exiaor_eda_mcp.board_lab.routing import _obstacles
from exiaor_eda_mcp.board_lab.constraints import BoardRules
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.board_lab.spatial import BoardGeometry, LOCAL_ROUTING
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service


@pytest.fixture(autouse=True)
def _enable_board_lab(tmp_path):
    save_flags(tmp_path, {'board_lab': True})
from test_board_lab_m3 import board, line, pad
from test_board_lab_through_repour import rectangle


L1, L2, L3, L4 = (f'copper:{index}' for index in range(4))


@pytest.fixture
def multilayer(board):
    layers = tuple(Layer(name, f'L{index+1}', 'copper', copper_index=index)
                   for index, name in enumerate((L1, L2, L3, L4)))
    stackup = tuple(StackEntry(row.id, '1 oz', .035) for row in layers)
    net_rules = board.rules['net_rules']['SIGNAL']
    by_layer = net_rules['layers']
    physical = {**net_rules, 'layers': {row.id: by_layer[L1 if index < 3 else L2]
                                       for index, row in enumerate(layers)}}
    rules = {**board.rules, 'net_rules': {'SIGNAL': physical, 'GND': physical}}
    return replace(board, layers=(*layers, *(row for row in board.layers if row.copper_index is None)), stackup=stackup,
                   nets=(Network('SIGNAL', ()), Network('GND', ())), rules=rules)


def plated(uid, net, at, diameter, drill, kind, **data):
    land = Geometry(oval=Oval(at, diameter, diameter), filled=True)
    hole = Geometry(oval=Oval(at, drill, drill), filled=True)
    return Feature(uid, kind, (L1, L2, L3, L4), (land,), net=net, anchor_mm=at, hole=hole, plated=True, **data)


def test_pth_uses_larger_ring_and_inner_antipad_even_after_repour(multilayer):
    through = plated('tv1', 'SIGNAL', (0, 0), .65, .45, 'pad', ref='TV1', number='1')
    small = plated('via', 'GND', (1, .6), .32, .20, 'via', provenance=LOCAL_ROUTING)
    trace = replace(line('inner', 'GND', (-.7, .46), (.55, .46), .1, layer=L2), provenance=LOCAL_ROUTING)
    ground = rectangle('ground', 'pour', (-1.2, -.8, .9, .8), layer=L2, net='GND')
    local = replace(multilayer, features=(*multilayer.features, through, small, trace, ground),
                    copper_pours=(CopperPour('ground', (), 'SOLID', 0, True),))
    spatial = BoardGeometry(local)
    audit = audit_manufacturing(spatial)
    ring, = [row for row in audit['violations'] if row['code'] == 'fab_annular_ring']
    assert ring['refs'] == ['TV1.1'] and ring['origin'] == 'source'
    assert ring['measured'] == pytest.approx(.10, abs=.001) and ring['required'] == .15
    track, = [row for row in audit['violations'] if row['code'] == 'fab_hole_to_copper']
    assert track['required'] == .30 and track['origin'] == 'local'
    obstacles = _obstacles(spatial, BoardRules(local), 'GND', {L1: 0, L2: 1, L3: 2, L4: 3}, fabrication=True)
    assert any(row.get('track_gap') == .30 and row['shape'].equals(spatial.holes['tv1']) for row in obstacles)
    clean = replace(local, features=tuple(f for f in local.features if f.id != 'inner'))
    rebuilt, _ = repour(BoardGeometry(clean), manufacturing_profile=PROFILE)
    after = BoardGeometry(rebuilt)
    fill, = rebuilt.copper_pours[0].filled_ids
    assert after.regions[fill].distance(after.holes['tv1']) >= .30
    assert audit_manufacturing(after)['checks'] == {'fab_annular_ring': 1}


def test_via_inside_same_net_pad_is_visible_when_drill_consumes_the_pad(multilayer):
    surface = pad('smt', (0, 0), L1, ref='U1', number='3')
    via = plated('bad', 'SIGNAL', (0, 0), .75, .50, 'via', provenance=LOCAL_ROUTING)
    spatial = BoardGeometry(replace(multilayer, features=(*multilayer.features, surface, via)))
    assert not spatial.copper_by_feature.get(surface.id)
    audit = audit_manufacturing(spatial)
    assert audit['routing_findings'] == 1 and audit['fixed_findings'] == 0
    assert audit['checks'] == {'fab_via_in_pad': 1}


def reference_fixture(multilayer):
    tracks = (line('left', 'SIGNAL', (-1, 0), (0, 0), layer=L2),
              line('right', 'SIGNAL', (0, 0), (1, 0), layer=L2))
    upper = (rectangle('upper_left', 'poured', (-1.1, -.3, -.2, .3), layer=L1, net='GND'),
             rectangle('upper_right', 'poured', (.2, -.3, 1.1, .3), layer=L1, net='GND'))
    lower = rectangle('lower', 'poured', (-.3, -.4, .2, .4), layer=L3, net='GND')
    missing = rectangle('missing', 'pour', (.2, -.4, .4, .4), layer=L3, net='GND')
    anchor = pad('gnd', (-.6, .16), L1, net='GND')
    return replace(multilayer, features=(*multilayer.features, *tracks, *upper, lower, missing, anchor),
                   nets=(Network('SIGNAL', ()), Network('GND', ('gnd',))),
                   copper_pours=(CopperPour('missing', (), 'SOLID', 0, True),))


async def test_mcp_analysis_keeps_adjacent_planes_and_islands_distinct(tmp_path, multilayer):
    board = reference_fixture(multilayer)
    spatial = BoardGeometry(board)
    arguments = {'reference_net': 'GND', 'signal_nets': ['SIGNAL']}
    result = audit_return_paths(spatial, **arguments)
    route, = result['signals'][0]['layers']
    upper, lower = route['references']
    assert route['route_mm'] == pytest.approx(2.)
    assert upper['covered_mm'] == pytest.approx(1.6) and upper['single_island_mm'] == pytest.approx(.8)
    assert upper['pad_tied_mm'] == pytest.approx(.8) and lower['pad_tied_mm'] == 0.
    assert lower['unavailable_mm'] == pytest.approx(.2) and lower['uncovered_mm'] == pytest.approx(1.3)
    assert lower['at_mm'] and lower['layer'] == L3
    assert parse_profile(board, {'manufacturing_profile': PROFILE}).manufacturing_profile == PROFILE
    service = Service(Settings(tmp_path, 18767, 'fixture'))
    try:
        mid = service.store.save_serialized('board-lab-mirror', BoardLabService.serialize(board))
        native = await service.dispatch('board_lab.drc', {'mirror_id': mid})
        rich = await service.dispatch('board_lab.drc', {'mirror_id': mid, 'manufacturing_profile': PROFILE,
                                                       'limit': 1, 'return_paths': arguments})
        assert 'manufacturing' not in native and native['checks'] == rich['checks']
        assert rich['manufacturing']['profile_matches_copper'] and rich['return_paths'] == result
        assert not service.extensions and not service.active_operations
    finally:
        service.store.db.close()


def test_reference_gap_row_provides_a_canvas_jump(qapp):
    page = BoardLabPage(lambda: None, lambda: None, lambda: {})
    try:
        page._header = {'layers': [{'id': L1,'name': '顶层'}, {'id': L2,'name': '内层 1'}]}
        page.sandbox.show_drc({'return_paths': {'reference_net': 'GND', 'limitations': [], 'signals': [
            {'net': 'SIG', 'via_count': 0, 'layers': [{'layer': L1, 'route_mm': 1.4, 'references': [
                {'layer': L2,'covered_mm': 1.,'uncovered_mm': .3,'single_island_mm': .8,
                 'unavailable_mm': .1,'pad_tied_mm': .8,'at_mm': [1.2, 3.4]},
            ]}]},
        ]}})
        row = page.sandbox.report.item(2)
        assert '无覆盖 0.300 mm' in row.text() and '实填未知 0.100 mm' in row.text()
        assert row.data(Qt.ItemDataRole.UserRole)['at_mm'] == [1.2, 3.4]
    finally:
        page.close()

"""Coverage for the V3 region semantics and exact copper landing search."""
from dataclasses import replace

import numpy as np
import pytest
from shapely.geometry import Point, box

from exiaor_eda_mcp.board_lab.adapters.jlceda_pro import JlcedaProAdapter
from exiaor_eda_mcp.board_lab.constraints import forbids
from exiaor_eda_mcp.board_lab.drc import check_board
from exiaor_eda_mcp.board_lab.ir import CopperPour, Feature, Geometry, Network, Oval
from exiaor_eda_mcp.board_lab.repour import repour
from exiaor_eda_mcp.board_lab.routing import SearchEffort, add_through_via, route
from exiaor_eda_mcp.board_lab.spatial import BoardGeometry
from exiaor_eda_mcp.pcb_grid_search import native_available, search_indices
from exiaor_eda_mcp.pcb_router import Router
from exiaor_eda_mcp.pcb_rules import copper_zone_rules, hole_gap_rule
from test_board_lab_ir import captured
from test_board_lab_m3 import board, pad
from test_board_lab_through_repour import rectangle


def test_v3_copper_only_region_leaves_wire_and_through_via_available():
    shape = {'regionType': 'PROHIBIT', 'layerId': 12, 'width': 1, 'path': ['R', -20, 20, 40, 40, 0, 0]}
    records = [
        ('REGION', 'pour', {**shape, 'prohibitType': ['COPPER']}),
        ('REGION', 'route', {**shape, 'prohibitType': ['TRACK', 'VIA', 'COMPONENT']}),
    ]
    capture = JlcedaProAdapter().decode(captured(records))
    pour, route_area = (next(f for f in capture.features if capture.source.object_ids[f.id] == uid)
                        for uid in ('pour', 'route'))
    assert pour.native_keepout_rules == ('pour',)
    assert forbids(pour, 'poured') and not forbids(pour, 'track') and not forbids(pour, 'via')
    assert all(forbids(route_area, kind, native=True) for kind in ('track', 'via', 'component'))


def test_copper_landing_rejects_exposed_edge_when_pad_center_is_blocked(board):
    layer = 'copper:0'
    from_pad = pad('left', (-1, 0), layer)
    other = pad('right', (1, 0), layer)
    # A new route may not satisfy this pad by landing on the exposed edge.
    zone = rectangle('zone', 'keepout', (-2.5, -.5, -1.23, .5), constraints=('track',),
                     native_keepout_rules=('track',))
    fixture = replace(board, features=(*board.features, from_pad, other, zone),
                      nets=(Network('SIGNAL', ('left', 'right')),))
    changed, data = route(fixture, ['SIGNAL'], layers=[layer], timeout_s=4, step_mm=.035,
                          allow_vias=False, effort=SearchEffort(4, 2, 5, 30, use_copper_landings=True))
    assert data['nets'][0]['remaining_islands'] == 2
    assert data['added_ids'] == []
    report = check_board(BoardGeometry(changed))
    errors = [row.code for row in report.findings if row.severity in ('error', 'fatal')]
    assert errors == ['open']


def test_native_hole_clearance_is_enforced_by_via_placement_and_drc(board):
    configuration = {'config': {'Spacing': {'Other Spacing': {
        'default': {'unit': 'mil', 'isSetDefault': True, 'form': {'hole2Hole': 11.811}},
        'alternate': {'unit': 'mm', 'isSetDefault': False, 'form': {'hole2Hole': .6}},
    }}}}
    rule = hole_gap_rule(configuration)
    assert rule['minimum_mm'] == pytest.approx(.2999994)
    first, _ = add_through_via(board, 'SIGNAL', (0, 0))
    marginal, _ = add_through_via(first, 'SIGNAL', (.55, 0))
    with_gap = {**board.rules, 'hole_gap': rule}
    assert [row.code for row in check_board(BoardGeometry(replace(marginal, rules=with_gap)),
                                           hole_gap_mm=.1).findings] == ['drill_clearance']
    first = replace(first, rules=with_gap)
    with pytest.raises(ValueError, match='现有孔'):
        add_through_via(first, 'SIGNAL', (.55, 0))
    second, _ = add_through_via(first, 'SIGNAL', (.75, 0))
    assert not check_board(BoardGeometry(second)).findings


def test_zone_matrix_applies_to_repour_and_exact_clearance(board):
    labels = ['Track', 'SMD Pad', 'TH Pad', 'SMD Test Point', 'TH Test Point', 'Via',
              'Fill Region/Teardrop', 'Copper/Plane Zone', 'Slot Region', 'Board Outline']
    preset = board.rules['net_rules']['SIGNAL']['rule_names']['safeClearance']
    table = [[.254] * (i + 1) for i in range(len(labels) + 1)]
    config = {'config': {'Spacing': {'Safe Spacing': {
        preset: {'unit': 'mm', 'row': [*labels, 'Hole'], 'column': labels,
                 'tables': {'1': {'status': 1, 'content': table}}},
    }}}}
    zones = copper_zone_rules(config, [preset])
    assert zones[preset]['clearances_mm'] == dict.fromkeys(
        ('track', 'via', 'pad', 'fill', 'poured', 'outline', 'slot', 'hole'), .254)
    first = replace(board, rules={**board.rules, 'copper_zone': zones})
    drill = Geometry(oval=Oval((0, 0), .3, .3), filled=True)
    hole = Feature('npth', 'npth', (), (drill,), hole=drill)
    boundary = rectangle('field', 'pour', (-2.9, -1.4, 2.9, 1.4), net='SIGNAL')
    fixture = replace(first, features=(*first.features, hole, boundary),
                      copper_pours=(CopperPour('field', (), 'SOLID', 0, True),))
    result, _ = repour(BoardGeometry(fixture))
    spatial = BoardGeometry(result)
    fill, = result.copper_pours[0].filled_ids
    assert spatial.regions[fill].distance(spatial.holes['npth']) >= .254
    assert not spatial.regions[fill].covers(Point(0, 0))
    foreign = rectangle('foreign-copper', 'poured', (-1, -.3, -.4, .3), net='OTHER')
    source_pad = pad('pad', (0, 0), 'copper:0')
    geometry = BoardGeometry(replace(first, features=(*first.features, foreign, source_pad)))
    violation, = [row for row in check_board(geometry).findings if row.code == 'copper_clearance']
    assert violation.rule == 'copperZoneClearance' and violation.required == .254


@pytest.mark.skipif(not native_available(), reason='CPU search library has not been built')
def test_compiled_multi_source_grid_uses_a_real_through_transition():
    extent = {'x_mm': 0, 'y_mm': 0, 'width_mm': 4, 'height_mm': 3}
    router = Router([], [], extent, (1, 2), .05, outline=box(0, 0, 4, 3))
    result, _ = router.route_copper([(1, box(.6, 1, .9, 1.3))], [(2, box(2.9, 1, 3.2, 1.3))],
                                    'NET', .15, True, 2)
    lines, vias = result
    assert {row['layer'] for row in lines} <= {1, 2}
    assert len(vias) == 1
    assert router.via_clear(vias[0]['x_mm'], vias[0]['y_mm'], 'NET')


@pytest.mark.skipif(not native_available(), reason='CPU search library has not been built')
def test_native_deadline_survives_more_than_one_clock_checkpoint():
    board = np.zeros((2, 100, 220), dtype=np.bool_)
    board[:, :80, 90:92] = True
    vias = np.zeros(board.shape[1:], dtype=np.bool_)
    x0 = np.array([np.ravel_multi_index((0, 20, 12), board.shape)], dtype=np.int32)
    x1 = np.array([np.ravel_multi_index((1, 30, 200), board.shape)], dtype=np.int32)
    result, visited, status = search_indices(board, vias, None, x0, np.zeros(1, dtype=np.float32),
                                             x1, 45, 12., (1., 1.), 2.)
    assert visited > 1024 and status == 'routed'
    assert result[0] == (0, 20, 12) and result[-1] == (1, 30, 200)

"""Regressions for differences observed against same-source native DRC."""
from dataclasses import replace
from math import cos, pi, sin

import pytest
from shapely.geometry import Point

from exiaor_eda_mcp.board_lab.calibration import compare_native, native_ratline_evidence
from exiaor_eda_mcp.board_lab.constraints import forbids
from exiaor_eda_mcp.board_lab.drc import check_board
from exiaor_eda_mcp.board_lab.geometry import rectangle
from exiaor_eda_mcp.board_lab.ir import Feature, Geometry, Network, Oval
from exiaor_eda_mcp.board_lab.mirror import decode_mirror
from exiaor_eda_mcp.board_lab.scoring import score_board
from exiaor_eda_mcp.board_lab.spatial import BoardGeometry, connectivity
from exiaor_eda_mcp.pcb_rules import RULE_CONFIGURATION_API, outline_slot_rule
from test_board_lab_ir import captured
from test_board_lab_m3 import board, line, pad
from test_pcb_rules import API, export


def with_empty_native_ratlines(board):
    native = {'ratline_calculation_status': 'active', 'ratlines': {'items': [], 'complete': True}}
    return replace(board, rules={**board.rules, 'native_ratlines': native_ratline_evidence(board, native)})


@pytest.mark.parametrize('offset,via_net,code', (
    (0, 'SIGNAL', 'via_in_pad_connectivity'),
    (.01, 'SIGNAL', 'open'),
    (0, 'OTHER', 'open'),
))
def test_pad_inside_via_bore_preserves_copper_and_routing_groups(board, offset, via_net, code):
    top, bottom = 'copper:0', 'copper:1'
    loc = (offset, 0)
    terminal = pad('first', loc, top)
    terminal = replace(terminal, geometry=(Geometry(oval=Oval(loc, .25, .25), filled=True),))
    via = Feature('via', 'via', (top, bottom), (Geometry(oval=Oval((0, 0), .4, .4), filled=True),),
                  net=via_net, hole=Geometry(oval=Oval((0, 0), .3, .3), filled=True), plated=True, anchor_mm=(0, 0))
    trace = line('track', 'SIGNAL', (0, 0), (1, 0), layer=bottom)
    calibrated = with_empty_native_ratlines(replace(
        board, features=(*board.features, terminal, via, trace, pad('last', (1, 0), bottom)),
        nets=(Network('SIGNAL', ('first', 'last')),)))
    spatial = BoardGeometry(calibrated)
    report = check_board(spatial)
    result = next(row for row in report.findings if row.code == code)
    assert len(connectivity(spatial)['SIGNAL']) == 2
    assert len(report.ratlines) == 1
    assert score_board(spatial, report)['gates']['open'] == 1
    if code == 'via_in_pad_connectivity':
        assert result.severity == 'warning'
        assert result.feature_ids == ('first', 'via')
        assert result.measured == pytest.approx(.025, abs=.0005)
        assert spatial.copper[spatial.copper_by_feature['first'][0]].shape.distance(
            spatial.copper[spatial.copper_by_feature['via'][0]].shape) > .024


def test_poured_diagnostic_is_bound_to_copper_geometry_and_source(board):
    layer = 'copper:0'
    shapes = tuple(Geometry((rectangle(bounds),), filled=True)
                   for bounds in ((-1.5, -.5, -.006, .5), (.006, -.5, 1.5, .5)))
    fill = Feature('pour', 'poured', (layer,), shapes, net='SIGNAL', provenance='native poured contours')
    a = pad('first', (-1, 0), layer)
    b = pad('last', (1, 0), layer)
    fixture = replace(board, features=(*board.features, fill, a, b), nets=(Network('SIGNAL', (a.id, b.id)),))
    calibrated = with_empty_native_ratlines(fixture)
    spatial = BoardGeometry(calibrated)
    report = check_board(spatial)
    diagnostic = next(row for row in report.findings if row.code == 'poured_island_connectivity')
    assert diagnostic.measured == pytest.approx(.012)
    assert len(report.ratlines) == 1 and len(connectivity(spatial)['SIGNAL']) == 2
    assert all(row.code != 'open' for row in report.findings)
    for changed in (
        fixture,
        replace(calibrated, source=replace(fixture.source, source_fingerprint='different')),
        replace(calibrated, features=(*fixture.features, line('added', 'SIGNAL', (1, 0), (1.2, 0)))),
    ):
        current = BoardGeometry(changed)
        fresh = check_board(current)
        assert check_board(current, previous=(spatial, report)).findings == fresh.findings
        assert any(row.code == 'open' for row in fresh.findings)
        assert all(row.code != 'poured_island_connectivity' for row in fresh.findings)


@pytest.mark.parametrize('status,page', (
    ('inactive', {'items': [], 'complete': True}),
    ('active', {'items': [], 'complete': False}),
    ('active', {'items': [{'id': 'ratline'}], 'complete': True}),
))
def test_native_ratline_observation_requires_active_complete_empty_result(board, status, page):
    assert native_ratline_evidence(board, {'ratline_calculation_status': status, 'ratlines': page}) is None


@pytest.mark.parametrize('native_available,layer,expected', (
    (True, 12, {'penetrating'}),
    (False, 12, {'penetrating', 'outside'}),
    (True, 1, {'penetrating', 'outside'}),
))
def test_circle_boundary_uses_native_rule_only_for_a_matched_router_contour(native_available, layer, expected):
    data = export()
    data['prohibitedRegions'] = [{'layers': [1, 2], 'path': [
        [cos(pi*i/12), sin(pi*i/12)] for i in range(24)]}]
    native_region = {'PrimitiveType': 'Region', 'PrimitiveId': 'native-guard', 'Layer': layer,
                     'ComplexPolygon': {'kind': 'pcb-polygon', 'source': ['CIRCLE', 0, 0, 1/.0254]},
                     'RuleType': [5, 6, 7, 8]}
    fixture = decode_mirror(captured(native={'regions': [native_region] if native_available else []},
                                     rules={'data': data, 'api': API}))
    outside = line('outside', 'SIGNAL', (-.2, 1.16), (.2, 1.16))
    inside = line('penetrating', 'SIGNAL', (-.2, .99), (.2, .99))
    fixture = replace(fixture, features=(*fixture.features, outside, inside))
    report = check_board(BoardGeometry(fixture))
    actual = {uid for f in report.findings if f.code == 'copper_keepout' for uid in f.feature_ids
              if uid in {outside.id, inside.id}}
    assert actual == expected
    guards = [f for f in fixture.features if f.kind == 'keepout']
    if native_available and layer == 12:
        guard, = guards
        assert fixture.source.object_ids[guard.id] == 'native-guard'
        assert forbids(guard, 'via') and not forbids(guard, 'via', native=True)
        assert forbids(guard, 'poured', native=True)
        finding, = [f for f in report.findings if f.code == 'copper_keepout']
        assert finding.required is None and finding.rule == 'RuleType'


def spacing_configuration(minimum=.3, unit='mm', status=1):
    matrix = {'status': status, 'content': [[.1], [.1, .1], [.2, minimum]]}
    rule = {'unit': unit, 'isSetDefault': True, 'row': ['Track', 'Slot Region', 'Board Outline'],
            'column': ['Track', 'Slot Region'], 'tables': {'1': matrix}}
    return {'config': {'Spacing': {'Safe Spacing': {'example': rule}}}}


def test_outline_slot_rule_uses_labelled_enabled_native_matrix():
    assert outline_slot_rule(spacing_configuration()) == {
        'source_api': RULE_CONFIGURATION_API, 'name': 'example', 'minimum_mm': .3}
    assert outline_slot_rule(spacing_configuration(12, 'mil'))['minimum_mm'] == pytest.approx(.3048)
    assert outline_slot_rule(spacing_configuration(status=0)) is None
    assert outline_slot_rule(spacing_configuration(unit='unknown')) is None
    assert outline_slot_rule(spacing_configuration(minimum=True)) is None
    config = spacing_configuration()
    tables = config['config']['Spacing']['Safe Spacing']['example']['tables']
    tables['2'] = {'status': 1, 'content': [[.1], [.1, .1], [.2, .4]]}
    assert outline_slot_rule(config) is None


@pytest.mark.parametrize('gap,required,slot_region,expected', (
    (-.20, .3, True, 0),
    (0, .3, True, 0),
    (.29, .3, True, .29),
    (.30, .3, True, None),
    (.31, .3, True, None),
    (.15, None, True, None),
    (.15, .3, False, None),
))
def test_outline_to_slot_uses_finished_edge_and_manufacturing_gate(board, gap, required, slot_region, expected):
    loc = (2.54 - .2 - gap, 0)
    slot = Feature('slot', 'npth', ('copper:0', 'copper:1'),
                   (Geometry(oval=Oval(loc, .4, .4), filled=True),), slot_region=slot_region)
    rules = dict(board.rules)
    if required is not None:
        rules['outline_slot'] = outline_slot_rule(spacing_configuration(required))
    spatial = BoardGeometry(replace(board, features=(*board.features, slot), rules=rules))
    report = check_board(spatial)
    found = [f for f in report.findings if f.code == 'board_outline_slot_clearance']
    assert score_board(spatial, report)['gates']['manufacturing'] == int(expected is not None)
    if expected is None:
        assert not found
        if required is None:
            assert any('板框到槽区' in text for text in report.limitations)
    else:
        finding, = found
        assert finding.severity == 'error' and finding.required == .3
        assert finding.measured == pytest.approx(expected)
        assert set(finding.feature_ids) == {board.features[0].id, 'slot'}


def test_explicit_cutout_subtracts_material_even_when_crossing_the_outline():
    records = [('POLY', 'cutout', {'layerId': 11, 'polyType': 'BOARD_CUTOUT', 'path': ['R', 90, 0, 20, 20, 0, 0]}),
               ('HOLE', 'drill', {'centerX': -100, 'centerY': -25, 'holeDiameter': 8}),
               ('SLOT', 'slot', {'centerX': 15, 'centerY': 25, 'holeDiameter': 8, 'length': 12, 'angle': 27})]
    fixture = decode_mirror(captured(records, native={'rule_configuration': spacing_configuration()}))
    spatial = BoardGeometry(fixture)
    assert {fixture.source.object_ids[uid] for uid in spatial.slots} == {'cutout', 'slot'}
    assert not spatial.outline.covers(Point(2.4, -.1))
    assert not spatial.outline.covers(Point(2.6, -.1))
    row, = [f for f in check_board(spatial).findings if f.code == 'board_outline_slot_clearance']
    assert {fixture.source.object_ids[uid] for uid in row.feature_ids} == {'outline', 'cutout'}


@pytest.mark.parametrize('native_x,failed,matched', ((100, 0, True), (99, 0, False), (100, 1, False)))
def test_expanded_native_slot_identity_requires_unique_same_source_position(board, native_x, failed, matched):
    loc = (2.54, 0)
    slot = Feature('slot', 'npth', ('copper:0', 'copper:1'),
                   (Geometry(oval=Oval(loc, .4, .4), filled=True),), slot_region=True, anchor_mm=loc)
    object_ids = {**board.source.object_ids, 'slot': 'component-source'}
    fixture = replace(board, source=replace(board.source, object_ids=object_ids), features=(*board.features, slot),
                      rules={**board.rules, 'outline_slot': outline_slot_rule(spacing_configuration())})
    before = fixture.source.source_fingerprint
    detail = {'obj1Type': 'Board Outline', 'obj1': 'outline', 'obj2Type': 'Slot Region',
              'obj2': 'expanded-slot', 'position': {'x': native_x, 'y': 0}}
    evidence = {'source_before': before, 'source_after': before,
                'raw': [{'errorType': 'Clearance Error', 'errorObjType': 'Board Outline to Slot Region',
                         'explanation': 'spacing', 'objs': ['outline', 'expanded-slot']}],
                'detailed_result': {'totalCount': 1, 'failedItems': failed, 'violations': [detail]}}
    compared = compare_native(fixture, check_board(BoardGeometry(fixture)), evidence,
                              {'Board Outline to Slot Region': 'board_outline_slot_clearance'})
    assert bool(compared['matched']) == matched
    assert bool(compared['native_only']) != matched

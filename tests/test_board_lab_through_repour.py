"""Offline through-hole routing and reconstruction from solid pour definitions."""
from dataclasses import replace
import json

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from shapely.geometry import Point

from exiaor_eda_mcp.board_lab.candidates import board_digest, make_plan
from exiaor_eda_mcp.board_lab.drc import check_board
from exiaor_eda_mcp.board_lab.ir import Contour, CopperPour, Feature, Geometry, Network, Oval
from exiaor_eda_mcp.board_lab.mirror import read_mirror
from exiaor_eda_mcp.board_lab.pours import inspect_pours
from exiaor_eda_mcp.board_lab.repour import repour
from exiaor_eda_mcp.board_lab.routing import add_through_via, route
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.board_lab.spatial import BoardGeometry, connectivity
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service


@pytest.fixture(autouse=True)
def _enable_board_lab(tmp_path):
    save_flags(tmp_path, {'board_lab': True})
from test_board_lab_m3 import board, line, pad


TOP, BOTTOM = 'copper:0', 'copper:1'


def rectangle(uid, kind, bounds, *, net='', layer=TOP, **options):
    left, bottom, right, top = bounds
    contour = Contour((left, bottom), ((right, bottom), (right, top), (left, top)), True)
    return Feature(uid, kind, (layer,), (Geometry((contour,), filled=True),), net=net, **options)


@pytest.fixture
def crossing(board):
    features = (*board.features, pad('source', (-1, 0), TOP), pad('target', (1, 0), BOTTOM))
    plane = rectangle('plane', 'pour', (-2.6, -1.2, 2.6, 1.2), layer=BOTTOM, net='GND')
    rules = board.rules['net_rules']
    return replace(board, features=(*features, plane), nets=(Network('SIGNAL', ('source', 'target')), Network('GND', ())),
                   rules={**board.rules, 'net_rules': {**rules, 'GND': rules['SIGNAL']}},
                   copper_pours=(CopperPour('plane', (), 'SOLID', 0, True),))


def test_cross_layer_route_rebuilds_missing_plane_and_keeps_a_real_antipad(crossing):
    failure, unchanged = route(crossing, ['SIGNAL'], allow_vias=True, timeout_s=3)
    assert failure == crossing and unchanged['new_vias'] == 0
    rebuilt, result = route(crossing, ['SIGNAL'], allow_vias=True, rebuild_pours=True, timeout_s=3)
    assert result['new_vias'] == 1 and result['nets'][0]['remaining_islands'] == 1
    spatial = BoardGeometry(rebuilt)
    via, = (f for f in rebuilt.features if f.kind == 'via')
    fill, = (f for f in rebuilt.features if f.kind == 'poured')
    assert via.plated and via.layers == (TOP, BOTTOM)
    assert not spatial.regions[fill.id].covers(Point(via.anchor_mm))
    minimum = rebuilt.rules['net_rules']['SIGNAL']['layers'][BOTTOM]['clearances_mm']['viaToFillRegion']
    assert spatial.regions[fill.id].distance(spatial.regions[via.id]) >= minimum
    assert not [f for f in check_board(spatial).findings if f.severity in ('fatal', 'error')]
    assert inspect_pours(spatial)[0]['fill_state'] == 'rebuilt'


def test_repour_preserves_board_exclusions_priority_and_unknown_states(crossing):
    ground = rectangle('slot', 'npth', (-1.2, -.8, -.9, -.55), slot_region=True)
    keepout = rectangle('keepout', 'keepout', (.7, .6, .95, .92), layer=BOTTOM, constraints=('poured',))
    small = rectangle('small', 'pour', (-.4, -.3, .4, .3), layer=BOTTOM, net='SIGNAL')
    no_seed = rectangle('drop', 'pour', (1.6, -.5, 2.1, .5), net='SIGNAL')
    unsupported = rectangle('hatch', 'pour', (-2, -.4, -1.5, .4), net='GND')
    definitions = (CopperPour('plane', (), 'SOLID', 1, True), CopperPour('small', (), 'SOLID', 0, True),
                   CopperPour('drop', (), 'SOLID', 0, False), CopperPour('hatch', (), 'GRID_LINE', 0, True))
    board = replace(crossing, features=(*crossing.features, ground, keepout, small, no_seed, unsupported),
                    copper_pours=definitions)
    old = BoardGeometry(board)
    rebuilt, result = repour(old)
    spatial = BoardGeometry(rebuilt)
    rows = {r['boundary_id']: r for r in inspect_pours(spatial)}
    assert rows['drop']['fill_state'] == 'rebuilt_empty' and rows['drop']['filled_mm2'] == 0
    assert rows['hatch']['fill_state'] == 'unavailable' and set(result['skipped']) == {'hatch'}
    assert spatial.unavailable_pour_ids == {'hatch'}
    assert rows['plane']['definition_outside_board_mm2'] > 0 and rows['plane']['filled_outside_board_mm2'] == 0
    gnd = spatial.regions[rows['plane']['filled_ids'][0]]
    signal = spatial.regions[rows['small']['filled_ids'][0]]
    assert signal.covers(Point(0, 0)) and gnd.distance(signal) > .1
    assert gnd.disjoint(spatial.holes['slot']) and gnd.disjoint(spatial.regions['keepout'])
    assert repour(spatial)[0] == rebuilt
    loaded = read_mirror(json.loads(json.dumps(rebuilt.as_dict())))
    assert loaded.copper_pours == rebuilt.copper_pours and board_digest(loaded) == board_digest(rebuilt)
    assert make_plan(board, rebuilt)['ready_for_review'] is False


async def test_manual_through_hole_is_a_local_branch_with_physical_drill(tmp_path, crossing):
    traces = (line('upper', 'SIGNAL', (-1, 0), (0, 0)), line('lower', 'SIGNAL', (0, 0), (1, 0), layer=BOTTOM))
    board = replace(crossing, features=(*crossing.features, *traces))
    source = BoardLabService.serialize(board)
    service = Service(Settings(tmp_path, 18767, 'fixture'))
    try:
        mirror = service.store.save_serialized('board-lab-mirror', source)
        args = {'mirror_id': mirror, 'action': 'via', 'nets': ['SIGNAL'], 'rebuild_pours': True}
        result = await service.dispatch('board_lab.route', {**args, 'at_mm': [0, 0]})
        branch = result['branch_id']
        assert result['state'] == 'completed' and result['result']['eda_writes'] == 0
        saved = read_mirror(service.store.get(branch))
        assert len(connectivity(BoardGeometry(saved))['SIGNAL']) == 1
        assert service.store.get(mirror) == json.loads(source)
        again = await service.dispatch('board_lab.route', {**args, 'branch_id': branch, 'at_mm': [0, 0]})
        assert again['state'] == 'no_change'
        with pytest.raises(ValueError, match='焊盘'):
            await service.dispatch('board_lab.route', {**args, 'at_mm': [-1, 0]})
        npth = Feature('hole', 'npth', (), (Geometry(oval=Oval((0, .65), .3, .3), filled=True),))
        with pytest.raises(ValueError, match='现有孔'):
            add_through_via(replace(board, features=(*board.features, npth)), 'SIGNAL', (0, .65), rebuild_pours=True)
        fresh = await service.dispatch('board_lab.repour', {'mirror_id': mirror, 'layers': [TOP]})
        assert fresh['state'] == 'no_change'
        standalone = await service.dispatch('board_lab.repour', {'mirror_id': mirror, 'layers': [BOTTOM]})
        assert standalone['state'] == 'completed' and standalone['result']['rebuilt'][0]['prior_fill_unavailable']
        assert not service.extensions and not service.active_operations
    finally:
        service.store.db.close()


def test_canvas_routes_via_click_and_repour_to_local_service(qapp, crossing):
    page = BoardLabPage(lambda: None, lambda: None, lambda: {})
    calls = []
    page.request.connect(lambda action, args: calls.append((action, args)))
    raw = json.loads(BoardLabService.serialize(crossing))
    page.resize(1100, 720)
    page.set_snapshot({'mirror_id': 'fixture', **raw['header']}, raw['features'])
    page.show()
    page._connected = True
    QTest.qWait(150)
    page.network_combo.setCurrentIndex(page.network_combo.findData('SIGNAL'))
    page.sandbox.rebuild.setChecked(True)
    page.sandbox.via_mode.click()
    QTest.mouseClick(page.canvas.viewport(), Qt.MouseButton.LeftButton, pos=page.canvas.mapFromScene(QPointF(0, 0)))
    action, params = calls[-1]
    assert action == 'board_lab.route' and params['action'] == 'via'
    assert params['nets'] == ['SIGNAL'] and params['rebuild_pours']
    page._local_pending = None
    page._actions()
    page.sandbox.repour.click()
    assert calls[-1] == ('board_lab.repour', {'mirror_id': 'fixture', 'branch_id': None})
    page.close()

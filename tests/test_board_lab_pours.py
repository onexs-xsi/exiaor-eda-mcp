"""Copper pour definitions, realized geometry, and the saved-mirror view."""
from dataclasses import replace
from datetime import datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from shapely.geometry import Point

from exiaor_eda_mcp.board_lab.constraints import BoardRules
from exiaor_eda_mcp.board_lab.drc import check_board
from exiaor_eda_mcp.board_lab.ir import Contour, Geometry
from exiaor_eda_mcp.board_lab.mirror import decode_mirror, read_mirror
from exiaor_eda_mcp.board_lab.routing import _obstacles
from exiaor_eda_mcp.board_lab.scoring import score_board
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.board_lab.spatial import BoardGeometry
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from test_board_lab_ir import captured

UTC_CAPTURE = "2026-11-21T20:04:05.597+00:00"


@pytest.fixture
def pour_board():
    definition = {"order": 1, "pourType": {"pourType": "SOLID"}, "keepIsland": False,
                  "path": [-120, -25, "L", 90, -25, 90, 25, -120, 25]}
    records = [
        ("POUR", "top", {**definition, "name": "Top GND", "layerId": 1, "netName": "GND"}),
        ("POURED", '["POURED","top"]', {"pourFill": [
            {"fill": True, "strokeWidth": 0, "path": [
                [-8, -3, "L", 8, -3, 8, 3, -8, 3],
                [-1, -1, "L", 1, -1, 1, 1, -1, 1]
            ]},
            {"fill": False, "strokeWidth": .2, "path": [[-2, -2, "L", -2, 2]]}
        ]}),
        ("POUR", "inner", {**definition, "name": "Inner 3V3", "layerId": 15, "netName": "3V3"}),
        ("POLY", "doc-guide", {"layerId": 13, "polyType": "NORMAL", "width": 10, "path": ["R", -45, 15, 90, 30, 0, 0]}),
    ]
    return decode_mirror({**captured(records, copper=(1, 15, 2)), "captured_at": UTC_CAPTURE})


def test_pour_capture_distinguishes_real_copper_and_unavailable_fill(pour_board):
    spatial = BoardGeometry(pour_board)
    boundaries = {spatial.features[row.boundary_id].label: row for row in pour_board.copper_pours}
    full, missing = boundaries["Top GND"], boundaries["Inner 3V3"]
    assert full.style == "SOLID" and full.priority == 1 and full.keep_islands is False
    fill, = full.filled_ids
    assert not missing.filled_ids
    assert spatial.regions[fill].covers(Point(-.5, 0))
    assert not spatial.regions[fill].covers(Point(0, 0))
    assert {c.feature.id for c in spatial.copper} == {fill}
    assert spatial.unavailable_pour_ids == {missing.boundary_id}
    assert any(w.code == "pour_fill_unavailable" and w.feature_id == missing.boundary_id
               for w in pour_board.coverage_warnings)
    report = check_board(spatial)
    assert "poured_board_edge" not in report.as_dict()["by_check"]
    assert any("1 处铺铜缺少实填数据" in text for text in report.limitations)
    guarded = list(_obstacles(spatial, BoardRules(pour_board), "3V3", {"copper:0": 1, "copper:1": 15, "copper:2": 2}))
    assert [row["layer"] for row in guarded if row["net"] == ""] == [15]
    assert guarded[-1]["shape"].covers(Point(0, 0))


def test_legacy_mirror_recovers_pour_binding_without_inventing_fill(pour_board):
    raw = pour_board.as_dict()
    raw.pop("copper_pours")
    restored = read_mirror(raw)
    assert [(p.boundary_id, p.filled_ids) for p in restored.copper_pours] == [
        (p.boundary_id, p.filled_ids) for p in pour_board.copper_pours]
    assert restored.source == pour_board.source and restored.features == pour_board.features
    assert restored.copper_pours[0].style == ""


def test_drc_reports_actual_poured_copper_outside_board(pour_board):
    segment = Contour((2.48, .1), ((2.67, .1), (2.67, -.1), (2.48, -.1)), True)
    features = tuple(replace(f, geometry=(*f.geometry, Geometry((segment,), filled=True)))
                     if f.kind == "poured" else f for f in pour_board.features)
    spatial = BoardGeometry(replace(pour_board, features=features))
    report = check_board(spatial)
    finding, = [row for row in report.findings if row.code == "poured_board_edge"]
    assert finding.severity == "error" and finding.layer == "copper:0"
    assert finding.at_mm[0] > 2.54
    assert score_board(spatial, report)["gates"]["manufacturing"] == 1


def test_workbench_saved_timestamp_and_independent_pour_layers(qapp, pour_board, tmp_path, monkeypatch):
    import json
    from PySide6.QtCore import QSettings
    from exiaor_eda_mcp import desktop_board_studio

    workspace = QSettings(str(tmp_path / "board-lab.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(desktop_board_studio, "QSettings", lambda *_: workspace)
    page = BoardLabPage(lambda: None, lambda: None, dict)
    page.resize(1040, 720)
    page.show()
    raw = json.loads(BoardLabService.serialize(pour_board))
    page.accept("board_lab.summaries", {"items": [
        {"board_name": "Board", "captured_at": UTC_CAPTURE, "mirror_id": "saved"}]}, {})
    local = datetime.fromisoformat(UTC_CAPTURE).astimezone().strftime("%Y-%m-%d %H:%M")
    item = page.saved_list.item(0)
    assert item.text() == f"Board\n原板基准 · {local[5:]}"
    assert local in item.toolTip() and '设计 saved' in item.toolTip()
    assert page.saved_list.selected() == "saved"
    assert not page.saved_list.isVisible()
    page.workspace.buttons["mirrors"].click()
    assert page.saved_list.isVisible()
    page.set_snapshot({"mirror_id": "saved", **raw["header"]}, raw["features"])
    assert not page.saved_list.isVisible()
    for _ in range(20):
        if page.canvas.loaded:
            break
        QTest.qWait(10)
    assert page.canvas.loaded
    assert page.canvas._bounds.left() == pytest.approx(-2.54)
    assert page.canvas.sceneRect().left() < -3
    layers = {page.layer_list.item(i).text(): page.layer_list.item(i) for i in range(page.layer_list.count())}
    solid = page.canvas._pour_groups["copper:0", "poured"]
    border = page.canvas._pour_groups["copper:0", "pour"]
    assert solid.isVisible() and not border.isVisible()
    layers["铺铜边界"].setCheckState(Qt.CheckState.Checked)
    assert solid.isVisible() and border.isVisible()
    layers["实填覆铜"].setCheckState(Qt.CheckState.Unchecked)
    assert not solid.isVisible() and border.isVisible()
    layers["顶层铜"].setCheckState(Qt.CheckState.Unchecked)
    assert not border.isVisible()
    assert "文档（辅助）" in layers
    coverage = [page.coverage.item(index).text() for index in range(page.coverage.count())]
    assert "铺铜 · 1 / 2 处有实填数据" in coverage
    page.close()

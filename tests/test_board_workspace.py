"""Exercise the actual Qt controls using in-memory PCB geometry only."""
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from exiaor_eda_mcp.board_lab.mirror import decode_mirror
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from test_board_lab_ir import captured


@pytest.fixture
def page(qapp):
    widget = BoardLabPage(lambda: None, lambda: None, dict)
    widget.resize(800, 600)
    widget.show()
    widget.activateWindow()
    qapp.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


@pytest.fixture
def board(page, qapp):
    raw = captured([("NET", '["NET","SIGNAL"]', {}),
                    ("LINE", "track", dict(layerId=1, startX=-800, startY=0,
                                          endX=800, endY=0, width=6, netName="SIGNAL"))])
    snapshot = json.loads(BoardLabService.serialize(decode_mirror(raw)))
    page.set_snapshot(dict(snapshot["header"], mirror_id="mirror"), snapshot["features"])
    for _ in range(6):
        qapp.processEvents()
    assert page.canvas.loaded
    return page


def test_empty_canvas_prioritizes_explicit_source_selection(page, qapp):
    ws = page.workspace
    requests = []
    page.request.connect(lambda op, args: requests.append((op, args)))
    assert ws.start.isVisible() and not ws.capture.isEnabled()
    assert ws.drawer is None and not ws.recent.isVisible()
    assert not any(w.isVisible() for w in (*ws.tools, *ws.zoom, page.studio.panel))
    assert page.canvas.viewport().width() == page.width()
    assert page.canvas.height() > page.height() * .8
    doc = dict(session="s", project_id="p", document_id="d")
    page.update_context(True, [dict(doc, type=3, opened=False), dict(doc, type=1, opened=True)])
    ws.capture.click()
    assert page.target_list.isVisible() and not page.capture_button.isEnabled()
    page.update_context(True, [dict(doc, type=3, active=True)])
    assert page.capture_button.isEnabled()
    ws.saved.click()
    assert page.saved_list.isVisible() and not page.target_list.isVisible()
    assert not requests
    ws.capture.click()
    assert not requests
    page.capture_button.click()
    assert requests == [("board_lab.submit", doc)]
    assert not ws.capture.isEnabled() and not ws.start.isVisible()
    page.fail("cancelled")
    assert ws.start.isVisible()


def test_recent_mirror_uses_latest_list_identity_and_respects_disconnect(page):
    requests = []
    page.request.connect(lambda op, args: requests.append((op, args)))
    page.update_context(True, [])
    def refresh(*ids):
        page.accept("board_lab.summaries", {"items": [
            dict(mirror_id=key, board_name="重名", captured_at="2026-12-18T12:00:00Z")
            for key in ids]}, {})
    refresh("older")
    refresh("latest", "older")
    assert page.saved_list.selected() == "older"
    page.update_context(False, [])
    page.workspace.recent.click()
    assert not requests
    page.update_context(True, [])
    page.workspace.recent.click()
    assert requests == [("board_lab.open", {"mirror_id": "latest"})]


def test_drawers_and_bottom_panels_share_space_in_compact_window(board, qapp):
    ws, s = board.workspace, board.studio
    assert ws.drawer is None and not ws.start.isVisible()
    assert not any(w.isVisible() for w in (s.source, s.inspector, s.panel))
    ws.buttons["layers"].click()
    assert board.layer_list.isVisible() and board.network_combo.isVisible()
    ws.buttons["inspect"].click()
    assert not s.source.isVisible() and s.inspector.isVisible() and ws.metrics.isVisible()
    assert not ws.buttons["layers"].isChecked()
    ws.buttons["experiment"].click()
    assert s.old_tabs.currentIndex() == 2 and not ws.metrics.isVisible()
    s.old_tabs.setCurrentIndex(1)
    assert ws.buttons["inspect"].isChecked() and ws.metrics.isVisible()
    ws.timeline.click()
    assert not s.inspector.isVisible() and s.history_tab.isVisible()
    ws.monitor.click()
    assert s.resource_tab.isVisible() and s.readout.isVisible()
    s.panel.cornerWidget().click()
    assert not s.panel.isVisible()
    board.resize(1540, 950)
    qapp.processEvents()
    ws.buttons["inspect"].click()
    ws.timeline.click()
    assert s.inspector.isVisible() and s.history_tab.isVisible()
    board.resize(800, 600)
    qapp.processEvents()
    assert s.inspector.isVisible() and not s.panel.isVisible()


def test_fit_tracks_drawers_but_keeps_manual_zoom_and_pan(board, qapp):
    canvas = board.canvas
    canvas.fit_board()
    scale = canvas.transform().m11()
    board.workspace.buttons["inspect"].click()
    qapp.processEvents()
    assert canvas.fitted() and canvas.transform().m11() < scale
    assert canvas.mapToScene(canvas.viewport().rect()).boundingRect().contains(canvas._bounds)
    board.workspace.buttons["inspect"].click()
    qapp.processEvents()
    assert canvas.transform().m11() == pytest.approx(scale)
    canvas.horizontalScrollBar().setValue(canvas.horizontalScrollBar().value() + 40)
    assert not canvas.fitted()
    board.studio.bookmark()
    board.workspace.buttons["layers"].click()
    qapp.processEvents()
    assert canvas.transform().m11() == pytest.approx(scale)
    canvas.zoom_step(2)
    board.workspace.open_drawer(None)
    qapp.processEvents()
    assert canvas.transform().m11() == pytest.approx(2 * scale)
    board.fit_button.click()
    assert canvas.fitted()
    board.studio.bookmark()
    canvas.zoom_step(2)
    board.studio.recall()
    assert canvas.fitted()


def test_focus_restores_drawers_and_handles_dismissal(board, qapp):
    ws, s = board.workspace, board.studio
    ws.buttons["layers"].click()
    ws.focus.click()
    qapp.processEvents()
    assert s.focused and ws.exit_focus.isVisible()
    assert board.canvas.size() == board.size()
    assert not any(w.isVisible() for w in (ws.footer, ws.header, s.source))
    QTest.keyClick(board.canvas, Qt.Key.Key_F11)
    assert not s.focused and board.layer_list.isVisible()
    QTest.keyClick(board.canvas, Qt.Key.Key_F11)
    assert s.focused
    ws.exit_focus.click()
    assert not s.focused and ws.header.isVisible()
    ws.focus.click()
    board.mirror_changed(dict(state="trashed", mirror_id=board._header["mirror_id"]), "removed")
    assert not s.focused and ws.drawer is None and ws.start.isVisible()
    assert not ws.focus.isVisible()


def test_capture_limits_and_write_receipt_are_visible(board):
    board._header.update(capture_health=dict(sections=dict(geometry=dict(
        state='missing',label='几何测量',detail='边界未知'))),
        measurement_scope=dict(not_attempted=[dict(id='part-1',field='bbox')]))
    board._show_coverage()
    rows = [board.coverage.item(i) for i in range(board.coverage.count())]
    assert any('几何测量 · 缺失' in it.text() for it in rows)
    assert any('part-1' in it.toolTip() for it in rows)
    studio = board.studio
    bound = dict(session='s', project_id='project', document_id='board', instance_id='window',
                 tab_id='tab',document_type=3)
    doc = dict(session='s',project_id='project',id='board',type=3,tab_id='tab',active=True)
    board._header.update(capture_target=bound)
    board.session_state = lambda:dict(sessions=[dict(id='s',instance_id='window',document=doc)])
    board.update_context(True,[doc])
    receipt = dict(plan_id='test', target=bound, state='needs_review', backup_id='copy', pending=dict(action='save'),
                   operation_counts=dict(confirmed=1,unconfirmed=1,not_dispatched=2,
                                         request_id='original-id',receipt_state='unconfirmed'))
    studio.present_receipt(receipt)
    labels = [studio.review_list.item(i).text() for i in range(studio.review_list.count())]
    assert any('已确认 1 · 待核对 1 · 未派发 2' in row for row in labels)
    assert any('original-id' in row for row in labels)
    assert not studio.restore_button.isEnabled()
    studio.present_receipt(dict(receipt, state='verified', pending=None))
    assert studio.restore_button.isEnabled()
    studio.present_receipt(dict(receipt, state='awaiting_approval'))
    assert not studio.restore_button.isEnabled()

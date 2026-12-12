"""End-to-end tests for /workbench bidirectional collaboration, L0 capture, L1 gating, and L2 proposals."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import socket
import threading
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
pytest.importorskip('PySide6')
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from exiaor_eda_mcp import mcp_server
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop import DesktopWindow
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.store import Store
from test_desktop import app


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def _pump_until(app_instance, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app_instance.processEvents()
        QTest.qWait(10)
        time.sleep(0.005)
    assert predicate()


def _run_coro_pumped(app_instance, coro_fn, timeout=8.0):
    """Run an async MCP/service call on a worker thread while pumping Qt GUI events."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(lambda: asyncio.run(coro_fn()))
        deadline = time.monotonic() + timeout
        while not future.done() and time.monotonic() < deadline:
            app_instance.processEvents()
            QTest.qWait(10)
            time.sleep(0.005)
        app_instance.processEvents()
        return future.result(timeout=1.0)


@pytest.fixture
def live_collab(app, tmp_path):
    port = _free_port()
    token = 'test-workbench-collab-token-' + ('x' * 24)
    (tmp_path / 'token').write_text(token, encoding='utf-8')
    from exiaor_eda_mcp.features import save_flags
    from exiaor_eda_mcp.usage_reporting import consent
    consent(tmp_path, True)
    save_flags(tmp_path, {'board_lab': True})
    settings = Settings(tmp_path, port, token)
    service_holder = {}
    ready = threading.Event()
    stopped = threading.Event()
    loop_holder = {}

    def serve_thread():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop_holder['loop'] = loop
        svc = Service(settings)
        service_holder['service'] = svc

        async def runner():
            ready.set()
            await svc.run()

        try:
            loop.run_until_complete(runner())
        finally:
            try:
                svc.store.db.close()
            except Exception:
                pass
            loop.close()
            stopped.set()

    thread = threading.Thread(target=serve_thread, daemon=True)
    thread.start()
    assert ready.wait(3.0)
    # Wait until TCP port accepts connections
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.02)

    window = DesktopWindow(settings, autorefresh=False, workbench_bridge=True)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.show()
    _pump_until(app, lambda: window._bridge_connected and bool(service_holder['service'].workbench_registry.workbenches))

    server = mcp_server.create_server(settings)
    try:
        yield window, service_holder['service'], server, settings
    finally:
        window.close()
        app.processEvents()
        svc = service_holder.get('service')
        loop = loop_holder.get('loop')
        if svc and loop and not loop.is_closed():
            loop.call_soon_threadsafe(svc.stop_event.set)
        stopped.wait(3.0)
        window.pool.waitForDone(2000)
        window.control_pool.waitForDone(2000)


def test_workbench_observation_capture_modes_and_proposals(app, live_collab):
    window, service, server, settings = live_collab

    # 1. L0 workbench_instances & live ui_state sync on navigate / collapse
    instances = _run_coro_pumped(app, lambda: server.call_tool('workbench_instances', {}))
    data = instances.structured_content
    assert data['count'] == 1
    assert data['default_workbench_id'] == window.workbench_id

    window.navigate(6)
    window.toggle_sidebar(True)
    _pump_until(app, lambda: service.workbench_registry.get_state(window.workbench_id, include_proposals=False)['active_page'] == 'board_lab')
    state = _run_coro_pumped(app, lambda: server.call_tool('workbench_state', {'workbench_id': window.workbench_id}))
    st = state.structured_content
    assert st['active_page'] == 'board_lab'
    assert st['sidebar_collapsed'] is True
    assert st['collab_mode'] == 'silent'
    rev_before = st['revision']

    # 2. L1 workbench_navigate in silent mode defers & shows notice without switching page
    nav_silent = _run_coro_pumped(app, lambda: server.call_tool('workbench_navigate', {
        'page': 'connection', 'note': '请查看连接状态', 'workbench_id': window.workbench_id,
    }))
    assert nav_silent.structured_content['deferred_in_silent_mode'] is True
    assert nav_silent.structured_content['applied'] is False
    _pump_until(app, lambda: window.collab_notice_frame.isVisible())
    assert window.pages.currentIndex() == 6
    assert window.collab_jump_button.isVisible()

    # 3. Stale expected_revision is rejected cleanly
    stale = _run_coro_pumped(app, lambda: server.call_tool('workbench_navigate', {
        'page': 'overview', 'expected_revision': max(0, rev_before - 1), 'workbench_id': window.workbench_id,
    }))
    assert stale.structured_content['applied'] is False
    assert stale.structured_content['reason'] == 'revision_conflict'

    # 4. Switch to follow mode -> workbench_navigate executes immediately
    window.collab_mode_combo.setCurrentIndex(window.collab_mode_combo.findData('follow'))
    _pump_until(app, lambda: service.workbench_registry.get_state(window.workbench_id, include_proposals=False)['collab_mode'] == 'follow')
    nav_follow = _run_coro_pumped(app, lambda: server.call_tool('workbench_navigate', {
        'page': 'overview', 'sidebar_collapsed': False, 'note': '已定位概览', 'workbench_id': window.workbench_id,
    }))
    assert nav_follow.structured_content['applied'] is True
    assert window.pages.currentIndex() == 0
    assert window.sidebar.width() == 196

    # 5. Switch to manual_lock -> L1 navigate is rejected, L0 capture STILL works
    window.collab_mode_combo.setCurrentIndex(window.collab_mode_combo.findData('manual_lock'))
    _pump_until(app, lambda: service.workbench_registry.get_state(window.workbench_id, include_proposals=False)['collab_mode'] == 'manual_lock')
    nav_locked = _run_coro_pumped(app, lambda: server.call_tool('workbench_navigate', {
        'page': 'logs', 'workbench_id': window.workbench_id,
    }))
    assert nav_locked.structured_content['applied'] is False
    assert nav_locked.structured_content['reason'] == 'rejected_by_human_lock'
    assert window.pages.currentIndex() == 0

    cap = _run_coro_pumped(app, lambda: server.call_tool('workbench_capture', {
        'workbench_id': window.workbench_id, 'target': 'window', 'max_width': 960,
    }))
    assert not cap.is_error
    meta = json.loads(cap.content[0].text)
    assert meta['workbench_id'] == window.workbench_id
    assert meta['width'] <= 960
    png_bytes = base64.b64decode(cap.content[1].data)
    assert png_bytes[:8] == b'\x89PNG\r\n\x1a\n'

    # 6. L2 workbench_propose renders non-modal proposal card & persists human decision
    prop_res = _run_coro_pumped(app, lambda: server.call_tool('workbench_propose', {
        'title': '写入候选方案 A 到 EDA',
        'summary': '已通过本地 Shapely 净空零违例核验，等待人工批准。',
        'kind': 'board_lab_apply',
        'plan_id': 'plan-demo-01',
        'workbench_id': window.workbench_id,
    }))
    proposal = prop_res.structured_content
    pid = proposal['proposal_id']
    assert proposal['requires_human_confirmation'] is True
    _pump_until(app, lambda: window.proposal_frame.isVisible() and pid in window.proposal_title.text())

    window.proposal_approve_button.click()
    _pump_until(app, lambda: not window.proposal_frame.isVisible())
    reader = Store(settings.directory)
    try:
        _pump_until(app, lambda: (reader.workbench_proposal(pid) or {}).get('state') == 'approved')
        stored = reader.workbench_proposal(pid)
    finally:
        reader.db.close()
    assert stored['state'] == 'approved'


def test_board_lab_saved_mirror_and_canvas_on_normal_workbench_channel(app, live_collab):
    from exiaor_eda_mcp.board_lab.mirror import decode_mirror
    from exiaor_eda_mcp.board_lab.service import BoardLabService
    from test_board_lab_ir import captured
    from test_pcb_rules import API, export

    window, service, server, settings = live_collab
    scope = captured(
        [("NET", '["NET","SIGNAL"]', {}),
         ("LINE", "move-label", {"layerId": 1, "startX": -40, "startY": 0, "endX": 40,
                                  "endY": 0, "width": 8, "netName": "SIGNAL"})],
        rules={"api": API, "sha256": "test", "data": export()})
    local = Store(settings.directory)
    try:
        mirror = local.save_serialized("board-lab-mirror", BoardLabService.serialize(decode_mirror(scope)))
    finally:
        local.db.close()
    window.refresh()
    _pump_until(app, lambda: window.loaded)
    window.navigate(6)
    page = window.board_lab_page
    _pump_until(app, lambda: page.saved_list.selected() == mirror)
    page.open_button.click()
    _pump_until(app, lambda: page.canvas.loaded)
    state = lambda: service.workbench_registry.get_state(window.workbench_id, include_proposals=False)
    _pump_until(app, lambda: state()["ui_state"]["board_lab"]["active_mirror_id"] == mirror)
    assert "copper:0" in state()["ui_state"]["board_lab"]["visible_layers"]
    args = {"board_net": "SIGNAL", "workbench_id": window.workbench_id}
    silent = _run_coro_pumped(app, lambda: server.call_tool("workbench_navigate", args))
    assert silent.structured_content["applied"] is False
    assert window.snapshot_ui_state()["board_lab"]["selected_nets"] == []
    window.collab_mode_combo.setCurrentIndex(window.collab_mode_combo.findData("follow"))
    _pump_until(app, lambda: state()["collab_mode"] == "follow" and state()["revision"] == window._ui_revision)
    denied = _run_coro_pumped(app, lambda: server.call_tool("workbench_navigate", args))
    assert denied.structured_content["reason"] == "expected_revision_required"
    _pump_until(app, lambda: (state()["revision"] == window._ui_revision
                            and not page._state_timer.isActive() and not window._ui_resize_timer.isActive()))
    move_args = {**args, "expected_revision": state()["revision"], "board_viewport_mm": [-1.2, -.6, 1.2, .6]}
    accepted = _run_coro_pumped(app, lambda: server.call_tool("workbench_navigate", move_args))
    assert accepted.structured_content["applied"] is True, accepted.structured_content
    _pump_until(app, lambda: state()["ui_state"]["board_lab"]["selected_nets"] == ["SIGNAL"])
    assert state()["ui_state"]["board_lab"]["viewport_mm"]
    window.collab_mode_combo.setCurrentIndex(window.collab_mode_combo.findData("manual_lock"))
    _pump_until(app, lambda: state()["collab_mode"] == "manual_lock")
    locked = _run_coro_pumped(app, lambda: server.call_tool("workbench_navigate", move_args))
    assert locked.structured_content["reason"] == "rejected_by_human_lock"
    image = _run_coro_pumped(app, lambda: server.call_tool("workbench_capture", {
        "target": "board_canvas", "workbench_id": window.workbench_id, "max_width": 960}))
    assert not image.is_error
    assert base64.b64decode(image.content[1].data).startswith(b'\x89PNG\r\n\x1a\n')

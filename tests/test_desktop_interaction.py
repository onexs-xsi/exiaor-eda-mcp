"""Regression tests for user actions while background reads are still pending."""
import asyncio
from copy import deepcopy
import time

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from test_desktop import app, ui, load, settle
from test_desktop_logs import log_ui
from exiaor_eda_mcp import __version__


def wait_until(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
        time.sleep(.002)
    assert predicate()


def test_stop_is_immediate_during_slow_poll_and_late_running_state_is_ignored(ui):
    window, service = ui
    service.state['service']['version'] = __version__
    load(window)
    events = []
    release = [False]
    old_state = deepcopy(service.state)

    async def transport(settings, operation, parameters, *, client):
        events.append(operation)
        if operation == 'dashboard.state':
            while not release[0]:
                await asyncio.sleep(.005)
            return old_state
        return {'service': {'state': 'stopped'}}

    window.request_fn = transport
    window.refresh()
    wait_until(lambda: 'dashboard.state' in events)
    assert window.stop_backend_button.isEnabled()
    assert window.restart_backend_button.isEnabled()
    assert window.refresh_button.isEnabled()
    geometry = window.refresh_button.geometry()
    window.navigate(3)
    QTest.mouseClick(window.stop_backend_button, Qt.MouseButton.LeftButton)
    wait_until(lambda: 'backend.stop' in events)
    wait_until(lambda: not window.loaded)
    # Result and finished are separate queued Qt signals. Wait for the action's
    # own completion, while deliberately keeping the unrelated poll pending.
    wait_until(lambda: 'backend.stop' not in window._busy)
    assert 'dashboard.state' in window._busy
    assert window.start_backend_button.isEnabled()
    release[0] = True
    settle(window)
    assert window.state['service']['state'] == 'stopped'
    assert window.refresh_button.text() == '刷新'
    assert window.refresh_button.geometry() == geometry


def test_poll_does_not_block_pairing_navigation_or_draft(ui):
    window, service = ui
    load(window)
    service.delay = .2
    window.refresh()
    window.navigate(1)
    window.document_search.setText('电源控制器草稿')
    window.navigate(5)
    window.mcp_config_page.format_combo.setCurrentIndex(window.mcp_config_page.format_combo.findData('chatgpt'))
    window.navigate(3)
    assert window.pair_open_button.isEnabled()
    window.pair_open_button.click()
    window.pair_open_button.click()
    assert window.pair_open_button.property('pending')
    assert window.refresh_button.isEnabled()
    settle(window)
    assert len([item for item in service.calls if item[0] == 'pairing.open']) == 1
    assert window._pairing_code == '841629'
    assert window.document_search.text() == '电源控制器草稿'
    assert window.mcp_config_page.format_combo.currentData() == 'chatgpt'


def test_unchanged_refresh_preserves_tree_items_collapsed_groups_and_job_selection(ui):
    window, service = ui
    load(window)
    group = window.documents_tree.topLevelItem(0)
    child = group.child(0)
    window.documents_tree.setCurrentItem(child)
    group.setExpanded(False)
    window.jobs_table.selectRow(1)
    item = window.jobs_table.item(1, 0)
    signals = []
    window.jobs_table.itemSelectionChanged.connect(lambda: signals.append(True))
    load(window)
    assert window.documents_tree.currentItem() is child
    assert not group.isExpanded()
    assert window.jobs_table.item(1, 0) is item
    assert window.jobs_table.currentRow() == 1
    assert not signals


def test_poll_failure_keeps_actions_and_earlier_action_error(ui):
    window, service = ui
    load(window)
    window._request_error('documents.activate', '图纸占用未释放')
    service.error = '暂时超时'
    load(window)
    assert window.loaded
    assert window.stop_backend_button.isEnabled()
    assert window.pair_open_button.isEnabled()
    assert '图纸占用未释放' in window.banner.text()
    assert '重试' in window.sync_status.text()
    assert window.timer.interval() == 5000
    service.error = None
    load(window)
    assert '图纸占用未释放' in window.banner.text()
    assert window.timer.interval() == 2500


def test_backend_controls_do_not_block_log_requests(ui):
    window, service = ui
    load(window)
    service.delay = .2
    window.stop_backend_button.click()
    window.log_panel.send('observability.query', {'view_revision': window.log_panel.revision})
    settle(window)
    assert any(item[0] == 'observability.query' for item in service.calls)
    assert not window.log_panel.inflight


def test_conflicting_document_actions_are_scoped_and_not_replayed(ui):
    window, service = ui
    load(window)
    window.documents_tree.setCurrentItem(window.documents_tree.topLevelItem(0).child(0))
    service.delay = .15
    window.activate_button.click()
    assert not window.close_button.isEnabled()
    assert window.pair_open_button.isEnabled()
    window.close_button.click()
    settle(window)
    assert not any(item[0] == 'documents.close' for item in service.calls)
    assert window.close_button.isEnabled()


def test_log_navigation_and_manual_refresh_keep_pinned_record(log_ui):
    window, backend = log_ui
    panel = window.log_panel
    panel._opened = True
    panel.table.setCurrentCell(2, 0)
    settle(window)
    identity = panel.selected['id']
    details = panel.metadata.toPlainText()
    window.navigate(3)
    window.navigate(4)
    panel.refresh_button.click()
    settle(window)
    assert panel.selected['id'] == identity
    assert panel.metadata.toPlainText() == details
    assert not panel.auto.isChecked()


def test_start_remains_available_while_stopped_status_is_slow(ui):
    window, service = ui
    service.state = {'service': {'state': 'stopped'}}
    load(window)
    async def transport(settings, operation, parameters, *, client):
        await asyncio.sleep(.15 if operation == 'backend.status' else .005)
        if operation == 'backend.start':
            return {'service': {'version': __version__, 'state': 'running'}}
        return {'service': {'version': __version__, 'state': 'running'}}
    window.request_fn = transport
    window.refresh()
    assert window.start_backend_button.isEnabled()
    window.start_backend_button.click()
    wait_until(lambda: window.loaded)
    assert 'backend.status' in window._busy
    settle(window)
    assert window.loaded

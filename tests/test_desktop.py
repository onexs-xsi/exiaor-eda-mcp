"""Exercise the native widgets with a real Qt event loop and a fake transport."""
import asyncio
from copy import deepcopy
import os
from pathlib import Path
from threading import Event
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QTreeWidget

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop import DesktopWindow, document_parameters, document_rows, safe_text


BASE_STATE = {
    'service': {'version': '0.2.0', 'pid': 7000, 'uptime_seconds': 150},
    'sessions': [{'id': 'eda-A', 'name': 'EDA · A', 'version': '0.2.0', 'connected': True, 'inventory_loaded': True,
                  'project_name': '电源控制器', 'document_name': '主控原理图'},
                 {'id': 'eda-B', 'name': 'EDA · B', 'version': '0.2.0', 'connected': True, 'inventory_loaded': True}],
    'documents': [{'id': 'sheet-1', 'project_id': 'project-A', 'project_name': '电源控制器',
                   'name': '主控原理图', 'type': 'schematic', 'session_id': 'eda-A', 'active': True},
                  {'id': 'sheet-1', 'project_id': 'project-B', 'project_name': '传感器采集板',
                   'name': '传感器接口', 'type': 'schematic', 'session_id': 'eda-A', 'active': False},
                  {'id': 'pcb-1', 'project_id': 'project-C', 'project_name': '扩展底板',
                   'name': '底板 PCB', 'type': 'pcb', 'session_id': 'eda-B', 'active': True}],
    'clients': [{'id': 'codex-A', 'name': 'Codex · 布局助手', 'last_seen': 1788861200},
                {'id': 'codex-B', 'name': 'Codex · 电路检查', 'last_seen': 1788861180}],
    'operations': [{'id': 'op1', 'operation': 'schematic.review', 'client_name': 'Codex · 电路检查',
                    'client_id': 'codex-B', 'document_id': 'sheet-1', 'status': 'running'},
                   {'id': 'op2', 'operation': 'pcb.placement', 'client_name': 'Codex · 布局助手',
                    'client_id': 'codex-A', 'document_id': 'pcb-1', 'status': 'queued'}],
    'jobs': [{'id': 'job1', 'operation': 'circuit.verify', 'document_id': 'sheet-1', 'state': 'running',
              'progress': {'stage': '读取图纸'}},
             {'id': 'job2', 'operation': 'pcb.routing_plan', 'document_id': 'pcb-1', 'state': 'finished'}],
    'editor': {'state': 'ready', 'version': '4.1.128', 'transport': 'official-cli'},
    'logs': [{'time': '14:23:18', 'level': 'info', 'message': 'extension.connected · EDA A'},
             {'time': '14:23:21', 'level': 'info', 'message': '图纸读取完成 · 主控原理图'}],
}


class FakeService:
    def __init__(self):
        self.state = deepcopy(BASE_STATE)
        self.calls = []
        self.delay = 0.005
        self.error = None
        self.reply_allowed = None

    async def __call__(self, settings, operation, parameters, *, client):
        self.calls.append((operation, dict(parameters), dict(client)))
        await asyncio.sleep(self.delay)
        if self.reply_allowed is not None:
            if not await asyncio.to_thread(self.reply_allowed.wait, 5):
                raise RuntimeError('test did not release the backend response')
        if self.error:
            raise RuntimeError(self.error)
        if operation == 'dashboard.state':
            return deepcopy(self.state)
        if operation == 'schematic.native_check':
            return {'canvas': {'state': 'ready'}, 'persistence': {'state': 'non_folder'},
                    'overlaps': {'state': 'incomplete', 'checked': 48, 'count': 0, 'unchecked': 1}}
        return {'ok': True}


@pytest.fixture(scope='module')
def app(qapp):
    application = qapp
    application.setStyle('Fusion')
    # Qt's Windows offscreen backend does not enumerate system fonts itself.
    if not QFontDatabase.families() and os.name == 'nt':
        for name in ('msyh.ttc', 'msyhbd.ttc', 'segoeui.ttf', 'consola.ttf'):
            font = Path(os.environ['WINDIR']) / 'Fonts' / name
            if font.exists():
                QFontDatabase.addApplicationFont(str(font))
    return application


@pytest.fixture
def ui(app, tmp_path):
    service = FakeService()
    window = DesktopWindow(Settings(tmp_path, 18767, 'never-display-this-token'),
                           request_fn=service, autorefresh=False)
    window.show()
    yield window, service
    window.close()
    window.pool.waitForDone(3000)
    app.processEvents()


def settle(window, timeout=3000):
    until = time.monotonic() + timeout / 1000
    while window._busy and time.monotonic() < until:
        QTest.qWait(10)
        # qWait pumps Qt but can retain the GIL on Windows. Yield to Python
        # QRunnable workers as the application's real exec event loop does.
        time.sleep(.001)
    assert not window._busy


def load(window):
    window.refresh()
    settle(window)


def test_native_schematic_check_binds_result_to_the_active_project(ui):
    window, service = ui
    load(window)
    window.navigate(1)
    projects = [window.documents_tree.topLevelItem(index) for index in range(window.documents_tree.topLevelItemCount())]
    active = next(project.child(0) for project in projects if project.childCount() and
                  project.child(0).text(0) == '主控原理图')
    other = next(project.child(0) for project in projects if project.childCount() and
                 project.child(0).text(0) == '传感器接口')
    window.documents_tree.setCurrentItem(active)
    assert window.native_check_button.isEnabled()
    window.native_check_button.click()
    settle(window)
    assert any(operation == 'schematic.native_check' and params == {
        'session': 'eda-A', 'project_id': 'project-A', 'document_id': 'sheet-1'
    } for operation, params, _ in service.calls)
    assert '已查 48 个' in window.native_check_result.text()
    assert '未覆盖 1 个' in window.native_check_result.text()
    assert not window.native_check_result.isHidden()
    window.documents_tree.setCurrentItem(other)
    assert not window.native_check_button.isEnabled()
    assert window.native_check_result.isHidden()


def test_polling_never_blocks_gui_and_coalesces_duplicate_requests(ui):
    window, service = ui
    assert window.metrics['sessions'].text() == '—'
    service.reply_allowed = Event()
    responsive = []
    try:
        window.refresh()
        window.refresh()
        QTimer.singleShot(15, lambda: responsive.append(True))
        QTest.qWait(60)
        assert responsive
        assert not window.loaded
    finally:
        service.reply_allowed.set()
    settle(window)
    assert len(service.calls) == 1
    assert window.loaded
    assert window.metrics['sessions'].text() == '2'


def test_targets_include_project_identity_and_preserve_selection(ui):
    window, service = ui
    load(window)
    assert len(document_rows(window.state)) == 3
    assert window.documents_tree.topLevelItemCount() == 3
    chosen = window.documents_tree.topLevelItem(1).child(0)
    window.documents_tree.setCurrentItem(chosen)
    window.activate_button.click()
    settle(window)
    action = next(call for call in service.calls if call[0] == 'documents.activate')
    assert action[1] == {'session': 'eda-A', 'project_id': 'project-B', 'document_id': 'sheet-1'}
    assert action[2]['id'].startswith('desktop-')
    assert document_parameters(window._selected_document()) == action[1]
    window.document_search.setText('底板')
    assert window.documents_tree.topLevelItemCount() == 1
    assert not window.activate_button.isEnabled()


def test_close_button_requires_open_tab_and_keeps_exact_identity(ui, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    window, service = ui
    load(window)
    active = window.documents_tree.topLevelItem(0).child(0)
    window.documents_tree.setCurrentItem(active)
    assert window.close_button.isEnabled()
    window.close_button.click()
    assert not any(call[0] == 'documents.close' for call in service.calls)
    assert '占用此图纸' in window.banner.text()
    service.state['documents'][0]['lease'] = {'lease_id': 'lease-A', 'client_id': window.client['id']}
    load(window)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.No)
    window.close_button.click()
    assert not any(call[0] == 'documents.close' for call in service.calls)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    window.close_button.click()
    settle(window)
    action = next(call for call in service.calls if call[0] == 'documents.close')
    assert action[1] == {'session': 'eda-A', 'project_id': 'project-A', 'document_id': 'sheet-1',
                         'exclusive_editor_control': True}
    other = window.documents_tree.topLevelItem(1).child(0)
    window.documents_tree.setCurrentItem(other)
    assert not window.close_button.isEnabled()


def test_only_owned_lease_can_be_renewed_or_released(ui):
    window, service = ui
    load(window)
    chosen = window.documents_tree.topLevelItem(0).child(0)
    window.documents_tree.setCurrentItem(chosen)
    window.claim_button.click()
    settle(window)
    claim = next(call for call in service.calls if call[0] == 'document.claim')
    assert claim[1]['ttl_seconds'] == 120
    service.state['documents'][0]['lease'] = {'lease_id': 'lease-A', 'client_id': 'someone-else', 'owner': '其他程序'}
    load(window)
    assert not window.release_button.isEnabled()
    assert not window.renew_button.isEnabled()
    service.state['documents'][0]['lease']['client_id'] = window.client['id']
    load(window)
    assert window.release_button.isEnabled()
    window.release_button.click()
    settle(window)
    release = next(call for call in service.calls if call[0] == 'document.release')
    assert release[1] == {'lease_id': 'lease-A'}


def test_cli_refresh_does_not_copy_or_show_any_secret(ui, app):
    window, service = ui
    load(window)
    window.navigate(3)
    app.clipboard().setText('unchanged')
    window.cli_refresh.click()
    settle(window)
    assert window.cli_state.text() == '官方 CLI 已就绪'
    assert window.cli_version.text() == '4.1.128'
    assert [params for op, params, _ in service.calls if op == 'status'] == [{'refresh_cli': True}]
    assert not any(op.startswith('pairing.') for op, *_ in service.calls)
    assert app.clipboard().text() == 'unchanged'
    assert not hasattr(window, 'pair_open_button')
    assert window.settings.token not in window.cli_detail.text()


@pytest.mark.parametrize('state,expected', [('no_windows', '等待工程窗口'), ('unavailable', '官方 CLI 不可用'),
                                             ('idle', '等待官方 CLI 状态')])
def test_cli_diagnostics_distinguish_failures_from_empty_windows(ui, state, expected):
    window, service = ui
    service.state.update(editor={'state': state, 'reason': 'untrusted_client'}, sessions=[])
    load(window)
    assert window.cli_state.text() == expected
    if state == 'unavailable':
        assert 'untrusted_client' in window.cli_detail.text()
    assert window.cli_refresh.isEnabled()


def test_detected_editor_readonly_and_recovery_are_consistent(ui):
    window, service = ui
    state = service.state
    session = state['sessions'][0]
    state.update(sessions=[], documents=[], editor=dict(state='unavailable', reason='document_unconfirmed',
                                                        visible_windows=1, unconfirmed_windows=1))
    load(window)
    assert '待确认' in window.eda_badge.text()
    assert '已发现 1' in window.connected_eda_title.text() and '待确认' in window.connected_eda_tag.text()
    assert '1 个 EDA 窗口' in window.footer_status.text()
    assert '已发现' in window.sessions_empty.text() and window.metrics['sessions'].text() == '1'
    assert '已发现' in window.documents_empty.text()
    window._request_result('status', state, {'refresh_cli': True})
    assert '1 个待确认' in window.banner.text() and window._banner_timer.isActive()
    assert window.banner_frame.objectName() == 'bannerWarning'
    session.update(document_read_only=True, active_page_only=True)
    state.update(sessions=[session], documents=deepcopy(BASE_STATE['documents'][:1]),
                 editor=dict(state='ready', visible_windows=1, read_only_windows=1, active_page_only_windows=1))
    load(window)
    assert all('只读' in w.text() for w in (window.eda_badge, window.footer_status, window.connected_eda_tag,
                                         window.cli_state, window.sessions_table.item(0, 3)))
    assert '当前原理图页' in window.cli_detail.text()
    window.navigate(1)
    window.documents_tree.setCurrentItem(window.documents_tree.topLevelItem(0).child(0))
    assert not window.activate_button.isEnabled() and not window.close_button.isEnabled()
    assert not window.claim_button.isEnabled()
    assert not window.native_check_button.isEnabled()
    assert window.documents_tree.currentItem().text(4) == '只读'
    state['editor'].update(visible_windows=2, unconfirmed_windows=1)
    load(window)
    assert '部分受限' in window.eda_badge.text() and '1 个待确认' in window.footer_status.text()
    session.update(document_read_only=False, active_page_only=False)
    state.update(editor=dict(state='ready', visible_windows=1))
    load(window)
    assert '已连接' in window.eda_badge.text() and '只读' not in window.footer_status.text()
    assert window.connected_eda_tag.text() == '已就绪'
    assert window.activate_button.isEnabled()


def test_action_error_remains_visible_after_successful_background_refresh(ui):
    window, service = ui
    load(window)
    service.error = '图纸正被其他调用者占用'
    window.perform('documents.list', {'refresh': True})
    settle(window)
    assert '图纸正被其他调用者占用' in window.banner.text()
    assert window.banner.isVisible()
    service.error = None
    load(window)
    assert window.banner.isVisible()
    assert '图纸正被其他调用者占用' in window.log_view.toPlainText()


def test_task_selection_cannot_drift_to_another_job_on_refresh(ui):
    window, service = ui
    load(window)
    window.jobs_table.selectRow(1)
    assert window.cancel_button.isEnabled()
    service.state['jobs'] = [service.state['jobs'][1]]
    load(window)
    assert not window.cancel_button.isEnabled()


def test_online_unsettled_write_cannot_be_resolved_from_ui(ui):
    window, service = ui
    service.state['blocks'] = [{'project_id': 'project-A', 'document_id': 'sheet-1',
                                 'request_id': 'blocked-operation-1', 'reason': '写入结果未确认', 'connected': True}]
    load(window)
    window.blocks_table.selectRow(0)
    assert not window.resolve_button.isEnabled()
    service.state['blocks'][0]['connected'] = False
    load(window)
    assert window.resolve_button.isEnabled()


def test_unconfirmed_write_is_visible_from_any_page_with_target_and_details(ui):
    window, service = ui
    service.state['blocks'] = [{
        'project_id': 'project-A', 'document_id': 'sheet-1',
        'request_id': 'blocked-operation-1', 'path': 'sch_PrimitiveComponent.create',
        'stage': 'calling_api', 'time': 1790244120, 'owner': {'name': 'EDA client'},
        'reason': '写入结果未确认', 'connected': False,
    }]
    load(window)
    assert window.pages.currentIndex() == 0
    assert window.block_notice.isVisible()
    assert '电源控制器 / 主控原理图' in window.block_notice_text.text()
    assert '放置原理图元件' in window.block_notice_text.text()
    assert '1 项写入待核对' in window.connection_badge.text()
    assert '阻塞 1' in window.navigation[2].text()
    window.block_notice_button.click()
    assert window.pages.currentIndex() == 2
    assert window.blocks_table.currentRow() == 0
    assert 'blocked-operation-1' in window.block_details.text()
    assert '正在调用 EDA 接口' in window.block_details.text()
    assert window.resolve_button.isEnabled()
    service.state['blocks'] = []
    load(window)
    assert not window.block_notice.isVisible()
    assert window.navigation[2].text() == '协作与任务'


def test_safe_log_text_filters_nested_credentials():
    rendered = safe_text({'event': 'connected', 'token': 'private', 'nested': {'password': 'hidden', 'ok': 1}})
    assert 'private' not in rendered and 'hidden' not in rendered
    assert 'connected' in rendered


def test_new_compatible_sessions_are_discovered_once_without_repolling(ui):
    window, service = ui
    for session in service.state['sessions']:
        session['inventory_loaded'] = False
    load(window)
    discoveries = [call for call in service.calls if call[0] == 'documents.list']
    assert [call[1]['session'] for call in discoveries] == ['eda-A', 'eda-B']
    assert all(call[1]['refresh'] for call in discoveries)
    load(window)
    assert len([call for call in service.calls if call[0] == 'documents.list']) == 2


def test_other_callers_task_cannot_be_cancelled_from_desktop(ui):
    window, service = ui
    service.state['jobs'][0]['client_id'] = 'different-codex-process'
    load(window)
    window.jobs_table.selectRow(1)
    assert not window.cancel_button.isEnabled()
    assert '提交' in window.cancel_button.toolTip()


def test_review_is_submitted_as_an_owned_job_for_exact_selected_document(ui):
    window, service = ui
    load(window)
    window.documents_tree.setCurrentItem(window.documents_tree.topLevelItem(0).child(0))
    assert window.review_button.isEnabled()
    window.review_button.click()
    settle(window)
    submitted = next(call for call in service.calls if call[0] == 'job.submit')
    assert submitted[1] == {'operation': 'review', 'parameters': {
        'session': 'eda-A', 'project_id': 'project-A', 'document_id': 'sheet-1', 'kind': 'sch', 'include_drc': True}}
    assert submitted[2]['id'] == window.client['id']
    assert window.pages.currentIndex() == 2
    service.state['documents'][0]['type'] = 'symbol_library'
    load(window)
    assert not window.review_button.isEnabled()


def test_report_dialog_shows_engineering_findings_without_conflating_job_success(ui):
    window, service = ui
    window._show_job_result({'id': 'job1', 'state': 'finished', 'operation': 'review',
                             'result': {'state': 'needs_review', 'warnings': ['网络 N1 尚未连接'],
                                        'token': 'private-secret'}})
    dialog = window._result_dialogs[-1]
    tree = dialog.findChild(QTreeWidget)
    assert tree.topLevelItemCount() == 2
    assert tree.topLevelItem(0).text(1) == 'needs_review'
    assert tree.topLevelItem(1).child(0).text(1) == '网络 N1 尚未连接'
    dialog.close()


def test_unopened_projects_remain_visible_searchable_and_cannot_be_action_targets(ui):
    window, service = ui
    service.state['projects'] = [{'id': 'unopened', 'name': '尚未打开的电机项目', 'session_id': 'eda-A',
                                   'current': False, 'documents_complete': False, 'document_count': 0}]
    load(window)
    assert window.documents_tree.topLevelItemCount() == 4
    unopened = window.documents_tree.topLevelItem(0)
    assert unopened.text(0) == '尚未打开的电机项目'
    assert not unopened.isExpanded()
    assert unopened.text(4) == '请先在 EDA 中打开工程'
    window.documents_tree.setCurrentItem(unopened)
    assert not window.activate_button.isEnabled()
    window.document_search.setText('电机')
    assert window.documents_tree.topLevelItemCount() == 1
    assert window.documents_tree.topLevelItem(0).text(0) == '尚未打开的电机项目'


def test_offline_clients_are_explicitly_marked_offline(ui):
    window, service = ui
    service.state['clients'][0].update(status='offline', last_operation='old-operation')
    load(window)
    assert window.clients_table.item(0, 2).text() == '离线'


def test_partial_inventory_keeps_failure_detail_visible_after_state_refresh(ui):
    window, service = ui
    load(window)
    window._request_result('documents.list', {'state': 'partial', 'warnings': ['EDA B 连接中断']}, {'refresh': True})
    settle(window)
    assert window.banner.isVisible()
    assert '部分更新' in window.banner.text()
    assert 'EDA B 连接中断' in window.banner.text()
    assert 'EDA B 连接中断' in window.workspace_warning.text()
    assert 'EDA B 连接中断' in window.log_view.toPlainText()


def test_resolving_block_targets_only_selected_request_id(ui, monkeypatch):
    window, service = ui
    service.state['blocks'] = [
        {'project_id': 'project-A', 'document_id': 'sheet-1', 'request_id': request_id,
         'reason': '结果未确认', 'connected': False} for request_id in ('blocked-A', 'blocked-B')]
    load(window)
    window.blocks_table.selectRow(1)
    assert window.resolve_button.isEnabled()
    monkeypatch.setattr(QMessageBox, 'exec', lambda self: None)
    monkeypatch.setattr(QMessageBox, 'clickedButton', lambda self: next(
        item for item in self.buttons() if self.buttonRole(item) == QMessageBox.ButtonRole.AcceptRole))
    window.resolve_button.click()
    settle(window)
    sent = next(call for call in service.calls if call[0] == 'coordination.resolve')
    assert sent[1] == {'request_id': 'blocked-B', 'acknowledge': True}
    assert window.blocks_table.item(window.blocks_table.currentRow(), 0).data(256)['request_id'] == 'blocked-B'


def test_connected_timed_out_check_uses_automatic_recovery_without_confirmation(ui, monkeypatch):
    window, service = ui
    service.state['blocks'] = [{'project_id': 'project-A', 'document_id': 'sheet-1',
        'request_id': 'check-A', 'path': 'sch_Drc.check', 'connected': True,
        'automatic_check_recovery': True}]
    load(window)
    window.blocks_table.selectRow(0)
    monkeypatch.setattr(QMessageBox, 'exec', lambda self: pytest.fail('Automatic checks must not ask for manual confirmation'))
    assert window.resolve_button.isEnabled()
    assert window.resolve_button.text() == '自动核对并恢复检查'
    window.resolve_button.click()
    settle(window)
    assert any(call[:2] == ('coordination.reconcile_check', {'request_id': 'check-A'}) for call in service.calls)


def test_native_grouping_and_scope_on_refresh(ui):
    w, service = ui
    page = service.state['documents'][0]
    page.update(board_id='b1', board_name='Board1', schematic_id='s1', schematic_name='Power', page_index=1, name='P1')
    service.state['documents'] = [page, {**page,'name':'PCB1','id':'pcb1','type':3,'active':False},
                                  {**page,'board_id':'b2','board_name':'Board2','id':'other','active':False}]
    service.state['warnings'] = ['仅列出前 50 个项目；可传入 team_id/folder_id 缩小范围。']
    load(w)
    root = w.documents_tree.topLevelItem(0)
    board = root.child(0)
    assert board.text(0) == 'Board1' and board.child(0).text(0) == 'Power'
    assert board.child(1).text(0) == 'PCB1' and root.childCount() == 2
    w.documents_tree.setCurrentItem(board.child(0).child(0))
    assert 'Board1  ›  Power  ›  1. P1' in w.selected_title.text()
    assert w.document_counts.text().endswith('3 张图纸')
    assert w.workspace_warning.objectName() == 'infoMessage'
    assert 'team_id' not in w.workspace_warning.text()
    root.child(1).setExpanded(False)
    w.document_search.setText('Board2')
    settle(w)
    assert w.documents_tree.topLevelItem(0).child(0).text(0) == 'Board2'
    assert w.document_counts.text().endswith('1 张图纸')
    w.document_search.clear()
    settle(w)
    assert not w.documents_tree.topLevelItem(0).child(1).isExpanded()


def test_project_page_more_and_full_session_width(ui):
    window, service = ui
    sid = '8c1b75c5b34a470b924b6b0c03022654'
    service.state['sessions'][0].update(id=sid, project_page={'end':50,'total':124,'anchor':'last'})
    service.state['documents'][0]['session_id'] = sid
    load(window)
    window.navigation[1].click()
    QApplication.processEvents()
    assert not window.workspace_more.isHidden()
    assert window.documents_tree.columnWidth(2) >= window.documents_tree.fontMetrics().horizontalAdvance(sid)
    calls = []
    window.perform = lambda op,args: calls.append((op,args))
    window.workspace_more.click()
    assert calls == [('documents.list', {'refresh': True, 'load_more': True, 'session': ''})]

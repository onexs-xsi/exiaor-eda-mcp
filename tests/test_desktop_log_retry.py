"""Retry only the failed log read that still matches the visible view."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from exiaor_eda_mcp import connection, transport
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_logs import LogPanel
from exiaor_eda_mcp.desktop_theme import STYLE
from exiaor_eda_mcp.desktop_widgets import ServiceRequest
from exiaor_eda_mcp.history import History
from exiaor_eda_mcp.store import Store
from test_desktop_logs import app, log_ui, settle


@pytest.fixture
def logs(qapp):
    panel = LogPanel()
    panel.timer.stop()
    panel.setStyleSheet(STYLE + panel.styleSheet())
    panel.resize(810, 605)
    panel.show()
    qapp.processEvents()
    requests = []
    panel.request.connect(lambda op, data: requests.append((op, data)))
    yield panel, requests
    panel.stop()
    panel.close()


def failed(panel, request):
    operation, params = request
    panel.fail(operation, '读取超时', params)
    assert not panel.retry_button.isEnabled()
    panel.finished(operation)
    assert panel.retry_button.isVisible() and panel.retry_button.isEnabled()


@pytest.mark.parametrize('view', ['calls', 'events', 'jobs'])
def test_exact_query_retries_page_snapshot_and_original_since_once(logs, view):
    panel, requests = logs
    panel.view.setCurrentIndex(panel.view.findData(view))
    panel.search.setText('fixture')
    panel.client.setText('test-client')
    panel.observers.setChecked(True)
    panel.debounce.stop()
    panel.snapshot = 123
    panel.page_records(50)
    first = deepcopy(requests[-1])
    assert first[1]['offset'] == 50 and first[1]['snapshot_seq'] == 123 and first[1]['since']
    failed(panel, requests[-1])
    panel.retry_button.click()
    panel.retry_button.click()
    assert requests == [first, first]
    assert not panel.retry_button.isVisible()
    panel.accept(first[0], {'items': [], 'total': 50}, first[1])
    panel.finished(first[0])
    assert '读取失败' not in panel.status.text()


def test_filter_invalidates_reply_before_debounce_and_queued_reads_replace_old_errors(logs):
    panel, requests = logs
    panel.fetch()
    op, original = requests[-1]
    panel.search.setText('new')
    panel.fail(op, '过期错误', original)
    panel.accept(op, {'items': [{'id': 'outdated'}]}, original)
    assert not panel.retry_button.isVisible() and not panel.records
    panel.debounce.stop()
    panel.reset()
    assert len(requests) == 1
    panel.finished(op)
    assert len(requests) == 2 and requests[-1][1]['query'] == 'new'
    failed(panel, requests[-1])
    panel.search.setText('newer')
    panel.retry_button.click()
    assert not panel.retry_button.isVisible() and len(requests) == 2


def test_trace_retry_preserves_selection_and_ignores_previous_trace(logs):
    panel, requests = logs
    panel.render({'items': [dict(id=str(i), trace_id=f'trace-{i}') for i in range(2)], 'total': 2})
    panel.table.setCurrentCell(0, 0)
    op, first = requests[-1]
    panel.table.setCurrentCell(1, 0)
    panel.fail(op, '过期错误', first)
    assert not panel.retry_button.isVisible()
    panel.finished(op)
    assert requests[-1][1]['trace_id'] == 'trace-1'
    panel.finished(op)
    panel.fetch_trace(200)
    expected = deepcopy(requests[-1])
    failed(panel, requests[-1])
    QTest.mouseClick(panel.retry_button, Qt.MouseButton.LeftButton)
    assert requests[-1] == expected and requests[-1][1]['offset'] == 200
    assert panel.selected['id'] == '1' and not panel.auto.isChecked()
    panel.accept(op, {'items': [], 'total': 200}, expected[1])
    panel.finished(op)
    assert '已重新读取' in panel.status.text()


def test_artifact_retry_keeps_path_offset_and_mode_then_expires_on_edit(logs):
    panel, requests = logs
    panel.artifact_id.setText('fixture')
    panel.artifact_mode.setCurrentIndex(1)
    panel.artifact_path.setText('["source", 3]')
    panel.artifact_offset = 8192
    panel.fetch_artifact()
    first = deepcopy(requests[-1])
    failed(panel, requests[-1])
    requests[-1][1]['path'].append(4)
    panel.retry_button.click()
    assert requests[-1] == first
    assert first[1]['mode'] == 'json' and first[1]['offset'] == 8192
    failed(panel, requests[-1])
    panel.artifact_path.setText('["different"]')
    panel.artifact_path.setText('["source", 3]')
    panel.retry_button.click()
    assert len(requests) == 2 and not panel.retry_button.isVisible()


@pytest.mark.parametrize('operation', ['observability.export', 'artifact.export', 'job.status'])
def test_non_retryable_action_never_replays(logs, operation):
    panel, requests = logs
    panel.send(operation, {})
    panel.send(operation, {})
    panel.fail(operation, '未完成', {})
    panel.finished(operation)
    panel.retry_button.click()
    assert not panel.retry_button.isVisible() and requests == [(operation, {})]
    if operation.endswith('export'):
        assert '导出失败' in panel.status.text()


def test_follow_tick_does_not_duplicate_failed_read_or_expand_compact_layout(qapp, logs):
    panel, requests = logs
    panel.fetch()
    op, params = requests[-1]
    panel.fail(op, '示例错误' * 120, params)
    panel.finished(op)
    panel.tick()
    qapp.processEvents()
    assert len(requests) == 1
    assert panel.retry_button.isVisible() and panel.retry_button.x() > panel.status.geometry().right()
    assert panel.width() == 810 and panel.heightForWidth(810) <= 605
    panel.stop()
    panel.retry_button.click()
    assert len(requests) == 1


def test_parallel_list_completion_does_not_replace_artifact_error(logs):
    panel, requests = logs
    panel.fetch()
    op, params = requests[-1]
    panel.artifact_id.setText('fixture')
    panel.fetch_artifact()
    failed(panel, requests[-1])
    panel.accept(op, {'items': [], 'total': 0}, params)
    panel.finished(op)
    assert '响应读取失败' in panel.status.text() and panel.retry_button.isVisible()
    panel.export()
    panel.export()
    assert '正在导出' in panel.status.text() and not panel.retry_button.isVisible()
    assert len(requests) == 3 and requests[-1][0] == 'observability.export'


def test_workbench_worker_error_retries_actual_artifact_request(log_ui):
    window, backend = log_ui
    panel = window.log_panel
    panel.table.setCurrentCell(0, 0)
    settle(window)
    attempts = []

    async def flaky(settings, operation, params, *, client):
        if operation == 'artifact.slice':
            attempts.append(deepcopy(params))
            if len(attempts) == 1:
                raise TimeoutError('fixture')
        return await backend(settings, operation, params, client=client)

    window.request_fn = flaky
    panel.open_artifact.click()
    settle(window)
    assert panel.retry_button.isVisible()
    QTest.mouseClick(panel.retry_button, Qt.MouseButton.LeftButton)
    settle(window)
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert not panel.retry_button.isVisible() and panel.artifact_tree.topLevelItemCount() == 2


@pytest.mark.parametrize('error, offline', [
    (ConnectionRefusedError('not connected'), True),
    (transport.ServiceStoppedError('paused'), True),
    (TimeoutError('reply lost'), False),
    (ConnectionResetError('reply lost'), False),
    (OSError('unknown'), False),
    (transport.RequestError({'message': 'rejected'}), False),
    (transport.AuthenticationError('unverified'), False),
])
def test_export_falls_back_only_if_definitely_offline(qapp, tmp_path, error, offline):
    Store(tmp_path).db.close()
    committed = isinstance(error, (TimeoutError, ConnectionResetError))

    async def invoke(settings, operation, parameters, **kwargs):
        if committed:
            History(settings.directory).export(parameters)
        raise error

    results, failures = [], []
    worker = ServiceRequest(Settings(tmp_path, 0, 'test-token'), 'observability.export',
                            {'format': 'csv'}, invoke, {'id': 'test', 'name': 'test'})
    worker.signals.result.connect(lambda op, value, params: results.append(value))
    worker.signals.error.connect(lambda op, detail: failures.append(detail))
    worker.run()
    files = list((tmp_path / 'exports').glob('*.csv'))
    assert len(files) == int(offline or committed)
    if offline:
        assert not failures and results[0]['offline'] and Path(results[0]['path']) == files[0]
    else:
        assert not results and len(failures) == 1 and type(error).__name__ in failures[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('error_type', [TimeoutError, ConnectionResetError, OSError, ConnectionRefusedError])
async def test_credential_rediscovery_never_replays_uncertain_writes(tmp_path, monkeypatch, error_type):
    settings = Settings(tmp_path, 1, 'test-token')
    monkeypatch.setattr(connection, 'RESOLVED', {})
    monkeypatch.setattr(connection, 'connection_candidates',
                        lambda s: [replace(s, port=2), replace(s, port=3)])
    calls = []

    async def invoke(candidate, operation, parameters, **kwargs):
        calls.append(candidate.port)
        if candidate.port == 1:
            raise transport.AuthenticationError('stale')
        if candidate.port == 2:
            raise error_type('fixture')
        return {'rows': 1}

    request = connection.connected_request(settings, 'observability.export', {}, request_fn=invoke)
    if error_type is ConnectionRefusedError:
        assert await request == {'rows': 1} and calls == [1, 2, 3]
    else:
        with pytest.raises(error_type):
            await request
        assert calls == [1, 2]

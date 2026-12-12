"""Native retry actions must keep identity, including during automatic discovery."""
import asyncio
from threading import Event

import pytest

from test_desktop import app, ui, load, settle
from exiaor_eda_mcp import desktop_connection
from exiaor_eda_mcp.workspace_discovery import discover_sessions


def test_timeout_button_retries_exact_session_once_and_rearms_if_failed(ui):
    w, service = ui
    load(w)
    service.error = 'RequestError: documents.list 超过 25 秒仍未返回；没有自动重试。'
    w.perform('documents.list', {'session': 'eda-A', 'refresh': True, 'extra': 'do not replay'})
    settle(w)
    assert '25 秒' in w.banner.text() and 'RequestError' not in w.banner.text()
    assert w.retry_button.isVisible() and w.feedback_error_button.isVisible()
    assert w._banner_error_operation == 'documents.list'
    service.reply_allowed = Event()
    try:
        w.retry_button.click()
        assert not w.retry_button.isEnabled()
        w.retry_button.click()
    finally:
        service.reply_allowed.set()
    settle(w)
    assert w.retry_button.isEnabled()
    service.error = None
    w.retry_button.click()
    settle(w)
    calls = [p for op, p, _ in service.calls if op == 'documents.list']
    assert len(calls) == 3
    assert calls[1:] == [{'session': 'eda-A', 'refresh': True}] * 2
    assert not w.retry_button.isVisible() and not w.feedback_error_button.isVisible()
    assert '已完成' in w.banner.text()


def test_automatic_discovery_success_for_another_session_never_clears_failure(ui):
    w, service = ui
    load(w)
    service.error = 'EDA A 未响应'
    w._discovery_queue.append('eda-A')
    w._discover_next_session()
    settle(w)
    service.error = None
    w._discovery_queue.append('eda-B')
    w._discover_next_session()
    settle(w)
    assert 'EDA A 未响应' in w.banner.text()
    assert w.retry_button.isEnabled()
    service.state['sessions'][0]['id'] = 'eda-replacement'
    load(w)
    assert not w.retry_button.isEnabled() and '断开' in w.retry_button.toolTip()
    before = len(service.calls)
    w.retry_button.click()
    assert len(service.calls) == before
    w.banner_close.click()
    assert not w._retry.operation and not w._retry.sessions


def test_partial_inventory_retries_only_failed_session_and_keeps_feedback_category(ui):
    w, service = ui
    load(w)
    w._request_result('documents.list', {'state': 'partial', 'failed_sessions': ['eda-B'],
                      'warnings': ['EDA A / misleading error text']}, {'refresh': True})
    settle(w)
    assert w._banner_error_operation == 'documents.list'
    w.retry_button.click()
    settle(w)
    assert [p for op, p, _ in service.calls if op == 'documents.list'] == [
        {'session': 'eda-B', 'refresh': True}]
    assert not w.retry_button.isVisible()


def test_multiple_failed_reads_are_combined_without_repeating_successes(ui):
    w, service = ui
    load(w)
    service.error = '暂时离线'
    w._discovery_queue.extend(['eda-A', 'eda-B'])
    w._discover_next_session()
    settle(w)
    service.error = None
    w.retry_button.click()
    settle(w)
    assert [p for op, p, _ in service.calls if op == 'documents.list'][-1] == {
        'refresh': True, 'retry_sessions': ['eda-A', 'eda-B']}


def test_inventory_batch_scopes_each_request_and_reduces_next_retry(monkeypatch):
    calls = []

    async def fetch(session):
        if session == 'A':
            return {'projects': [], 'warnings': ['non-fatal']}
        raise TimeoutError('slow')

    result = asyncio.run(discover_sessions(['A', 'B', 'C'], fetch))
    assert result['state'] == 'partial' and result['failed_sessions'] == ['B', 'C']

    async def connected(settings, operation, params, **kwargs):
        calls.append((operation, params, kwargs['autostart']))
        if params['session'] == 'C':
            raise RuntimeError('disconnected')
        return {'projects': []}

    monkeypatch.setattr(desktop_connection, 'connected_request', connected)
    run = desktop_connection.desktop_request
    retry = asyncio.run(run(None, 'documents.list', {'retry_sessions': ['B', 'C', 'B']}))
    assert calls == [('documents.list', {'session': target, 'refresh': True}, False) for target in ['B', 'C']]
    assert retry['failed_sessions'] == ['C']
    for invalid in [[], [''], 'A', None]:
        with pytest.raises(ValueError):
            asyncio.run(run(None, 'documents.list', {'retry_sessions': invalid}))
    assert len(calls) == 2


def test_status_and_disconnected_actions_only_retry_read_only_probe(ui):
    w, service = ui
    service.error = '读取超时'
    load(w)
    service.error = None
    w.retry_button.click()
    settle(w)
    assert service.calls[-1][:2] == ('dashboard.state', {'read_only': True})
    assert not w.banner_frame.isVisible()
    w.loaded = False
    w.perform('job.submit', {'job': 'never submit'})
    w.retry_button.click()
    settle(w)
    assert service.calls[-1][:2] == ('backend.status', {'read_only': True})
    assert not any(op == 'job.submit' for op, *_ in service.calls)


def test_job_retry_retains_original_job_across_selection_change(ui, monkeypatch):
    w, service = ui
    load(w)
    monkeypatch.setattr(w, '_show_job_result', lambda result: None)
    service.error = '暂时失败'
    w.perform('job.status', {'job_id': 'job1'})
    settle(w)
    w.jobs_table.selectRow(1)
    service.error = None
    w.retry_button.click()
    settle(w)
    assert service.calls[-1][:2] == ('job.status', {'job_id': 'job1'})
    assert not w.banner_frame.isVisible()


def test_dismissal_and_unrelated_errors_never_replay_mutations(ui):
    w, service = ui
    load(w)
    for op in ['documents.activate', 'documents.close', 'document.claim', 'job.submit', 'job.cancel',
               'pairing.open', 'backend.restart', 'backend.switch', 'schematic.native_check', 'desktop.update']:
        w._request_error('dashboard.state', '读取超时')
        assert w.retry_button.isVisible()
        w._request_error(op, '结果未知')
        assert not w.retry_button.isVisible()
        w.retry_button.click()
        w.banner_close.click()
    assert len(service.calls) == 1

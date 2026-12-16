"""Isolated incident boundaries. All transport is loopback and uploads are replaced."""
import asyncio
import json
import sqlite3
import sys
import threading
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import github_updates, incident_hooks as hooks, incident_payload, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_logging import ToolLogging
from exiaor_eda_mcp.transport import RequestError, request
from test_result_delivery import backend, extension, result, spin


@pytest.fixture
def reports(monkeypatch):
    from exiaor_eda_mcp import incident_reporting
    rows = []

    def capture(directory, component, area, error=None, **fields):
        options = dict(kind='failure', code=None, duration_ms=None, connected=None,
                       runtime='', shell='', operation='unknown')
        options.update(fields)
        rows.append(incident_payload.automatic(directory, component, area, error, **options))

    monkeypatch.setattr(incident_payload, 'identifiers', lambda _: ('a' * 64, 'b' * 32))
    monkeypatch.setattr(incident_reporting, 'capture', capture)
    monkeypatch.setattr(incident_reporting, 'retry', lambda directory: None)
    monkeypatch.setattr(usage_reporting, 'observe', lambda *args, **kw: None)
    monkeypatch.delenv('EXIAOR_TELEMETRY', raising=False)
    return rows


def test_permission_crash_hooks_and_cleanup(tmp_path, reports, monkeypatch):
    handled = []
    main = lambda *_: handled.append('main')
    thread = lambda *_: handled.append('thread')
    monkeypatch.setattr(sys, 'excepthook', main)
    monkeypatch.setattr(threading, 'excepthook', thread)
    with pytest.raises(RuntimeError, match='private-value'):
        with hooks.process_hooks(tmp_path, 'desktop'):
            sys.excepthook(ValueError, ValueError('private-value'), None)
            assert not reports
            usage_reporting.consent(tmp_path, True)
            sys.excepthook(RuntimeError, RuntimeError('private-value'), None)
            threading.excepthook(SimpleNamespace(exc_value=OSError('private-value')))
            threading.excepthook(SimpleNamespace(exc_value=SystemExit()))
            raise RuntimeError('private-value')
    assert sys.excepthook is main and threading.excepthook is thread
    assert handled == ['main', 'main', 'thread', 'thread']
    assert [r['kind'] for r in reports] == ['crash'] * 3
    assert 'private-value' not in json.dumps(reports)
    usage_reporting.consent(tmp_path, False)
    hooks.failure(tmp_path, 'backend', 'documents.list', RuntimeError())
    assert len(reports) == 3


def _tool(name):
    return SimpleNamespace(method='tools/call', request_id='private-value',
                           params={'name': name, 'arguments': {'document_id':'private-value'}})


async def test_sdk_and_backend_rejection_have_one_owner(tmp_path, reports):
    async with backend(tmp_path) as service:
        journal = ToolLogging(service.settings)
        journal.save = lambda row: None
        service.dispatch = AsyncMock(side_effect=ValueError('private-value'))

        async def remote(_):
            try:
                await request(service.settings, 'schematic.review', autostart=False)
            except RequestError:
                return {'isError': True, 'content': [{'text': 'private-value'}]}

        assert (await journal(_tool('private-value'), remote))['isError']
        assert [(r['component'], r['area'], r['operation']) for r in reports] == [('backend','schematic','check')]
        assert reports[0]['connected'] is False and reports[0]['duration'] == 'lt1s'
        local = AsyncMock(return_value={'isError': True, 'content': [{'text':'private-value'}]})
        assert (await journal(_tool('component_search'), local))['isError']
        assert reports[-1]['component'] == 'mcp' and reports[-1]['operation'] == 'search'
        with pytest.raises(TimeoutError):
            await journal(_tool('private-value'), AsyncMock(side_effect=TimeoutError('private-value')))
        assert reports[-1]['kind'] == 'timeout'
        assert len(reports) == 3 and 'private-value' not in json.dumps(reports)


async def test_backend_failure_replayed_ack_timeout_and_disconnect(tmp_path, reports):
    async with backend(tmp_path) as service, extension(service, shell_version='0.2.53') as (ws, session):
        async def dispatch(*_):
            return await service.call(session, 'documents.list', {}, timeout=1)
        service.dispatch = dispatch
        pending = asyncio.create_task(request(service.settings, 'documents.list', autostart=False))
        command = json.loads(await ws.recv())
        frame = json.dumps(result(command['id'], ok=False, error='private-value'))
        for _ in range(2):
            await ws.send(frame)
            assert json.loads(await ws.recv())['type'] == 'result_ack'
        with pytest.raises(RequestError, match='private-value'):
            await pending
        assert len(reports) == 1 and reports[0]['component'] == 'backend'
        assert reports[0]['runtime'] == '0.2.1' and reports[0]['shell'] == '0.2.53'
        assert reports[0]['duration'] == 'lt1s' and reports[0]['connected'] is True
        with pytest.raises(TimeoutError):
            await service.call(session, 'documents.list', {}, timeout=.03)
        await ws.recv()
        assert len(reports) == 2 and reports[-1]['kind'] == 'timeout'
        pending = asyncio.create_task(request(service.settings, 'documents.list', autostart=False))
        await ws.recv()
        await ws.close(1011, 'private-value')
        with pytest.raises(RequestError):
            await pending
        assert len(reports) == 3 and reports[-1]['connected'] is False
        assert 'private-value' not in json.dumps(reports)


async def test_update_rejection_is_not_reported_for_busy_or_normal_close(tmp_path, reports, monkeypatch):
    async with backend(tmp_path) as service:
        async with extension(service) as (ws, session):
            peer = service.extensions[session]
            peer.update(offered_hash='a' * 64, updating=True)
            for deferred in (True, False, False):
                await ws.send(json.dumps(dict(type='runtime.update_result', ok=False, deferred=deferred,
                                              error='private-value')))
            await spin(lambda: 'rejected_hash' in peer)
        await spin(lambda: session not in service.extensions)
        assert len(reports) == 1
        assert (reports[0]['component'], reports[0]['operation']) == ('plugin', 'sync')
        monkeypatch.setattr(github_updates, 'check', lambda: {'state':'unavailable', 'message':'private-value'})
        assert (await service.github.refresh())['state'] == 'unavailable'
        assert len(reports) == 2 and reports[-1]['operation'] == 'check'
        assert 'private-value' not in json.dumps(reports)


async def test_reporting_faults_do_not_change_tool_results(tmp_path, reports, monkeypatch):
    from exiaor_eda_mcp import incident_reporting
    usage_reporting.consent(tmp_path, True)
    def unavailable(*_, **__):
        raise OSError('queue unavailable')
    monkeypatch.setattr(incident_reporting, 'capture', unavailable)
    monkeypatch.setattr(incident_reporting, 'retry', unavailable)
    journal = ToolLogging(Settings(tmp_path, 18767, 'private-value'))
    journal.save = lambda row: None
    with hooks.process_hooks(tmp_path, 'mcp'):
        with pytest.raises(ValueError, match='original failure'):
            await journal(_tool('test'), AsyncMock(side_effect=ValueError('original failure')))
        result = await journal(_tool('test'), AsyncMock(return_value={'isError': False}))
        assert result == {'isError': False}
    assert not reports


async def test_async_job_reports_host_version_and_does_not_repeat_at_parent(tmp_path, reports):
    async with backend(tmp_path) as service, extension(service, shell_version='0.2.53'):
        original = TypeError('private-value')
        receipt = service.jobs.submit('board_lab.render', {'mirror_id':'private-value'},
                                      local_runner=AsyncMock(side_effect=original))
        error = await service.jobs.tasks[receipt['job_id']]
        assert error is original
        wrapped = RuntimeError('private-value')
        wrapped.__cause__ = original
        hooks.failure(tmp_path, 'backend', 'job.submit', wrapped)
        assert len(reports) == 1
        row = reports[0]
        assert row['area'] == 'board' and row['operation'] == 'render'
        assert row['runtime'] == '0.2.1' and row['shell'] == '0.2.53' and row['connected'] is True
        assert 'private-value' not in json.dumps(row)


def test_worker_persists_only_opted_in_classifications(tmp_path, qapp, monkeypatch):
    from exiaor_eda_mcp import incident_reporting as api
    from exiaor_eda_mcp.desktop_widgets import ServiceRequest

    attempts = []
    monkeypatch.setattr(incident_payload, 'identifiers', lambda _: ('a' * 64, 'b' * 32))
    monkeypatch.setattr(api, 'retry', lambda directory: attempts.append(directory))
    monkeypatch.setattr(api, '_send', lambda *_: pytest.fail('unexpected network delivery'))
    monkeypatch.delenv('EXIAOR_TELEMETRY', raising=False)
    settings = Settings(tmp_path, 18767, 'private-value')
    usage_reporting.consent(tmp_path, True)
    def run(error):
        worker = ServiceRequest(settings, 'github.download', {'path':'private-value'},
                                AsyncMock(side_effect=error), {'id':'private-value','name':'private-value'})
        worker.run()
        return worker.backend_failure

    run(ValueError('private-value'))
    assert not attempts and api.status(tmp_path)['pending'] == 0
    api.set_auto(tmp_path, True)
    assert run(ValueError('private-value'))
    assert run(RequestError({'message':'private-value'}))
    assert attempts == [tmp_path] and api.status(tmp_path)['pending'] == 1
    with closing(sqlite3.connect(tmp_path / api._DB)) as db:
        body, = db.execute('SELECT body FROM reports').fetchone()
    report = json.loads(body)
    assert report['component'] == 'updater' and report['operation'] == 'download'
    assert report['exception'] == 'ValueError' and report['duration'] == 'lt1s'
    assert b'private-value' not in body

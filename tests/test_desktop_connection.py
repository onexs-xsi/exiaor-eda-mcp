"""Desktop compatibility recovery uses only the service's guarded stop API."""
import pytest

from exiaor_eda_mcp import desktop_connection
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.transport import RequestError


CLIENT = {'id': 'desktop-test', 'name': '桌面用户', 'pid': 42}


@pytest.mark.asyncio
async def test_background_refresh_never_launches_or_upgrades_backend(monkeypatch, tmp_path):
    calls = []

    async def fake_request(settings, operation, parameters, *, client, autostart=True):
        calls.append((operation, autostart))
        raise OSError('offline')

    monkeypatch.setattr(desktop_connection, 'request', fake_request)
    result = await desktop_connection.desktop_request(Settings(tmp_path, 18767, 'test'),
        'dashboard.state', {'read_only': True}, client=CLIENT)
    assert result['service']['state'] == 'stopped'
    assert calls == [('dashboard.state', False)]


@pytest.mark.asyncio
async def test_missing_dashboard_on_older_daemon_stops_idle_service_then_reconnects(monkeypatch, tmp_path):
    calls = []
    answers = [RequestError({'message': 'Unknown operation: dashboard.state'}),
               {'version': '0.1.11'}, {'stopping': True}, {'service': {'version': '0.1.12'}}]

    async def fake_request(settings, operation, parameters, *, client, autostart=True):
        calls.append((operation, parameters, client, autostart))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(desktop_connection, 'request', fake_request)
    monkeypatch.setattr(desktop_connection, '__version__', '0.1.12')
    monkeypatch.setattr(desktop_connection, '_RESTART_GRACE_SECONDS', 0)
    result = await desktop_connection.desktop_request(Settings(tmp_path, 18767, 'test'), 'dashboard.state', {}, client=CLIENT)
    assert result == {'service': {'version': '0.1.12'}}
    assert [call[0] for call in calls] == ['dashboard.state', 'status', 'stop', 'dashboard.state']
    assert [call[3] for call in calls] == [True, False, False, True]
    assert all(call[2] == CLIENT for call in calls)


@pytest.mark.asyncio
async def test_busy_old_daemon_is_never_forced_to_stop_and_can_retry_next_poll(monkeypatch, tmp_path):
    calls = []

    async def fake_request(settings, operation, parameters, *, client, autostart=True):
        calls.append(operation)
        if operation == 'dashboard.state':
            raise RequestError({'message': 'Unknown operation: dashboard.state'})
        if operation == 'status':
            return {'version': '0.1.11'}
        raise RequestError({'message': 'Service has active EDA requests; wait before stopping'})

    monkeypatch.setattr(desktop_connection, 'request', fake_request)
    monkeypatch.setattr(desktop_connection, '__version__', '0.1.12')
    for _ in range(2):
        with pytest.raises(RuntimeError, match='旧版后台仍有正在运行的任务'):
            await desktop_connection.desktop_request(Settings(tmp_path, 18767, 'test'), 'dashboard.state', {}, client=CLIENT)
    assert calls == ['dashboard.state', 'status', 'stop'] * 2


@pytest.mark.asyncio
async def test_normal_dashboard_has_no_compatibility_probe(monkeypatch, tmp_path):
    calls = []

    async def fake_request(settings, operation, parameters, *, client, autostart=True):
        calls.append(operation)
        return {'service': {'version': '0.1.12'}}

    monkeypatch.setattr(desktop_connection, 'request', fake_request)
    await desktop_connection.desktop_request(Settings(tmp_path, 18767, 'test'), 'dashboard.state', {}, client=CLIENT)
    assert calls == ['dashboard.state']


@pytest.mark.asyncio
@pytest.mark.parametrize('remote_version', ['0.1.12', '0.1.13', 'unknown'])
async def test_same_newer_or_unrecognized_daemon_is_never_restarted(monkeypatch, tmp_path, remote_version):
    calls = []

    async def fake_request(settings, operation, parameters, *, client, autostart=True):
        calls.append(operation)
        if operation == 'dashboard.state':
            raise RequestError({'message': 'Unknown operation: dashboard.state'})
        return {'version': remote_version}

    monkeypatch.setattr(desktop_connection, 'request', fake_request)
    monkeypatch.setattr(desktop_connection, '__version__', '0.1.12')
    with pytest.raises(RequestError, match='Unknown operation'):
        await desktop_connection.desktop_request(Settings(tmp_path, 18767, 'test'), 'dashboard.state', {}, client=CLIENT)
    assert calls == ['dashboard.state', 'status']


@pytest.mark.asyncio
async def test_action_failure_never_restarts_daemon(monkeypatch, tmp_path):
    calls = []

    async def fake_request(settings, operation, parameters, *, client, autostart=True):
        calls.append(operation)
        raise RequestError({'message': 'Unknown operation: documents.activate'})

    monkeypatch.setattr(desktop_connection, 'request', fake_request)
    with pytest.raises(RequestError):
        await desktop_connection.desktop_request(Settings(tmp_path, 18767, 'test'), 'documents.activate', {}, client=CLIENT)
    assert calls == ['documents.activate']

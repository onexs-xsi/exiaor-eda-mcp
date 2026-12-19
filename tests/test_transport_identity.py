import json
import os
import sys

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp import transport


class Socket:
    def __init__(self, *, error=None):
        self.sent = []
        self.closed = False
        self.error = error

    async def send(self, value):
        self.sent.append(json.loads(value))

    async def recv(self):
        if len(self.sent) == 1:
            return json.dumps({'type': 'welcome', 'features': {'editor_transport': 'official-cli'}})
        return json.dumps({'id': self.sent[-1]['id'], 'ok': not self.error,
                           'result': {'ok': True}, 'error': self.error})

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize('op', ['documents.list', 'api.call', 'job.submit', 'status'])
async def test_same_version_plugin_backend_cannot_receive_cli_requests(tmp_path, monkeypatch, op):
    from exiaor_eda_mcp import __version__
    socket = Socket()

    async def old_hello():
        return json.dumps({'type': 'welcome', 'version': __version__, 'features': {'bounded_responses': True}})

    async def connect(*args, **kwargs):
        return socket

    socket.recv = old_hello
    monkeypatch.setattr(transport, 'connect', connect)
    with pytest.raises(RuntimeError, match='官方 CLI'):
        await transport.request(Settings(tmp_path, 1234, 'test-token'), op, {'refresh_cli': True})
    assert socket.closed and len(socket.sent) == 1 and socket.sent[0]['type'] == 'hello'


@pytest.mark.asyncio
async def test_control_connections_share_process_identity_and_allow_ui_override(tmp_path, monkeypatch):
    connections = []

    async def connect(*args, **kwargs):
        result = Socket()
        connections.append(result)
        return result

    monkeypatch.setattr(transport, 'connect', connect)
    settings = Settings(tmp_path, 1234, 'test-token')
    await transport.request(settings, 'status')
    await transport.request(settings, 'coordination.status')
    custom = {'id': 'desktop-ui', 'name': 'Desktop operator'}
    await transport.request(settings, 'status', client=custom)
    assert connections[0].sent[0]['client'] == connections[1].sent[0]['client'] == transport.client_identity()
    assert connections[2].sent[0]['client'] == custom
    assert all(connection.closed for connection in connections)


@pytest.mark.asyncio
async def test_frozen_service_autostart_uses_executable_subcommand_and_fresh_environment(tmp_path, monkeypatch):
    from exiaor_eda_mcp import service_launch
    calls = []
    count = 0

    async def connect(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            raise OSError('Not started')
        return Socket()

    async def sleep(_):
        pass

    monkeypatch.setattr(transport, 'connect', connect)
    monkeypatch.setattr(transport.asyncio, 'sleep', sleep)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setenv('EXIAOR_EDA_MCP_DATA_DIR', 'wrong inherited profile')
    monkeypatch.setenv('EXIAOR_EDA_MCP_PORT', '999')
    if os.name == 'nt':
        def launch(command, environment, directory):
            calls.append((command, {'env': environment}))
            return 123
        monkeypatch.setattr(service_launch, '_launch_windows', launch)
    else:
        from types import SimpleNamespace
        def launch(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(pid=123)
        monkeypatch.setattr(service_launch.subprocess, 'Popen', launch)
    await transport.request(Settings(tmp_path, 1234, 'test-token'), 'status')
    assert calls[0][0] == [sys.executable, 'service']
    assert calls[0][1]['env']['PYINSTALLER_RESET_ENVIRONMENT'] == '1'
    assert calls[0][1]['env']['EXIAOR_EDA_MCP_DATA_DIR'] == str(tmp_path)
    assert calls[0][1]['env']['EXIAOR_EDA_MCP_PORT'] == '1234'
    assert os.environ['EXIAOR_EDA_MCP_DATA_DIR'] == 'wrong inherited profile'


@pytest.mark.asyncio
async def test_busy_response_preserves_owner_details_without_retry(tmp_path, monkeypatch):
    socket = Socket(error={'code': 'CoordinationBusy', 'message': 'EDA target busy: Codex A',
                           'details': {'owner': {'id': 'codex-a', 'name': 'Codex A'}}})

    async def connect(*args, **kwargs):
        return socket

    monkeypatch.setattr(transport, 'connect', connect)
    with pytest.raises(transport.RequestError, match='Codex A') as error:
        await transport.request(Settings(tmp_path, 1234, 'test-token'), 'review')
    assert error.value.code == 'CoordinationBusy'
    assert error.value.details['owner']['id'] == 'codex-a'
    assert len(socket.sent) == 2 and socket.closed

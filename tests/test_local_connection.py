import json
import os
from dataclasses import replace

import pytest
from websockets.asyncio.server import serve

from exiaor_eda_mcp import desktop_connection, local_connection, transport
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('USERPROFILE', str(tmp_path / 'user'))
    desktop_connection._RESOLVED.clear()
    directory = tmp_path / 'profile'
    directory.mkdir()
    (directory / 'token').write_text('a' * 43, encoding='utf-8')
    return Settings(directory, 18767, 'a' * 43)


def test_registry_lifecycle_contains_no_secret_and_respects_new_owner(profile):
    path = local_connection.record_path(profile.port)
    with local_connection.published_service(profile, 'first', '0.1.14'):
        assert profile.token not in path.read_text()
        candidates = local_connection.connection_candidates(replace(profile, token='stale'))
        assert candidates[0] == replace(profile, service_id='first')
        value = json.loads(path.read_text())
        value['service_id'] = 'second'
        path.write_text(json.dumps(value))
    assert path.exists()
    with local_connection.published_service(profile, 'third', '0.1.14'):
        assert path.exists()
    assert not path.exists()
    assert local_connection.process_alive(os.getpid())
    assert not local_connection.process_alive(-1)


def test_invalid_registry_does_not_create_credentials(profile):
    path = local_connection.record_path(profile.port)
    path.parent.mkdir(parents=True)
    path.write_text('{bad json')
    missing = replace(profile, directory=profile.directory / 'missing')
    assert local_connection.connection_candidates(missing) == []
    assert not missing.directory.exists()


@pytest.mark.asyncio
async def test_stale_desktop_credentials_recover_and_cache(profile, monkeypatch):
    calls = []
    async def request(settings, operation, parameters, **kwargs):
        calls.append((settings, operation, kwargs))
        if settings.token != profile.token:
            raise transport.AuthenticationError('stale')
        return {'ready': True}
    monkeypatch.setattr(desktop_connection, 'request', request)
    stale = replace(profile, token='stale')
    for _ in range(2):
        assert await desktop_connection.desktop_request(stale, 'dashboard.state') == {'ready': True}
    assert len(calls) == 3
    assert calls[1][2]['autostart'] is False


@pytest.mark.asyncio
async def test_live_service_recovers_rotated_token_and_wrong_profile(profile):
    service = Service(profile)
    async with serve(service.connection, '127.0.0.1', 0) as server:
        port = server.sockets[0].getsockname()[1]
        current = replace(profile, port=port)
        with local_connection.published_service(current, service.instance_id, '0.1.14'):
            wrong = replace(current, directory=profile.directory / 'other', token='wrong')
            result = await desktop_connection.desktop_request(wrong, 'status')
            assert result['pid'] == os.getpid()
            (profile.directory / 'token').write_text('b' * 43)
            result = await desktop_connection.desktop_request(wrong, 'status')
            assert result['pid'] == os.getpid()
            assert service.settings.token == 'b' * 43
            assert service.pairing_window.settings.token == 'b' * 43


@pytest.mark.asyncio
async def test_bad_auth_and_wrong_instance_never_send_operation(profile):
    operations = []
    async def peer(socket):
        hello = json.loads(await socket.recv())
        if hello['token'] != profile.token:
            await socket.close(1008, 'Pairing or protocol mismatch')
            return
        await socket.send(json.dumps({'type': 'welcome', 'service_id': 'real'}))
        async for message in socket:
            operations.append(json.loads(message))
    async with serve(peer, '127.0.0.1', 0) as server:
        current = replace(profile, port=server.sockets[0].getsockname()[1])
        for candidate in [replace(current, token='wrong'), replace(current, service_id='stale')]:
            with pytest.raises(transport.AuthenticationError):
                await transport.request(candidate, 'documents.activate', autostart=False)
    assert operations == []


@pytest.mark.asyncio
async def test_lost_operation_reply_is_never_retried(profile):
    from websockets.exceptions import ConnectionClosed
    operations = []
    async def peer(socket):
        await socket.recv()
        await socket.send(json.dumps({'type': 'welcome'}))
        operations.append(json.loads(await socket.recv()))
        await socket.close(1008, 'Failure after operation')
    async with serve(peer, '127.0.0.1', 0) as server:
        current = replace(profile, port=server.sockets[0].getsockname()[1])
        with pytest.raises(ConnectionClosed):
            await desktop_connection.desktop_request(current, 'documents.activate')
    assert len(operations) == 1

"""Authorization boundaries tested with local profiles, fake device IDs and no uploads."""
import asyncio
import hashlib
import json
import socket
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from websockets.asyncio.client import connect

from exiaor_eda_mcp import cli, config, usage_identity, usage_reporting as usage
from exiaor_eda_mcp.service import Service


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv('EXIAOR_EDA_MCP_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('EXIAOR_EDA_MCP_PORT', '0')
    monkeypatch.setattr(usage_identity, '_seed', lambda _: 'a' * 32)
    monkeypatch.setattr(usage, '_send', lambda _: pytest.fail('unexpected upload'))
    yield config.settings()
    usage_identity.identifiers.cache_clear()


def respond(monkeypatch, profile, action):
    """Drive the real dialog in its local Qt event loop without opening the workbench."""
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtTest import QTest
    from exiaor_eda_mcp.usage_choice import UsageChoice

    initial = []
    execute = UsageChoice.exec

    def show(dialog):
        initial.append((dialog.agree.isChecked(), usage.identity(profile.directory)))

        def choose():
            if action == 'escape':
                QTest.keyClick(dialog, Qt.Key.Key_Escape)
            elif action == 'close':
                dialog.close()
            elif action == 'decline':
                dialog.decline.click()
            else:
                if action == 'uncheck' and dialog.agree.isChecked():
                    dialog.agree.click()
                dialog.confirm.click()

        QTimer.singleShot(0, choose)
        return execute(dialog)

    monkeypatch.setattr(UsageChoice, 'exec', show)
    return initial


@pytest.mark.parametrize('action', ['decline', 'close', 'escape', 'uncheck'])
def test_declined_workbench_exits_before_startup(qapp, profile, monkeypatch, action):
    from exiaor_eda_mcp import desktop, usage_choice

    (profile.directory / 'usage-consent-v1').write_text('b' * 32)
    monkeypatch.setattr(desktop, 'DesktopWindow', lambda *a, **kw: pytest.fail('workbench started'))
    initial = respond(monkeypatch, profile, action)
    assert desktop.run_desktop(profile) == 1
    assert initial == [(True, None)]
    assert not usage.identity(profile.directory)
    assert not (profile.directory / 'usage-consent-v1').exists()
    assert not usage_choice.authorize(profile)
    assert initial[-1] == (False, None)


def test_first_confirmation_is_persisted_only_after_click(qapp, profile, monkeypatch):
    from exiaor_eda_mcp.usage_choice import authorize

    initial = respond(monkeypatch, profile, 'accept')
    assert authorize(profile)
    grant = usage.identity(profile.directory)
    assert grant and authorize(profile)
    assert usage.identity(profile.directory) == grant
    assert initial == [(True, None)]


@pytest.mark.parametrize('command', ['pair', 'build-extension', 'update-status', 'shell-update',
                                     'shell-reload', 'shell-self-test', 'shell-rollback-test'])
def test_plugin_commands_removed(monkeypatch, capsys, command):
    monkeypatch.setattr(sys, 'argv', ['exiaor-eda-mcp', command])
    with pytest.raises(SystemExit) as failure:
        cli.main()
    assert failure.value.code == 2
    assert 'invalid choice' in capsys.readouterr().err


@pytest.mark.parametrize('command', ['serve', 'service', 'doctor', 'restart'])
def test_cli_refuses_unauthorized_service_and_mcp(profile, monkeypatch, capsys, command):
    monkeypatch.setattr(sys, 'argv', ['exiaor-eda-mcp', command])
    with pytest.raises(SystemExit) as failure:
        cli.main()
    assert failure.value.code == 2
    assert '未授权' in capsys.readouterr().err


async def test_mcp_disables_existing_client_even_if_user_reauthorizes(profile, monkeypatch):
    from exiaor_eda_mcp import mcp_server

    started = []
    monkeypatch.setattr(mcp_server.MCPServer, 'run', lambda server: started.append(server))
    with pytest.raises(PermissionError):
        mcp_server.create_server(profile).run()
    usage.consent(profile.directory, True)
    monkeypatch.setattr(sys, 'argv', ['exiaor-eda-mcp', 'serve'])
    cli.main()
    server, = started
    assert await server.list_tools()
    usage.consent(profile.directory, False)
    assert await server.list_tools() == []
    usage.consent(profile.directory, True)
    with pytest.raises(mcp_server.ToolError, match='撤回'):
        await server.call_tool('eda_sessions', {})


async def test_service_refuses_without_listening(profile, monkeypatch):
    from exiaor_eda_mcp import service

    monkeypatch.setattr(service, 'serve', lambda *a, **kw: pytest.fail('opened a listener'))
    backend = Service(profile)
    try:
        with pytest.raises(PermissionError):
            await backend.run()
    finally:
        backend.store.db.close()


async def test_revoke_blocks_new_client_and_operations_then_drains(profile, monkeypatch):
    from exiaor_eda_mcp import rpc_routes_core

    usage.consent(profile.directory, True)
    backend = Service(profile)
    ready = asyncio.Event()
    busy = asyncio.Event()
    stop = rpc_routes_core._stop

    def try_stop(service, params):
        try:
            return stop(service, params)
        except ValueError:
            busy.set()
            raise

    monkeypatch.setattr(rpc_routes_core, '_stop', try_stop)
    monkeypatch.setattr(backend.github, 'schedule', ready.set)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        url = f'ws://127.0.0.1:{listener.getsockname()[1]}/control'
        running = asyncio.create_task(backend.run(listener=listener))
        try:
            await asyncio.wait_for(ready.wait(), 5)
            async with connect(url, proxy=None) as client:
                await client.send(json.dumps({'protocol': 1, 'token': profile.token}))
                welcome = json.loads(await asyncio.wait_for(client.recv(), 2))
                assert welcome['type'] == 'welcome' and welcome['authorized'] is True
                backend.active_operations['in-flight'] = 1
                usage.consent(profile.directory, False)
                with pytest.raises(PermissionError):
                    await backend.dispatch('features.list', {})
                async with connect(url, proxy=None) as blocked:
                    await asyncio.wait_for(blocked.wait_closed(), 2)
                    assert blocked.close_code == 1008
                await asyncio.wait_for(busy.wait(), 4)
                assert not running.done()
                backend.active_operations.clear()
                await asyncio.wait_for(running, 4)
                assert client.close_code is not None
        finally:
            backend.stop_event.set()
            await asyncio.gather(running, return_exceptions=True)
            backend.store.db.close()


def test_one_device_distinguishes_reinstall_and_upgrade(profile, monkeypatch):
    folder = profile.directory
    today = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(usage, 'datetime', SimpleNamespace(now=lambda tz: today))
    runtime = SimpleNamespace(frozen=True, platform='win32')
    monkeypatch.setattr(usage_identity, 'sys', runtime)
    sent = []
    monkeypatch.setattr(usage, '_send', lambda event: sent.append(event) or True)

    def start(location, version):
        install = folder / location
        install.mkdir(exist_ok=True)
        for component in usage.COMPONENTS:
            runtime.executable = str(install / (component + '.exe'))
            usage_identity.identifiers.cache_clear()
            usage._process(folder, component, version, 'active', usage.identity(folder))

    with pytest.raises(ValueError):
        usage_identity.identifiers(folder)
    usage.consent(folder, True)
    grant = usage.identity(folder)
    start('first', '0.3.1')
    start('first', '0.3.1')
    start('second', '0.3.1')
    start('second', '0.3.2')
    start('second', '0.3.2')
    devices = {event['device'] for event in sent}
    assert len(devices) == 1
    device = devices.pop()
    assert usage_identity.display_code(folder) == hashlib.sha256(bytes.fromhex(device)).hexdigest()[:16].upper()
    assert all(value not in json.dumps(sent) for value in (grant, 'a' * 32, folder.name))
    installs = [event for event in sent if event['kind'] == 'install']
    upgrades = [event for event in sent if event['kind'] == 'upgrade']
    assert len(installs) == 2 * len(usage.COMPONENTS)
    assert len(upgrades) == len(usage.COMPONENTS)
    assert len({event['installation'] for event in installs}) == 2
    assert {event['installation'] for event in upgrades} == {installs[-1]['installation']}
    assert {event['previous'] for event in upgrades} == {'0.3.1'}
    assert len({event['event_id'] for event in sent}) == len(sent)

    usage.consent(folder, False)
    assert not usage_identity.display_code(folder)
    usage.consent(folder, True)
    count = len(sent)
    usage._process(folder, 'desktop', '0.3.3', 'active', grant)
    assert len(sent) == count
    start('second', '0.3.2')
    assert {event['event_id'] for event in sent[count:]} <= {event['event_id'] for event in sent[:count]}


def test_revoke_in_update_center_closes_workbench(qapp, profile):
    from PySide6.QtWidgets import QWidget
    from exiaor_eda_mcp.update_center import UpdateCenter

    usage.consent(profile.directory, True)
    owner = QWidget()
    owner.settings = profile
    dialog = UpdateCenter(owner)
    try:
        owner.show()
        dialog.show()
        assert dialog.metrics.isChecked()
        dialog.metrics.click()
        assert not usage.identity(profile.directory)
        assert not dialog.isVisible() and not owner.isVisible()
    finally:
        owner.close()


def test_decline_during_upgrade_signals_failed_handoff(qapp, profile, monkeypatch):
    from exiaor_eda_mcp.usage_choice import authorize

    path = profile.directory / 'handoff.json'
    respond(monkeypatch, profile, 'decline')
    assert not authorize(profile, path)
    receipt = json.loads(path.read_text('utf-8'))
    assert receipt['state'] == 'failed' and '授权' in receipt['error']


async def test_permission_revoked_during_hello_cannot_receive_welcome(profile):
    from unittest.mock import AsyncMock

    usage.consent(profile.directory, True)
    backend = Service(profile)
    grant = usage.identity(profile.directory)
    backend.authorized = lambda: usage.identity(profile.directory) == grant

    async def receive():
        usage.consent(profile.directory, False)
        return json.dumps({'protocol': 1, 'token': profile.token})

    peer = AsyncMock()
    peer.request.path = '/control'
    peer.recv.side_effect = receive
    try:
        await backend.connection(peer)
        peer.send.assert_not_awaited()
        assert peer.close.await_args.args[0] == 1008
    finally:
        backend.store.db.close()


def test_upgrade_uses_running_version_then_closes_on_external_revocation(qapp, profile, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QWidget
    from exiaor_eda_mcp import __version__, transport, usage_choice

    async def status(settings, operation, params, *, autostart):
        assert settings == profile and operation == 'status' and not autostart
        return {'version': '0.2.5', 'sessions': [{'version': '0.2.4'}]}

    sent = []
    monkeypatch.setattr(transport, 'request', status)
    monkeypatch.setattr(usage, '_send', lambda event: sent.append(event) or True)
    respond(monkeypatch, profile, 'accept')
    receipt = profile.directory / 'handoff.json'
    window = usage_choice.authorized_window(lambda *a, **kw: QWidget(), profile, receipt)
    try:
        window.show()
        for component in usage.COMPONENTS:
            usage._process(profile.directory, component, __version__, 'active', usage.identity(profile.directory))
        assert not any(event['kind'] == 'install' for event in sent)
        assert {e['component']: e['previous'] for e in sent if e['kind'] == 'upgrade'} == {
            'backend': '0.2.5', 'desktop': '0.2.5', 'plugin': '0.2.4',
        }
        usage.consent(profile.directory, False)
        assert not (profile.directory / 'usage-upgrade.json').exists()
        for guard in window.findChildren(QTimer):
            guard.timeout.emit()
        assert not window.isVisible()
    finally:
        window.close()


def test_handoff_failure_does_not_activate_or_rewind(profile, monkeypatch):
    sent = []
    usage.consent(profile.directory, True)
    grant = usage.identity(profile.directory)
    monkeypatch.setattr(usage, '_send', lambda event: sent.append(event) or True)
    usage._process(profile.directory, 'desktop', '0.3.2', 'active', grant)
    recorded = (profile.directory / 'usage-desktop.json').read_bytes()
    sent.clear()
    for revision in ('0.3.3', '0.3.1'):
        usage._process(profile.directory, 'desktop', revision, 'failure', grant)
    assert [event['kind'] for event in sent] == ['failure', 'failure']
    assert (profile.directory / 'usage-desktop.json').read_bytes() == recorded

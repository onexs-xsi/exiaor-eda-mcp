"""Verify frozen stdio autostart without a GUI or pre-existing service."""
import asyncio
import json
import os
from pathlib import Path
import socket

from mcp import Client, StdioServerParameters
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.local_connection import process_alive
from exiaor_eda_mcp.transport import request


def visible_windows(pid):
    import ctypes
    import win32gui
    import win32process
    windows = []

    def visit(window, _):
        if win32process.GetWindowThreadProcessId(window)[1] == pid and win32gui.IsWindowVisible(window):
            windows.append(win32gui.GetWindowText(window))
        return True

    ctypes.windll.kernel32.SetLastError(0)
    win32gui.EnumWindows(visit, None)
    return windows


async def verify_stdio_backend_lifetime(bundle, folder):
    profile = folder / 'stdio 生命周期 中文 space'
    profile.mkdir()
    from exiaor_eda_mcp.usage_reporting import consent
    consent(profile, True)
    (profile / 'token').write_text('isolated-bundle-lifetime-check', encoding='utf-8')
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    environment = {**os.environ, 'EXIAOR_CLI_OFFLINE':'1', 'EXIAOR_TELEMETRY':'0', 'EXIAOR_UPDATE_CHECK':'0', 'EXIAOR_EDA_MCP_DATA_DIR': str(profile), 'EXIAOR_EDA_MCP_PORT': str(port),
                   'USERPROFILE': str(profile / 'user'), 'LOCALAPPDATA': str(profile / 'local-appdata'),
                   'PYINSTALLER_RESET_ENVIRONMENT': '1',
                   'PYTHONHOME': str(profile / 'missing-python'), 'PYTHONPATH': str(profile / 'missing-python-path'),
                   'PATH': str(Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'System32')}
    settings = Settings(profile, port, 'isolated-bundle-lifetime-check')
    registry = profile / 'user/.exiaor-eda-mcp/service-instances' / f'{port}.json'
    pid = None
    try:
        parameters = StdioServerParameters(command=str(bundle / 'exiaor-eda-mcp-cli.exe'), args=['serve'], env=environment)
        async with Client(parameters) as client:
            assert 'eda_sessions' in {tool.name for tool in (await client.list_tools()).tools}
            result = await client.call_tool('eda_sessions')
            assert not result.is_error, result
            status = result.structured_content
            pid = status['pid']
            version = status['version']
            assert status['editor'] == {'transport': 'official-cli', 'state': 'offline'}
            assert status['sessions'] == []
            record = json.loads(registry.read_text(encoding='utf-8'))
            assert record['pid'] == pid and record['port'] == port
            assert Path(record['directory']).resolve() == profile.resolve()
            assert visible_windows(pid) == []
        await asyncio.sleep(.2)
        assert process_alive(pid), 'Frozen MCP SDK cleanup killed the autostarted backend'
        status = await request(settings, 'status', autostart=False)
        assert status['pid'] == pid and status['sessions'] == []
        assert visible_windows(pid) == []
        # A second fresh stdio client must discover the existing service.
        async with Client(parameters) as client:
            result = await client.call_tool('eda_sessions')
            assert not result.is_error and result.structured_content['pid'] == pid
        assert process_alive(pid)
        return {'state': 'verified', 'version': version, 'pid': pid, 'port': port,
                'sdk_exit_survived': True, 'fresh_client_reused_backend': True,
                'hidden': True, 'isolated_profile': True, 'eda_sessions': []}
    finally:
        if process_alive(pid):
            await request(settings, 'stop', autostart=False)
            for _ in range(100):
                if not process_alive(pid):
                    break
                await asyncio.sleep(.1)
            assert not process_alive(pid), 'Isolated lifetime backend did not stop'
            assert not registry.exists()

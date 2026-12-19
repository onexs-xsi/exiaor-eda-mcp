"""The first stdio client must not own the persistent service's lifetime."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.local_connection import process_alive, record_path
from exiaor_eda_mcp.transport import request


@pytest.mark.skipif(os.name != 'nt', reason='Windows MCP SDK job lifetime regression')
async def test_service_survives_autostarting_sdk_client_exit(tmp_path, monkeypatch):
    from mcp import Client, StdioServerParameters

    profile = tmp_path / '隔离配置 中文 space'
    profile.mkdir()
    from exiaor_eda_mcp.usage_reporting import consent
    consent(profile, True)
    (profile / 'token').write_text('isolated-lifetime-test', encoding='utf-8')
    monkeypatch.setenv('USERPROFILE', str(tmp_path / 'user'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local-appdata'))
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    settings = Settings(profile, port, 'isolated-lifetime-test')
    environment = {**os.environ, 'EXIAOR_CLI_OFFLINE':'1', 'EXIAOR_TELEMETRY':'0', 'EXIAOR_UPDATE_CHECK':'0', 'EXIAOR_EDA_MCP_DATA_DIR': str(profile), 'EXIAOR_EDA_MCP_PORT': str(port)}
    pid = None
    try:
        async with Client(StdioServerParameters(
            command=sys.executable, args=['-m', 'exiaor_eda_mcp', 'serve'],
            env=environment, cwd=str(Path(__file__).resolve().parents[1]),
        )) as client:
            assert 'eda_sessions' in {tool.name for tool in (await client.list_tools()).tools}
            response = await client.call_tool('eda_sessions')
            assert not response.is_error, response
            status = response.structured_content
            pid = status['pid']
            assert status['sessions'] == []
            assert status['editor'] == {'transport':'official-cli', 'state':'offline'}
            assert process_alive(pid)
            assert record_path(port).exists()
            record = json.loads(record_path(port).read_text(encoding='utf-8'))
            assert record['pid'] == pid and record['port'] == port
            assert Path(record['directory']).resolve() == profile.resolve()
        await asyncio.sleep(.2)
        assert process_alive(pid), 'MCP SDK job cleanup killed the persistent backend'
        status = await request(settings, 'status', autostart=False)
        assert status['pid'] == pid
        assert status['sessions'] == []
    finally:
        if process_alive(pid):
            await request(settings, 'stop', autostart=False)
            for _ in range(100):
                if not process_alive(pid):
                    break
                await asyncio.sleep(.05)
            assert not process_alive(pid)
            assert not record_path(port).exists()

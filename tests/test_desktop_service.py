import asyncio
import json
import socket

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.transport import request


@pytest.mark.asyncio
async def test_control_only_and_closed_plugin_endpoints(tmp_path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    s = Settings(tmp_path, port, 'only-the-local-user-knows-this')
    service = Service(s)
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    serving = asyncio.create_task(service.run())
    await asyncio.sleep(.05)
    try:
        for path in ('/extension', '/pairing', '/shell-maintenance'):
            async with connect(s.url + path, proxy=None) as peer:
                with pytest.raises(ConnectionClosed):
                    await peer.recv()
                assert peer.close_code == 1008
        dashboard = await request(s, 'dashboard.state', client={'id': 'desktop-test', 'name': '桌面用户'})
        assert 'pairing' not in dashboard and dashboard['editor']['transport'] == 'official-cli'
        assert dashboard['sessions'] == [] and dashboard['documents'] == []
        assert s.token not in json.dumps(dashboard)
        assert len([c for c in dashboard['clients'] if c['id'] == 'desktop-test']) == 1
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        service.store.db.close()

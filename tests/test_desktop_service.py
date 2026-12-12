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
async def test_native_control_opens_pairing_and_unauthenticated_discovery_has_no_secret(tmp_path):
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
        opened = await request(s, 'pairing.open', client={'id': 'desktop-test', 'name': '桌面用户'})
        async with connect(s.url + '/pairing', proxy=None) as peer:
            await peer.send(json.dumps({'type': 'discover', 'protocol': 1}))
            discovery = json.loads(await peer.recv())
            assert discovery['pairing_open']
            assert opened['code'] not in repr(discovery) and s.token not in repr(discovery)
        async with connect(s.url + '/pairing', proxy=None) as peer:
            await peer.send(json.dumps({'type': 'pair', 'protocol': 1, 'code': opened['code']}))
            assert json.loads(await peer.recv())['configuration']['token'] == s.token
        async with connect(s.url + '/pairing', proxy=None) as peer:
            await peer.send(json.dumps({'type': 'pair', 'protocol': 1, 'code': opened['code']}))
            assert json.loads(await peer.recv())['type'] == 'pairing_error'
        async with connect(s.url + '/pairing', origin='https://example.org', proxy=None) as peer:
            with pytest.raises(ConnectionClosed):
                await peer.recv()
        dashboard = await request(s, 'dashboard.state', client={'id': 'desktop-test', 'name': '桌面用户'})
        assert not dashboard['pairing']['enabled']
        assert dashboard['sessions'] == [] and dashboard['documents'] == []
        assert s.token not in json.dumps(dashboard)
        assert len([c for c in dashboard['clients'] if c['id'] == 'desktop-test']) == 1
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        service.store.db.close()

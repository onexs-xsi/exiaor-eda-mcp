"""One focused end-to-end check: real MCP stdio -> service -> simulated EDA socket."""
import asyncio
import json
import os
import socket
import sys

from mcp import Client, StdioServerParameters
import pytest
from websockets.asyncio.client import connect

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.transport import request


@pytest.mark.asyncio
async def test_stdio_service_extension(tmp_path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    (tmp_path / 'token').write_text('integration-token', encoding='utf-8')
    s = Settings(tmp_path, port, 'integration-token')
    service = Service(s)
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(.1)
    try:
        async with connect(s.url + '/extension') as extension:
            await extension.send(json.dumps({'type': 'hello', 'protocol': 1, 'token': s.token,
                                             'version': '0.1.13', 'document': {'id': 'example-sch'}}))
            assert json.loads(await extension.recv())['type'] == 'welcome'
            async def respond():
                async for raw in extension:
                    message = json.loads(raw)
                    assert message['parameters']['document_id'] == 'example-sch'
                    if message['action'] == 'api.capabilities':
                        assert message['parameters']['paths'] == ['sch_Drc.check']
                        await extension.send(json.dumps({'type': 'result', 'id': message['id'], 'ok': True,
                            'result': {'runtime_version': '0.1.13', 'methods': [
                                {'path': 'sch_Drc.check', 'available': True, 'implementation': 'native'}]}}))
                        continue
                    await extension.send(json.dumps({'type': 'result', 'id': message['id'], 'ok': True,
                                                     'result': '{"type":"COMPONENT","id":"R1"}||{"positionX":10,"positionY":20}|'}))
            responder = asyncio.create_task(respond())
            try:
                parameters = StdioServerParameters(command=sys.executable, args=['-m', 'exiaor_eda_mcp', 'serve'],
                    env={**os.environ, 'OTOOL_DATA_DIR': str(tmp_path), 'OTOOL_PORT': str(port)})
                async with Client(parameters) as client:
                    tools = await client.list_tools()
                    assert 'schematic_snapshot' in [t.name for t in tools.tools]
                    assert {'schematic_design_review','schematic_review_snapshot','schematic_query','schematic_review_findings'}<={t.name for t in tools.tools}
                    from test_design_review import snapshot as review_snapshot, rules
                    review_snapshot_id=service.store.save('snapshot',review_snapshot())
                    review=await client.call_tool('schematic_review_snapshot',{'snapshot_id':review_snapshot_id,'constraints':rules(5)})
                    assert not review.is_error
                    assert review.structured_content['state']=='needs_attention'
                    assert review.structured_content['freshness']=='stored_snapshot'
                    selected=await client.call_tool('schematic_query',{'snapshot_id':review.structured_content['review_id'],'refs':['U1']})
                    assert not selected.is_error and selected.structured_content['total']==1
                    invalid=await client.call_tool('schematic_review_snapshot',{'snapshot_id':review_snapshot_id,'constraints':{'rails':[{'net':'SUPPLY','voltage':5}]}})
                    assert invalid.is_error  # Source/provenance is part of the actual MCP schema.
                    sessions = await client.call_tool('eda_sessions')
                    assert not sessions.is_error
                    session = next(iter(service.extensions))
                    capabilities = await client.call_tool('eda_api_capabilities', {
                        'session': session, 'document_id': 'example-sch', 'paths': ['sch_Drc.check']})
                    assert not capabilities.is_error
                    assert capabilities.structured_content['methods'][0]['available'] is True
                    assert 'Function presence only' in capabilities.structured_content['scope']
                    snapshot = await client.call_tool('schematic_snapshot', {'session': session, 'document_id': 'example-sch', 'include_semantics': False})
                    assert not snapshot.is_error
                    data = snapshot.structured_content
                    assert data['counts']['COMPONENT'] == 1
                    stored = await request(s, 'artifact', {'id': data['snapshot_id'], 'section': 'component'})
                    assert stored['items'][0]['id'] == 'R1'
                    rejected = await client.call_tool('eda_api_call', {'session': session, 'path': 'sch_PrimitiveComponent.delete', 'args': [['R1']]})
                    assert rejected.is_error
            finally:
                responder.cancel()
                await asyncio.gather(responder, return_exceptions=True)
        assert not service.pending
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        service.store.db.close()

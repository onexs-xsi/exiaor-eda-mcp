"""One focused end-to-end check: real MCP stdio -> service -> simulated official CLI."""
import asyncio
import os
import socket
import sys

from mcp import Client, StdioServerParameters
import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp import cli_host
from exiaor_eda_mcp.transport import request
from cli_frames import pack, unpack


@pytest.mark.asyncio
async def test_stdio_service_cli(tmp_path, monkeypatch):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    (tmp_path / 'token').write_text('integration-token', encoding='utf-8')
    s = Settings(tmp_path, port, 'integration-token')
    doc = dict(id='example-sch', project_id='p', type=1, tab_id='tab')
    monkeypatch.delenv('EXIAOR_CLI_OFFLINE', raising=False)
    monkeypatch.setattr(cli_host, 'adapter_source', lambda: 'fixed')

    class Editor(cli_host.EditorClient):
        version = '4.1.128'

        def __enter__(self):
            return self

        def _close(self, *, abort):
            pass

        def _call(self, name, fields):
            if name == 'session.list':
                return [dict(sessionId='live', renderId=1, origin='user', status='alive', headless=False)]
            assert name == 'invoke' and fields['session'] == 'live'
            if fields['code'] == cli_host._CURRENT:
                return {'document': doc}
            assert fields['code'] == 'fixed'
            args = unpack(fields['args'])
            message = args['request']
            assert message['parameters']['document_id'] == doc['id']
            if message['action'] == 'documents.ready':
                result = {'current': doc}
            elif message['action'] == 'api.capabilities':
                assert message['parameters']['paths'] == ['sch_Drc.check']
                result = {'runtime_version': args['version'], 'methods': [
                    {'path': 'sch_Drc.check', 'available': True, 'implementation': 'native'}]}
            else:
                result = '{"type":"COMPONENT","id":"R1"}||{"positionX":10,"positionY":20}|'
            return pack(id=message['id'], action=message['action'], scope=args['scope'],
                        ok=True, result=result, document=doc)

    monkeypatch.setattr(cli_host, 'EditorClient', Editor)
    service = Service(s)
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(.1)
    try:
        parameters = StdioServerParameters(command=sys.executable, args=['-m', 'exiaor_eda_mcp', 'serve'],
            env={**os.environ, 'EXIAOR_EDA_MCP_DATA_DIR': str(tmp_path), 'EXIAOR_EDA_MCP_PORT': str(port)})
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
            assert sessions.structured_content['editor']['transport'] == 'official-cli'
            session = sessions.structured_content['sessions'][0]['id']
            assert session == 'live'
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
        assert not service.pending
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        service.store.db.close()

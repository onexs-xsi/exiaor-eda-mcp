import json

import pytest

from exiaor_eda_mcp.responses import pack, slice_artifact
from exiaor_eda_mcp.store import Store


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path)
    yield value
    value.db.close()


def test_large_unicode_response_roundtrips_through_literal_nested_chunks(store):
    text = '图纸😀' * 40000
    value = {'a."b[0]': [text], 'state': 'partial', 'job_id': 'job'}
    response = pack(store, value)
    assert response['state'] == 'partial' and response['job_id'] == 'job'
    key = response['artifact_id']
    assert pack(store, value)['artifact_id'] == key
    assert store.db.execute('SELECT count(*) FROM artifacts').fetchone()[0] == 1
    assert len(json.dumps(response).encode()) < 2000
    chunks = []; offset = 0
    while offset is not None:
        page = slice_artifact(store, key, ['a."b[0]', 0], offset, 8192)
        assert len(json.dumps(page, ensure_ascii=False).encode('utf-8')) <= 49152
        chunks.append(page['text']); offset = page['next_offset']
    assert ''.join(chunks) == text
    entries = slice_artifact(store, key, ['a."b[0]'])['items']
    assert entries[0]['inline'] is False and entries[0]['path'] == ['a."b[0]', 0]


def test_small_result_keeps_shape_and_job_acceptance_survives_large_result(store):
    small = {'result': [1, True, None]}
    assert pack(store, small) is small
    result = {'state': 'finished', 'result_state': 'verification_failed', 'requires_attention': True,
              'acceptance': 'needs_review', 'result': {'state': 'verification_failed', 'backup_id': 'backup', 'data': 'x'*100000}}
    packed = pack(store, result)
    assert packed['state'] == 'finished' and packed['requires_attention']
    assert packed['result'] == {'state': 'verification_failed', 'backup_id': 'backup'}
    assert store.get(packed['artifact_id']) == result


def test_growth_metadata_reports_legacy_coverage_and_does_not_delete(store):
    store.db.execute("INSERT INTO artifacts VALUES ('old','legacy','2026-01-01','{}')")
    store.db.commit()
    store.save('snapshot', {'x': '中文' * 50})
    store.save('snapshot', {'x': '中文' * 50})
    result = store.storage_usage()
    assert result['artifacts'] == 3 and result['unindexed_legacy_artifacts'] == 1
    assert result['indexed_artifacts'] == 2 and result['exact_duplicate_payload_bytes'] > 0
    assert result['cas_unique_blobs'] >= 0 and result['event_log_rows'] >= 0
    assert store.get('old') == {}


@pytest.mark.parametrize('path', [[True], [-1], ['a']*21, [{}]])
def test_slice_rejects_ambiguous_paths(store, path):
    key = store.save('data', {'a': []})
    with pytest.raises(ValueError): slice_artifact(store, key, path)


def test_bounded_response_dedup_survives_reopen(tmp_path):
    one = Store(tmp_path); data = {'value': 'x'*100000}
    key = pack(one, data)['artifact_id']; one.db.close()
    two = Store(tmp_path)
    try: assert pack(two, data)['artifact_id'] == key
    finally: two.db.close()


async def test_real_tool_catalog_keeps_short_instructions_and_exposes_guidance(tmp_path):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.mcp_server import create_server, INSTRUCTIONS, DETAILED_INSTRUCTIONS
    server = create_server(Settings(tmp_path, 12345, 'offline'))
    tools = await server.list_tools()
    names = {tool.name for tool in tools}
    assert {'engineering_workflow_submit','engineering_job_steps','artifact_slice','performance_read','storage_usage','exiaor_eda_mcp_guidance','eda_document_close'} <= names
    assert len(INSTRUCTIONS) < 800 and len(DETAILED_INSTRUCTIONS) > 3000
    assert all(INSTRUCTIONS not in (tool.description or '') for tool in tools)
    for topic, text in [('library', 'Footprint dimensions are mm'), ('review', 'missing voltages'),
                        ('coordination', 'leases'), ('workflow', 'No arbitrary API calls')]:
        result = await server.call_tool('exiaor_eda_mcp_guidance', {'topic': topic})
        assert text in json.dumps(result.structured_content)


async def test_component_tool_defaults_to_job_and_retains_opt_in_sync(tmp_path, monkeypatch):
    from exiaor_eda_mcp import mcp_server
    from exiaor_eda_mcp.config import Settings
    calls = []
    async def request(*args, **kwargs):
        calls.append((args[1], args[2], kwargs))
        return {'job_id': 'job'} if args[1] == 'job.submit' else {'created': []}
    monkeypatch.setattr(mcp_server, 'transport_request', request)
    server = mcp_server.create_server(Settings(tmp_path, 12345, 'offline'))
    p = {'session': 's', 'project_id': 'p', 'document_id': 'd',
         'components': [{'uuid': 'device', 'libraryUuid': 'library', 'x': 0, 'y': 0}]}
    result = await server.call_tool('component_place', p)
    assert result.structured_content['job_id'] == 'job'
    assert calls[0][0] == 'job.submit' and calls[0][1]['operation'] == 'component.place'
    await server.call_tool('component_place', {**p, 'as_job': False})
    assert calls[1][0] == 'component.place'


async def test_stdio_returns_artifact_and_literal_slice_without_eda(tmp_path):
    import asyncio, os, socket, sys
    from mcp import Client, StdioServerParameters
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.service import Service
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
    token = 'offline-integration-token'
    (tmp_path/'token').write_text(token)
    service = Service(Settings(tmp_path, port, token))
    text = '源数据😀' * 30000
    key = service.store.save('test', {'source': text})
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(.1)
    try:
        params = StdioServerParameters(command=sys.executable, args=['-m','exiaor_eda_mcp','serve'],
                                       env={**os.environ,'EXIAOR_EDA_MCP_DATA_DIR':str(tmp_path),'EXIAOR_EDA_MCP_PORT':str(port)})
        async with Client(params) as client:
            result = await client.call_tool('artifact_read', {'artifact_id': key})
            # artifact_read retains its existing {data: ...} public wrapper.
            assert not result.is_error and result.structured_content['data']['response_mode'] == 'artifact'
            selected = await client.call_tool('artifact_slice', {'artifact_id': result.structured_content['data']['artifact_id'],
                                                               'path': ['source'], 'limit': 8192})
            assert selected.structured_content['text'] == text[:8192]
            assert selected.structured_content['next_offset'] == 8192
            timings = await client.call_tool('performance_read', {'stage': 'request'})
            assert timings.structured_content['total'] >= 2
            assert not service.extensions
    finally:
        task.cancel(); await asyncio.gather(task, return_exceptions=True)
        service.store.db.close()


async def test_old_backend_is_rejected_before_operation_is_sent(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from exiaor_eda_mcp import transport
    from exiaor_eda_mcp.config import Settings
    socket = AsyncMock()
    socket.recv.return_value = json.dumps({'type': 'welcome', 'protocol': 1})
    monkeypatch.setattr(transport, 'connect', AsyncMock(return_value=socket))
    with pytest.raises(RuntimeError, match='bounded_responses'):
        await transport.request(Settings(tmp_path, 12345, 'test'), 'api.call',
                                {'allow_write': True}, response_budget_bytes=49152, autostart=False)
    assert socket.send.await_count == 1
    assert json.loads(socket.send.await_args.args[0])['type'] == 'hello'
    socket.close.assert_awaited_once()

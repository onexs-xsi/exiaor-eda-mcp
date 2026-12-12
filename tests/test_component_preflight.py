import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from exiaor_eda_mcp.workflows import Workflows
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.mark.asyncio
async def test_missing_library_device_never_reaches_write():
    workflow = Workflows(SimpleNamespace(store=None))
    workflow.api = AsyncMock(return_value=None)
    workflow.backup = AsyncMock()
    with pytest.raises(ValueError, match='does not resolve'):
        await workflow.component_place({'components': [dict(uuid='project-local', libraryUuid='public', x=1, y=2)]})
    assert workflow.api.await_args.args[1:] == ('lib_Device.get', ['project-local', 'public'])
    workflow.backup.assert_not_awaited()


@pytest.mark.asyncio
async def test_uncertain_write_stops_queue_and_saves_diagnostic(tmp_path):
    service = Service(Settings(tmp_path, 12345, 'test-token'))
    socket = SimpleNamespace(send=AsyncMock())
    service.extensions['test'] = {'socket': socket}
    try:
        with pytest.raises(TimeoutError, match='sch_PrimitiveComponent.create'):
            await service.call('test', 'api.call', {'path': 'sch_PrimitiveComponent.create',
                                'args': [{'uuid': 'bad', 'libraryUuid': 'public'}]}, timeout=.01)
        with pytest.raises(RuntimeError, match='Host write still unresolved'):
            await service.call('test', 'api.call', {'path': 'sch_PrimitiveComponent.getAll'})
        assert socket.send.await_count == 1
        row = service.store.db.execute("SELECT id FROM artifacts WHERE kind='host-timeout'").fetchone()
        diagnostic = service.store.get(row[0])
        assert diagnostic['component']['uuid'] == 'bad'
        assert 'native_prompt' not in diagnostic
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_placement_timeout_links_control_trace_and_native_request_without_assuming_dialog(tmp_path):
    service = Service(Settings(tmp_path, 12345, 'test-token'))

    async def send(raw):
        native = json.loads(raw)
        service.progress[native['id']] = {'stage': 'calling_api'}

    socket = SimpleNamespace(send=AsyncMock(side_effect=send))
    service.extensions['test'] = {'socket': socket, 'version': '0.2.53'}
    try:
        with service.telemetry.span('request', 'api.call', request_id='control-request') as control:
            with pytest.raises(TimeoutError, match='pending placement confirmation') as error:
                await service.call('test', 'api.call', {'path': 'sch_PrimitiveComponent.create',
                    'project_id': 'project', 'document_id': 'sheet', 'args': [{'uuid': 'part'}]}, timeout=.01)
        native_id = json.loads(socket.send.await_args.args[0])['id']
        trace_rows = service.telemetry.read(trace_id=control['trace_id'])['items']
        host, = [row for row in trace_rows if row['stage'] == 'host']
        assert host['native_request_id'] == native_id and host['request_id'] == 'control-request'
        assert host['native_stage'] == 'calling_api' and host['state'] == 'failed'
        diagnostic = service.store.get(host['diagnostic_id'])
        assert diagnostic['request_id'] == native_id and diagnostic['control_request_id'] == 'control-request'
        assert diagnostic['trace_id'] == control['trace_id'] and diagnostic['native_prompt'] == 'unobserved'
        assert diagnostic['failure_type'] == 'TimeoutError' and diagnostic['write_uncertain']
        assert native_id in str(error.value) and host['diagnostic_id'] in str(error.value)
        assert service.store.host_blocks()[0]['request_id'] == native_id
        assert socket.send.await_count == 1
    finally:
        service.store.db.close()

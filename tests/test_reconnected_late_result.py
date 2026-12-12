"""Late native results reconcile exact persistent requests after socket replacement."""
import asyncio
import json
import socket

import pytest
from websockets.asyncio.client import connect

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


async def spin(predicate):
    for _ in range(200):
        if predicate(): return
        await asyncio.sleep(.005)
    raise AssertionError('Native socket test condition did not arrive')


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['success', 'failure', 'other_instance', 'other_project', 'other_document',
    'unknown_request', 'missing_ok', 'string_ok', 'numeric_ok', 'no_heartbeat', 'missing_original_instance',
    'heartbeat_other_instance', 'old_netlist_deadline_runtime', 'old_original_runtime', 'missing_original_runtime'])
async def test_reconnected_late_result_requires_exact_persistent_request_and_fresh_native_target(tmp_path, case):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0)); port = probe.getsockname()[1]
    settings = Settings(tmp_path, port, 'test-token')
    service = Service(settings)
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    server = asyncio.create_task(service.run())
    await asyncio.sleep(.1)
    document = {'id': 'sheet', 'project_id': 'project'}
    hello = {'type': 'hello', 'protocol': 1, 'token': settings.token, 'version': '0.1.125',
             'instance_id': 'native-host', 'document': document}
    try:
        async with connect(settings.url + '/extension', proxy=None) as old:
            await old.send(json.dumps(hello)); assert json.loads(await old.recv())['type'] == 'welcome'
            await spin(lambda: len(service.extensions) == 1)
            old_session = next(iter(service.extensions))
            block = {'request_id': 'original-native-request', 'session': old_session,
                     'instance_id': 'native-host', 'project_id': 'project', 'document_id': 'sheet',
                     'path': 'sch_ManufactureData.getNetlistFile', 'runtime_version': '0.1.125', 'write_uncertain': True}
            if case == 'missing_original_instance': block.pop('instance_id')
            if case == 'old_original_runtime': block['runtime_version'] = '0.1.124'
            if case == 'missing_original_runtime': block.pop('runtime_version')
            service.store.host_block(block['request_id'], block)
            service.unsettled_writes[old_session] = block
        await spin(lambda: not service.extensions)
        assert service.store.host_blocks()[0]['request_id'] == block['request_id']
        replacement_hello = {**hello, 'instance_id': 'other' if case == 'other_instance' else 'native-host'}
        if case == 'old_netlist_deadline_runtime': replacement_hello['version'] = '0.1.124'
        async with connect(settings.url + '/extension', proxy=None) as current:
            await current.send(json.dumps(replacement_hello)); assert json.loads(await current.recv())['type'] == 'welcome'
            await spin(lambda: len(service.extensions) == 1)
            new_session = next(iter(service.extensions)); assert new_session != old_session
            other = {**block, 'request_id': 'new-session-request', 'session': new_session, 'path': 'sch_Document.save'}
            service.store.host_block(other['request_id'], other)
            service.unsettled_writes[new_session] = other
            target = {**document}
            if case == 'other_project': target['project_id'] = 'different-project'
            if case == 'other_document': target['id'] = 'different-sheet'
            if case != 'no_heartbeat':
                await current.send(json.dumps({'type': 'heartbeat', 'instance_id': 'different-heartbeat-host' if case == 'heartbeat_other_instance' else replacement_hello['instance_id'],
                                                'document': target}))
                assert json.loads(await current.recv())['type'] == 'heartbeat_ack'
            response = {'type': 'result', 'id': 'unknown' if case == 'unknown_request' else block['request_id'],
                        'ok': case != 'failure', 'result': {'native': 'completed'}, 'error': 'native rejected' if case == 'failure' else None}
            if case == 'missing_ok': response.pop('ok')
            if case == 'string_ok': response['ok'] = 'true'
            if case == 'numeric_ok': response['ok'] = 1
            await current.send(json.dumps(response))
            # Barrier message confirms response processing without assuming a scheduling delay.
            await current.send(json.dumps({'type': 'heartbeat', 'instance_id': replacement_hello['instance_id'], 'document': target}))
            assert json.loads(await current.recv())['type'] == 'heartbeat_ack'
            remaining = {b['request_id'] for b in service.store.host_blocks()}
            assert service.unsettled_writes[new_session]['request_id'] == other['request_id']
            assert other['request_id'] in remaining
            stored = json.loads(service.store.db.execute('SELECT value FROM host_blocks WHERE id=?', (block['request_id'],)).fetchone()[0])
            if case in ('success', 'failure'):
                assert remaining == {other['request_id']}
                assert stored['resolution']['method'] == 'reconnected-late-host-result'
                assert stored['resolution']['ok'] is (case == 'success')
                receipt = service.store.get(stored['resolution']['receipt_id'])
                assert receipt['old_session'] == old_session and receipt['session'] == new_session
                assert receipt['request_id'] == block['request_id'] and receipt['request_replayed'] is False
            else:
                assert remaining == {block['request_id'], other['request_id']}
                assert 'resolution' not in stored
            assert not service.pending, 'No old native request may be replayed'
    finally:
        server.cancel(); await asyncio.gather(server, return_exceptions=True)
        service.store.db.close()

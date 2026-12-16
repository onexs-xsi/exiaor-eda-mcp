"""Fault-injected result transport: durable ACKs without native request replay."""
import asyncio
from contextlib import asynccontextmanager
import json
import socket
import time
from unittest.mock import AsyncMock

import pytest
from websockets.asyncio.client import connect

from exiaor_eda_mcp.config import Settings
from legacy_editor import NATIVE_HEARTBEAT_MAX_AGE, Service
from exiaor_eda_mcp.transport import RequestError, request


DOC = {'id': 'sheet', 'project_id': 'project', 'tab_id': 'sheet@project', 'type': 1}
PARAMS = {'project_id': 'project', 'document_id': 'sheet', 'path': 'sch_Document.save', 'args': []}
HELLO = {'type': 'hello', 'protocol': 1, 'token': 'test-token', 'version': '0.2.1',
         'instance_id': 'native-host', 'document': DOC}


async def spin(predicate):
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(.005)
    raise AssertionError('Transport test condition did not arrive')


@asynccontextmanager
async def backend(tmp_path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    service = Service(Settings(tmp_path, port, 'test-token'))
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(.05)
    try:
        yield service
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        service.store.db.close()


@asynccontextmanager
async def extension(service, **hello_fields):
    before = set(service.extensions)
    async with connect(service.settings.url + '/extension', proxy=None) as ws:
        await ws.send(json.dumps({**HELLO, **hello_fields}))
        welcome = json.loads(await ws.recv())
        assert welcome['features']['result_ack'] == 1
        await spin(lambda: len(set(service.extensions) - before) == 1)
        yield ws, (set(service.extensions) - before).pop()


def result(key, **patch):
    return {'type': 'result', 'id': key, 'receipt_id': 'receipt-' + key,
            'instance_id': 'native-host', 'ok': True, 'result': {'saved': True}, **patch}


async def heartbeat(ws, document=DOC, **fields):
    await ws.send(json.dumps({'type': 'heartbeat', 'instance_id': 'native-host', 'document': document, **fields}))
    assert json.loads(await ws.recv())['type'] == 'heartbeat_ack'


@pytest.mark.asyncio
@pytest.mark.parametrize('as_job', [False, True])
async def test_cleanup_plan_survives_control_disconnect_and_returns_the_original_result(tmp_path, monkeypatch, as_job):
    from exiaor_eda_mcp import jobs, local_cleanup_workflows

    monkeypatch.setattr(jobs, 'CLEANUP_PLAN_INLINE_WAIT', .02)
    entered, release = asyncio.Event(), asyncio.Event()
    invocations = []

    async def planner(workflows, parameters):
        invocations.append(parameters)
        entered.set()
        await release.wait()
        plan = workflows.store.save('marker-cleanup-plan', {'target': DOC, 'unresolved': ['overlap']})
        return {'state': 'blocked', 'plan_id': plan}

    monkeypatch.setattr(local_cleanup_workflows, 'local_cleanup_plan', planner)
    async with backend(tmp_path) as service, extension(service) as (_, session):
        service.activate_target = AsyncMock()
        service.require_schematic = AsyncMock()
        p = {'session': session, 'project_id': DOC['project_id'], 'document_id': DOC['id'],
             'mode': 'markers', 'primitive_ids': ['netport'],
             'anchor_moves': [{'primitive_id': 'netport', 'x': 20, 'y': 10}], 'as_job': as_job}
        try:
            receipt = await request(service.settings, 'schematic.cleanup.plan', p, autostart=False)
            job_id = receipt['job_id']
            assert receipt['result_tool'] == 'engineering_job_status'
            assert receipt['state'] in {'queued', 'running'} and 'plan_id' not in receipt
            if as_job:
                assert receipt['state'] == 'queued'
            await asyncio.wait_for(entered.wait(), 2)
            running = await request(service.settings, 'job.status', {'job_id': job_id}, autostart=False)
            assert running['execution_state'] == 'running'
            active, = service.coordinator.snapshot()['active']
            assert active['project_id'] == DOC['project_id'] and active['document_id'] is None
            task = service.jobs.tasks[job_id]
            release.set()
            await task
            finished = await request(service.settings, 'job.status', {'job_id': job_id}, autostart=False)
            assert finished['execution_state'] == 'finished' and finished['result_state'] == 'blocked'
            assert finished['requires_attention'] and finished['acceptance'] == 'needs_review'
            assert service.store.get(finished['result']['plan_id'])['unresolved'] == ['overlap']
            assert service.store.db.execute('SELECT COUNT(*) FROM operation_receipts').fetchone()[0] == 0
            assert len(invocations) == 1 and invocations[0]['_job_id'] == job_id
            assert service.store.get(finished['input_artifact_id'])['parameters']['anchor_moves'] == p['anchor_moves']
        finally:
            release.set()
            await asyncio.gather(*service.jobs.tasks.values(), return_exceptions=True)


@pytest.mark.asyncio
async def test_semantic_snapshot_status_exposes_original_host_receipt_after_native_deadline(tmp_path, monkeypatch):
    from exiaor_eda_mcp import schematic_snapshot_jobs
    from exiaor_eda_mcp.host_receipts import NativeResultUnconfirmed

    async def capture(workflows, parameters):
        try:
            await workflows.api(parameters, schematic_snapshot_jobs.NATIVE_NETLIST, ['result.enet', 'JLCEDA'], timeout=.05)
        except NativeResultUnconfirmed as error:
            return {'state': 'incomplete', 'native_netlist': {'state': 'awaiting_host', 'request_id': error.request_id},
                    'request_replayed': False}
        raise AssertionError('The original result was released before its native deadline')

    monkeypatch.setattr(schematic_snapshot_jobs, 'run_semantic_snapshot', capture)
    async with backend(tmp_path) as service, extension(service, version='0.2.60') as (ws, session):
        service.activate_target = AsyncMock()
        service.require_schematic = AsyncMock()
        call = {'session': session, 'project_id': DOC['project_id'], 'document_id': DOC['id'],
                'kind': 'sch', 'semantic': True, 'as_job': True}
        submitted = await request(service.settings, 'snapshot', call, autostart=False)
        job_id = submitted['job_id']
        invoked = json.loads(await asyncio.wait_for(ws.recv(), 2))
        assert invoked['parameters']['path'] == schematic_snapshot_jobs.NATIVE_NETLIST
        await service.jobs.tasks[job_id]
        query = {'job_id': job_id}
        pending = await request(service.settings, 'job.status', query, autostart=False)
        assert pending['native_receipt']['state'] == 'awaiting_host'
        assert pending['native_receipt']['request_id'] == invoked['id']
        reply = result(invoked['id'], ok=False, result=None, error={'message': 'Native annotation affected source'})
        for _ in range(2):
            await ws.send(json.dumps(reply))
            assert json.loads(await asyncio.wait_for(ws.recv(), 2))['type'] == 'result_ack'
        retrieved = await request(service.settings, 'job.status', query, autostart=False)
        assert retrieved['result_state'] == 'incomplete' and retrieved['native_receipt']['state'] == 'received'
        assert retrieved['native_receipt']['request_replayed'] is False
        artifact = service.store.get(retrieved['native_receipt']['artifact_id'], kind='host-result')
        assert artifact['snapshot_job_id'] == job_id and artifact['error'] == reply['error']
        assert not service.store.host_blocks()
        assert service.store.db.execute('SELECT COUNT(*) FROM host_requests').fetchone()[0] == 1


@pytest.mark.asyncio
async def test_cleanup_plan_keeps_fast_result_and_validation_error(tmp_path, monkeypatch):
    from exiaor_eda_mcp import local_cleanup_workflows

    async def planner(workflows, parameters):
        if parameters.get('expected_fingerprint') == 'stale':
            raise ValueError('Local cleanup source fingerprint is stale')
        return {'state': 'planned', 'plan_id': workflows.store.save('local-cleanup-plan', {'target': DOC})}

    monkeypatch.setattr(local_cleanup_workflows, 'local_cleanup_plan', planner)
    async with backend(tmp_path) as service, extension(service) as (_, session):
        service.activate_target = AsyncMock()
        service.require_schematic = AsyncMock()
        p = {'session': session, 'project_id': DOC['project_id'], 'document_id': DOC['id'], 'primitive_ids': ['label']}
        result = await request(service.settings, 'schematic.cleanup.plan', p, autostart=False)
        assert result['state'] == 'planned' and result['plan_id']
        assert service.store.job(result['job_id'])['result']['plan_id'] == result['plan_id']
        with pytest.raises(RequestError, match='fingerprint is stale') as error:
            await request(service.settings, 'schematic.cleanup.plan', {**p, 'expected_fingerprint': 'stale'}, autostart=False)
        assert error.value.code == 'ValueError'
        with pytest.raises(RequestError, match='explicit project_id and document_id'):
            await request(service.settings, 'schematic.cleanup.plan', {**p, 'document_id': ''}, autostart=False)
        assert service.store.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 2


@pytest.mark.asyncio
async def test_component_replacement_expiry_is_a_durable_write_barrier(tmp_path):
    modern = {'delivery_protocol': 1, 'pending_results': 0}
    params = {'project_id': DOC['project_id'], 'document_id': DOC['id'],
              'path': 'sch_SourcePrimitiveComponent.replace', 'primitive_id': 'component'}
    async with backend(tmp_path) as service, extension(service, **modern) as (ws, session):
        task = asyncio.create_task(service.call(session, 'schematic.component.replace', params, timeout=.1))
        sent = json.loads(await ws.recv())
        assert sent['action'] == 'schematic.component.replace'
        with pytest.raises(TimeoutError):
            await task
        block, = service.store.host_blocks()
        assert block['request_id'] == sent['id'] and block['write_uncertain']
        with pytest.raises(RuntimeError, match='Host write still unresolved'):
            await service.call(session, 'schematic.component.replace', params)
        await ws.send(json.dumps(result(sent['id'], result={'ok': True, 'value': {'primitiveId': 'replacement'}})))
        assert json.loads(await ws.recv())['type'] == 'result_ack'
        assert not service.store.host_blocks()


@pytest.mark.asyncio
async def test_live_reconnect_retires_only_idle_predecessor_from_the_same_window(tmp_path):
    modern = {'delivery_protocol': 1, 'pending_results': 0}
    async with backend(tmp_path) as service, extension(service, **modern) as (_, old):
        async with extension(service, instance_id='independent-window', **modern) as (_, other):
            async with extension(service, **modern) as (fresh, current):
                assert set(service.extensions) == {old, other, current}
                await heartbeat(fresh, **modern)
                assert set(service.extensions) == {old, other, current}
                service.extensions[old]['last_seen'] = time.time() - NATIVE_HEARTBEAT_MAX_AGE - 1
                service.extensions[other]['last_seen'] = service.extensions[old]['last_seen']
                await heartbeat(fresh, **modern)
                await spin(lambda: set(service.extensions) == {other, current})


@pytest.mark.asyncio
async def test_reconnect_preserves_pending_native_request_until_original_receipt(tmp_path):
    modern = {'delivery_protocol': 1, 'pending_results': 0}
    async with backend(tmp_path) as service, extension(service, **modern) as (first, old):
        call = asyncio.create_task(service.call(old, 'api.call', PARAMS))
        key = json.loads(await first.recv())['id']
        async with extension(service, **modern) as (second, current):
            service.extensions[old]['last_seen'] = time.time() - NATIVE_HEARTBEAT_MAX_AGE - 1
            await heartbeat(second, **modern)
            assert old in service.extensions and not call.done()
            await first.send(json.dumps(result(key)))
            assert json.loads(await first.recv())['type'] == 'result_ack'
            assert await call == {'saved': True}
            service.extensions[old]['last_seen'] = time.time() - NATIVE_HEARTBEAT_MAX_AGE - 1
            await heartbeat(second, **modern)
            await spin(lambda: set(service.extensions) == {current})
            assert not service.store.host_blocks()


@pytest.mark.asyncio
async def test_reconnect_does_not_retire_a_predecessor_reporting_unacknowledged_results(tmp_path):
    modern = {'delivery_protocol': 1, 'pending_results': 0}
    async with backend(tmp_path) as service, extension(service, delivery_protocol=1, pending_results=1) as (first, old):
        async with extension(service, **modern) as (second, current):
            service.extensions[old]['last_seen'] = time.time() - NATIVE_HEARTBEAT_MAX_AGE - 1
            await heartbeat(second, **modern)
            assert old in service.extensions
            await heartbeat(first, **modern)
            service.extensions[old]['last_seen'] = time.time() - NATIVE_HEARTBEAT_MAX_AGE - 1
            await heartbeat(second, **modern)
            await spin(lambda: set(service.extensions) == {current})


@pytest.mark.asyncio
async def test_reconnect_keeps_predecessor_with_an_unsettled_write_and_its_durable_record(tmp_path):
    modern = {'delivery_protocol': 1, 'pending_results': 0}
    async with backend(tmp_path) as service, extension(service, **modern) as (first, old):
        call = asyncio.create_task(service.call(old, 'api.call', PARAMS, timeout=.1))
        key = json.loads(await first.recv())['id']
        with pytest.raises(TimeoutError):
            await call
        assert service.unsettled_writes[old]['request_id'] == key
        service.extensions[old]['last_seen'] = time.time() - NATIVE_HEARTBEAT_MAX_AGE - 1
        async with extension(service, **modern) as (second, current):
            await heartbeat(second, **modern)
            assert set(service.extensions) == {old, current}
            assert service.store.host_blocks()[0]['request_id'] == key


@pytest.mark.asyncio
@pytest.mark.parametrize('reply', [
    {'document': ['unreadable target']},
    {'document': DOC, 'canvas': {'state': 'ready'}, 'persistence': {'state': 'non_folder'}},
    {'document': DOC, 'canvas': {'state': 'ready'}, 'persistence': {'state': 'non_folder'},
     'overlaps': {'state': 'clear', 'checked': 3, 'count': 0, 'unchecked': 1}}
])
async def test_schematic_native_rejects_unreadable_or_inconsistent_host_results(tmp_path, reply):
    service = Service(Settings(tmp_path, 18768, 'test-token'))

    async def native(session, action, target):
        assert (session, action, target) == ('host', 'schematic.native',
                                             {'project_id': 'project', 'document_id': 'sheet', 'mode': 'review'})
        return reply

    service.call = native
    try:
        with pytest.raises(ValueError, match='Native schematic'):
            await service.workflows.schematic_native({'session': 'host', 'project_id': 'project', 'document_id': 'sheet'})
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_durable_ack_duplicate_and_conflicting_result(tmp_path):
    async with backend(tmp_path) as service, extension(service) as (ws, sid):
        call = asyncio.create_task(service.call(sid, 'api.call', PARAMS))
        execution = json.loads(await ws.recv())
        key = execution['id']
        assert service.host_receipts.get(key)['path'] == 'sch_Document.save'
        envelope = result(key)
        await ws.send(json.dumps(envelope))
        ack = json.loads(await ws.recv())
        assert ack['type'] == 'result_ack' and ack['receipt_id'] == envelope['receipt_id']
        assert await call == {'saved': True}
        stored = service.host_receipts.get(key)['receipt']
        assert service.store.get(stored['artifact_id'])['result'] == {'saved': True}
        await ws.send(json.dumps(envelope))
        assert json.loads(await ws.recv()) == ack
        await ws.send(json.dumps({**envelope, 'result': {'saved': False}}))
        await heartbeat(ws)  # No ACK for the conflicting result.
        assert service.host_receipts.get(key)['receipt'] == stored
        assert service.store.db.execute("SELECT count(*) FROM artifacts WHERE kind='host-result'").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_connection_loss_delivers_only_original_result_after_native_heartbeat(tmp_path):
    async with backend(tmp_path) as service:
        async with extension(service) as (ws, sid):
            call = asyncio.create_task(service.call(sid, 'api.call', PARAMS))
            key = json.loads(await ws.recv())['id']
            await ws.close()
            with pytest.raises(TimeoutError):
                await call
        await spin(lambda: not service.extensions)
        assert service.store.host_blocks()[0]['request_id'] == key
        async with extension(service) as (ws, new_sid):
            assert sid != new_sid
            await ws.send(json.dumps(result(key)))
            await heartbeat(ws)  # First result cannot be accepted from hello alone.
            assert service.store.host_blocks()
            await ws.send(json.dumps(result(key)))
            assert json.loads(await ws.recv())['type'] == 'result_ack'
            assert service.store.host_blocks() == []
            assert not service.pending
            await heartbeat(ws)  # There is no repeated execute frame.
            stored = service.host_receipts.get(key)['receipt']
            assert service.store.get(stored['artifact_id'])['request_replayed'] is False


@pytest.mark.asyncio
async def test_crash_before_timeout_journal_and_lost_ack_survive_backend_restart(tmp_path):
    settings = Settings(tmp_path, 18768, 'test-token')
    crashed = Service(settings)
    key = 'pre-crash-native-write'
    crashed.host_receipts.dispatched(key, {'request_id': key, 'session': 'old-session',
        'instance_id': 'native-host', 'project_id': 'project', 'document_id': 'sheet',
        'path': 'sch_Document.save', 'runtime_version': '0.2.1', 'write_uncertain': True})
    assert not crashed.store.host_blocks()  # Simulate exit before the exception handler.
    crashed.store.db.close()
    async with backend(tmp_path) as service, extension(service) as (ws, _):
        assert service.store.host_blocks()[0]['stage'] == 'backend_interrupted'
        await heartbeat(ws)
        await ws.send(json.dumps(result(key)))
        first_ack = json.loads(await ws.recv())
        stored = service.host_receipts.get(key)['receipt']
        assert not service.store.host_blocks()
    async with backend(tmp_path) as service, extension(service) as (ws, _):
        # The initial ACK was lost to the runtime. A second process can prove
        # exactly the same receipt from storage, without executing anything.
        await ws.send(json.dumps(result(key)))
        assert json.loads(await ws.recv()) == first_ack
        assert service.host_receipts.get(key)['receipt'] == stored
        assert not service.store.host_blocks() and not service.pending


@pytest.mark.parametrize('case', ['unknown', 'instance', 'missing_ok', 'numeric_ok', 'no_heartbeat', 'project', 'document'])
def test_receipt_requires_known_request_instance_and_native_target(tmp_path, case):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    try:
        service.host_receipts.dispatched('known', {'request_id': 'known', 'session': 'old',
            'instance_id': 'native-host', 'project_id': 'project', 'document_id': 'sheet',
            'write_uncertain': True})
        message = result('unknown' if case == 'unknown' else 'known')
        peer = {'instance_id': 'native-host', 'document': dict(DOC), 'native_document_heartbeat': time.time()}
        if case == 'instance': message['instance_id'] = 'other-host'
        if case == 'missing_ok': message.pop('ok')
        if case == 'numeric_ok': message['ok'] = 1
        if case == 'no_heartbeat': peer.pop('native_document_heartbeat')
        if case == 'project': peer['document']['project_id'] = 'other'
        if case == 'document': peer['document']['id'] = 'other'
        assert service.host_receipts.accept('new', peer, message) is None
        assert 'receipt' not in service.host_receipts.get('known')
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_cached_active_document_still_checks_native_readiness(tmp_path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    service.extensions['host'] = {'document': DOC, 'version': '0.2.1'}
    calls = []
    async def native(session, action, parameters, **kwargs):
        calls.append((action, parameters))
        return {'current': DOC, 'readiness': {'project_state': 'ready', 'document_state': 'ready'}}
    service.call = native
    try:
        assert await service.activate_target('host', 'project', 'sheet') == DOC
        assert calls == [('documents.ready', {'project_id': 'project', 'document_id': 'sheet'})]
    finally:
        service.store.db.close()

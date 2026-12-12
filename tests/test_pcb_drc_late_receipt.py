"""Exercise the PCB DRC job and durable host receipts over isolated sockets."""
import asyncio
import json

import pytest

from exiaor_eda_mcp.transport import request
from test_result_delivery import backend, extension, heartbeat, result


PCB = {'id': 'test-pcb', 'project_id': 'test-project', 'tab_id': 'test-pcb@tab', 'type': 3}
NATIVE_DOC = {'uuid': PCB['id'], 'parentProjectUuid': PCB['project_id'], 'tabId': PCB['tab_id'], 'documentType': 3}
DRC = [
    {'name': 'Clearance', 'count': 1, 'list': [
        {'errorType': 'Clearance Error', 'objs': ['pad-a', 'pad-b'], 'explanation': 'clearance'}]},
    {'name': 'Connection', 'count': 1, 'list': [
        {'errorType': 'Connection Error', 'objs': ['pad-a'], 'explanation': 'connection'}]},
]


def source(x):
    return (
        '{"type":"DOCHEAD"}||' + json.dumps({'uuid': PCB['id'], 'docType': 'PCB'}) + '|\n'
        '{"type":"TEXT","id":"t"}||' + json.dumps({'x': x, 'value': 'fixture'}) + '|'
    )


async def receive(ws):
    return json.loads(await asyncio.wait_for(ws.recv(), 3))


async def native_call(ws, path=None, *, action='api.call'):
    envelope = await receive(ws)
    assert envelope['type'] == 'execute' and envelope['action'] == action
    parameters = envelope['parameters']
    assert parameters['document_id'] == PCB['id'] and parameters['project_id'] == PCB['project_id']
    if path:
        assert parameters['path'] == path
    return envelope


async def send_result(ws, envelope):
    await ws.send(json.dumps(envelope))
    ack = await receive(ws)
    assert ack['type'] == 'result_ack'
    assert (ack['id'], ack['receipt_id']) == (envelope['id'], envelope['receipt_id'])
    return ack


async def answer(ws, value, path=None, *, action='api.call'):
    call = await native_call(ws, path, action=action)
    await send_result(ws, result(call['id'], result=value))


async def start_job(service, session, ws, *, implicit_project=False):
    target = {'session': session, 'document_id': PCB['id'], 'kind': 'pcb'}
    if not implicit_project:
        target['project_id'] = PCB['project_id']
    queued = await request(service.settings, 'job.submit', {
        'operation': 'pcb.drc', 'parameters': target,
    }, autostart=False)
    assert queued['state'] == 'queued'
    await answer(ws, {'current': PCB}, action='documents.ready')
    await answer(ws, source(10), 'sys_FileManager.getDocumentSource')
    await answer(ws, '4.1.126', 'sys_Environment.getEditorCurrentVersion')
    check = await native_call(ws, 'pcb_Drc.check')
    assert check['parameters']['args'] == [False, False, True]
    return queued['job_id'], check


def fast_native_wait(service, *, late):
    call = service.call
    seen = []

    async def call_with_short_wait(session, action, args, timeout=40):
        if args.get('path') == 'pcb_Drc.check':
            seen.append(timeout)
            timeout = .08 if late else 2
        return await call(session, action, args, timeout=timeout)

    service.call = call_with_short_wait
    return seen


async def job_status(service, job_id):
    return await request(service.settings, 'job.status', {'job_id': job_id}, autostart=False)


async def wait_result(service, job_id, states):
    async with asyncio.timeout(3):
        while True:
            status = await job_status(service, job_id)
            if status['execution_state'] == 'finished' and status['result_state'] in states:
                return status
            await asyncio.sleep(.01)


async def verify_source(ws, x=10):
    await answer(ws, NATIVE_DOC, 'dmt_SelectControl.getCurrentDocumentInfo')
    await answer(ws, source(x), 'sys_FileManager.getDocumentSource')
    await answer(ws, NATIVE_DOC, 'dmt_SelectControl.getCurrentDocumentInfo')


@pytest.mark.asyncio
async def test_standalone_pcb_drc_has_a_dedicated_wait_budget(tmp_path):
    async with backend(tmp_path) as service, extension(service, document=PCB) as (ws, session):
        waits = fast_native_wait(service, late=False)
        job_id, check = await start_job(service, session, ws)
        await send_result(ws, result(check['id'], result=DRC))
        await answer(ws, source(10), 'sys_FileManager.getDocumentSource')
        status = await wait_result(service, job_id, {'violations_found'})
        assert waits == [90] and status['result']['total_count'] == 2
        assert 'late_receipt' not in status['result']


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['duplicate', 'changed_source', 'switched_target'])
async def test_late_pcb_drc_reuses_only_original_receipt_with_a_current_fingerprint(tmp_path, case):
    async with backend(tmp_path) as service, extension(service, document=PCB) as (ws, session):
        waits = fast_native_wait(service, late=True)
        job_id, check = await start_job(service, session, ws, implicit_project=(case == 'switched_target'))
        request_id = check['id']
        initial = (await wait_result(service, job_id, {'incomplete'}))['result']
        assert initial['late_receipt'] == {'state': 'pending', 'request_id': request_id}
        assert len(service.store.host_blocks()) == 1
        if case == 'switched_target':
            await heartbeat(ws, document={**PCB, 'id': 'other-pcb', 'type': 3})
        envelope = result(request_id, result=DRC)
        await send_result(ws, envelope)
        assert not service.store.host_blocks()
        if case == 'switched_target':
            await heartbeat(ws, document=PCB)
            before_retry = await job_status(service, job_id)
            assert before_retry['result']['artifact_id'] == initial['artifact_id']
        identity = await native_call(ws, 'dmt_SelectControl.getCurrentDocumentInfo')
        if case == 'duplicate':
            await send_result(ws, envelope)
        await send_result(ws, result(identity['id'], result=NATIVE_DOC))
        await answer(ws, source(20 if case == 'changed_source' else 10), 'sys_FileManager.getDocumentSource')
        await answer(ws, NATIVE_DOC, 'dmt_SelectControl.getCurrentDocumentInfo')
        if case == 'changed_source':
            async with asyncio.timeout(3):
                while (await job_status(service, job_id))['result']['late_receipt']['state'] == 'pending':
                    await asyncio.sleep(.01)
            recovered = (await job_status(service, job_id))['result']
            assert recovered['state'] == 'incomplete'
            assert recovered['late_receipt']['state'] == 'source_changed'
            assert recovered['before_fingerprint'] != recovered['after_fingerprint']
            assert not recovered['current_state_verified'] and recovered['total_count'] is None
        else:
            recovered = (await wait_result(service, job_id, {'violations_found'}))['result']
            assert recovered['late_receipt']['state'] == 'recovered'
            assert recovered['current_state_verified'] and recovered['details_complete']
            assert recovered['before_fingerprint'] == recovered['after_fingerprint']
            assert recovered['by_type'] == {'Clearance Error': 1, 'Connection Error': 1}
        provenance = recovered['late_receipt']
        assert provenance['request_id'] == request_id and provenance['receipt_id'] == envelope['receipt_id']
        assert provenance['initial_artifact_id'] == initial['artifact_id']
        assert service.store.get(provenance['host_result_artifact_id'])['result'] == DRC
        await send_result(ws, envelope)
        await heartbeat(ws, document=PCB)
        assert (await job_status(service, job_id))['result']['artifact_id'] == recovered['artifact_id']
        assert service.store.db.execute("SELECT count(*) FROM artifacts WHERE kind='pcb-drc'").fetchone()[0] == 2
        assert waits == [90]


@pytest.mark.asyncio
async def test_receipt_arriving_before_timeout_job_finalizes_is_adopted(tmp_path):
    async with backend(tmp_path) as service, extension(service, document=PCB) as (ws, session):
        fast_native_wait(service, late=True)
        waiting, finish = asyncio.Event(), asyncio.Event()
        pcb_drc = service.workflows.pcb_drc

        async def finish_after_ack(parameters):
            report = await pcb_drc(parameters)
            waiting.set()
            await finish.wait()
            return report

        service.workflows.pcb_drc = finish_after_ack
        try:
            job_id, check = await start_job(service, session, ws)
            await asyncio.wait_for(waiting.wait(), 3)
            await send_result(ws, result(check['id'], result=DRC))
            assert service.store.job(job_id)['state'] == 'running'
            assert not service.drc_receipt_tasks
        finally:
            finish.set()
        await verify_source(ws)
        recovered = await wait_result(service, job_id, {'violations_found'})
        assert recovered['result']['late_receipt']['request_id'] == check['id']


@pytest.mark.asyncio
async def test_persisted_late_receipt_can_be_verified_after_backend_restart(tmp_path):
    async with backend(tmp_path) as service, extension(service, document=PCB) as (ws, session):
        fast_native_wait(service, late=True)
        job_id, check = await start_job(service, session, ws)
        initial = await wait_result(service, job_id, {'incomplete'})
        await heartbeat(ws, document={**PCB, 'id': 'other-pcb'})
        await send_result(ws, result(check['id'], result=DRC))
        assert not service.drc_receipt_tasks and not service.store.host_blocks()

    async with backend(tmp_path) as restarted, extension(restarted, document=PCB) as (ws, replacement):
        assert replacement != session
        await heartbeat(ws, document=PCB)
        status = await job_status(restarted, job_id)
        assert status['result']['artifact_id'] == initial['result']['artifact_id']
        await verify_source(ws)
        recovered = await wait_result(restarted, job_id, {'violations_found'})
        assert recovered['result']['late_receipt']['request_id'] == check['id']
        assert recovered['result']['before_fingerprint'] == recovered['result']['after_fingerprint']

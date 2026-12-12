import asyncio
import json

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.jobs import Jobs
from exiaor_eda_mcp.service import Service
from test_coordination import A, B, spin_until

P = {'session': 'host', 'project_id': 'project', 'document_id': 'sheet'}


@pytest.fixture
def service(tmp_path):
    service = Service(Settings(tmp_path, 18769, 'isolated-test-token'))
    service.extensions['host'] = {'document': {'id': 'sheet', 'project_id': 'project'}, 'version': '0.1.42'}
    async def activate(*args, **kwargs): return service.extensions['host']['document']
    service.activate_target = activate
    yield service
    service.store.db.close()


def sequence(*steps):
    return {**P, 'steps': list(steps)}


@pytest.mark.parametrize('missing',[None,'passed','source_verified','native_component_types_verified','native_coverage_verified'])
async def test_network_marker_sequence_requires_complete_native_expression_audit(service,missing):
    actual=service._dispatch;calls=[]
    audit={k:True for k in ['passed','source_verified','native_component_types_verified','native_coverage_verified']}
    if missing:audit.pop(missing)
    async def dispatch(operation,p):
        if operation=='workflow.run':return await actual(operation,p)
        calls.append(operation)
        if operation=='netlabel.place':return {'state':'completed','network_expression_audit':audit}
        return {'fingerprint':'a'*64}
    service._dispatch=dispatch
    key=service.jobs.submit('workflow.run',sequence({'id':'ports','operation':'netlabel.place','parameters':{'placements':[]}},
        {'id':'later','operation':'snapshot'}),client=A)['job_id']
    await service.jobs.tasks[key]
    assert service.jobs.status(key)['result_state']==('completed' if missing is None else 'needs_review')
    assert calls==(['netlabel.place','snapshot'] if missing is None else ['netlabel.place'])


@pytest.mark.parametrize('state',['patched','reconciled','unchanged'])
async def test_text_patch_job_persists_before_completion_and_never_replays(service,state):
    actual=service._dispatch;entered=asyncio.Event();release=asyncio.Event();writes=[]
    async def dispatch(operation,p):
        if operation=='workflow.run':return await actual(operation,p)
        if operation=='snapshot':return {'fingerprint':'a'*64}
        assert operation=='document.text_patch' and p['expected_fingerprint']=='a'*64
        assert all(p[k]==v for k,v in P.items()) and p['_job_id']
        writes.append(operation);entered.set();await release.wait()
        return {'state':state,'current_state_verified':True,'requires_save_reopen':True}
    service._dispatch=dispatch
    submitted=service.jobs.submit('workflow.run',sequence(
        {'id':'before','operation':'snapshot'},
        {'id':'patch','operation':'document.text_patch','parameters':{'expected_fingerprint':{'$step':'before','field':'fingerprint'},'updates':[{'primitive_id':'note','content':'new'}]}}),client=A)
    key=submitted['job_id'];await entered.wait()
    assert service.store.job(key)['state']=='running' and writes==['document.text_patch']
    assert service.store.job_steps(key)['items'][1]['state']=='running'
    release.set();await service.jobs.tasks[key]
    result=service.jobs.status(key)
    assert result['result_state']=='completed' and writes==['document.text_patch']
    assert service.store.get(result['steps'][1]['result_artifact_id'])['state']==state


@pytest.mark.parametrize('result',[
    {'state':'partial','current_state_verified':False},
    {'state':'patched','current_state_verified':False},
    {'state':'patched'},
    {'state':'patched','current_state_verified':True,'error':'independent proof failed'},
])
async def test_unverified_text_patch_stops_sequence_without_later_operations(service,result):
    actual=service._dispatch;calls=[]
    async def dispatch(operation,p):
        if operation=='workflow.run':return await actual(operation,p)
        calls.append(operation);return result
    service._dispatch=dispatch
    key=service.jobs.submit('workflow.run',sequence(
        {'id':'patch','operation':'document.text_patch','parameters':{'expected_fingerprint':'a'*64}},
        {'id':'later','operation':'snapshot'}),client=A)['job_id']
    await service.jobs.tasks[key]
    assert service.jobs.status(key)['result_state']=='needs_review'
    assert calls==['document.text_patch']


async def test_sequence_references_persist_and_stop_after_partial(service):
    actual = service._dispatch
    calls = []
    async def dispatch(op, p):
        if op == 'workflow.run': return await actual(op, p)
        calls.append(op)
        if op == 'circuit.plan': return {'state': 'planned', 'plan_id': 'saved-plan'}
        assert p['plan_id'] == 'saved-plan' and all(p[k] == v for k, v in P.items())
        return {'state': 'partial', 'created': ['one-primitive'], 'error': 'Read-back mismatch'}
    service._dispatch = dispatch
    key = service.jobs.submit('workflow.run', sequence(
        {'id': 'plan', 'operation': 'circuit.plan'},
        {'id': 'place', 'operation': 'circuit.apply', 'parameters': {'plan_id': {'$step': 'plan', 'field': 'plan_id'}}},
        {'id': 'verify', 'operation': 'circuit.verify'}), client=A)['job_id']
    await service.jobs.tasks[key]
    status = service.jobs.status(key)
    assert calls == ['circuit.plan', 'circuit.apply']
    assert status['result_state'] == 'needs_review' and status['requires_attention']
    assert [x['state'] for x in status['steps']] == ['completed', 'needs_review', 'pending']
    result = service.store.get(status['steps'][1]['result_artifact_id'])
    assert result['created'] == ['one-primitive']
    assert service.store.get(status['input_artifact_id'])['parameters']['steps'][1]['parameters']['plan_id']['$step'] == 'plan'
    assert service.telemetry.read(job_id=key)['total'] >= 5


@pytest.mark.parametrize('step', [
    {'id': 'x', 'operation': 'api.call', 'parameters': {'path': 'sch_Document.save'}},
    {'id': 'x', 'operation': 'component.place', 'parameters': {'document_id': 'other'}},
    {'id': 'x', 'operation': 'component.place', 'parameters': {'_client': B}},
    {'id': 'x', 'operation': 'circuit.apply', 'parameters': {'plan_id': {'$step': 'future', 'field': 'plan_id'}}},
    {'id': 'x', 'operation': 'library.apply'},
    {'id': 'x', 'operation': 'workflow.run'},
])
def test_invalid_sequence_is_rejected_before_job_or_artifact(service, step):
    with pytest.raises(ValueError): service.jobs.submit('workflow.run', sequence(step), client=A)
    assert not service.jobs.tasks
    assert service.store.db.execute('SELECT count(*) FROM artifacts').fetchone()[0] == 0


async def test_sequence_owns_host_until_last_step_and_cancellation_does_not_replay(service):
    actual = service._dispatch
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def dispatch(op, p):
        if op == 'workflow.run': return await actual(op, p)
        calls.append(op)
        if op == 'circuit.plan': return {'state': 'planned', 'plan_id': 'p'}
        entered.set(); await release.wait()
        service.jobs.checkpoint(p['_job_id'])
        return {'state': 'parts_ready'}
    service._dispatch = dispatch
    p = sequence({'id': 'plan', 'operation': 'circuit.plan'}, {'id': 'place', 'operation': 'circuit.apply'})
    key = service.jobs.submit('workflow.run', p, client=A)['job_id']
    task = service.jobs.tasks[key]
    await entered.wait()
    later = asyncio.create_task(service.dispatch('component.place', {**P, '_client': B}))
    await spin_until(lambda: bool(service.coordinator.snapshot()['queued']))
    assert calls == ['circuit.plan', 'circuit.apply']
    later.cancel(); await asyncio.gather(later, return_exceptions=True)
    with pytest.raises(ValueError, match='owner'): service.jobs.cancel(key, client=B)
    service.jobs.cancel(key, client=A)
    release.set(); await task
    assert service.jobs.status(key)['state'] == 'cancelled'
    assert [x['state'] for x in service.store.job_steps(key)['items']] == ['completed', 'cancelled']
    assert not service.active_operations
    assert len(calls) == 2


def test_restart_preserves_input_completed_receipts_and_interrupts_running_step(service):
    service.store.job('old', {'id': 'old', 'state': 'running', 'owner': A, 'input_artifact_id': 'input'})
    service.store.job_step('old', 0, {'id': 'one', 'state': 'completed', 'result_artifact_id': 'receipt'})
    service.store.job_step('old', 1, {'id': 'two', 'state': 'running'})
    Jobs(service)
    assert service.store.job('old')['state'] == 'interrupted'
    assert service.store.job('old')['input_artifact_id'] == 'input'
    assert [s['state'] for s in service.store.job_steps('old')['items']] == ['completed', 'interrupted']
    assert not service.jobs.tasks


async def test_request_timings_record_size_not_sensitive_payload(service):
    class Socket:
        sent = None
        async def send(self, raw): self.sent = json.loads(raw)
    socket = Socket()
    async def dispatch(op, p): return {'native_source': '秘密' * 100000}
    service._dispatch = dispatch
    await service.control_reply(socket, {'id': 'req-1', 'operation': 'test', 'parameters': {'private': 'never-in-trace'}, 'response_budget_bytes': 49152}, A)
    assert socket.sent['ok']
    assert socket.sent['result']['response_mode'] == 'artifact'
    trace = service.telemetry.read(stage='request')['items'][0]
    assert trace['request_id'] == 'req-1' and trace['response_bytes'] < 2000
    rows = service.store.db.execute('SELECT value FROM timings').fetchall()
    assert not any('秘密' in row[0] or 'never-in-trace' in row[0] for row in rows)
    assert {'request','operation','response_pack','encode'} <= {r['stage'] for r in service.telemetry.read()['items']}


async def test_failed_request_is_persisted_with_failed_state(service):
    class Socket:
        async def send(self, raw): self.response = json.loads(raw)
    socket = Socket()
    await service.control_reply(socket, {'id': 'bad', 'operation': 'status', 'parameters': {'_job_id': 'forged'}}, A)
    assert socket.response['ok'] is False
    assert service.telemetry.read(stage='request')['items'][0]['state'] == 'failed'


async def test_component_job_records_ids_backup_progress_and_phase_durations(service):
    from test_component_placement_flags import setup, descriptor
    workflow, native = setup({'addIntoPcb': True})
    workflow.service, workflow.store = service, service.store
    service.workflows = workflow
    key = service.jobs.submit('component.place', {**P, 'components': [descriptor(), descriptor(x=30)]}, client=A)['job_id']
    await service.jobs.tasks[key]
    saved = service.jobs.status(key)
    assert saved['result_state'] == 'completed'
    assert saved['created_ids'] == ['created-1', 'created-2']
    assert saved['backup']['backup_id'] == 'isolated-backup'
    assert saved['progress']['completed_components'] == 2
    phases = service.telemetry.read(job_id=key, stage='phase')['items']
    assert {row['operation'] for row in phases} == {'preflight', 'place', 'verify'}
    assert all(row['state'] == 'completed' and row['elapsed_ms'] >= 0 for row in phases)

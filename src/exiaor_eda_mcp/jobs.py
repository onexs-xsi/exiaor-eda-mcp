"""Persistent, bounded engineering jobs; cancellation occurs between host operations."""
import asyncio
import time
import os
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from .coordination import normalize_client
from .rpc_routes import core_job_operations
from .store import now


# Leave time for encoding and sending the reply within the 55-second control deadline.
CLEANUP_PLAN_INLINE_WAIT = 40


class JobCancelled(Exception):
    pass


class Jobs:
    # Derived declaratively from core RpcRoute(job_capable=True) registrations.
    ALLOWED = core_job_operations()

    def __init__(self, service):
        self.service = service
        self.allowed = set(self.ALLOWED)
        self.tasks = {}
        self.cancelled = set()
        self.phases = {}
        rows = service.store.db.execute("SELECT id,value FROM jobs WHERE state IN ('queued','running','cancelling')").fetchall()
        import json
        for key, text in rows:
            value = json.loads(text)
            message = ('后台重启，已完成的布线轮次仍可查看。' if value.get('mirror_id')
                       else 'Service restarted; inspect document and backup before any retry')
            value.update(state='interrupted', error=message)
            service.store.job(key, value)
            service.store.db.execute("UPDATE job_steps SET state='interrupted' WHERE job_id=? AND state='running'", (key,))
        service.store.db.commit()

    def update(self, key, **changes):
        value = self.service.store.job(key)
        if changes.get('state') == 'running' and not value.get('started_at'):
            changes['started_at'] = time.time()
        value.update(changes)
        self.service.store.job(key, value)

    def checkpoint(self, key, **progress):
        if not key:
            return
        if progress:
            previous = self.service.store.job(key).get('progress', {})
            if progress.get('stage', previous.get('stage')) != previous.get('stage'):
                previous = {k:v for k,v in previous.items() if k in {'step_id','completed_steps','total_steps'}}
            self.update(key, progress={**previous, **progress})
            if progress.get('stage') and getattr(self.service, 'telemetry', None):
                self._phase(key, str(progress['stage'])[:80])
        if key in self.cancelled:
            raise JobCancelled('Cancelled at a host-operation boundary; inspect partial result and backup')

    def _finish_phase(self, key, state='completed'):
        current = self.phases.pop(key, None)
        if current:
            row, start = current
            row.update(state=state, elapsed_ms=round((time.perf_counter()-start)*1000, 3), finished=now())
            self.service.telemetry.record(row)

    def _phase(self, key, name):
        if key in self.phases and self.phases[key][0]['operation'] == name:
            return
        self._finish_phase(key)
        parent = self.service.telemetry.current.get() or {}
        row = {'id': uuid4().hex, 'trace_id': parent.get('trace_id', uuid4().hex), 'parent_id': parent.get('id'),
               'job_id': key, 'stage': 'phase', 'operation': name, 'state': 'running', 'started': now(), 'elapsed_ms': None}
        from .log_records import PROCESS_BIRTH
        row.update(owner_pid=os.getpid(),owner_birth=PROCESS_BIRTH)
        self.phases[key] = (row, time.perf_counter())
        self.service.telemetry.record(row)

    def status(self, key):
        value = self.service.store.job(key)
        result = value.get('result') or {}
        state = result.get('state', 'not_available') if isinstance(result, dict) else 'unknown'
        attention = value['state'] in {'failed','interrupted','cancelled'} or state in {'blocked','failed','partial','delete_partial','electrical_failed','needs_layout','needs_review','needs_attention','violations_found','unavailable','incomplete','verification_failed'}
        if isinstance(result, dict):
            from .drc import drc_needs_attention
            attention = attention or bool(result.get('warnings')) or bool(result.get('requires_attention'))
            for field in ('drc', 'drc_summary', 'native_drc'):
                if field in result and not (isinstance(result[field], dict) and result[field].get('state') == 'not_requested'):
                    attention = attention or drc_needs_attention(result[field])
            if value.get('operation') in {'pcb.drc', 'schematic.drc'} or 'drc_schema_version' in result:
                attention = attention or drc_needs_attention(result)
        decision = {}
        if isinstance(result, dict) and ('can_continue' in result or state in ('paused', 'written_needs_review', 'rejected')):
            attention = attention or result.get('can_continue') is not True
            decision = dict(can_continue=not attention, reason=result.get('reason') or (state if attention else None))
        current_verified = not isinstance(result, dict) or result.get('current_state_verified') is not False
        steps = self.service.store.job_steps(key)['items'] if value.get('operation') == 'workflow.run' else []
        verified_change = state in {'created','transformed','merged','updated'} or (
            state == 'replaced' and result.get('connectivity_verified') is True)
        if attention:
            acceptance = 'needs_review'
        elif not current_verified:
            acceptance = 'not_fully_verified'
        elif state in ('captured', 'inventoried') and result.get('current_state_verified') is True:
            acceptance = 'verified_readback'
        elif (state == 'verified' and result.get('persistence_verified') is True
              and result.get('reopened') is True and result.get('current_state_verified') is True):
            acceptance = 'verified_persistence'
        elif (state == 'verified' and result.get('persistence_verified') is False
              and result.get('editor_roundtrip_verified') is True and result.get('project_export_verified') is True
              and result.get('reopened') is True and result.get('current_state_verified') is True):
            acceptance = 'verified_editor_roundtrip'
        elif verified_change:
            acceptance = 'verified_change'
        else:
            acceptance = {'electrical_pass': 'pin_intent_pass', 'clear': 'geometry_clear',
                          'deleted': 'verified_deletion'}.get(state, 'not_fully_verified')
        return {**value, 'steps': steps, 'execution_state': value['state'], 'result_state': state, 'requires_attention': bool(attention),
                'acceptance': acceptance, **decision}

    async def bounded_plan(self, operation, parameters):
        parameters = dict(parameters)
        as_job = parameters.pop('as_job', False)
        if type(as_job) is not bool:
            raise ValueError('as_job must be a boolean')
        receipt = self.submit(operation, parameters)
        key = receipt['job_id']
        receipt['result_tool'] = 'engineering_job_status'
        if as_job:
            return receipt

        task = self.tasks[key]
        # The control request can time out or disconnect without cancelling the job.
        completed, _ = await asyncio.wait({task}, timeout=CLEANUP_PLAN_INLINE_WAIT)
        status = self.service.store.job(key)
        if status['state'] == 'finished':
            return {**status['result'], 'job_id': key}
        if completed and not task.cancelled():
            error = task.result()
            if error is not None:
                raise error
        return {**receipt, 'state': status['state']}

    def register_operations(self, operations) -> None:
        self.allowed.update(operations)

    def submit(self, operation, parameters, client=None, *, local_runner=None):
        local = local_runner is not None
        if operation not in self.allowed and not local:
            raise ValueError('Unsupported job operation')
        parameters = deepcopy(parameters)
        if operation == 'workflow.run':
            from .sequences import validate
            parameters = validate(parameters)
        session = None if local else parameters.get('session')
        peer = {} if local else self.service.extensions.get(session)
        if not local and (not peer or peer.get('updating') or peer.get('retiring')):
            raise ValueError('Select a connected session that is not updating')
        owner = normalize_client(client if client is not None else parameters.get('_client'))
        router = getattr(self.service, 'rpc_router', None)
        if not local and router is not None:
            parameters = router.prepare_job_params(self.service, operation, {**parameters, '_client': owner})
        if len(self.tasks) >= 4:
            raise ValueError('At most four queued/running jobs are supported')
        key = uuid4().hex
        telemetry = getattr(self.service,'telemetry',None)
        submission = dict(telemetry.current.get() or {}) if telemetry else {}
        trace_fields = {k:submission[k] for k in ('trace_id','tool_name','tool_call_id') if submission.get(k)}
        if submission.get('id'):trace_fields['parent_id']=submission['id']
        p = {**parameters, '_job_id': key, '_client': owner}
        document = peer.get('document') or {}
        if not local and router is not None:
            p = router.prepare_library_job_project(self.service, operation, p)
        input_id = self.service.store.save('job-input', {'operation': operation,
                                           'parameters': {k:v for k,v in parameters.items() if not k.startswith('_')}})
        self.service.store.job(key, {'id': key, 'state': 'queued', 'operation': operation, 'input_artifact_id': input_id,
                                    'session': session, 'project_id': p.get('project_id') or document.get('project_id'),
                                    'document_id': p.get('document_id'), 'client': owner, 'owner': owner,
                                    'submitted_at': time.time(), 'progress': {}, 'trace_id':submission.get('trace_id'),
                                    'tool_name':submission.get('tool_name'),
                                    **({'mirror_id':parameters['mirror_id']} if local else {})})
        if operation == 'workflow.run':
            for index, step in enumerate(parameters['steps']):
                self.service.store.job_step(key, index, {'id': step['id'], 'operation': step['operation'], 'state': 'pending'})
        if not local:
            self.service.active_operations[session] = self.service.active_operations.get(session, 0) + 1

        async def run():
            started = time.monotonic()
            try:
                self.checkpoint(key)
                # Service dispatch acquires the complete workflow lease and marks
                # this job running only after any conflicting workflow exits.
                telemetry = getattr(self.service, 'telemetry', None)
                with telemetry.span('job', operation, detached=True, job_id=key, client_id=owner['id'],client_name=owner['name'],**trace_fields) if telemetry else nullcontext() as timing:
                    if local:
                        self.update(key, state='running')
                        result = await local_runner(p)
                    else:
                        result = await self.service.dispatch(operation, p)
                    if timing is not None:
                        from .log_records import outcome
                        hints=outcome(result)
                        if 'state' in hints:hints.setdefault('result_state',hints.pop('state'))
                        timing.update(hints)
                self.update(key, state='finished', result=result)
                if not local and operation == 'pcb.drc' and (result.get('late_receipt') or {}).get('state') == 'pending':
                    # The receipt may have arrived while this job was saving the timeout result.
                    from .drc_workflows import schedule_late_pcb_drc
                    schedule_late_pcb_drc(self.service, key)
            except asyncio.CancelledError:
                running = bool(self.service.store.job(key).get('started_at'))
                self.update(key, state='interrupted' if running else 'cancelled',
                            error='Task interrupted; inspect document and backup before retry' if running else
                                  'Cancelled while waiting; no queued host call was started')
                raise
            except JobCancelled as error:
                self.update(key, state='cancelled', error=str(error))
            except Exception as error:
                from .incident_hooks import backend_failure
                backend_failure(self.service, operation, error, started, session)
                self.update(key, state='failed', error=f'{type(error).__name__}: {error}')
                # A caller still waiting for a quick result receives the original error.
                return error
            finally:
                current_state = self.service.store.job(key)['state']
                self._finish_phase(key, 'completed' if current_state == 'finished' else current_state)
                self.update(key, finished_at=time.time())
                if not local:
                    self.service.active_operations[session] -= 1
                    if not self.service.active_operations[session]:
                        del self.service.active_operations[session]
                self.tasks.pop(key, None)
                self.cancelled.discard(key)
        self.tasks[key] = asyncio.create_task(run())
        return {'job_id': key, 'state': 'queued', 'owner': owner,
                'result_semantics': 'finished means execution ended; inspect result.state for engineering acceptance'}

    def cancel(self, key, client=None):
        value = self.service.store.job(key)
        if client is not None and value.get('owner') and normalize_client(client)['id'] != value['owner']['id']:
            raise ValueError(f'Only job owner {value["owner"]["name"]} can cancel this job')
        if key in self.tasks:
            self.cancelled.add(key)
            self.update(key, state='cancelling')
            if value['state'] == 'queued':
                # The service sets running before its first native operation.
                # Do not cancel before run() starts: its finally block owns cleanup.
                task = self.tasks[key]
                if task.get_coro().cr_await is not None:
                    task.cancel()
            return {'job_id': key, 'state': 'cancelling', 'note': 'No host API is forcibly interrupted and no write is replayed'}
        return {'job_id': key, 'state': value['state']}

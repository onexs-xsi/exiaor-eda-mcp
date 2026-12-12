"""Bounded, single-document sequences; no arbitrary calls and no write replay/resume."""
import asyncio
from copy import deepcopy
import re
import time

from .coordination import validate_public_parameters

STATES = {
    'snapshot': {None}, 'document.backup': {None, 'backed_up'},
    'component.place': {'completed'}, 'circuit.plan': {'planned'},
    'circuit.apply': {'parts_ready', 'wired_needs_verification'},
    'circuit.finalize': {'finalized_needs_verification'}, 'circuit.verify': {'electrical_pass'},
    'visual.review': {'clear'},
    'document.text_patch': {'patched', 'reconciled', 'unchanged'},
    'netlabel.place': {'completed'},
}
TARGET_KEYS = {'session', 'project_id', 'document_id', '_client', '_job_id', '_operation_token', '_coordination'}


def validate(parameters):
    for name in ('session', 'project_id', 'document_id'):
        if not isinstance(parameters.get(name), str) or not parameters[name].strip():
            raise ValueError('Workflow requires explicit session/project_id/document_id')
    steps = parameters.get('steps')
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ValueError('Workflow requires 1..20 steps')
    names = set()

    def references(value):
        if isinstance(value, dict):
            if '$step' in value:
                if set(value) != {'$step', 'field'} or value['$step'] not in names or not isinstance(value['field'], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', value['field']):
                    raise ValueError('Step references require an earlier step and one public result field')
            else:
                for item in value.values(): references(item)
        elif isinstance(value, list):
            for item in value: references(item)

    for step in steps:
        if not isinstance(step, dict) or set(step) - {'id', 'operation', 'parameters'}:
            raise ValueError('Step fields are id, operation, parameters')
        name = step.get('id')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,39}', name) or name in names:
            raise ValueError('Step ids must be unique simple identifiers')
        if step.get('operation') not in STATES:
            raise ValueError('Unsupported workflow step operation')
        p = step.get('parameters', {})
        validate_public_parameters(p)
        if TARGET_KEYS.intersection(p):
            raise ValueError('Step cannot override the workflow target or identity')
        references(p)
        names.add(name)
    return deepcopy(parameters)


def resolve(value, results):
    if isinstance(value, dict):
        if '$step' in value:
            result = results[value['$step']]
            item = result[value['field']]
            if item is not None and type(item) not in (str, int, float, bool):
                raise ValueError('Step references may only select scalar result fields')
            return item
        return {k: resolve(v, results) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, results) for v in value]
    return value


async def run(service, p):
    job = p.get('_job_id')
    if not job:
        raise ValueError('Submit workflow.run as a persistent engineering job')
    results = {}
    target = {key: p[key] for key in ('session', 'project_id', 'document_id', '_job_id', '_client') if key in p}
    for index, step in enumerate(p['steps']):
        service.jobs.checkpoint(job, stage='workflow', step_id=step['id'], completed_steps=index, total_steps=len(p['steps']))
        row = {'id': step['id'], 'operation': step['operation'], 'state': 'running', 'started_at': time.time()}
        service.store.job_step(job, index, row)
        try:
            parameters = {**resolve(step.get('parameters', {}), results), **target}
            service.assert_no_host_block(p['session'], p['project_id'], p['document_id'], step['operation'])
            with service.telemetry.span('step', step['operation'], step_id=step['id']):
                result = await service._dispatch(step['operation'], parameters)
            artifact = service.store.save('workflow-step-result', result)
            row['result_artifact_id'] = artifact
            row['result_state'] = result.get('state') if isinstance(result, dict) else None
            # A successful RPC or missing state is not permission to proceed after a partial write.
            good = (isinstance(result, dict) and row['result_state'] in STATES[step['operation']]
                    and not result.get('error') and not result.get('warnings'))
            if step['operation']=='document.text_patch':
                good = good and result.get('current_state_verified') is True
            if step['operation']=='netlabel.place':
                audit=result.get('network_expression_audit') or {}
                good=good and all(audit.get(key) is True for key in
                    ['passed','source_verified','native_component_types_verified','native_coverage_verified'])
            row['state'] = 'completed' if good else 'needs_review'
            row['finished_at'] = time.time()
            service.store.job_step(job, index, row)
            if not good:
                return {'state': 'needs_review', 'stopped_step': step['id'], 'completed_steps': index,
                        'result_artifact_id': artifact, 'recovery': 'Inspect saved step result. No later step was executed and no write is replayed.'}
            results[step['id']] = result
        except BaseException as error:
            row.update(state='cancelled' if isinstance(error, asyncio.CancelledError) or type(error).__name__ == 'JobCancelled' else 'failed',
                       error_type=type(error).__name__, finished_at=time.time())
            service.store.job_step(job, index, row)
            raise
    service.jobs.checkpoint(job, stage='workflow', completed_steps=len(p['steps']), total_steps=len(p['steps']))
    return {'state': 'completed', 'completed_steps': len(p['steps']),
            'acceptance_note': 'Sequence completed within its declared scope; read every step result for engineering acceptance.'}

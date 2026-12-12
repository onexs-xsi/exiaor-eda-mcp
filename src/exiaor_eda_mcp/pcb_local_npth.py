"""Add unconnected round drills to one explicitly selected project footprint."""
import math

from .document_source import content_fingerprint, parse_source


PLAN_KIND = 'pcb-local-npth-plan'


def _targets(p):
    keys = ('project_id', 'document_id', 'component_id', 'footprint_uuid')
    if any(not isinstance(p.get(key), str) or not p[key].strip() for key in keys):
        raise ValueError('Exact project, PCB, component and embedded footprint IDs are required')
    return {key: p[key] for key in keys}


def _native_holes(holes):
    fields = ('x_mm', 'y_mm', 'diameter_mm')
    if not isinstance(holes, list) or not 1 <= len(holes) <= 32:
        raise ValueError('Provide 1..32 round NPTH holes')
    converted = []
    for row in holes:
        if (not isinstance(row, dict) or set(row) != set(fields)
                or any(type(row[key]) not in (int, float) or not math.isfinite(row[key]) for key in fields)
                or row['diameter_mm'] <= 0):
            raise ValueError('Each local NPTH requires finite x_mm, y_mm and a positive diameter_mm')
        converted.append({field.replace('_mm', '_mil'): row[field] / .0254 for field in fields})
    return converted


async def plan(w, p):
    target = _targets(p)
    native = _native_holes(p.get('holes'))
    value = await w.service.call(p['session'], 'pcb.local_npth.inspect', {**target, 'holes': native})
    document = value['document']
    if ((document.get('id'), document.get('project_id')) != (target['document_id'], target['project_id'])
            or value['component_id'] != target['component_id'] or value['footprint_uuid'] != target['footprint_uuid']):
        raise ValueError('Native NPTH preflight returned a different PCB instance or footprint')
    prepared = {'state': 'planned', 'session': p['session'], 'target': target, 'guard': value['guard'],
                'holes_mm': p['holes'], 'native_holes': native, 'footprint_name': value['footprint_name'],
                'numbered_pads': value['numbered_pads'], 'scope': 'selected_project_footprint'}
    key = w.store.save(PLAN_KIND, prepared)
    return {'plan_id': key, **{k: v for k, v in prepared.items() if k != 'native_holes'}}


async def apply(w, p):
    key = p['plan_id']
    prepared = w.store.get(key, kind=PLAN_KIND)
    target = prepared['target']
    if (p['session'], p['project_id'], p['document_id']) != (prepared['session'], target['project_id'], target['document_id']):
        raise ValueError('NPTH plan belongs to a different session, project or PCB')
    operation = 'pcb-local-npth:' + key
    prior = w.store.operation_receipt(operation)
    if prior is not None:
        return prior
    request = {**target, 'holes': prepared['native_holes']}
    fresh = await w.service.call(p['session'], 'pcb.local_npth.inspect', {**request, 'include_sources': True})
    if fresh['guard'] != prepared['guard']:
        raise ValueError('PCB, footprint or pad inventory changed after NPTH planning')
    backup = await w.backup({**p, 'kind': 'pcb'})
    if backup['fingerprint'] != content_fingerprint(parse_source(fresh['board_source'], fresh['document'], 'pcb')):
        raise ValueError('PCB changed while backing up the NPTH target')
    footprint_backup = w.store.save('pcb-local-npth-footprint-backup', {**target, 'source': fresh['footprint_source']})
    receipt = {'state': 'attempted', 'plan_id': key, 'backup_id': backup['backup_id'],
               'footprint_backup_id': footprint_backup, 'before_fingerprint': backup['fingerprint'],
               'target': target, 'request_replayed': False}
    w.service.jobs.checkpoint(p.get('_job_id'), stage='native_footprint_npth')
    w.store.operation_receipt(operation, receipt)
    try:
        result = await w.service.call(p['session'], 'pcb.local_npth.apply', {**request, 'guard': fresh['guard']})
        if (not isinstance(result, dict) or result.get('saved') is not True or result.get('electrical_pads_preserved') is not True
                or len(result.get('holes', [])) != len(prepared['holes_mm'])):
            raise ValueError('The native NPTH write or readback was not confirmed')
        after = await w.capture({**p, 'kind': 'pcb'})
        receipt.update(result, state='created', numbered_pads_preserved=prepared['numbered_pads'],
                       current_state_verified=True, after_fingerprint=after['fingerprint'])
    except (RuntimeError, ValueError, TimeoutError, ConnectionError) as error:
        receipt.update(state='needs_review', current_state_verified=False, error=str(error),
                       recovery='Inspect the original response, both backups and the named footprint editor before proceeding.')
    w.store.operation_receipt(operation, receipt)
    return receipt

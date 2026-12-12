"""Direct native checks and bounded queries over saved DRC evidence."""
import asyncio

from .drc import normalize_drc, severity
from .host_receipts import NativeResultUnconfirmed
from .store import now


PCB_DRC_PATH = 'pcb_Drc.check'
PCB_DRC_NATIVE_WAIT = 90


def _target(snapshot, p, kind):
    doc = snapshot.get('document') or {}
    if not p.get('document_id') or doc.get('id') != p['document_id']:
        raise ValueError('DRC target document differs from captured document')
    if p.get('project_id') and doc.get('project_id') != p['project_id']:
        raise ValueError('DRC target project differs from captured document')
    heads = snapshot.get('dochead') or []
    actual = heads[0].get('properties', {}).get('docType') if heads else None
    expected = 'PCB' if kind == 'pcb' else 'SCH_PAGE'
    if actual != expected:
        raise ValueError('Active document is not a ' + ('PCB' if kind == 'pcb' else 'schematic page'))


async def run_drc(workflows, parameters):
    p = dict(parameters)
    kind = p.get('kind', 'sch')
    if kind not in ('sch', 'pcb'):
        raise ValueError('DRC kind must be sch or pcb')
    p['kind'] = kind
    before = await workflows.capture(p)
    _target(before, p, kind)
    host_version, version_error = None, None
    try:
        host_version = await workflows.api(p, 'sys_Environment.getEditorCurrentVersion')
    except (RuntimeError, ValueError, TimeoutError) as error:
        version_error = str(error)
    check_error, late_request_id = None, None
    try:
        if kind == 'pcb':
            raw = await workflows.api(p, PCB_DRC_PATH, [False, False, True], timeout=PCB_DRC_NATIVE_WAIT)
        else:
            raw = await workflows.api(p, 'sch_Drc.check', [False, False, True])
    except (RuntimeError, ValueError, TimeoutError) as error:
        raw, check_error = None, str(error)
        if isinstance(error, NativeResultUnconfirmed) and p.get('_job_id'):
            request = workflows.service.host_receipts.get(error.request_id)
            if request and request.get('drc_job_id') == p['_job_id']:
                late_request_id = error.request_id
    result = normalize_drc(raw, kind)
    result.update(document=before['document'], fingerprint=before['fingerprint'],
                  before_fingerprint=before['fingerprint'], after_fingerprint=None,
                  host_version=host_version, checked_at=now(), current_state_verified=False)
    if version_error:
        result['host_version_error'] = version_error
    if check_error:
        result['error'] = check_error
    if late_request_id:
        result.update(state='incomplete', late_receipt={'state': 'pending', 'request_id': late_request_id})
        result['completeness_issues'].append({'path': 'native_receipt', 'reason': 'Waiting for the original check result'})
        return _save_drc(workflows, result)
    try:
        after = await workflows.capture(p)
        _target(after, p, kind)
        result['after_fingerprint'] = after['fingerprint']
        consistent = before['document'] == after['document'] and before['fingerprint'] == after['fingerprint']
        if not consistent:
            raise ValueError('Document changed during native DRC')
        result['current_state_verified'] = True
    except (RuntimeError, ValueError, TimeoutError) as error:
        result.update(state='incomplete', complete=False, counts_complete=False,
                      details_complete=False, requires_attention=True)
        result['completeness_issues'].append({'path': 'document', 'reason': str(error)})
    return _save_drc(workflows, result)


def _save_drc(workflows, result):
    key = workflows.store.save('pcb-drc' if result['kind'] == 'pcb' else 'schematic-drc', result)
    return {k: v for k, v in result.items() if k not in ('raw', 'findings')} | {
        'artifact_id': key, 'read_hint': 'Use drc_findings with artifact_id and filters; original raw is saved in the artifact.'}


def schedule_late_pcb_drc(service, job_id):
    """Reconcile a persisted native receipt without blocking the socket reader."""
    if job_id in service.drc_receipt_tasks:
        return
    try:
        job = service.store.job(job_id)
    except ValueError:
        return
    if job.get('operation') != 'pcb.drc' or job.get('state') != 'finished':
        return
    original = job.get('result')
    if not isinstance(original, dict):
        return
    late = original.get('late_receipt') or {}
    if original.get('state') != 'incomplete' or late.get('state') != 'pending' or not original.get('before_fingerprint'):
        return

    request = service.host_receipts.get(late.get('request_id')) or {}
    receipt = request.get('receipt') or {}
    project_id, document_id = job.get('project_id'), job.get('document_id')
    doc = original.get('document') or {}
    identity = (job_id, job.get('session'), project_id, document_id, 'api.call', PCB_DRC_PATH)
    if (not project_id or not document_id or not receipt.get('artifact_id')
            or doc.get('project_id') != project_id or doc.get('id') != document_id
            or identity != tuple(request.get(k) for k in
                                 ('drc_job_id', 'session', 'project_id', 'document_id', 'action', 'path'))):
        return

    instance_id = request['instance_id']
    peers = {}
    for session, peer in service.extensions.items():
        current = peer.get('document') or {}
        if (peer.get('instance_id') == instance_id and not peer.get('retiring') and not peer.get('updating')
                and (current.get('project_id'), current.get('id'), current.get('type')) == (project_id, document_id, 3)):
            peers[session] = peer
    session = receipt['session']
    if session not in peers:
        if len(peers) != 1:
            return  # Polling job status can resume when this PCB is active.
        session = next(iter(peers))

    async def reconcile():
        service.active_operations[session] = service.active_operations.get(session, 0) + 1
        try:
            peer = peers[session]
            async with service.coordinator.operation(session, project_id, document_id, job.get('owner'),
                    'pcb.drc.receipt', host_id=instance_id, job_id=job_id, wait_timeout=8):
                if service.extensions.get(session) is not peer or peer.get('retiring') or peer.get('updating'):
                    return
                service.assert_no_host_block(session, project_id, document_id, 'pcb.drc.receipt')
                await _verify_late_pcb_drc(service, job_id, request, receipt, original, session)
        except (RuntimeError, ValueError, TimeoutError) as error:
            service.store.log('pcb.drc.receipt_deferred', job_id=job_id, request_id=request['request_id'], reason=str(error))
        finally:
            service.active_operations[session] -= 1
            if not service.active_operations[session]:
                service.active_operations.pop(session)
            service.drc_receipt_tasks.pop(job_id, None)

    service.drc_receipt_tasks[job_id] = asyncio.create_task(reconcile())


async def _verify_late_pcb_drc(service, job_id, request, receipt, original, session):
    proof = service.store.get(receipt['artifact_id'])
    fields = ('request_id', 'drc_job_id', 'instance_id', 'session', 'project_id', 'document_id', 'action', 'path')
    if (not isinstance(proof, dict) or type(proof.get('ok')) is not bool
            or any(proof.get(field) != request.get(field) for field in fields)
            or proof.get('id') != request['request_id'] or proof.get('receipt_id') != receipt['id']
            or proof.get('received_session') != receipt['session'] or proof.get('request_replayed') is not False):
        raise ValueError('Native DRC receipt does not identify the original dispatch')

    after_fingerprint = None
    if proof['ok']:
        target = {'session': session, 'project_id': request['project_id'],
                  'document_id': request['document_id'], 'kind': 'pcb'}
        before = await service.workflows.check_target(target)
        if before.get('documentType') != 3:
            raise ValueError('Active target is not a PCB editor')
        snapshot = await service.workflows.capture(target)
        _target(snapshot, target, 'pcb')
        after = await service.workflows.check_target(target)
        if after.get('documentType') != 3 or before.get('tabId') != after.get('tabId'):
            raise ValueError('Active PCB tab changed during receipt verification')
        after_fingerprint = snapshot['fingerprint']

    verified = after_fingerprint == original['before_fingerprint']
    if verified:
        state, issue = 'recovered', None
    elif proof['ok']:
        state, issue = 'source_changed', 'PCB source differs from the fingerprint before native DRC'
    else:
        state, issue = 'native_failed', proof.get('error') or 'Native DRC failed'

    current = service.store.job(job_id).get('result') or {}
    if current.get('artifact_id') != original['artifact_id'] or current.get('late_receipt') != original['late_receipt']:
        return
    result = {k: v for k, v in original.items() if k not in ('artifact_id', 'read_hint', 'error')}
    result.update(normalize_drc(proof.get('result') if verified else None, 'pcb'))
    result.update(current_state_verified=verified, after_fingerprint=after_fingerprint, late_receipt={
        'state': state, 'request_id': request['request_id'], 'receipt_id': receipt['id'],
        'initial_artifact_id': original['artifact_id'], 'host_result_artifact_id': receipt['artifact_id'],
        'received_at': receipt['received_at'], 'reconciled_at': now(), 'request_replayed': False})
    if issue:
        result.update(state='incomplete', error=issue)
        result['completeness_issues'].append({'path': 'native_receipt', 'reason': issue})
    service.jobs.update(job_id, result=_save_drc(service.workflows, result))


def _identities(value):
    """Exact primitive identities across PCB objs and schematic primitives."""
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return set().union(*(_identities(v) for v in value)) if value else set()
    if isinstance(value, dict):
        return {str(value[k]) for k in ('primitiveId', 'PrimitiveId', 'id', 'uuid')
                if isinstance(value.get(k), (str, int))}
    return set()


def findings(workflows, p):
    evidence = workflows.store.get(p['artifact_id'])
    if not isinstance(evidence, dict) or not isinstance(evidence.get('findings'), list) or (
        'drc_schema_version' not in evidence and not all(k in evidence for k in ('raw', 'count', 'by_type'))):
        raise ValueError('Expected a saved DRC artifact')
    # Old immutable PCB receipts can be queried without changing their stored data.
    if 'drc_schema_version' not in evidence:
        evidence = {**evidence, **normalize_drc(evidence['raw'], 'pcb')}
    offset, limit = p.get('offset', 0), p.get('limit', 20)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError('offset >= 0 and limit 1..50 required')
    level = p.get('severity', '')
    if level and level != 'unknown':
        level = severity(level)
        if level == 'unknown':
            raise ValueError('Invalid DRC severity')
    error_type, object_id, net = p.get('error_type', ''), p.get('object_id', ''), p.get('net', '')
    rows = [r for r in evidence['findings'] if
            (not level or r.get('severity') == level) and
            (not error_type or error_type in (r.get('errorType'), r.get('rule'), r.get('type'))) and
            (not object_id or object_id in _identities(r.get('objs')) | _identities(r.get('primitives'))) and
            (not net or net in _identities(r.get('net')))]
    return {k: evidence.get(k) for k in ('document', 'fingerprint', 'host_version', 'state', 'detail_level',
                                        'details_complete', 'detail_reason', 'total_count', 'findings_count')} | {
        'artifact_id': p['artifact_id'], 'total': len(rows), 'offset': offset,
        'items': rows[offset:offset + limit], 'next_offset': offset + limit if offset + limit < len(rows) else None}

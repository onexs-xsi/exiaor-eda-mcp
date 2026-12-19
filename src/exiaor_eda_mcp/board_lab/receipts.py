"""Reconcile only the original bound receipt. No write, save or DRC is repeated."""
from ..drc import normalize_drc
from ..drc_workflows import _save_drc
from ..native_scope import pin_target
from ..store import now
from .assessment import decision


def pending_proof(lab, record):
    pending = record.get('pending') or {}
    key = pending.get('request_id')
    if not key:
        return None
    request = lab.service.host_receipts.get(key) or {}
    receipt = request.get('receipt') or {}
    target = record['target']
    fields = {k:target[k] for k in ('session', 'instance_id', 'project_id', 'document_id', 'tab_id')}
    fields.update(request_id=key, plan_id=record['plan_id'], native_job_id=record['job_id'],
                  native_phase=pending['action'], operation_index=pending.get('index'),
                  action='api.call', path=pending['path'])
    if pending['action'] in ('drc_before', 'drc_after'):
        fields.update(drc_job_id=record['job_id'], path='pcb_Drc.check')
    if (not receipt.get('artifact_id') or receipt.get('session') != target['session']
            or any(request.get(k) != v for k,v in fields.items())):
        return None
    try:
        proof = lab.store.get(receipt['artifact_id'], kind='host-result')
    except (ValueError, KeyError, OSError):
        return None
    if (proof.get('receipt_id') != receipt['id'] or proof.get('id') != key
            or proof.get('received_session') != target['session'] or proof.get('request_replayed') is not False
            or type(proof.get('ok')) is not bool or any(proof.get(k) != v for k,v in fields.items())):
        return None
    return receipt, proof


def progress(lab, record):
    pending = record.get('pending') or {}
    first = record.get('applied_count', 0)
    total = record.get('edit_count', 0)
    key = pending.get('request_id')
    request = lab.service.host_receipts.get(key) if key else None
    attempted = bool(key and (not request or request.get('dispatched') is not False))
    uncertain = int(attempted and ('index' in pending or pending.get('action') == 'restore'))
    status = dict(confirmed=first, unconfirmed=uncertain, not_dispatched=max(0,total-first-uncertain))
    if key:
        evidence = pending_proof(lab, record)
        status.update(request_id=key, receipt_state='not_sent' if not attempted else 'unconfirmed')
        if evidence:
            receipt, proof = evidence
            status.update(receipt_state='returned' if proof['ok'] else 'native_failed',
                          receipt_id=receipt['id'], host_result_artifact_id=receipt['artifact_id'])
    return status


def drc_result(journal, native):
    fields = ('fatal_errors', 'errors', 'warnings', 'infos', 'total_count')
    before = journal['native_before']
    journal['native_delta'] = {k:native[k]-before[k] for k in fields
                               if type(native.get(k)) is int and type(before.get(k)) is int}
    review = native.get('requires_attention') or journal['pour_readback']['requires_review']
    journal.update(state='written_needs_review' if review else 'verified', pending=None)


async def reconcile(lab, record):
    pending = record.get('pending') or {}
    phase = pending.get('action')
    if record.get('state') != 'needs_review' or phase not in ('drc_before','drc_after'):
        return
    field = 'native_before' if phase == 'drc_before' else 'native_drc'
    initial = record.get(field) or {}
    late = initial.get('late_receipt') or {}
    if late.get('state') != 'pending' or late.get('request_id') != pending.get('request_id'):
        return
    evidence = pending_proof(lab, record)
    if not evidence:
        return
    receipt, proof = evidence
    svc, target, key = lab.service, record['target'], pending['request_id']
    expected = record.get('source_fingerprint' if phase == 'drc_before' else 'after_fingerprint')
    if not expected or initial.get('before_fingerprint') != expected:
        return
    # Only an exact receipt can settle this specific DRC. Never clear a copper/save block.
    if any(b['request_id'] == key and b.get('path') == 'pcb_Drc.check' for b in lab.store.host_blocks()):
        lab.store.resolve_host_block(key, dict(receipt_id=receipt['id'],request_replayed=False))
    sid = target['session']
    if (svc.unsettled_writes.get(sid) or {}).get('request_id') == key:
        svc.unsettled_writes.pop(sid)
    fingerprint = None
    if proof['ok']:
        try:
            with pin_target(svc, target):
                svc.assert_no_host_block(sid,target['project_id'],target['document_id'],'pcb.drc.receipt')
                p = {**target, 'kind':'pcb'}
                async with svc.coordinator.operation(sid, target['project_id'], target['document_id'],
                        None, 'pcb.drc.receipt', host_id=target['instance_id'], wait_timeout=0):
                    for step in range(2):
                        doc = await svc.workflows.check_target(p)
                        if doc.get('tabId') != target['tab_id'] or doc.get('documentType') != 3:
                            return
                        if not step:
                            fingerprint = (await svc.workflows.capture(p))['fingerprint']
        except (ValueError, RuntimeError, OSError, TimeoutError):
            return
    current = lab.record(record['plan_id'])
    if current.get('pending') != pending or current.get('state') != 'needs_review':
        return
    verified = fingerprint == expected
    result = normalize_drc(proof['result'] if verified else None, 'pcb')
    result.update(before_fingerprint=expected, after_fingerprint=fingerprint, current_state_verified=verified,
                  document=initial.get('document'), checked_at=initial.get('checked_at'),
                  late_receipt=dict(state='recovered' if verified else 'source_changed' if proof['ok'] else 'native_failed',
                                    request_id=key, receipt_id=receipt['id'], request_replayed=False,
                                    host_result_artifact_id=receipt['artifact_id'], initial_artifact_id=initial['artifact_id']))
    record[field] = _save_drc(svc.workflows, result)
    record['reconciled_at'] = now()
    if phase == 'drc_after' and verified and result.get('complete') and record.get('editor_readback_verified'):
        record.pop('error', None)
        drc_result(record, result)
    elif phase == 'drc_before':
        record.update(state='failed', pending=None, error='写前检查迟到，未执行铜变更，请重新审阅')
    else:
        record.update(state='written_needs_review', pending=None, error='迟到的原生检查未能核实当前版本')
    record.update(decision(record['state'], reason=record.get('error')))
    record['initial_artifact_id'] = record.get('artifact_id')
    record['artifact_id'] = lab.store.save('board-lab-native-reconciliation',record)
    lab.save(record['plan_id'],record)
    job = lab.store.job(record['job_id'])
    if job.get('state') == 'finished' and (job.get('result') or {}).get('plan_id') == record['plan_id']:
        svc.jobs.update(record['job_id'], result=record)

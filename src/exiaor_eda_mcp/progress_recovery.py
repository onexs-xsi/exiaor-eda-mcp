"""Clear only a stale native progress overlay on the explicit current document."""
from .store import now
from .updates import version


async def recover_progress(workflows, p):
    peer = workflows.service.extensions.get(p.get('session'), {})
    if version(peer.get('version', '0.0.0')) < (0, 1, 35):
        raise ValueError('Progress recovery requires EDA runtime 0.1.35 or newer')
    current = await workflows.check_target(p)
    document_type = current.get('documentType')
    if document_type not in (1, 3) or isinstance(document_type, bool):
        raise ValueError('Progress recovery requires the current schematic page or PCB')
    target = {**p, 'kind': 'sch' if document_type == 1 else 'pcb'}
    before = await workflows.capture(target)
    if len(before.get('source', '')) > 8 * 1024 * 1024:
        raise ValueError('Document source exceeds the bounded recovery audit limit')
    before_id = workflows.store.save('progress-recovery-before', before)
    result = {'state': 'failed', 'document': before['document'], 'before_artifact_id': before_id,
              'before_fingerprint': before['fingerprint'], 'requested_at': now(),
              'recovery_attempted': False, 'source_unchanged': False,
              'scope': 'Native progress bar only; no loading mask, document closure, restart or retry'}
    try:
        latest = await workflows.check_target(target)
        if latest.get('documentType') != document_type:
            raise ValueError('Current document type changed before progress recovery')
        result['recovery_attempted'] = True
        response = None
        native_error = None
        try:
            response = await workflows.service.call(p['session'], 'ui.recover_progress',
                {'project_id': p['project_id'], 'document_id': p['document_id']}, timeout=15)
        except Exception as error:
            native_error = f'{type(error).__name__}: {error}'
            result['native_error'] = native_error
        result['native_result'] = response
        latest = await workflows.check_target(target)
        if latest.get('documentType') != document_type:
            raise ValueError('Current document type changed during progress recovery')
        after = await workflows.capture(target)
        result['after_artifact_id'] = workflows.store.save('progress-recovery-after', after)
        result['after_fingerprint'] = after['fingerprint']
        result['source_unchanged'] = after['fingerprint'] == before['fingerprint']
        if not result['source_unchanged']:
            result['state'] = 'verification_failed'
            result['error'] = 'Document content changed during progress recovery; no rollback or retry was attempted'
        elif native_error:
            result['state'] = 'failed'
            result['error'] = native_error
        elif not isinstance(response, dict) or response.get('state') != 'cleared':
            result['state'] = 'rejected'
            result['error'] = 'Native progress recovery was not confirmed as cleared'
        else:
            result['state'] = 'cleared'
    except Exception as error:
        result['state'] = 'failed'
        result['error'] = f'{type(error).__name__}: {error}'
    result['finished_at'] = now()
    return {**result, 'artifact_id': workflows.store.save('progress-recovery-result', result)}

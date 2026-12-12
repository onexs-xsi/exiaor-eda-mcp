"""Verify native PCB command-group rollback against the complete source records."""
from collections import Counter, defaultdict

from .store import fingerprint


BEGIN = 'pcb_Document.beginCommandGroup'
COMMIT = 'pcb_Document.commitCommandGroup'
ROLLBACK = 'pcb_Document.rollbackCommandGroup'
PATHS = {BEGIN, COMMIT, ROLLBACK}
RESTORE_RECEIPT = 'pcb-command-group-restore:'


def _inventory(snapshot):
    inventory = defaultdict(Counter)
    for row in snapshot['records']:
        if row['type'] == 'DOCHEAD':
            # Source export can change these host fields without editing copper.
            volatile = {'client', 'updateTime', 'version'}
            row = {**row, 'properties': {k: v for k, v in row['properties'].items() if k not in volatile}}
        native = {k: v for k, v in row.items() if k != 'attributes'}
        inventory[(row['type'], fingerprint(row.get('id')))][fingerprint(native)] += 1
    return inventory


def _stamp(inventory):
    return fingerprint([(key, dict(inventory[key])) for key in sorted(inventory)])


def _delta(before, after):
    by_type = defaultdict(lambda: Counter(removed=0, added=0, changed=0))
    for key in before.keys() | after.keys():
        old, new = before.get(key, Counter()), after.get(key, Counter())
        removed, added = sum((old - new).values()), sum((new - old).values())
        changed = min(removed, added)
        if removed or added:
            counts = by_type[key[0]]
            counts.update(removed=removed - changed, added=added - changed, changed=changed)
    return {kind: dict(by_type[kind]) for kind in sorted(by_type)}


async def _read_pcb(workflows, target):
    native = await workflows.check_target(target)
    if native.get('documentType') != 3:
        raise ValueError('Command group requires the exact active PCB editor')
    snapshot = await workflows.capture(target)
    heads = snapshot.get('dochead', [])
    if (snapshot.get('warnings') or len(heads) != 1 or not isinstance(heads[0].get('properties'), dict)
            or heads[0]['properties'].get('docType') != 'PCB'):
        raise ValueError('Complete PCB source is required for command-group verification')
    current = await workflows.check_target(target)
    if current.get('documentType') != 3 or current.get('tabId') != native.get('tabId'):
        raise ValueError('PCB editor changed during command-group source capture')
    return snapshot


async def call_command_group(service, p, path):
    session, document_id = p['session'], p['document_id']
    project = service.target_project(session, p)
    target = {'session': session, 'project_id': project, 'document_id': document_id, 'kind': 'pcb'}
    peer = service.extensions[session]
    scope = {'project_id': project, 'document_id': document_id, 'instance_id': peer.get('instance_id') or session}
    workflows, store = service.workflows, service.store
    args = p.get('args', [])

    async def invoke():
        return await service.call(session, 'api.call', {
            'project_id': project, 'document_id': document_id, 'path': path, 'args': args, 'document_write_only': True})

    if path == BEGIN:
        snapshot = await _read_pcb(workflows, target)
        backup_id = store.save('document-backup', {**snapshot, 'pcb_command_group': True})
        opened = await invoke()
        group_id = opened.get('groupId') if isinstance(opened, dict) else None
        if isinstance(group_id, str) and group_id:
            key = f'pcb-command-group:{group_id}'
            if store.operation_receipt(key):
                raise ValueError('Host reused a tracked PCB group ID; inspect the target before continuing')
            store.operation_receipt(key, {**scope, 'backup_id': backup_id, 'state': 'open'})
        return opened

    if not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], str) or not args[0]:
        raise ValueError('An explicit PCB command group ID is required')
    group_id = args[0]
    key = f'pcb-command-group:{group_id}'
    saved = store.operation_receipt(key)
    if saved and any(saved.get(k) != v for k, v in scope.items()):
        raise ValueError('PCB command group belongs to another project, document or host instance')
    if saved and saved['state'] != 'open':
        if saved['state'] == 'settled' and saved['path'] == path:
            return saved['result']
        raise ValueError('PCB command group already dispatched or closed; inspect the original result')

    native = await workflows.check_target(target)
    if native.get('documentType') != 3:
        raise ValueError('Command group requires the exact active PCB editor')
    backup_id = (saved or {}).get('backup_id')
    attempt = {**scope, 'backup_id': backup_id, 'path': path, 'state': 'dispatched'}
    store.operation_receipt(key, attempt)
    native_ack = await invoke()
    if path == COMMIT:
        outcome = native_ack
    else:
        outcome = await _verify_rollback(workflows, target, group_id, backup_id, native_ack)
    store.operation_receipt(key, {**attempt, 'state': 'settled', 'result': outcome})
    return outcome


async def _verify_rollback(workflows, target, group_id, backup_id, native_ack):
    result = {'state': 'unverified' if native_ack is True else 'native_rejected', 'group_id': group_id,
              'native_ack': native_ack is True, 'persistence_verified': False}
    if not backup_id:
        result['reason'] = 'The group has no captured pre-command PCB baseline'
        return result

    old = workflows.store.get(backup_id)
    result.update(backup_id=backup_id, before_fingerprint=old['fingerprint'])
    try:
        after = await _read_pcb(workflows, target)
    except (RuntimeError, ValueError, TimeoutError) as error:
        result.update(state='verification_failed', reason=str(error))
        return result
    result.update(after_fingerprint=after['fingerprint'],
                  after_artifact_id=workflows.store.save('pcb-command-group-after', after))
    previous, observed = _inventory(old), _inventory(after)
    result['record_delta'] = _delta(previous, observed)
    matched = not result['record_delta'] and old['fingerprint'] == after['fingerprint']
    if native_ack is True and matched:
        result['state'] = 'verified'
    elif native_ack is True:
        result['state'] = 'verification_failed'
        workflows.store.operation_receipt(RESTORE_RECEIPT + backup_id, {'observed_source_stamp': _stamp(observed)})
        result['restore'] = {'operation': 'document.restore',
                             'parameters': {**target, 'backup_id': backup_id, 'expected_fingerprint': after['fingerprint']}}
    return result


def verify_restore_target(store, backup_id, current):
    receipt = store.operation_receipt(RESTORE_RECEIPT + backup_id)
    if not receipt or receipt['observed_source_stamp'] != _stamp(_inventory(current)):
        raise ValueError('Current PCB records differ from the reviewed rollback fingerprint; restore refused')


def exact_restore_matches(before, after):
    return not after.get('warnings') and _inventory(before) == _inventory(after)

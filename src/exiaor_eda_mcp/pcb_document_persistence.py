"""Save and close one verified current V4 PCB; never infer clean from dirty=None.

Unlike schematic Save All, the installed public PCB save targets the active tab.
No other tab is activated, backed up or saved by this workflow. A successful
save/close still needs separate reopen/readback acceptance for persistence.
Caller confirmation of exclusive editor control is a prerequisite, not a native
UI lock: source checks detect visible drift but cannot make save/close atomic.
"""
import asyncio
from uuid import uuid4

from .editor_inventory import compact_editor_tabs, native_editor_tabs, native_split_tabs, validate_compact_tabs
from .document_close_control import EDITOR_CONTROL_ASSUMPTION, require_exclusive_editor_control
from .store import now

CLOSE_WAIT_SECONDS = 8
CLOSE_MAX_POLLS = 60
CLOSE_POLL_INTERVAL = .1


def _explicitly_empty(inventory):
    return (isinstance(inventory, dict) and type(inventory.get('tabs')) is list
            and inventory['tabs'] == [] and type(inventory.get('warnings')) is list
            and inventory['warnings'] == [] and 'current' in inventory and inventory['current'] is None)


async def _prove_empty_editor(service, p, split_ids, before):
    """Do not infer absence from a failed/empty compact projection alone."""
    if not split_ids or not _explicitly_empty(before):
        raise ValueError('Empty editor observation lacks complete prior split identities or explicit empty fields')
    async def read(path, args):
        return await service.call(p['session'], 'api.call', {'project_id': p['project_id'],
            'document_id': '', 'path': path, 'args': args})
    for split in split_ids:
        tabs = await native_split_tabs(service.workflows, {**p,'document_id':''}, split)
        if type(tabs) is not list or tabs != []:
            raise ValueError('An empty compact projection does not match the independent native split tabs')
    if await read('dmt_SelectControl.getCurrentDocumentInfo', []) is not None:
        raise ValueError('An empty compact projection still has a native current document')
    after = await service.call(p['session'], 'documents.list', {
        'project_id': p['project_id'], 'include_projects': False})
    if not _explicitly_empty(after):
        raise ValueError('Empty editor inventories did not remain explicit and stable')
    return {'method': 'independent_empty_editor_proof', 'known_split_ids': split_ids,
            'native_split_tabs_empty': True, 'native_current_none': True, 'bracketed_empty_inventories': True}


async def _native_target(w, p, tab):
    current = await w.check_target(p)
    if (type(current.get('documentType')) is not int or current['documentType'] != 3
            or current.get('tabId') != tab):
        raise ValueError('The exact already-open PCB tab is not active; close was not attempted')
    tree = await native_editor_tabs(w, p)
    matches = [row for row in tree['tabs'] if row.get('tabId') == tab]
    if len(matches) != 1:
        raise ValueError('Target is not a unique opened native PCB tab')
    data = matches[0]['data']
    if (data.get('doctype') != 3 or data.get('pid') != p['project_id']
            or data.get('data-model-sheet-uuid') not in (None, p['document_id'])):
        raise ValueError('Fresh native PCB tab identity differs from the selected target')
    # Save can legitimately update a dirty flag. It cannot replace/move the tab.
    return (p['project_id'], p['document_id'], tab, 3, data.get('containerId'))


async def close_pcb(service, p):
    """Under confirmed exclusive control, save/close once and only observe."""
    if not all(isinstance(p.get(key), str) and p[key] for key in ('session', 'project_id', 'document_id')):
        raise ValueError('PCB close requires explicit session, project_id and document_id')
    lease = require_exclusive_editor_control(service, p)
    if p.get('save_before_close', True) is not True:
        raise ValueError('PCB close requires save_before_close=True; unknown dirty state is never treated as clean')
    target = {**p, 'kind': 'pcb'}
    tab = p.get('_close_tab_id') or f'{p["document_id"]}@{p["project_id"]}'
    if tab != f'{p["document_id"]}@{p["project_id"]}':
        raise ValueError('Verified PCB tab does not match the exact document/project')
    w = service.workflows
    identity = await _native_target(w, target, tab)
    receipt_id = 'pcb-close:' + uuid4().hex
    receipt = {'operation': 'documents.close', 'kind': 'pcb', 'session': p['session'],
               'project_id': p['project_id'], 'document_id': p['document_id'], 'tab_id': tab,
               'state': 'preparing', 'stage': 'backing_up', 'saved': False, 'closed': False,
               'exclusive_editor_control': True, 'lease_id': lease['lease_id'],
               'editor_control_assumption': EDITOR_CONTROL_ASSUMPTION,
               'save_attempted': False, 'close_attempted': False, 'started_at': now()}

    def journal(stage, **changes):
        receipt.update(stage=stage, **changes)
        service.store.operation_receipt(receipt_id, receipt)

    async def verify_source(fingerprint):
        if await _native_target(w, target, tab) != identity:
            raise ValueError('PCB tab identity changed; no further write was attempted')
        snapshot = await w.capture(target)
        if snapshot['fingerprint'] != fingerprint:
            raise ValueError('PCB source changed while saving; close was not attempted')
        current = await w.check_target(target)
        if current.get('tabId') != tab or current.get('documentType') != 3:
            raise ValueError('PCB target changed during source verification; close was not attempted')

    try:
        journal('backing_up')
        backup = await w.backup(target)
        if not backup.get('backup_id') or not backup.get('fingerprint'):
            raise ValueError('PCB backup did not return a verified source fingerprint')
        fingerprint = backup['fingerprint']
        journal('backed_up', backup_id=backup['backup_id'], source_fingerprint=fingerprint)
        await verify_source(fingerprint)
        journal('saving', save_attempted=True)
        accepted = await w.api(target, 'pcb_Document.save')
        journal('save_returned', save_ack=accepted)
        if accepted is not True:
            raise ValueError('Host did not confirm PCB saving; close was not attempted')
        journal('saved', saved=True)
        await verify_source(fingerprint)
        opened = await compact_editor_tabs(service, target)
        known = opened.get(tab)
        if not known or (known.get('document_id'), known.get('project_id'), known.get('type')) != (p['document_id'], p['project_id'], 3):
            raise ValueError('Saved PCB identity changed before closing')
        split_ids = sorted({row['split_screen_id'] for row in opened.values()})
        journal('closing', close_attempted=True, known_split_ids=split_ids)
        accepted = await service.call(p['session'], 'api.call', {
            'project_id': p['project_id'], 'document_id': '',
            'path': 'dmt_EditorControl.closeDocument', 'args': [tab]})
        journal('close_returned', close_ack=accepted)
        if accepted is not True:
            raise ValueError('Host did not confirm closing the saved PCB; no retry performed')
        journal('close_acknowledged', closed=None)
        # Only read again after the one accepted dispatch. Do not reopen a page
        # or clear an unsettled-write barrier when observation fails.
        try:
            async with asyncio.timeout(CLOSE_WAIT_SECONDS):
                for attempt in range(CLOSE_MAX_POLLS):
                    try:
                        inventory = await service.call(p['session'], 'documents.list', {
                            'project_id': p['project_id'], 'include_projects': False})
                        if _explicitly_empty(inventory):
                            observation = await _prove_empty_editor(service, target, split_ids, inventory)
                            break
                        if tab not in validate_compact_tabs(inventory):
                            observation = {'method': 'compact_target_tab_absence'}
                            break
                    except RuntimeError as error:
                        if str(error).removeprefix('Error: ') != 'EDA 焦点在读取文档列表期间发生变化，请刷新列表。':
                            raise
                    if attempt + 1 < CLOSE_MAX_POLLS:
                        await asyncio.sleep(CLOSE_POLL_INTERVAL)
                else:
                    raise TimeoutError('Saved PCB remains in the native editor inventory; close was not retried')
        except Exception as error:
            result = {'state': 'close_acknowledged_observation_unverified', 'saved': True, 'closed': None,
                      'project_id': p['project_id'], 'document_id': p['document_id'], 'tab_id': tab,
                      'backup_id': backup['backup_id'], 'source_fingerprint': fingerprint,
                      'receipt_id': receipt_id, 'reopen_verified': False, 'requires_attention': True,
                      'editor_control_assumption': receipt['editor_control_assumption'],
                      'error': f'{type(error).__name__}: {error}',
                      'persistence': 'Close acknowledged; native disappearance and reopen/readback remain unverified'}
            journal('close_observation_unverified', **result, finished_at=now())
            return result
        result = {'state': 'closed_reopen_unverified', 'saved': True, 'closed': True,
                  'project_id': p['project_id'], 'document_id': p['document_id'], 'tab_id': tab,
                  'backup_id': backup['backup_id'], 'source_fingerprint': fingerprint,
                  'receipt_id': receipt_id, 'reopen_verified': False,
                  'close_observation': observation,
                  'scope': 'The exact current PCB only; other tabs were not activated or saved',
                  'editor_control_assumption': receipt['editor_control_assumption'],
                  'persistence': 'Save acknowledged and tab closed; separate reopen/readback is still required'}
        journal('closed', **result, finished_at=now())
        return result
    except BaseException as error:
        journal('failed', state='partial', error=f'{type(error).__name__}: {error}',
                failed_at_stage=receipt['stage'],
                write_outcome_unknown=bool(service.unsettled_writes.get(p['session'])), finished_at=now())
        service.store.log('document.close_partial', receipt_id=receipt_id, backup_id=receipt.get('backup_id'),
                          project_id=p['project_id'], document_id=p['document_id'], error=str(error))
        raise

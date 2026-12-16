"""Read-only Save All scope preview and explicit sibling-page verification."""
import re

from . import embedded_devices
from .document_close_control import require_exclusive_editor_control
from .document_persistence import _current_save_scope


def _identity(service, p):
    peer = service.extensions.get(p['session'], {})
    if (peer.get('transport') != 'official-cli' or not peer.get('instance_id')
            or not p.get('_client', {}).get('id')):
        raise ValueError('A live CLI window and client identity are required')
    return dict(session=p['session'], project_id=p['project_id'], document_id=p['document_id'],
                instance_id=peer['instance_id'], owner=p['_client']['id'])


async def storage(w, p):
    """Keep the host signal independent from actual filesystem evidence."""
    state = await w.api(p, 'sch_SourceDocument.getPersistState', [{'projectId': p['project_id']}])
    value = state.get('value') if isinstance(state, dict) and state.get('ok') is True else None
    if not isinstance(value, dict) or type(value.get('isFolder')) is not bool:
        raise ValueError('The native editor did not identify project storage')
    return 'folder' if value['isFolder'] else 'non_folder'


def approved_tabs(p):
    """Expected tabs from the backend-bound review, single target by default."""
    scope = p.get('_reviewed_scope')
    return scope['opened'] if scope else [(p['document_id'], f"{p['document_id']}@{p['project_id']}")]


async def preview(service, p):
    """No tab navigation, editing, save or close. Unknown editable tabs block approval."""
    identity = _identity(service, p)
    w = service.workflows
    info = await w.check_target(p)
    if info.get('documentType') != 1 or info.get('tabId') != f"{p['document_id']}@{p['project_id']}":
        raise ValueError('Select the exact active schematic before preview')
    conflicts = []
    group, opened = await _current_save_scope(w, p, conflicts=conflicts)
    project_storage = await storage(w, p)
    if _identity(service, p) != identity or (await w.check_target(p)).get('tabId') != info['tabId']:
        raise ValueError('Active window or document changed during preview')
    result = dict(schematic_id=group, project_storage=project_storage,
                  local_save_candidate=project_storage == 'folder' and not conflicts,
                  verification='folder' if project_storage == 'folder' else 'project_export',
                  requires_project_export=project_storage == 'non_folder',
                  opened=[dict(document_id=d, tab_id=t) for d, t in opened],
                  sibling_ids=[d for d, _ in opened if d != p['document_id']], conflicts=conflicts,
                  state='blocked' if conflicts else 'review_required' if len(opened) > 1 else 'single_page')
    if not conflicts:
        result['scope_id'] = w.store.save('schematic-save-preview', dict(
            kind='schematic-save-preview', **identity, **result))
    return result


def bind(service, p):
    approved = p.get('allow_schematic_save_all', False)
    if approved is False and 'scope_id' not in p and 'sibling_fingerprints' not in p:
        return None
    key, siblings = p.get('scope_id'), p.get('sibling_fingerprints')
    if (approved is not True or not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key)
            or not isinstance(siblings, dict) or not 1 <= len(siblings) <= 99
            or any(not isinstance(fp, str) or not re.fullmatch('[0-9a-f]{64}', fp) for fp in siblings.values())):
        raise ValueError('Multi-page save requires explicit approval, preview and every reviewed sibling fingerprint')
    preview = service.store.get(key)
    if (preview.get('kind') != 'schematic-save-preview' or preview.get('state') != 'review_required'
            or preview.get('conflicts') != [] or set(preview['sibling_ids']) != set(siblings)
            or any(preview.get(k) != v for k, v in _identity(service, p).items())):
        raise ValueError('Save preview does not match this client, window or exact reviewed sibling set')
    return dict(group=preview['schematic_id'], project_storage=preview.get('project_storage'),
                opened=[(v['document_id'], v['tab_id']) for v in preview['opened']],
                leases=leases(service, p))


def leases(service, p):
    return {doc: require_exclusive_editor_control(service, {**p, 'document_id': doc})['lease_id']
            for doc in p['sibling_fingerprints']}


async def visit(w, p, proofs, checkpoint, *, backup=False):
    """Only activate an already-open tab. Keep the target selected on normal return."""
    service = w.service
    project, session = p['project_id'], p['session']
    try:
        for doc, expected in p['sibling_fingerprints'].items():
            checkpoint('backing_up_siblings' if backup else 'verifying_siblings')
            tab = f'{doc}@{project}'
            await service.activate_target(session, project, doc, tab_id=tab)
            target = {**p, 'document_id': doc}
            native = await w.check_target(target)
            if (native.get('documentType') != 1 or native.get('tabId') != tab
                    or (await w.schematic_native(target, 'canvas'))['canvas']['state'] != 'ready'):
                raise ValueError('Sibling tab is not a ready schematic')
            source = await w.capture(target)
            heads = source.get('dochead', [])
            if (len(heads) != 1 or heads[0]['properties'].get('docType') != 'SCH_PAGE'
                    or source['fingerprint'] != expected):
                raise ValueError('Sibling schematic changed since review')
            parts = await w.api(target, 'sch_PrimitiveComponent.getAll')
            evidence = await embedded_devices.capture(w, target, source['source'], parts, track_all=True)
            if backup:
                receipt = await w.backup(target)
                if receipt['fingerprint'] != expected:
                    raise ValueError('Sibling changed during backup')
                proofs[doc] = dict(backup_id=receipt['backup_id'], fingerprint=expected, evidence=evidence)
                service.jobs.update(p['_job_id'], sibling_backup_ids={k: v['backup_id'] for k, v in proofs.items()})
            elif proofs[doc]['evidence'] != evidence or (await w.capture(target))['fingerprint'] != expected:
                raise ValueError('Sibling devices, pins, wires or page source changed')
    finally:
        checkpoint('returning_to_target')
        await service.activate_target(session, project, p['document_id'], tab_id=f"{p['document_id']}@{project}")

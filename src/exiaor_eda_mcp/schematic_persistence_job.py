"""Save one reviewed local schematic and verify a fresh read under the same lease."""
import re

from . import embedded_devices
from .document_close_control import require_exclusive_editor_control
from .document_persistence import _current_save_scope, wait_saved_scope
from .schematic_reopen import component_digest, reopen_saved


def prepare(service, p):
    if any(not isinstance(p.get(k), str) or not p[k].strip()
           for k in ('session', 'project_id', 'document_id')):
        raise ValueError('Specify the exact session, project_id and document_id')
    if not isinstance(p.get('expected_fingerprint'), str) or not re.fullmatch('[0-9a-f]{64}', p['expected_fingerprint']):
        raise ValueError('Use the edited page fingerprint from schematic_snapshot')
    if p.get('allow_project_save_all') or p.get('save_before_close', True) is not True:
        raise ValueError('Verification saves only one open schematic page')
    instance, lease = _binding(service, p)
    return {**p, '_save_instance': instance, '_save_lease': lease}


def _binding(service, p):
    lease = require_exclusive_editor_control(service, p)
    peer = service.extensions.get(p['session'], {})
    if peer.get('transport') != 'official-cli' or not peer.get('instance_id'):
        raise ValueError('A live official CLI window is required')
    return peer['instance_id'], lease['lease_id']


async def verify(service, p):
    job = p.get('_job_id')
    if not job:
        raise ValueError('Submit schematic.save_reopen_verify as a persistent job')
    p = {**p, 'kind': 'sch'}
    w = service.workflows
    session, project, doc = p['session'], p['project_id'], p['document_id']
    expected = p['expected_fingerprint']
    tab = f'{doc}@{project}'
    progress = {}

    def checkpoint(stage):
        service.jobs.checkpoint(job, stage=stage, **progress)
        if _binding(service, p) != (p['_save_instance'], p['_save_lease']):
            raise ValueError('The original CLI window or document lease changed')

    async def exact_scope():
        info = await w.check_target(p)
        if info.get('documentType') != 1 or info.get('tabId') != tab:
            raise ValueError('Select the exact open schematic tab before saving')
        group, opened = await _current_save_scope(w, p)
        if not group or opened != [(doc, tab)]:
            raise ValueError('Save All requires the target to be the only editable page')
        return group, opened

    async def check_source():
        snapshot = await w.capture(p)
        heads = snapshot.get('dochead', [])
        if len(heads) != 1 or heads[0]['properties'].get('docType') != 'SCH_PAGE':
            raise ValueError('Expected one native schematic page source')
        if snapshot['fingerprint'] != expected:
            raise ValueError('The edited schematic fingerprint changed')
        return snapshot

    async def step(path, args, callback):
        if path == 'dmt_EditorControl.closeDocument' and args == [tab]:
            checkpoint('closing')
        elif path == 'document.reopen' and args == [doc]:
            progress['closed'] = True  # Observed absence in a complete editor inventory.
            checkpoint('reopening')
        else:
            raise ValueError('Unsupported persistence operation')
        result = await callback()
        if path == 'dmt_EditorControl.closeDocument' and result is True:
            progress['close_acknowledged'] = True
            service.jobs.checkpoint(job, stage='observing_close', **progress)
        elif path == 'document.reopen':
            progress['reopen_acknowledged'] = True
            service.jobs.checkpoint(job, stage='reading_reopened_page', **progress)
        return result

    checkpoint('preflight')
    group, opened = await exact_scope()
    state = await w.api(p, 'sch_SourceDocument.getPersistState', [{'projectId': project}])
    if (not isinstance(state, dict) or state.get('ok') is not True
            or not isinstance(state.get('value'), dict) or state['value'].get('isFolder') is not True):
        raise ValueError('Can only verify persistence for a local folder project')
    if (await w.schematic_native(p, 'canvas'))['canvas']['state'] != 'ready':
        raise ValueError('Edited schematic canvas is not ready')
    edited = await check_source()
    source_ids = [row.get('id') for row in edited.get('component', [])]
    native = await w.api(p, 'sch_PrimitiveComponent.getAll')
    parts = component_digest(native)
    if len(source_ids) != len(native) or set(source_ids) != {row['PrimitiveId'] for row in native}:
        raise ValueError('Native components do not cover the edited schematic source')
    embedded = await embedded_devices.capture(w, p, edited['source'], native)
    backup = await w.backup(p)
    progress['backup_id'] = backup['backup_id']
    service.jobs.update(job, backup_id=backup['backup_id'])
    if backup['fingerprint'] != expected or await exact_scope() != (group, opened):
        raise ValueError('Source or save scope changed during backup')
    await check_source()
    proof = dict(schematic_id=group, opened=opened, source_fingerprints={doc: expected})
    checkpoint('saving')
    if await w.api(p, 'sch_Document.save') is not True:
        raise ValueError('Save was not confirmed. Inspect the page and backup before further writes')
    progress['save_acknowledged'] = True
    service.jobs.checkpoint(job, stage='waiting_for_persistence', **progress)
    persistence = await wait_saved_scope(w, p, [doc])
    if persistence['state'] != 'persisted':
        raise ValueError('Local persistence was not confirmed. The page was left open')
    progress['persisted'] = True
    checkpoint('checking_saved_source')
    saved = await check_source()
    if embedded:
        await embedded_devices.recheck(w, p, saved['source'], embedded)
    readback = None
    try:
        readback = await reopen_saved(w, p, proof, expected, step)
        checkpoint('checking_readback')
        if readback['component_digest'] != parts:
            raise ValueError('Reopened components differ from the edited native model')
        if embedded:
            reopened = await check_source()
            await embedded_devices.recheck(w, p, reopened['source'], embedded)
        if await exact_scope() != (group, opened):
            raise ValueError('Schematic scope changed during readback')
        await check_source()
        checkpoint('verified')
        result = dict(**readback, state='verified', current_state_verified=True, persistence_verified=True,
                      closed=True, project_id=project, schematic_id=group, document_id=doc,
                      expected_fingerprint=expected, backup_id=backup['backup_id'],
                      lease_id=p['_save_lease'], native_persistence=persistence,
                      **({'embedded_devices': embedded} if embedded else {}))
        return {**result, 'artifact_id': w.store.save('schematic-save-reopen', result)}
    finally:
        service.workspaces.pop(session, None)
        peer = service.extensions.get(session)
        if peer and peer.get('instance_id') == p['_save_instance'] and readback is None:
            peer['document'] = None
            peer['force_activation'] = True

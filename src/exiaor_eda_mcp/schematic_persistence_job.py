"""Save one reviewed local schematic and verify a fresh read under the same lease."""
import asyncio
import re

from . import embedded_devices, eprj3, schematic_project_evidence, schematic_reopen_defaults, schematic_save_scope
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
    schematic_project_evidence.mode(p)
    instance, lease = _binding(service, p)
    scope = schematic_save_scope.bind(service, p)
    return {**p, '_save_instance': instance, '_save_lease': lease, '_reviewed_scope': scope}


def _binding(service, p):
    lease = require_exclusive_editor_control(service, p)
    peer = service.extensions.get(p['session'], {})
    if peer.get('transport') != 'official-cli' or not peer.get('instance_id'):
        raise ValueError('A live official CLI window is required')
    return peer['instance_id'], lease['lease_id']


def _verified_patch(service, p):
    """Resolve a completed edit from the backend, never from caller-supplied evidence."""
    key = p.get('text_patch_job_id')
    if not isinstance(key, str) or not re.fullmatch('[a-f0-9]{32}', key):
        raise ValueError('Use the job_id returned by schematic_text_patch')
    status = service.jobs.status(key)
    steps = status.get('steps', [])
    if (status.get('operation') != 'workflow.run' or status.get('state') != 'finished'
            or status.get('result_state') != 'completed' or status.get('requires_attention') is not False
            or status.get('owner', {}).get('id') != p['_client']['id']
            or any(status.get(field) != p[field] for field in ('session', 'project_id', 'document_id'))
            or len(steps) != 1 or steps[0].get('operation') != 'document.text_patch'
            or steps[0].get('state') != 'completed' or steps[0].get('result_state') != 'patched'):
        raise ValueError('A completed TEXT edit from this client and exact page is required')
    result = service.store.get(steps[0]['result_artifact_id'])
    doc = result.get('document', {})
    handoff = result.get('source_handoff', {})
    if (result.get('state') != 'patched' or result.get('current_state_verified') is not True
            or result.get('native_accepted') is not True or handoff.get('complete_source_verified') is not True
            or doc.get('id') != p['document_id'] or doc.get('project_id') != p['project_id']
            or result.get('fingerprint') != p['expected_fingerprint']
            or result.get('effective_target_fingerprint') != p['expected_fingerprint']
            or result.get('verification', 'folder') != schematic_project_evidence.mode(p)
            or result.get('embedded_devices') != handoff.get('embedded_devices')):
        raise ValueError('The TEXT edit receipt does not match the reviewed page fingerprint')
    original = service.store.get(result['backup_id'])
    if (original.get('document') != doc or original.get('fingerprint') != result.get('expected_fingerprint')
            or not original.get('source')):
        raise ValueError('Unable to verify the original TEXT edit backup')
    return result


async def _read_saved_placement(w, p, group, edited, native, ids, embedded, capture_page, *, switch_uids=None):
    """Reconcile a delayed V4 layer update without ever repeating a save.

    A complete but transient native mismatch needs two subsequent matching
    proofs. Invalid bindings, changed identities and read errors stop immediately.
    """
    from . import schematic_export_reload
    saved = await capture_page()
    stable = 0
    required = 1
    for attempt in range(3):
        defaults = None
        if saved['fingerprint'] != edited['fingerprint']:
            page = await schematic_project_evidence.page(w, p, group)
            defaults = await asyncio.to_thread(
                schematic_export_reload.verify_saved_placement, edited, saved, page, native, ids,
                **({'switch_uids':switch_uids} if switch_uids else {}))
        try:
            await embedded_devices.recheck(w, p, saved['source'], embedded)
        except embedded_devices.ProofMismatch:
            if attempt:
                raise
            required = 2
        else:
            stable += 1
        latest = await capture_page()
        if latest['fingerprint'] != saved['fingerprint']:
            if defaults or attempt:
                raise ValueError('Unstable placement source after save')
            stable = 0
        elif stable >= required:
            return saved, defaults
        saved = latest
    raise ValueError('Could not verify stable placement evidence after save')


async def verify(service, p, *, mutation=None):
    if mutation not in (None, 'annotation', 'transform', 'graphics', 'wires', 'remove'):
        raise ValueError('Unknown schematic edit')
    job = p.get('_job_id')
    if not job:
        raise ValueError('Submit schematic.save_reopen_verify as a persistent job')
    p = {**p, 'kind': 'sch', '_page_cache': eprj3.PageCache()}
    w = service.workflows
    session, project, doc = p['session'], p['project_id'], p['document_id']
    expected = p['expected_fingerprint']
    tab = f'{doc}@{project}'
    progress = {}
    scope = p['_reviewed_scope']
    siblings = {}

    def checkpoint(stage):
        service.jobs.checkpoint(job, stage=stage, **progress)
        if _binding(service, p) != (p['_save_instance'], p['_save_lease']):
            raise ValueError('The original CLI window or document lease changed')
        if scope and schematic_save_scope.leases(service, p) != scope['leases']:
            raise ValueError('Sibling lease changed since submission')

    async def exact_scope():
        info = await w.check_target(p)
        if info.get('documentType') != 1 or info.get('tabId') != tab:
            raise ValueError('Select the exact open schematic tab before saving')
        group, opened = await _current_save_scope(w, p)
        if scope:
            if (group, opened) != (scope['group'], scope['opened']):
                raise ValueError('Current save scope differs from the reviewed preview')
        elif not group or opened != [(doc, tab)]:
            raise ValueError('Save All requires the target to be the only editable page')
        return group, opened

    async def capture_page():
        snapshot = await w.capture(p)
        heads = snapshot.get('dochead', [])
        if len(heads) != 1 or heads[0]['properties'].get('docType') != 'SCH_PAGE':
            raise ValueError('Expected one native schematic page source')
        return snapshot

    async def check_source():
        snapshot = await capture_page()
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
    from .schematic_persistence_review import window_key
    service.jobs.update(job, save_window_digest=window_key(service, p))
    receipts = {'text_patch_job_id', 'placement_job_id', 'replacement_job_id'} & p.keys()
    if receipts and (mutation or len(receipts) != 1):
        raise ValueError('Cannot combine a persistence receipt with another edit')
    if scope and receipts.intersection({'placement_job_id', 'replacement_job_id'}):
        raise ValueError('Placement or replacement verification requires the only editable page')
    replacement = None
    switch_uids = {}
    placement = None
    edit = _verified_patch(service, p) if 'text_patch_job_id' in p else None
    group, opened = await exact_scope()
    storage = await schematic_save_scope.storage(w, p)
    if scope and storage != scope['project_storage']:
        raise ValueError('Project storage changed after the save preview')
    export = schematic_project_evidence.from_export(p)
    if export != (storage == 'non_folder'):
        raise ValueError('Use folder verification for a folder project. Non-folder projects require explicit '
                         'verification=project_export and project download access for editor readback')
    if (await w.schematic_native(p, 'canvas'))['canvas']['state'] != 'ready':
        raise ValueError('Edited schematic canvas is not ready')
    edited = await check_source()
    if scope and mutation:
        # Review and back up every sibling before the first target edit.
        await schematic_save_scope.visit(w, p, siblings, checkpoint, backup=True)
        if await exact_scope() != (group, opened):
            raise ValueError('Save scope changed before the edit')
        edited = await check_source()
    source_ids = [row.get('id') for row in edited.get('component', [])]
    native = await w.api(p, 'sch_PrimitiveComponent.getAll')
    parts = component_digest(native)
    if len(source_ids) != len(native) or set(source_ids) != {row['PrimitiveId'] for row in native}:
        raise ValueError('Native components do not cover the edited schematic source')
    edit_details = {}
    if mutation == 'remove':
        from . import schematic_removal
        edited, native, embedded, edit_details = await schematic_removal.apply(
            w, p, edited, native, group, checkpoint, exact_scope, progress)
    elif mutation == 'wires':
        from . import schematic_wire_job
        edited, native, embedded, edit_details = await schematic_wire_job.apply(
            w, p, edited, native, group, checkpoint, exact_scope, progress)
    elif mutation == 'graphics':
        from . import schematic_graphics_job
        edited, embedded, edit_details, operations = await schematic_graphics_job.apply(
            w, p, edited, native, group, checkpoint, exact_scope, progress)
    elif mutation == 'transform':
        from . import schematic_pose_job
        edited, native, embedded, edit_details = await schematic_pose_job.apply(
            w, p, edited, native, group, checkpoint, exact_scope, progress)
    elif mutation == 'annotation':
        from . import schematic_annotations
        prior = await embedded_devices.capture(w, p, edited['source'], native, track_all=True)
        edited, native, renames, steps = await schematic_annotations.apply(
            w, p, edited, native, group, checkpoint, exact_scope, progress)
        embedded = await embedded_devices.capture(w, p, edited['source'], native, renames=renames, track_all=True)
        if any(embedded[k] != v for k, v in prior.items() if k not in ('binding_digest', 'component_digest')):
            raise ValueError('Annotation update changed pins, wires or active project')
    elif 'replacement_job_id' in p:
        from . import schematic_replacement_receipt
        replacement, pairs = schematic_replacement_receipt.validate(service, p, edited, native)
        if replacement.get('verified_switch_ids'):
            switch_uids = {key:pairs[key]['attributes']['Unique ID'] for key in replacement['verified_switch_ids']}
            await schematic_replacement_receipt.check_switches(w, p, edited, pairs)
        progress.update(replacement)
        checkpoint('checking_replacement')
        embedded = await embedded_devices.capture(w, p, edited['source'], native, track_all=True, replaced=pairs)
    elif 'placement_job_id' in p:
        from . import schematic_placement_receipt
        placement = schematic_placement_receipt.validate(service, p, edited, native)
        progress.update(placement)
        checkpoint('checking_placement')
        embedded = await embedded_devices.capture(w, p, edited['source'], native,
                                                  track_all=True, placed=placement['placement_ids'])
    else:
        full = export or bool(schematic_reopen_defaults.attribute_owners(native)) and not edit
        embedded = await embedded_devices.capture(w, p, edited['source'], native, track_all=full)
    if mutation:
        expected = edited['fingerprint']
        parts = component_digest(native)
    if edit and edit.get('embedded_devices') != embedded:
        raise ValueError('Embedded device, pin or wire evidence changed since the TEXT edit')
    backup = await w.backup(p)
    progress['backup_id'] = backup['backup_id']
    service.jobs.update(job, backup_id=backup['backup_id'])
    if scope:
        await schematic_save_scope.visit(w, p, siblings, checkpoint, backup=not mutation)
    if backup['fingerprint'] != expected or await exact_scope() != (group, opened):
        raise ValueError('Source or save scope changed during backup')
    await check_source()
    fingerprints = {doc: expected, **{k: v['fingerprint'] for k, v in siblings.items()}}
    proof = dict(schematic_id=group, opened=opened, source_fingerprints=fingerprints)
    if export and await schematic_save_scope.storage(w, p) != storage:
        raise ValueError('Project storage changed before saving')
    checkpoint('saving')
    if await w.api(p, 'sch_Document.save') is not True:
        raise ValueError('Save was not confirmed. Inspect the page and backup before further writes')
    progress['save_acknowledged'] = True
    service.jobs.checkpoint(job, stage='waiting_for_persistence', **progress)
    persistence = await wait_saved_scope(w, p, list(fingerprints))
    if persistence['state'] != ('not_applicable' if export else 'persisted'):
        raise ValueError('Native save status does not match the project storage. The page was left open')
    if not export:
        progress['persisted'] = True
    checkpoint('checking_saved_source')
    reviewed_fingerprint = expected
    save_defaults = None
    if export and (placement or switch_uids) and embedded and embedded.get('all_parts_verified') is True:
        saved, save_defaults = await _read_saved_placement(
            w, p, group, edited, native, sorted(switch_uids) if switch_uids else placement['placement_ids'],
            embedded, capture_page, switch_uids=switch_uids)
    else:
        saved = await capture_page()
        if saved['fingerprint'] != expected:
            if (not export or scope or mutation or receipts or not embedded
                    or embedded.get('all_parts_verified') is not True):
                raise ValueError('The edited schematic fingerprint changed')
            from . import schematic_export_reload
            page = await schematic_project_evidence.page(w, p, group)
            wires = await w.api(p, 'sch_PrimitiveWire.getAll')
            anchored = embedded.get('anchored_hidden_net_ids', ())
            save_defaults = await asyncio.to_thread(
                schematic_export_reload.verify_saved_layers, edited, saved, page, native, wires,
                **({'anchored': anchored} if anchored else {}))
        if embedded:
            await embedded_devices.recheck(w, p, saved['source'], embedded)

    async def verify_saved_objects():
        if replacement:
            await schematic_replacement_receipt.check_disk(w, p, group, native, pairs)
        elif mutation == 'remove':
            await schematic_removal.check_disk(w, p, group, native, edit_details)
        elif mutation == 'wires':
            await schematic_wire_job.check_disk(w, p, group, native, edit_details)

    await verify_saved_objects()
    exported = None
    if export:
        checkpoint('checking_saved_export')
        exported = await schematic_project_evidence.compare_export(w, p, group, saved['source'], native)
        if save_defaults:
            if exported['exported_page_digest'] != save_defaults['export_digest']:
                raise ValueError('Project export changed while verifying saved attribute layers')
            # Keep the reviewed backup immutable. Bind every subsequent read and
            # the final pre-close guard to the exact observed post-save source.
            expected = fingerprints[doc] = saved['fingerprint']
            progress['saved_source_id'] = w.store.save('schematic-saved-source', saved)
            progress['saved_fingerprint'] = expected
        progress['saved_export_checked'] = True
        progress['saved_export_digest'] = exported['exported_page_digest']
        progress['saved_component_digest'] = parts
        if embedded and embedded.get('wire_digest'):
            progress['saved_wire_digest'] = embedded['wire_digest']
    if scope:
        await schematic_save_scope.visit(w, p, siblings, checkpoint)
    owners = schematic_reopen_defaults.attribute_owners(native) if embedded else {}

    async def verify_defaults(current):
        if export:
            from . import schematic_export_reload
            page = await schematic_project_evidence.page(w, p, group)
            ids = set(placement['placement_ids'] if placement else ())
            if not scope and not mutation and not replacement and not edit:
                from .schematic_placement_receipt import pending_reload_ids
                ids.update(pending_reload_ids(service, p, saved, native))
            sample = None
            if schematic_project_evidence.projection(current['source'], page, native) != exported:
                from .schematic_live_inventory import sample as measure_wires
                sample = await measure_wires(w, p, native)
            verified = await asyncio.to_thread(
                schematic_export_reload.verify, saved, current, page, native, ids,
                **({'switch_uids':switch_uids} if switch_uids else {}),
                **({'sample': sample} if sample is not None else {}),
                anchored=(embedded or {}).get('anchored_hidden_net_ids', ()))
            if verified['export_digest'] != exported['exported_page_digest']:
                raise ValueError('Project export changed while verifying first-reload attributes')
            return verified
        references = {c['PrimitiveId']: (c['Component'] if c.get('ComponentType') == 'part'
                                          else dict(c['Component'], marker_kind=c.get('ComponentType')))
                      for c in native if c['PrimitiveId'] in owners}
        return await schematic_reopen_defaults.compare(w, p, group, saved, current, owners, references,
                                                       replacement['replacement_ids'] if replacement else (),
                                                       placement['placement_ids'] if placement else ())

    readback = None
    try:
        readback = await reopen_saved(w, p, proof, expected, step,
                                      verify_defaults=verify_defaults if owners or export else None)
        expected = readback['fingerprint']
        checkpoint('checking_readback')
        if readback['component_digest'] != parts:
            raise ValueError('Reopened components differ from the edited native model')
        if embedded:
            reopened = await check_source()
            reordered = await embedded_devices.recheck(
                w, p, reopened['source'], embedded, previous_source=saved['source'])
            if reordered:
                readback['verified_wire_permutations'] = reordered
            if switch_uids:
                await schematic_replacement_receipt.check_switches(w, p, reopened, pairs)
                readback['switch_contacts_verified'] = True
        if scope:
            await schematic_save_scope.visit(w, p, siblings, checkpoint)
        await verify_saved_objects()
        if export:
            checkpoint('checking_reopened_export')
            reloaded = readback.get('reopen_defaults', {}).get('reopened_export', exported)
            if reloaded != await schematic_project_evidence.compare_export(w, p, group, reopened['source'], native):
                raise ValueError('Project export changed across close and reopen')
        if mutation == 'graphics':
            await schematic_graphics_job.readback(w, p, operations)
            edit_details['graphics_verified'] = len(operations)
        if mutation == 'annotation':
            await schematic_annotations.readback(w, p, steps)
        if await exact_scope() != (group, opened):
            raise ValueError('Schematic scope changed during readback')
        await check_source()
        checkpoint('verified')
        result = dict(**readback, state='verified', current_state_verified=True, persistence_verified=not export,
                      verification=schematic_project_evidence.mode(p), project_storage=storage,
                      closed=True, project_id=project, schematic_id=group, document_id=doc,
                      expected_fingerprint=reviewed_fingerprint, backup_id=backup['backup_id'],
                      lease_id=p['_save_lease'], native_persistence=persistence,
                      **({'embedded_devices': embedded} if embedded else {}))
        if save_defaults:
            result.update(save_defaults=save_defaults, saved_fingerprint=progress['saved_fingerprint'],
                          saved_source_id=progress['saved_source_id'])
        for key in ('verified_marker_caches', 'verified_frame_caches', 'net_visibility_differences', 'source_defaults'):
            if progress.get(key):
                result[key] = progress[key]
        if export:
            result.update(editor_roundtrip_verified=True, project_export=exported,
                          project_export_verified=True,
                          verification_scope='Reopened editor and matching project exports. Disk and remote sync unconfirmed.')
            display = readback.get('reopen_defaults', {}).get('display_review')
            if display:
                result.update(display_review=display, layout_review_required=display['layout_review_required'])
        result.update(edit_details)
        if scope:
            result.update(scope_id=p['scope_id'], siblings=siblings, siblings_verified=True)
        if mutation == 'annotation':
            result.update(edit_backup_id=progress['edit_backup_id'], original_fingerprint=p['expected_fingerprint'],
                          updated_ids=[step['id'] for step in steps], annotations_verified=len(steps),
                          pins_and_wires_unchanged=True)
        if replacement:
            result.update(replacement)
            result['replacement_in_export_verified' if export else 'replacement_on_disk_verified'] = True
        if placement:
            result.update(placement)
        if edit:
            result.update(text_patch_job_id=p['text_patch_job_id'], edit_backup_id=edit['backup_id'],
                          edit_receipt_verified=True)
        return {**result, 'artifact_id': w.store.save('schematic-save-reopen', result)}
    finally:
        service.workspaces.pop(session, None)
        peer = service.extensions.get(session)
        if peer and peer.get('instance_id') == p['_save_instance'] and readback is None:
            peer['document'] = None
            peer['force_activation'] = True

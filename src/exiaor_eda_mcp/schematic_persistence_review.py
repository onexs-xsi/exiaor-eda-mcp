"""Read-only observations for an existing persistence job. No tab activation."""
from .editor_inventory import validate_compact_tabs
from .store import fingerprint


OPERATIONS = {'schematic.save_reopen_verify', 'schematic.annotation_apply', 'component.transform_apply',
              'schematic.graphics_apply', 'schematic.wire_apply', 'schematic.component_remove_apply'}


def window_key(service, p):
    peer = service.extensions.get(p['session'], {})
    if peer.get('transport') != 'official-cli' or not peer.get('instance_id'):
        return None
    return fingerprint([p['session'], peer['instance_id'], p['project_id'], p['document_id']])


def _export_review_allowed(job, parameters):
    progress = job.get('progress', {})
    placement = parameters.get('placement_job_id')
    eligible = (job.get('operation') == 'schematic.save_reopen_verify' and job.get('state') == 'failed'
            and parameters.get('verification') == 'project_export'
            and not any(parameters.get(k) for k in ('replacement_job_id', 'text_patch_job_id',
                                                    'allow_schematic_save_all', 'scope_id', 'sibling_fingerprints'))
            and all(parameters.get(k) == job.get(k) for k in ('session', 'project_id', 'document_id'))
            and job.get('backup_id') and progress.get('backup_id') == job['backup_id']
            and progress.get('save_acknowledged') is True)
    if not eligible:
        return False
    if progress.get('stage') == 'checking_saved_source':
        fields = {'stage', 'save_acknowledged', 'backup_id'}
        if parameters.get('exclusive_editor_control') is not True:
            return False
        if placement:
            fields.update({'placement_job_id', 'edit_backup_id', 'placement_uid_layers_reconciled',
                           'placement_ids', 'placement_receipt_verified', 'placement_layout_review_required'})
            if (progress.get('placement_job_id') != placement or progress.get('placement_receipt_verified') is not True
                    or not progress.get('placement_ids') or not progress.get('edit_backup_id')
                    or progress.get('placement_uid_layers_reconciled') is not False
                    or type(progress.get('placement_layout_review_required')) is not bool):
                return False
        return set(progress) == fields
    return bool(progress.get('stage') == 'reading_reopened_page'
            and all(progress.get(k) is True for k in ('saved_export_checked',
                                                     'close_acknowledged', 'closed', 'reopen_acknowledged'))
            and ((placement and progress.get('placement_receipt_verified') is True
                  and progress.get('placement_job_id') == placement)
                 or (not placement and progress.get('saved_export_digest')
                     and progress.get('saved_component_digest'))))


async def _review_export(w, p, job, parameters, current):
    """Compare a fresh, in-memory export to both sources without replaying a job."""
    from . import embedded_devices, schematic_export_reload, schematic_live_inventory
    from . import schematic_placement_receipt, schematic_project_evidence as evidence
    from .document_source import content_fingerprint
    from .schematic_reopen import component_digest

    progress = job['progress']
    saved = w.store.get(job['backup_id'])
    if (saved['fingerprint'] != parameters['expected_fingerprint']
            or saved['fingerprint'] != content_fingerprint(saved) or saved['document'] != current['document']):
        raise ValueError('Save backup does not match the original reviewed page')
    target = dict(p, verification='project_export', kind='sch')
    parts = await w.api(target, 'sch_PrimitiveComponent.getAll')
    digest = component_digest(parts)
    if progress.get('saved_component_digest', digest) != digest:
        raise ValueError('Native model changed since save')
    placement = {}
    if parameters.get('placement_job_id'):
        placement = schematic_placement_receipt.validate(
            w.service, dict(target, placement_job_id=parameters['placement_job_id']), saved, parts)
        if any(progress.get(k) != v for k, v in placement.items()):
            raise ValueError('Placement evidence differs from the saved job')
    index = await evidence.location(w, target)
    group = await w.api(target, 'dmt_Schematic.getCurrentSchematicInfo')
    doc = target['document_id']
    if (group.get('parentProjectUuid') != target['project_id'] or not group.get('uuid')
            or sum(page.get('uuid') == doc for page in group.get('page', [])) != 1):
        raise ValueError('Schematic owner changed after save')
    docs = await evidence.documents(w, target, index, group['uuid'])
    page = docs['SCH_PAGE'][doc]
    pins, wires = await schematic_live_inventory.sample(w, target, parts)
    from . import schematic_net_display
    anchored = schematic_net_display.anchored(current['source'], parts, pins, wires) if any(
        c.get('ComponentType') in embedded_devices.MARKERS for c in parts) else ()
    before_close = progress['stage'] == 'checking_saved_source'
    baseline = saved

    def verify_save(snapshot):
        if placement:
            return schematic_export_reload.verify_saved_placement(saved, snapshot, page, parts, placement['placement_ids'])
        return schematic_export_reload.verify_saved_layers(saved, snapshot, page, parts, wires, anchored=anchored)

    if before_close:
        proof = verify_save(current)
    else:
        if 'saved_source_id' in progress:
            baseline = w.store.get(progress['saved_source_id'])
            if baseline['fingerprint'] != progress['saved_fingerprint']:
                raise ValueError('Saved source no longer matches the job')
            verify_save(baseline)
        ids = set(placement.get('placement_ids', ()))
        ids.update(schematic_placement_receipt.pending_reload_ids(w.service, target, baseline, parts))
        proof = schematic_export_reload.verify(baseline, current, page, parts, ids, anchored=anchored,
                                               sample=(pins, wires))
    if progress.get('saved_export_digest', proof['export_digest']) != proof['export_digest']:
        raise ValueError('Project export no longer matches the recorded export')

    def bindings(snapshot, pins=pins, wires=wires):
        return embedded_devices.verify_bindings(docs, doc, snapshot['source'], parts, pins, wires,
                                                track_all=True, export=True)

    checked = bindings(current)
    if placement and (checked != bindings(current, *await schematic_live_inventory.sample(w, target, parts))
                      or index != await evidence.location(w, target)):
        raise ValueError('Unstable pins, wires or project during placement review')
    if (checked != bindings(saved) or (baseline is not saved and checked != bindings(baseline))
            or component_digest(await w.api(target, 'sch_PrimitiveComponent.getAll')) != digest
            or (await w.capture(target))['fingerprint'] != current['fingerprint']):
        raise ValueError('Unstable schematic model during export review')
    return dict(current_export_verified=True, reviewed_source_verified=True, native_model_verified=True,
                saved_source_verified=not before_close,
                original_export_digest_available='saved_export_digest' in progress,
                original_job_unchanged=True, replayed=False, reviewed_fingerprint=saved['fingerprint'],
                reopen_verified=not before_close, saved_fingerprint=None if before_close else baseline['fingerprint'],
                exported_page_digest=proof['export_digest'], objects=proof['objects'],
                verified_placements=len(proof.get('verified_placements', ())), attributes_checked=len(proof['attributes']),
                verified_marker_templates=len(proof.get('verified_marker_templates', ())),
                **({'display_review': proof['display_review']} if proof.get('display_review') else {}),
                placement_layout_review_required=placement.get('placement_layout_review_required', False),
                uid_layer_defaults=sum(row['key'] == 'Unique ID' for row in proof['attributes']),
                negative_uid_layers=sum(row['key'] == 'Unique ID' and row['new_z'] == -5 for row in proof['attributes']),
                net_layer_defaults=sum(row['key'] == 'NET' for row in proof['attributes']),
                relevance_layer_defaults=sum(row['key'] == 'Relevance' for row in proof['attributes']),
                wire_count=checked['wire_count'], pin_count=checked['pin_count'],
                part_count=sum(row['ComponentType'] == 'part' for row in parts),
                scope='Current native model and export match the reviewed and active sources. Disk and remote sync unconfirmed.')


async def observe(w, p, job, parameters):
    """Separate historical acknowledgements from the presently visible source."""
    progress = job.get('progress', {})
    service = w.service
    doc, project = p['document_id'], p['project_id']
    tab = f'{doc}@{project}'
    key = job.get('save_window_digest')
    result = dict(last_stage=progress.get('stage'), persistence_verified=False,
                  acknowledgements={k: progress.get(k) is True for k in (
                      'save_acknowledged', 'persisted', 'close_acknowledged', 'closed', 'reopen_acknowledged')},
                  annotations_verified=progress.get('annotations_verified', 0))

    def same_window():
        return key and key == window_key(service, p)

    if not same_window():
        return dict(result, observation='window_unverified')

    async def inventory():
        listing = await service.call(p['session'], 'documents.list', {
            'project_id': project, 'include_projects': False})
        tabs = validate_compact_tabs(listing)
        if not same_window():
            return 'window_unverified'
        if tab not in tabs:
            return 'tab_absent'
        row = tabs[tab]
        if (row.get('type'), row.get('document_id'), row.get('project_id')) != (1, doc, project):
            return 'tab_identity_mismatch'
        return 'active' if (listing.get('current') or {}).get('tab_id') == tab else 'inactive'

    try:
        state = await inventory()
        if state != 'active':
            return dict(result, observation=state)
        references = {'reviewed_input': parameters['expected_fingerprint']}
        if progress.get('next_fingerprint'):
            references['pending_annotation'] = progress['next_fingerprint']
        for field in ('edit_backup_id', 'backup_id'):
            if job.get(field):
                backup = w.store.get(job[field])
                owner = backup.get('document') or {}
                if owner.get('id') != doc or owner.get('project_id') != project:
                    return dict(result, observation='backup_identity_mismatch')
                references[field] = backup['fingerprint']
        observed = None
        for _ in range(2):
            info = await w.check_target(p)
            if info.get('tabId') != tab or info.get('documentType') != 1 or not same_window():
                return dict(result, observation='target_changed')
            current = await w.capture({**p, 'kind': 'sch'})
            heads = current.get('dochead', [])
            if len(heads) != 1 or heads[0]['properties'].get('docType') != 'SCH_PAGE':
                return dict(result, observation='invalid_source')
            if observed is not None and current['fingerprint'] != observed:
                return dict(result, observation='source_changed')
            observed = current['fingerprint']
        if await inventory() != 'active':
            return dict(result, observation='target_changed')
        if _export_review_allowed(job, parameters):
            proof = await _review_export(w, p, job, parameters, current)
            if await inventory() != 'active':
                return dict(result, observation='target_changed')
            result['export_review'] = proof
        return dict(result, observation='stable_active_source', fingerprint=observed,
                    matches={k: observed == value for k, value in references.items()})
    except (ValueError, RuntimeError, KeyError, OSError) as error:
        return dict(result, observation='unavailable', error_type=type(error).__name__)

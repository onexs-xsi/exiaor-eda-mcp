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
        return dict(result, observation='stable_active_source', fingerprint=observed,
                    matches={k: observed == value for k, value in references.items()})
    except (ValueError, RuntimeError, KeyError, OSError) as error:
        return dict(result, observation='unavailable', error_type=type(error).__name__)

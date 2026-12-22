"""Authenticate a newly placed set before the local project has its records."""
import json
import re

from .document_source import content_fingerprint
from .schematic_persistence_review import window_key
from .schematic_reopen import component_digest


def pending_reload_ids(service, p, saved, native):
    """Find unreloaded instances after an earlier acknowledged placement save.

    These IDs authorize only first-reload presentation checks. They never
    authorize absent components in an export, edits, or a new placement.
    """
    from .schematic_persistence_review import _export_review_allowed
    from .store import fingerprint

    window = window_key(service, p)
    owner = p.get('_client', {}).get('id')
    if not window or not owner or not getattr(service.store, 'db', None):
        return []
    rows = service.store.db.execute(
        """SELECT value FROM jobs WHERE state='failed'
           AND json_extract(value,'$.operation')='schematic.save_reopen_verify'
           AND json_extract(value,'$.save_window_digest')=?
           AND json_extract(value,'$.owner.id')=?
           AND json_extract(value,'$.progress.stage')='checking_saved_source'
           AND json_extract(value,'$.progress.placement_receipt_verified')=1
           ORDER BY rowid DESC LIMIT 32""", (window, owner)).fetchall()
    if not rows:
        return []
    current = {c['PrimitiveId']: c for c in native}
    uid_fields = {r['id']: r['properties'] for r in saved['records'] if r['type'] == 'ATTR'
                  and r['properties'].get('key') == 'Unique ID'}
    confirmed = set()
    for (raw,) in rows:
        job = json.loads(raw)
        progress = job['progress']
        if any(job.get(k) != p[k] for k in ('session', 'project_id', 'document_id')):
            continue
        try:
            params = service.store.get(job['input_artifact_id'])['parameters']
            if not params.get('placement_job_id') or not _export_review_allowed(job, params):
                continue
            prior = service.store.get(job['backup_id'])
            if (prior['document'] != saved['document'] or prior['fingerprint'] != params['expected_fingerprint']
                    or content_fingerprint(prior) != prior['fingerprint']):
                continue
            # Validate the receipt against its original page membership. A later
            # job may have added other devices, markers, wires and NC records.
            original = [current[c['id']] for c in prior['component']]
            info = validate(service, dict(p, placement_job_id=params['placement_job_id']), prior, original)
            if any(progress.get(k) != v for k, v in info.items()):
                continue
            ids = set(info['placement_ids'])
            for row in prior['attr']:
                attr = row['properties']
                pid = attr.get('parentId')
                if attr.get('key') != 'Unique ID' or pid not in ids:
                    continue
                active = uid_fields.get(row['id'], {})
                if (type(active.get('zIndex')) is int and active['zIndex'] in (-5, 1)
                        and active.get('value') == current[pid].get('UniqueId')
                        and fingerprint(dict(active, zIndex=None)) == fingerprint(attr)
                        and all(attr.get(k, False) is None for k in ('x', 'y', 'rotation', 'keyVisible', 'valueVisible'))):
                    confirmed.add(pid)
        except (KeyError, ValueError, TypeError):
            # Missing or stale historical evidence gives no new permission.
            continue
    return sorted(confirmed)


def _placement_layers(edited, created, original):
    """Reconstruct only V4's null -> -5 placeholders on this exact created set."""
    if edited['fingerprint'] == original:
        return False
    pending = {c['PrimitiveId']: c.get('UniqueId') for c in created}
    records = []
    for row in edited.get('records', []):
        attr = row.get('properties') or {}
        owner = attr.get('parentId')
        if row['type'] == 'ATTR' and attr.get('key') == 'Unique ID' and owner in pending:
            uid = pending.pop(owner)
            if (not isinstance(uid, str) or not re.fullmatch(r'exiaor_eda_mcp_[a-f0-9]{32}', uid)
                    or attr.get('value') != uid or type(attr.get('zIndex')) is not int or attr['zIndex'] != -5
                    or any(k not in attr or attr[k] is not None for k in
                           ('x', 'y', 'rotation', 'keyVisible', 'valueVisible'))):
                raise ValueError('Unverified placement Unique ID layer')
            row = {**row, 'properties': {**attr, 'zIndex': None}}
        records.append(row)
    if pending or content_fingerprint({'records': records}) != original:
        raise ValueError('Placement source does not match the original receipt')
    return True


def validate(service, p, edited, native):
    key = p['placement_job_id']
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('Use the job_id returned by component_place')
    status = service.jobs.status(key)
    result = status.get('result') or {}
    window = window_key(service, p)
    if (status.get('state') != 'finished' or status.get('operation') != 'component.place'
            or result.get('state') not in ('completed', 'needs_layout')
            or status.get('owner', {}).get('id') != p['_client']['id']
            or any(p[k] != status.get(k) for k in ('session', 'project_id', 'document_id'))
            or not window or window != status.get('placement_window_digest')
            or status.get('backup', {}).get('backup_id') != result.get('backup_id')):
        raise ValueError('Require a successful placement in the same window, client, page and source')
    backup = service.store.get(result['backup_id'])
    if (backup.get('document') != edited['document'] or not backup.get('source')
            or backup.get('fingerprint') != result.get('fingerprint')):
        raise ValueError('Placement backup does not identify this page')
    created = result.get('created')
    recorded = component_digest(created)
    ids = {c['PrimitiveId'] for c in created}
    prior = {r['id'] for r in backup.get('component', [])}
    if (not ids or status.get('created_ids') != [c['PrimitiveId'] for c in created]
            or ids & prior or prior | ids != {c['PrimitiveId'] for c in native}
            or any(c.get('ComponentType') != 'part' or not (c.get('Component') or {}).get('libraryUuid')
                   for c in created)
            or component_digest([c for c in native if c['PrimitiveId'] in ids]) != recorded):
        raise ValueError('Placement receipt does not match the exact new native parts')
    layers = _placement_layers(edited, created, result.get('after_fingerprint'))
    return dict(placement_job_id=key, edit_backup_id=result['backup_id'],
                placement_uid_layers_reconciled=layers,
                placement_ids=sorted(ids), placement_receipt_verified=True,
                placement_layout_review_required=result['state'] == 'needs_layout')

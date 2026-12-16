"""Authenticate a newly placed set before the local project has its records."""
import re

from .schematic_persistence_review import window_key
from .schematic_reopen import component_digest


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
            or result.get('after_fingerprint') != edited['fingerprint']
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
    return dict(placement_job_id=key, edit_backup_id=result['backup_id'],
                placement_ids=sorted(ids), placement_receipt_verified=True,
                placement_layout_review_required=result['state'] == 'needs_layout')

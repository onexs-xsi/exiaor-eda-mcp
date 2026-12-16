"""Bind unsaved official library replacements to one completed native job."""
import asyncio
import re

from . import embedded_devices
from .schematic_persistence_review import window_key
from .schematic_reopen import component_digest
from .schematic_replacement import PLAN_KIND, PRESERVED
from .text_patch import source_records


def _original(before, ids):
    rows = source_records(before['source'])
    attrs = embedded_devices._attributes((r['properties'] for r in rows if r['key'][0] == 'ATTR'), ids)
    parts = {row['key'][1]: row['properties'].get('partId') for row in rows if row['key'][0] == 'COMPONENT'}
    if not ids <= parts.keys() or any(set(a) != {'Unique ID', 'Device', 'Symbol', 'Designator'}
                                     or not all(a.values()) for a in attrs.values()):
        raise ValueError('Original identities missing from replacement backup')
    return attrs, parts


def validate(service, p, edited, native):
    key = p['replacement_job_id']
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('Use the job_id returned by schematic_component_replace_apply')
    status = service.jobs.status(key)
    result = status.get('result') or {}
    window = window_key(service, p)
    if (status.get('state') != 'finished' or status.get('operation') != 'schematic.component_replace.apply'
            or result.get('state') != 'replaced' or result.get('connectivity_verified') is not True
            or result.get('current_state_verified') is not True or result.get('requires_attention')
            or not window or window != status.get('replacement_window_digest')
            or status.get('owner', {}).get('id') != p['_client']['id']
            or any(p[k] != status.get(k) for k in ('session', 'project_id', 'document_id'))
            or result.get('after_fingerprint') != edited['fingerprint']
            or status.get('replacement_component_digest') != component_digest(native)
            or not result.get('plan_id') or result['plan_id'] != status.get('replacement_plan_id')):
        raise ValueError('Require a complete replacement by this client in the same window and unchanged page')
    plan = service.store.get(result['plan_id'], kind=PLAN_KIND)
    items = result.get('items')
    if (not isinstance(items, list) or not items or len(items) != len(plan['items'])
            or len(items) != result.get('completed_count') or len(items) != result.get('planned_count')
            or plan['document'] != edited['document'] or items[0].get('backup_id') != result.get('backup_id')
            or not result.get('backup_id') or result['backup_id'] != status.get('backup', {}).get('backup_id')):
        raise ValueError('Incomplete replacement receipt or mismatched page')
    original_ids = {item['primitive_id'] for item in plan['items']}
    if len(original_ids) != len(items):
        raise ValueError('Ambiguous replacement plan')
    current = {c['PrimitiveId']:c for c in native}
    expected = plan['fingerprint']
    pairs = {}
    for n, (item, reviewed) in enumerate(zip(items, plan['items'], strict=True)):
        before = service.store.get(item['backup_id'], kind='document-backup')
        old, new = reviewed['primitive_id'], item.get('primitive_id')
        if (item.get('state') != 'replaced' or item.get('connectivity_verified') is not True
                or item.get('original_primitive_id') != old or not new or new not in current or new in pairs
                or item.get('before_fingerprint') != expected or before.get('fingerprint') != expected
                or before.get('document') != edited['document'] or not before.get('source')):
            raise ValueError('Replacement backup or edit chain is incomplete')
        if n == 0:
            attrs, parts = _original(before, original_ids)
            inventory = set(parts)
        if old not in inventory or old != new and new in inventory:
            raise ValueError('Replacement reused another instance ID')
        inventory.remove(old)
        inventory.add(new)
        original, part, target = reviewed['original'], current[new], reviewed['target']
        if (part.get('ComponentType') != 'part' or not (part.get('Component') or {}).get('libraryUuid')
                or part.get('Component') != item.get('device') or part.get('Footprint') != item.get('footprint')
                or part['Component'].get('libraryUuid') != target['library_uuid']
                or part['Component'].get('name') != target['name'] or part.get('SubPartName') != target['subpart']
                or any(part.get(k) != v for k, v in target['identity_properties'].items())
                or any(part.get(k) != original[k] for k in PRESERVED)
                or attrs[old]['Unique ID'] != part['UniqueId'] or attrs[old]['Designator'] != part['Designator']
                or not parts[old]):
            raise ValueError('Native replacement no longer matches the reviewed identity')
        pairs[new] = dict(original_id=old, attributes=attrs[old], part_id=parts[old])
        expected = item.get('fingerprint')
    if inventory != current.keys() or expected != edited['fingerprint']:
        raise ValueError('Replacement changed another component or the edited page')
    evidence = dict(replacement_job_id=key, edit_backup_id=result['backup_id'],
                    replacement_ids=sorted(pairs), replacement_receipt_verified=True)
    return evidence, pairs


async def check_disk(w, p, group, parts, pairs):
    index = await w.service.cli_host.active_index(p)
    doc = p['document_id']
    docs = await asyncio.to_thread(embedded_devices._saved, index, group, doc, p.get('_page_cache'))
    page = docs['SCH_PAGE'][doc]
    gone = {row['original_id'] for row in pairs.values()} - pairs.keys()
    if (set(page.get('COMPONENT', {})) != {part['PrimitiveId'] for part in parts}
            or any(a.get('parentId') in gone for a in page.get('ATTR', {}).values())
            or index != await w.service.cli_host.active_index(p)):
        raise ValueError('Replaced component set or obsolete references differ from the saved page')

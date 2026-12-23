"""Bind unsaved official library replacements to one completed native job."""
import re

from . import embedded_devices
from .schematic_persistence_review import window_key
from .schematic_reopen import component_digest
from .schematic_replacement import PLAN_KIND, PRESERVED
from .text_patch import source_records


def _original(before, ids, switches=None):
    rows = source_records(before['source'])
    attrs = embedded_devices._attributes((r['properties'] for r in rows if r['key'][0] == 'ATTR'), ids)
    parts = {row['key'][1]: row['properties'].get('partId') for row in rows if row['key'][0] == 'COMPONENT'}
    for key, proof in (switches or {}).items():
        if key not in parts:
            raise ValueError('Original switch is missing from backup')
        source = next(row['properties'] for row in rows if row['key'] == ('COMPONENT', key))
        device = proof['source_device']
        if (parts[key] != proof['source_part'] or attrs[key].get('Symbol') != proof['source_symbol']
                or attrs[key].get('Designator') != proof['request']['designator']
                or attrs[key].get('Device') not in ('', device['uuid'])
                or not embedded_devices._device_cache(source, device)):
            raise ValueError('Original switch source and measured library identity differ')
        attrs[key]['Device'] = device['uuid']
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
    selections, expected = plan['items'], plan['fingerprint']
    linked = plan.get('verified_previous')
    if linked:
        from .switch_recovery import join
        if result.get('previous_switch_job_id') != linked['job_id']:
            raise ValueError('Previous switch receipt is missing')
        selections, items, expected = join(service, p, plan, items)
    original_ids = {item['primitive_id'] for item in selections}
    if len(original_ids) != len(items):
        raise ValueError('Ambiguous replacement plan')
    current = {c['PrimitiveId']:c for c in native}
    pairs = {}
    switches = {row['primitive_id']:row['switch'] for row in selections if 'switch' in row}
    for n, (item, reviewed) in enumerate(zip(items, selections, strict=True)):
        before = service.store.get(item['backup_id'], kind='document-backup')
        old, new = reviewed['primitive_id'], item.get('primitive_id')
        state = 'verified_read_only' if linked and n == 0 else 'replaced'
        if (item.get('state') != state or item.get('connectivity_verified') is not True
                or item.get('original_primitive_id') != old or not new or new not in current or new in pairs
                or item.get('before_fingerprint') != expected or before.get('fingerprint') != expected
                or before.get('document') != edited['document'] or not before.get('source')):
            raise ValueError('Replacement backup or edit chain is incomplete')
        if n == 0:
            attrs, parts = _original(before, original_ids, switches)
            inventory = set(parts)
        if old not in inventory or old != new and new in inventory:
            raise ValueError('Replacement reused another instance ID')
        inventory.remove(old)
        inventory.add(new)
        original, part, target = reviewed['original'], current[new], reviewed['target']
        if old in switches:
            proof = switches[old]
            if (item.get('method') != 'staged_switch_half_turn' or item.get('switch_contacts') != proof
                    or item.get('effective_names_verified') is not True or item.get('target_rotation') != 180
                    or proof['rotation'] != 180 or original['Rotation'] != 0 or original['Mirror'] is not False
                    or item.get('no_connects') != proof['target_nc'] or new == old
                    or item.get('pin_positions') != reviewed['target_pin_positions']):
                raise ValueError('Incomplete half-turn switch readback or changed contact mapping')
            original = dict(original, Rotation=proof['rotation'])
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
        if old in switches:
            pairs[new].update(source_device=switches[old]['source_device'], switch=switches[old],
                              positions=reviewed['target_pin_positions'])
        expected = item.get('fingerprint')
    if inventory != current.keys() or expected != edited['fingerprint']:
        raise ValueError('Replacement changed another component or the edited page')
    evidence = dict(replacement_job_id=key, edit_backup_id=result['backup_id'],
                    replacement_ids=sorted(pairs), replacement_receipt_verified=True)
    if switches:
        evidence['verified_switch_ids'] = sorted(pairs)
    if linked:
        evidence.update(previous_switch_job_id=linked['job_id'], previous_switch_verified=True,
                        previous_switch_backup_id=linked['item']['backup_id'])
    return evidence, pairs


def _switch_pins(page, pairs, all_pins):
    from .schematic_replacement import _pin_positions, _verify_nc_records
    proofs = {key:row['switch'] for key,row in pairs.items() if 'switch' in row}
    for key, proof in proofs.items():
        pins = all_pins[key]
        if _pin_positions(pins, 'PinNumber', ('X','Y')) != pairs[key]['positions']:
            raise ValueError('Reviewed switch anchors changed before or after save')
        _verify_nc_records(page, pairs[key]['positions'], proof['target_nc'],
                           {row['PinNumber']:row['PrimitiveId'] for row in pins})
    return proofs


async def check_switches(w, p, page, pairs):
    from . import switch_replacement
    if not any('switch' in row for row in pairs.values()):
        return
    context = await w.native_measurements(p, page, include_boxes=False)
    proofs = _switch_pins(page, pairs, context['all_component_pins'])
    await switch_replacement.check_networks(w, p, page, context, proofs, replaced=True)


def check_reopened_switches(current, stored, pairs, parts, pins, wires):
    """Use the exact independent sample already bound to the reviewed export."""
    from . import marker_conversion, switch_replacement
    _verify_stored(stored, parts, pairs)
    proofs = _switch_pins(current, pairs, pins)
    if not proofs or proofs.keys() != pairs.keys():
        raise ValueError('Require an all-switch receipt')
    model = marker_conversion.model(current, parts, pins, wires)
    for key, proof in proofs.items():
        switch_replacement.verify_model(model, key, proof, replaced=True)


async def check_disk(w, p, group, parts, pairs):
    from . import schematic_project_evidence as evidence
    page = await evidence.page(w, p, group)
    _verify_stored(page, parts, pairs)


def _verify_stored(page, parts, pairs):
    gone = {row['original_id'] for row in pairs.values()} - pairs.keys()
    if (set(page.get('COMPONENT', {})) != {part['PrimitiveId'] for part in parts}
            or any(a.get('parentId') in gone for a in page.get('ATTR', {}).values())):
        raise ValueError('Replaced component set or obsolete references differ from the saved page')

"""Prove save and first-reload defaults against an epro2 export in editor coordinates."""
from collections import Counter, defaultdict
import math
import re

from .document_source import content_fingerprint, parse_source
from .embedded_devices import _device_cache, _library_cache
from .schematic_project_evidence import projection
from .store import fingerprint
from .text_patch import source_records


def verify_saved_layers(edited, saved, page, components, wires, *, anchored=()):
    """V4 materializes a pair of null wire layers on save, before any reload."""
    from .schematic_live_inventory import wire_names
    from .schematic_pose import _wire_model

    expected = projection(edited['source'], page, components)
    if (saved['document'] != edited['document'] or content_fingerprint(saved) != saved['fingerprint']
            or projection(saved['source'], page, components) != expected):
        raise ValueError('Saved page does not match the reviewed export')
    old = {r['key']: r['properties'] for r in source_records(edited['source'])}
    records = source_records(saved['source'])
    new = {r['key']: r['properties'] for r in records}
    if old.keys() != new.keys():
        raise ValueError('Changed record identities during save')
    counts = Counter(row.get('lineGroup') for (kind, _), row in old.items() if kind == 'LINE')
    labels = Counter(row.get('parentId') for (kind, _), row in old.items() if kind == 'ATTR')
    pairs = defaultdict(set)
    changes = []
    clean = parse_source(saved['source'], edited['document'], 'sch')
    for record in clean['records']:
        kind, aid = record['type'], record.get('id')
        if kind == 'DOCHEAD':
            continue
        a, b = old[kind, aid], record['properties']
        if fingerprint(a) == fingerprint(b):
            continue
        owner, key, z = a.get('parentId'), a.get('key'), b.get('zIndex')
        if (kind != 'ATTR' or ('WIRE', owner) not in old or labels[owner] != 2 or not counts[owner]
                or key not in ('Relevance', 'NET') or key in pairs[owner]
                or 'zIndex' not in a or a['zIndex'] is not None or type(z) is not int
                or fingerprint(dict(b, zIndex=None)) != fingerprint(a)
                or fingerprint(page['ATTR'][aid]) != fingerprint(a)):
            raise ValueError('Unverified attribute or object change during save')
        if key == 'Relevance':
            if (z != 0 or a.get('value') != '[]' or any(a.get(f, False) is not None
                    for f in ('x', 'y', 'rotation', 'keyVisible', 'valueVisible'))):
                raise ValueError('Expected an empty hidden wire linkage')
        elif (z != counts[owner] + 1 or not isinstance(a.get('value'), str) or not a['value'].strip()
              or a.get('keyVisible') is not False
              or not (a.get('valueVisible') is True or a.get('valueVisible') is False and aid in anchored)
              or any(type(a.get(f)) not in (int, float) or not math.isfinite(a[f]) for f in ('x', 'y'))):
            raise ValueError('Unexpected wire label layer or position during save')
        pairs[owner].add(key)
        record['properties'] = a
        changes.append(dict(primitive_id=aid, parent_id=owner, key=key, old_z=None, new_z=z))
    if (not pairs or any(keys != {'Relevance', 'NET'} for keys in pairs.values())
            or content_fingerprint(clean) != edited['fingerprint']):
        raise ValueError('Incomplete wire layer pair or other source change during save')
    _wire_model(saved, wires, allow_points=True)
    wire_names(records, {wire['PrimitiveId']: wire for wire in wires}, anchored=anchored)
    return dict(reviewed_fingerprint=edited['fingerprint'], saved_fingerprint=saved['fingerprint'],
                attributes=changes, export_digest=expected['exported_page_digest'], objects=expected['objects'])


def _negative_template(old, owner, part, fields, page):
    """Identify the V4 library template where the hidden ID precedes layers -4..-1."""
    expected = {'Add into BOM': (-4, part.get('AddIntoBom')), 'Convert to PCB': (-3, part.get('AddIntoPcb')),
                'Device': (-2, (part.get('Component') or {}).get('uuid')), 'Footprint': (-1, None)}
    if not (part.get('SubPartName') and old.get(('COMPONENT', owner), {}).get('partId') == part['SubPartName']):
        return False
    for key, (layer, value) in expected.items():
        if len(fields[key]) != 1:
            return False
        aid, row = fields[key][0]
        if (type(row.get('zIndex')) is not int or row['zIndex'] != layer
                or not _stored_layer(row, page['ATTR'].get(aid, {}))):
            return False
        if key in ('Add into BOM', 'Convert to PCB'):
            if type(value) is not bool or row.get('value') != ('yes' if value else 'no'):
                return False
        elif key == 'Device' and (not value or row.get('value') != value):
            return False
    return True


def _verified_uid(part, switch_uid):
    uid = part.get('UniqueId')
    if switch_uid is not None:
        return (bool(switch_uid) and uid == switch_uid and part.get('SupplierId') == 'C2826937'
                and part.get('Rotation') == 180 and part.get('Mirror') is False)
    return isinstance(uid, str) and bool(re.fullmatch('exiaor_eda_mcp_[a-f0-9]{32}', uid))


def _switch_cache(record, old, page, native, switch_uids):
    """Reconstruct only a confirmed empty -> populated name on the same cache UUID."""
    owner = record.get('id')
    if record['type'] != 'COMPONENT' or owner not in (switch_uids or {}):
        return False
    before, current = old['COMPONENT', owner], record['properties']
    part = native[owner]
    ref = part.get('Component') or {}
    if (not _verified_uid(part, switch_uids[owner]) or _device_cache(before, ref)
            or not _device_cache(current, ref)
            or not _library_cache(before, part, (a for (kind, _), a in old.items() if kind == 'ATTR'))
            or not _library_cache(page['COMPONENT'][owner], part, page['ATTR'].values())):
        return False
    current['attrs']['DeviceName'] = before['attrs']['DeviceName']
    return True


def verify_saved_placement(edited, saved, page, components, placements, *, switch_uids=None):
    """V4 assigns layer 1 or the library template's -5 to hidden placement IDs.

    Callers also verify native bindings, pins and wires against the project export.
    The saved source must reconstruct the exact reviewed fingerprint.
    """
    expected = projection(edited['source'], page, components)
    if (saved['document'] != edited['document'] or content_fingerprint(saved) != saved['fingerprint']
            or content_fingerprint(edited) != edited['fingerprint']
            or projection(saved['source'], page, components) != expected):
        raise ValueError('Saved placement does not match the reviewed export')
    native = {c['PrimitiveId']: c for c in components}
    pending = set(placements)
    if not pending or len(pending) != len(placements) or not pending <= native.keys():
        raise ValueError('Missing or ambiguous placement receipt')
    old = {r['key']: r['properties'] for r in source_records(edited['source'])}
    by_owner = defaultdict(lambda: defaultdict(list))
    for (kind, field_id), attr in old.items():
        if kind == 'ATTR' and attr.get('parentId') in pending:
            by_owner[attr['parentId']][attr.get('key')].append((field_id, attr))
    clean = parse_source(saved['source'], edited['document'], 'sch')
    changes = []
    for record in clean['records']:
        kind, aid = record['type'], record.get('id')
        if kind == 'DOCHEAD':
            continue
        a, b = old.get((kind, aid)), record['properties']
        if fingerprint(a) == fingerprint(b):
            continue
        if _switch_cache(record, old, page, native, switch_uids):
            changes.append(dict(primitive_id=aid, parent_id=aid, key='DeviceName'))
            continue
        owner = b.get('parentId')
        part = native.get(owner, {})
        z = b.get('zIndex')
        if (kind != 'ATTR' or owner not in pending or b.get('key') != 'Unique ID'
                or len(by_owner[owner]['Unique ID']) != 1
                or part.get('ComponentType') != 'part' or not (part.get('Component') or {}).get('libraryUuid')
                or not _verified_uid(part, (switch_uids or {}).get(owner))
                or b.get('value') != part['UniqueId'] or type(z) is not int
                or not (z == 1 or z == -5 and _negative_template(old, owner, part, by_owner[owner], page))
                or any(b.get(k, False) is not None for k in ('x', 'y', 'rotation', 'keyVisible', 'valueVisible'))
                or fingerprint(dict(b, zIndex=None)) != fingerprint(a)
                or fingerprint(page['ATTR'].get(aid)) != fingerprint(a)):
            raise ValueError(f'Unverified placement attribute or object change during save ({kind} {aid})')
        pending.remove(owner)
        record['properties'] = a
        changes.append(dict(primitive_id=aid, parent_id=owner, key='Unique ID', old_z=None, new_z=z))
    if (not changes or (pending and not switch_uids) or (switch_uids and set(switch_uids) != set(placements))
            or content_fingerprint(clean) != edited['fingerprint']):
        raise ValueError('Incomplete placement layers or other source change during save')
    return dict(reviewed_fingerprint=edited['fingerprint'], saved_fingerprint=saved['fingerprint'],
                attributes=changes, verified_placements=sorted(placements),
                export_digest=expected['exported_page_digest'], objects=expected['objects'])


def _layers(fields, side):
    layers = defaultdict(set)
    for key, pair in fields.items():
        row = pair[side]
        if row.get('x') is not None or row.get('y') is not None:
            if type(row.get('zIndex')) is not int:
                raise ValueError('Missing positioned attribute layer')
            layers[row['zIndex']].add(key)
    return [layers[z] for z in sorted(layers)]


def _placed(fields, component, live, stored, switch_uid=None):
    """Require a whole verified library instance, including both positioned labels."""
    device = component.get('Component') or {}
    uid = component.get('UniqueId')
    values = {'Unique ID': uid, 'Device': device.get('uuid'),
              'Symbol': (component.get('Symbol') or {}).get('uuid'), 'Designator': component.get('Designator')}
    cached = _device_cache(live, device)
    if switch_uid and 'Device' in fields and fields['Device'][0].get('value') == '':
        values['Device'] = ''
        cached = (_library_cache(live, component, (b for a, b in fields.values()))
                  and _library_cache(stored, component, (a for a, b in fields.values())))
    if (component.get('ComponentType') != 'part' or not device.get('libraryUuid')
            or not _verified_uid(component, switch_uid)
            or not cached or 'Name' not in fields
            or any((not v and not (switch_uid and k == 'Device' and v == ''))
                   or k not in fields or fields[k][0].get('value') != v for k, v in values.items())
            or not component.get('SubPartName') or stored.get('partId') != component['SubPartName']
            or live.get('partId') != component['SubPartName']
            or _layers(fields, 0) != _layers(fields, 1)):
        raise ValueError('Reopened component identity or positioned attribute order changed')
    observed = set()
    for key, (a, b) in fields.items():
        z = b.get('zIndex')
        if (type(z) is not int or not 1 <= z <= 100000 or z in observed
                or (key not in ('Name', 'Designator') and any(
                    a.get(field) is not None for field in ('x', 'y', 'keyVisible', 'valueVisible')))):
            raise ValueError('Unverified library template layers or visible attributes')
        observed.add(z)


def _stored_layer(a, saved, *, placement=False, switch_uid=None):
    if 'zIndex' not in saved:
        return False
    if saved['zIndex'] is None:
        # Only hidden placement IDs and NET labels use a null exported layer.
        uid = (a.get('key') == 'Unique ID' and (a.get('zIndex') == -5 or placement and a.get('zIndex') == 1)
               and (bool(re.fullmatch('exiaor_eda_mcp_[a-f0-9]{32}', a.get('value') or ''))
                    or bool(switch_uid) and a.get('value') == switch_uid)
               and all(k in a and a[k] is None for k in ('x', 'y', 'rotation', 'keyVisible', 'valueVisible')))
        if not uid and a.get('key') != 'NET':
            return False
        saved = {**saved, 'zIndex': a.get('zIndex')}
    if 'strikeout' not in saved and a.get('strikeout') is False:
        saved = {**saved, 'strikeout': False}
    return fingerprint(a) == fingerprint(saved)


def _default_style(a, b, native, old, page):
    """A source handoff omits false strikeout. Require the same stored layer and native owner."""
    owner, key = a.get('parentId'), a.get('key')
    part = native.get(owner, {})
    ref, subpart = part.get('Component') or {}, part.get('SubPartName')
    live = old.get(('COMPONENT', owner), {})
    stored = page.get('COMPONENT', {}).get(owner, {})
    if ('strikeout' in a or b.get('strikeout') is not False or b.get('zIndex') != a.get('zIndex')
            or not subpart or live.get('partId') != subpart or stored.get('partId') != subpart
            or not _device_cache(live, ref) or not _device_cache(stored, ref)):
        return False
    kind = part.get('ComponentType')
    if kind == 'part':
        return (key in {'Device', 'Symbol', 'Designator', 'Name', 'Unique ID', 'Footprint',
                        'Convert to PCB', 'Add into BOM'}
                and bool(re.fullmatch('exiaor_eda_mcp_[a-f0-9]{32}', part.get('UniqueId') or '')))
    if (kind, ref.get('name')) not in {('netflag', 'Ground-GND'), ('netport', 'Netport-IN'),
                                      ('netport', 'Netport-OUT')}:
        return False
    values = {'Name': part.get('Net'), 'Symbol': (part.get('Symbol') or {}).get('uuid'), 'Relevance': '[]'}
    if kind == 'netflag' and part.get('Net') == 'GND':
        values['Global Net Name'] = 'GND'
    return bool(values.get(key)) and a.get('value') == values[key]


def verify(saved, current, page, components, placements=(), *, anchored=(), sample=None, switch_uids=None):
    """Compare both snapshots to one independent export. Never edit caller data."""
    expected = projection(saved['source'], page, components)
    from . import schematic_reload_templates as templates
    observed = projection(current['source'], page, components)
    added = set(observed['net_visibility_differences']) - set(expected['net_visibility_differences'])
    if observed != dict(expected, net_visibility_differences=sorted(set(expected['net_visibility_differences']) | added)):
        raise ValueError('Export evidence changed across schematic reload')
    old = {r['key']: r['properties'] for r in source_records(saved['source'])}
    new = {r['key']: r['properties'] for r in source_records(current['source'])}
    if old.keys() != new.keys():
        raise ValueError('Reopened source has different record identities')
    native = {c['PrimitiveId']: c for c in components}
    switch_uids = switch_uids or {}
    placed = set(placements) | set(switch_uids)
    if not placed <= native.keys():
        raise ValueError('Missing placement component on reload')
    links, display = set(), None
    if added:
        links, display = templates.wire_changes(saved, current, page, components, sample, old, new, added)
    fields, nets = defaultdict(dict), defaultdict(list)
    stored_fields, checked_layers = defaultdict(dict), {}
    markers = {k for k, c in native.items() if c.get('ComponentType') in ('netflag', 'netport')
               and ('COMPONENT', k) in old and old['COMPONENT', k] != new['COMPONENT', k]}
    # A source edit may have populated DeviceName *before* the first save.
    # Even without a component delta require the entire known layer template.
    for (kind, aid), a in old.items():
        owner = a.get('parentId')
        if (kind == 'ATTR' and native.get(owner, {}).get('ComponentType') in ('netflag','netport')
                and a.get('zIndex') != new[kind, aid].get('zIndex')):
            markers.add(owner)
    for (kind, aid), a in old.items():
        if kind != 'ATTR':
            continue
        owner, key = a.get('parentId'), a.get('key')
        if owner in placed or owner in markers:
            if not key or key in fields[owner]:
                raise ValueError('Ambiguous placed attribute identity')
            fields[owner][key] = (a, new['ATTR', aid])
            if owner in switch_uids:
                stored_fields[owner][key] = page['ATTR'][aid]
        if key == 'NET':
            nets[owner].append(aid)

    clean = parse_source(current['source'], saved['document'], 'sch')
    changes, checked, checked_markers = [], set(), set()
    for record in clean['records']:
        if _switch_cache(record, old, page, native, switch_uids):
            changes.append(dict(primitive_id=record['id'], parent_id=record['id'], key='DeviceName'))
            checked.add(record['id'])
            _placed(fields[record['id']], native[record['id']], new['COMPONENT', record['id']],
                    page['COMPONENT'][record['id']], switch_uids[record['id']])
            continue
        if record['type'] != 'ATTR':
            continue
        aid = record['id']
        a, b = old['ATTR', aid], record['properties']
        if fingerprint(a) == fingerprint(b):
            continue
        owner, key, before, after = a.get('parentId'), a.get('key'), a.get('zIndex'), b.get('zIndex')
        if aid in added or aid in links:
            record['properties'] = a
            changes.append(dict(primitive_id=aid, parent_id=owner, key=key, old_z=before, new_z=after))
            continue
        base = dict(b)
        if 'strikeout' not in a and b.get('strikeout') is False:
            del base['strikeout']
        stored = page['ATTR'][aid]
        if owner in switch_uids and not _stored_layer(a, stored, placement=True, switch_uid=switch_uids[owner]):
            if owner not in checked_layers:
                checked_layers[owner] = templates.switch_layers(
                    fields[owner], stored_fields[owner], native[owner], switch_uids[owner])
            if key in checked_layers[owner]:
                stored = dict(stored, zIndex=before)
        if (owner in markers and key == 'Relevance' and before == 0
                and 'zIndex' in stored and stored['zIndex'] is None):
            stored = dict(stored, zIndex=0)
        if (type(before) is not int or not -5 <= before <= 100000 or type(after) is not int
                or not 1 <= after <= 100000 or fingerprint({**base, 'zIndex': before}) != fingerprint(a)
                or not _stored_layer(a, stored, placement=owner in placed, switch_uid=switch_uids.get(owner))):
            raise ValueError('Unconfirmed attribute change in project export')
        if key == 'NET':
            if (('WIRE', owner) not in old or owner not in page.get('WIRE', {})
                    or nets[owner] != [aid] or not isinstance(a.get('value'), str)
                    or a.get('keyVisible') is not False
                    or not (a.get('valueVisible') is True or a.get('valueVisible') is False and aid in anchored)
                    or before < 1 or (before != after and after != 1)):
                raise ValueError('Unverified network label layer on reload')
        elif owner in placed:
            if owner not in checked:
                _placed(fields[owner], native[owner], new['COMPONENT', owner], page['COMPONENT'][owner],
                        switch_uids.get(owner))
                checked.add(owner)
        elif owner in markers:
            if owner not in checked_markers:
                templates.marker(owner, fields[owner], old, new, page, native[owner])
                checked_markers.add(owner)
        elif not _default_style(a, b, native, old, page):
            raise ValueError('Attribute changed outside the verified placement')
        record['properties'] = a
        changes.append(dict(primitive_id=aid, parent_id=owner, key=key, old_z=before, new_z=after))
    if not changes or markers != checked_markers or content_fingerprint(clean) != saved['fingerprint']:
        raise ValueError('Reopened source differs from the saved source')
    return dict(saved_fingerprint=saved['fingerprint'], attributes=changes, verified_placements=sorted(checked),
                **({'verified_switch_templates': sorted(checked_layers)} if checked_layers else {}),
                **({'verified_marker_templates': sorted(checked_markers)} if checked_markers else {}),
                **({'display_review': display, 'reopened_export': observed} if display else {}),
                export_digest=expected['exported_page_digest'], objects=expected['objects'])

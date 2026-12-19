"""Authenticate V4 attribute defaults seen on first reload of native parts."""
import asyncio
import re
from collections import defaultdict

from . import embedded_devices
from .document_source import content_fingerprint, parse_source
from .store import fingerprint
from .text_patch import source_records


MARKER_TEMPLATE = {'Add into BOM', 'Convert to PCB', 'Designator', 'Unique ID', 'Manufacturer',
                   'Manufacturer Part', 'Supplier', 'Supplier Part', 'Description'}


def attribute_owners(components):
    marker = {'Symbol', 'Name', 'Device', 'Global Net Name', 'Relevance'} | MARKER_TEMPLATE
    formal = {'Symbol', 'Name', 'Device', 'Designator', 'Footprint', 'Unique ID', 'Add into BOM',
              'Convert to PCB', 'Group ID', 'Channel ID', 'Reuse Block'}
    return {c['PrimitiveId']: marker if c['ComponentType'] in embedded_devices.MARKERS else formal
            for c in components if c.get('ComponentType') in embedded_devices.MARKERS | {'part'}
            and (c.get('Component') or {}).get('libraryUuid')}


def _disk_match(old, stored):
    data = dict(stored)
    if data.pop('yAxisDirection', None) != 'up':
        return False
    if data.get('y') is not None:
        data['y'] = -data['y']
    # V4 creates an empty hidden marker linkage at layer zero, serializes
    # explicit null, and numbers the attribute when reopening the page.
    if (old.get('key') == 'Relevance' and old.get('value') == '[]' and type(old.get('zIndex')) is int
            and old['zIndex'] == 0 and 'zIndex' in data and data['zIndex'] is None
            and all(k in old and old[k] is None for k in ('x', 'y', 'rotation', 'keyVisible', 'valueVisible'))):
        data['zIndex'] = 0
    # A newly generated Unique ID has no label. Depending on when V4
    # serializes it, the original -5 placeholder is stored as explicit null.
    if (old.get('key') == 'Unique ID' and old.get('zIndex') == -5
            and 'zIndex' in data and data['zIndex'] is None
            and isinstance(old.get('value'), str) and re.fullmatch(r'(?:exiaor_eda_mcp|otool)_[a-f0-9]{32}', old['value'])
            and all(old.get(f) is None for f in ('x', 'y', 'keyVisible', 'valueVisible'))):
        data['zIndex'] = -5
    return fingerprint(data) == fingerprint(old)


def _replacement_disk_match(old, stored):
    """V4 writes template layer numbers on replacement, then numbers the live fields."""
    key, z = old.get('key'), stored.get('zIndex')
    layers = {'Device': -2, 'Symbol': 1, 'Unique ID': -5, 'Add into BOM': -4,
              'Convert to PCB': -3, 'Footprint': -1, 'Designator': 2}
    if (type(old.get('zIndex')) is not int or not 0 <= old['zIndex'] <= 100000
            or 'zIndex' not in stored or not (
                type(z) is int and (layers.get(key) == z or key == 'Name' and 2 < z <= 100000)
                or key == 'Unique ID' and z is None)):
        return False
    expected = {**old, 'zIndex': layers.get(key, z)}
    if (key in ('Symbol', 'Designator') and 'strikeout' not in old
            and stored.get('strikeout') is False):
        expected['strikeout'] = False
    return _disk_match(expected, stored)


def _marker_layers(old, new, disk, owners, references):
    """Verify the exact layer sequence for reused network templates."""
    templates = defaultdict(dict)
    for (kind, aid), row in old.items():
        owner = row.get('parentId')
        if kind == 'ATTR' and 'Relevance' in owners.get(owner, ()):
            templates[owner][row.get('key')] = (aid, row)
    result = set()
    for owner, fields in templates.items():
        if (owner not in disk.get('COMPONENT', {}) or ('COMPONENT',owner) not in old
                or not {'Name', 'Device'} <= fields.keys()
                or not fields['Name'][1].get('value')):
            continue
        device = fields['Device'][1].get('value')
        if device != '':
            ref = references.get(owner) or {}
            if (not isinstance(device, str) or not device or device != ref.get('uuid')
                    or not ref.get('libraryUuid')):
                continue
        if 'Global Net Name' not in fields:
            if not {'Symbol', 'Description'} <= fields.keys():
                continue
            description = fields['Description'][1].get('value')
            compact = description is None
            if compact:
                # A reused port can omit its library metadata. Require a real
                # native port and an independently checked symbol and label.
                if (references.get(owner) or {}).get('marker_kind') != 'netport':
                    continue
            elif (not {'Relevance', *MARKER_TEMPLATE} <= fields.keys()
                  or fields['Relevance'][1].get('value') != ''
                  or description not in ('Netport-BI', 'Netport-IN', 'Netport-OUT')):
                continue
            # Port labels and linkage must be authenticated by the ordinary
            # positioned-attribute checks below. Only Device is an extra companion.
            order = [('Symbol',1,2), ('Name',2,3), ('Relevance',10,4), ('Device',11,5),
                     ('Description',12,6), ('Add into BOM',13,7), ('Convert to PCB',14,8),
                     ('Designator',15,9), ('Unique ID',16,10), ('Manufacturer',17,11),
                     ('Manufacturer Part',18,12), ('Supplier',19,13), ('Supplier Part',20,14)]
            if compact:
                order = [('Symbol',1,2), ('Name',2,3), ('Device',11,5), ('Description',12,6)]
            if any(fields[k][1].get('zIndex') != a or new['ATTR',fields[k][0]].get('zIndex') != b
                   for k,a,b in order):
                continue
            aid, row = fields['Device']
            if (all(row.get(k) is None for k in ('x','y','keyVisible','valueVisible'))
                    and fingerprint({**row,'zIndex':5}) == fingerprint(new['ATTR',aid])
                    and _disk_match(row, disk['ATTR'].get(aid, {}))):
                result.add(aid)
            continue
        if ('Relevance' not in fields or fields['Name'][1]['value'] != fields['Global Net Name'][1].get('value')
                or fields['Relevance'][1].get('value') != '[]'):
            continue
        # The power and ground templates do not share layer numbers. Match the
        # complete visible header before accepting either hidden-field sequence.
        header = tuple((fields[key][1].get('zIndex'), new['ATTR', fields[key][0]].get('zIndex'))
                       for key in ('Name', 'Global Net Name', 'Relevance'))
        if header == ((3, 6), (17, 7), (0, 9)):
            start, target = 18, 8
        elif header == ((9, 4), (11, 5), (0, 7)):
            start, target = 12, 6
        else:
            continue
        changes = set()
        for offset, key in enumerate(('Device', 'Description', '3D Model', '3D Model Title', '3D Model Transform')):
            before = start + offset
            after = target + offset + int(offset > 0)  # The linkage field follows Device on reload.
            value = device if key == 'Device' else None
            aid, row = fields.get(key, (None, {}))
            if (row.get('zIndex') != before or 'value' not in row or row['value'] != value
                    or any(row.get(k) is not None for k in ('x','y','keyVisible','valueVisible'))
                    or fingerprint({**row,'zIndex':after}) != fingerprint(new['ATTR',aid])
                    or not _disk_match(row, disk['ATTR'].get(aid, {}))):
                break
            changes.add(aid)
        else:
            result.update(changes)
    return result


def _placed_layers(old, new, disk, placements, references):
    """Authenticate a contiguous V4 template shift, restricted to newly placed native parts."""
    result = set()
    for owner in set(placements).intersection(references):
        if ('COMPONENT', owner) not in old or owner not in disk.get('COMPONENT', {}):
            continue
        rows = [(row['zIndex'], aid, row) for (kind, aid),row in old.items()
                if kind == 'ATTR' and row.get('parentId') == owner
                and type(row.get('zIndex')) is int and row['zIndex'] >= 12]
        rows.sort(key=lambda item:item[0])
        keys = [r['key'] for _,_,r in rows]
        if (not rows or keys[0] != 'LCSC Part Name' or len(set(keys)) != len(keys)
                or not {'Name','Description','Supplier Part'} <= set(keys)):
            continue
        for expected, (z, aid, row) in enumerate(rows, 12):
            visible = row['key'] == 'Name'
            if (z != expected or 'strikeout' in row
                    or visible and (row.get('valueVisible') is not True or row.get('value') is not None
                                   or not all(type(row.get(k)) in (int,float) for k in ('x','y')))
                    or not visible and any(row.get(k) is not None for k in ('x','y','valueVisible','keyVisible'))
                    or fingerprint({**row,'zIndex':z-1}) != fingerprint(new['ATTR',aid])
                    or not _disk_match(row, disk['ATTR'].get(aid, {}))):
                break
        else:
            result.update(aid for _,aid,_ in rows)
    return result


def serialized_defaults(saved, current, disk, owners, references=None, replacements=(), placements=()):
    """Do not weaken normal fingerprints, preflight or collateral-change checks."""
    old = {r['key']: r['properties'] for r in source_records(saved['source'])}
    new = {r['key']: r['properties'] for r in source_records(current['source'])}
    if old.keys() != new.keys():
        raise ValueError('Reopened source has different record identities')
    clean = parse_source(current['source'], saved['document'], 'sch')
    changes, order = [], defaultdict(list)
    # A native marker lead has one empty NET field. Its display layer can be
    # null in storage and becomes 1 on first reload. Verify every other field.
    wire_fields = defaultdict(list)
    for (kind, aid), props in old.items():
        parent = props.get('parentId')
        if kind == 'ATTR' and props.get('key') == 'NET' and ('WIRE', parent) in old:
            wire_fields[parent].append(aid)
    materialized, companions, device_ids = set(), set(), set()
    references = references or {}
    replacement_defaults = set()
    shifted = _placed_layers(old, new, disk, placements, references)
    shifted.update(_marker_layers(old, new, disk, owners, references))
    for r in clean['records']:
        if r['type'] != 'ATTR':
            continue
        aid = r['id']
        a, b = old['ATTR', aid], r['properties']
        owner, key = a.get('parentId'), a.get('key')
        if key == 'NET' and a.get('value') == '' and wire_fields.get(owner) == [aid] and a != b:
            saved_field = disk.get('ATTR', {}).get(aid, {})
            if (owner not in disk.get('WIRE', {}) or type(a.get('zIndex')) is not int or a['zIndex'] < 1
                    or type(b.get('zIndex')) is not int or b['zIndex'] != 1
                    or a.get('keyVisible') is not False or a.get('valueVisible') is not True
                    or not _disk_match({**a, 'zIndex': None}, saved_field)
                    or fingerprint({**a, 'zIndex': 1}) != fingerprint(b)):
                raise ValueError('Unexpected empty wire attribute on reload')
            changes.append(dict(primitive_id=aid, parent_id=owner, key=key, old_z=a['zIndex'], new_z=1))
            b['zIndex'] = a['zIndex']
            continue
        if owner not in owners or (key not in owners[owner] and aid not in shifted):
            continue
        if fingerprint(a) != fingerprint(b):
            # The host emits these hidden grouping fields with no text style.
            companion = (key in {'Group ID', 'Channel ID', 'Reuse Block'} and 'strikeout' not in b
                         and all(a.get(f) is None for f in ('x', 'y', 'value', 'keyVisible', 'valueVisible')))
            if ('Relevance' in owners[owner] and key in MARKER_TEMPLATE and 'strikeout' not in b
                    and not any(a.get(k) for k in ('keyVisible','valueVisible'))):
                companion = True
            if aid in shifted:
                companion = True
            default = 'strikeout' not in a and b.get('strikeout') is False
            intended = a
            if key == 'Device' and a.get('value') == '' and b.get('value'):
                ref = references.get(owner)
                if ('Relevance' in owners[owner] or not ref or owner in device_ids or ref.get('uuid') != b['value']
                        or not all(embedded_devices._device_cache(src.get(('COMPONENT', owner), {}), ref)
                                   for src in (old, new))):
                    raise ValueError('Device UUID is not independently confirmed by both caches and native reference')
                intended = {**a, 'value': b['value']}
                b['value'] = ''
                device_ids.add(owner)
            data = disk['ATTR'].get(aid, {})
            normal = _disk_match(intended, data)
            if not normal and owner in replacements and _replacement_disk_match(intended, data):
                replacement_defaults.add(owner)
                normal = True
                # The visible Name can change layer without a new strikeout
                # field. Its order relative to all positioned text is checked below.
                if key == 'Name' and a.get('strikeout') is b.get('strikeout'):
                    companion = True
            if key == 'Relevance':
                unlinked = a.get('value') == '[]' and a.get('x') is None and a.get('y') is None
                template = (a.get('value') == '' and a.get('align') in ('RIGHT_MIDDLE', 'LEFT_MIDDLE')
                            and (a.get('zIndex') == 10 or (a.get('zIndex') == 13 and b.get('zIndex') == 4))
                            and type(a.get('rotation')) in (int,float) and a['rotation'] % 90 == 0
                            and all(type(a.get(k)) in (int,float) for k in ('x','y'))
                            and all(k in a and a[k] is None for k in ('keyVisible','valueVisible'))
                            and MARKER_TEMPLATE <= owners[owner] and ('COMPONENT',owner) in old)
                if not (unlinked or template):
                    raise ValueError('Unexpected marker linkage attribute')
            if (not (default or companion) or type(a.get('zIndex')) is not int or type(b.get('zIndex')) is not int
                    or not 0 <= b['zIndex'] <= 100000 or not normal):
                raise ValueError('Unexpected attribute change on first reload')
            changes.append(dict(primitive_id=aid, parent_id=owner, key=key,
                                old_z=a['zIndex'], new_z=b['zIndex']))
            if default:
                materialized.add(owner)
                b.pop('strikeout')
            else:
                companions.add(owner)
            b['zIndex'] = a['zIndex']
        if a.get('x') is not None or a.get('y') is not None:
            order[owner].append((a.get('zIndex'), new['ATTR', aid].get('zIndex'), aid))
    if not replacement_defaults <= device_ids:
        raise ValueError('Replacement defaults require the corresponding authenticated device')
    for row in clean['records']:
        if row['type'] == 'COMPONENT' and row['id'] in device_ids:
            row['properties']['attrs']['DeviceName'] = old['COMPONENT', row['id']]['attrs']['DeviceName']
    if not changes or companions - materialized or content_fingerprint(clean) != saved['fingerprint']:
        raise ValueError('Reopened source differs from the saved source')
    for owner in {c['parent_id'] for c in changes}:
        rows = order[owner]
        if any(type(z) is not int for a, b, _ in rows for z in (a, b)):
            raise ValueError('Cannot establish native attribute order on reload')
        # Preserve ties as well as the relative order of positioned labels.
        def layers(index):
            groups = defaultdict(set)
            for row in rows:
                groups[row[index]].add(row[2])
            return [groups[key] for key in sorted(groups)]
        if owner in replacement_defaults:
            stored = [disk['ATTR'].get(aid, {}).get('zIndex') for _, _, aid in rows]
            if any(type(z) is not int for z in stored):
                raise ValueError('Unverified saved replacement label order')
            rows = [(*r, z) for r, z in zip(rows, stored, strict=True)]
            if layers(3) != layers(0):
                raise ValueError('Saved replacement label order changed')
        if layers(0) != layers(1):
            raise ValueError('Native attribute order changed on reload')
    return dict(saved_fingerprint=saved['fingerprint'], default_strikeout=False, attributes=changes,
                materialized_device_ids=sorted(device_ids), replacement_layers=sorted(replacement_defaults))


async def compare(w, p, group, saved, current, owners, references=None, replacements=(), placements=()):
    from . import schematic_project_evidence as evidence
    page = await evidence.page(w, p, group)
    return await asyncio.to_thread(serialized_defaults, saved, current, page, owners, references, replacements, placements)

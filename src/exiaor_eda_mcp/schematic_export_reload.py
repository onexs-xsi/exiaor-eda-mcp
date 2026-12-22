"""Prove first-reload defaults against an epro2 export in editor coordinates."""
from collections import defaultdict
import re

from .document_source import content_fingerprint, parse_source
from .embedded_devices import _device_cache
from .schematic_project_evidence import projection
from .store import fingerprint
from .text_patch import source_records


def _layers(fields, side):
    layers = defaultdict(set)
    for key, pair in fields.items():
        row = pair[side]
        if row.get('x') is not None or row.get('y') is not None:
            if type(row.get('zIndex')) is not int:
                raise ValueError('Missing positioned attribute layer')
            layers[row['zIndex']].add(key)
    return [layers[z] for z in sorted(layers)]


def _placed(fields, component, live, stored):
    """Require a whole verified library instance, including both positioned labels."""
    device = component.get('Component') or {}
    uid = component.get('UniqueId')
    values = {'Unique ID': uid, 'Device': device.get('uuid'),
              'Symbol': (component.get('Symbol') or {}).get('uuid'), 'Designator': component.get('Designator')}
    if (component.get('ComponentType') != 'part' or not device.get('libraryUuid')
            or not isinstance(uid, str) or not re.fullmatch('exiaor_eda_mcp_[a-f0-9]{32}', uid)
            or not _device_cache(live, device) or 'Name' not in fields
            or any(not v or k not in fields or fields[k][0].get('value') != v for k, v in values.items())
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


def _stored_layer(a, saved):
    if 'zIndex' not in saved:
        return False
    if saved['zIndex'] is None:
        # Only hidden placement IDs and NET labels use a null exported layer.
        uid = (a.get('key') == 'Unique ID' and a.get('zIndex') == -5
               and all(k in a and a[k] is None for k in ('x', 'y', 'rotation', 'keyVisible', 'valueVisible')))
        if not uid and a.get('key') != 'NET':
            return False
        saved = {**saved, 'zIndex': a.get('zIndex')}
    if 'strikeout' not in saved and a.get('strikeout') is False:
        saved = {**saved, 'strikeout': False}
    return fingerprint(a) == fingerprint(saved)


def verify(saved, current, page, components, placements=()):
    """Compare both snapshots to one independent export. Never edit caller data."""
    expected = projection(saved['source'], page, components)
    if projection(current['source'], page, components) != expected:
        raise ValueError('Export evidence changed across schematic reload')
    old = {r['key']: r['properties'] for r in source_records(saved['source'])}
    new = {r['key']: r['properties'] for r in source_records(current['source'])}
    if old.keys() != new.keys():
        raise ValueError('Reopened source has different record identities')
    native = {c['PrimitiveId']: c for c in components}
    placed = set(placements)
    if not placed <= native.keys():
        raise ValueError('Missing placement component on reload')
    fields, nets = defaultdict(dict), defaultdict(list)
    for (kind, aid), a in old.items():
        if kind != 'ATTR':
            continue
        owner, key = a.get('parentId'), a.get('key')
        if owner in placed:
            if not key or key in fields[owner]:
                raise ValueError('Ambiguous placed attribute identity')
            fields[owner][key] = (a, new['ATTR', aid])
        if key == 'NET':
            nets[owner].append(aid)

    clean = parse_source(current['source'], saved['document'], 'sch')
    changes, checked = [], set()
    for record in clean['records']:
        if record['type'] != 'ATTR':
            continue
        aid = record['id']
        a, b = old['ATTR', aid], record['properties']
        if fingerprint(a) == fingerprint(b):
            continue
        owner, key, before, after = a.get('parentId'), a.get('key'), a.get('zIndex'), b.get('zIndex')
        base = dict(b)
        if 'strikeout' not in a and b.get('strikeout') is False:
            del base['strikeout']
        if (type(before) is not int or not -5 <= before <= 100000 or type(after) is not int
                or not 1 <= after <= 100000 or fingerprint({**base, 'zIndex': before}) != fingerprint(a)
                or not _stored_layer(a, page['ATTR'][aid])):
            raise ValueError('Unconfirmed attribute change in project export')
        if key == 'NET':
            if (('WIRE', owner) not in old or owner not in page.get('WIRE', {})
                    or nets[owner] != [aid] or not isinstance(a.get('value'), str)
                    or a.get('keyVisible') is not False or a.get('valueVisible') is not True
                    or before < 1 or (before != after and after != 1)):
                raise ValueError('Unverified network label layer on reload')
        elif owner in placed:
            if owner not in checked:
                _placed(fields[owner], native[owner], new['COMPONENT', owner], page['COMPONENT'][owner])
                checked.add(owner)
        else:
            raise ValueError('Attribute changed outside the verified placement')
        record['properties'] = a
        changes.append(dict(primitive_id=aid, parent_id=owner, key=key, old_z=before, new_z=after))
    if not changes or content_fingerprint(clean) != saved['fingerprint']:
        raise ValueError('Reopened source differs from the saved source')
    return dict(saved_fingerprint=saved['fingerprint'], attributes=changes, verified_placements=sorted(checked),
                export_digest=expected['exported_page_digest'], objects=expected['objects'])

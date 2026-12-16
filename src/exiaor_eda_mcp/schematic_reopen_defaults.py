"""Authenticate V4 attribute defaults seen on first reload of native parts."""
import asyncio
import re
from collections import defaultdict

from . import embedded_devices
from .document_source import content_fingerprint, parse_source
from .store import fingerprint
from .text_patch import source_records


def attribute_owners(components):
    marker = {'Symbol', 'Name', 'Device', 'Global Net Name', 'Relevance'}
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
    # A newly generated Unique ID has no label. Depending on when V4
    # serializes it, the original -5 placeholder is stored as explicit null.
    if (old.get('key') == 'Unique ID' and old.get('zIndex') == -5
            and 'zIndex' in data and data['zIndex'] is None
            and isinstance(old.get('value'), str) and re.fullmatch(r'otool_[a-f0-9]{32}', old['value'])
            and all(old.get(f) is None for f in ('x', 'y', 'keyVisible', 'valueVisible'))):
        data['zIndex'] = -5
    return fingerprint(data) == fingerprint(old)


def serialized_defaults(saved, current, disk, owners):
    """Do not weaken normal fingerprints, preflight or collateral-change checks."""
    old = {r['key']: r['properties'] for r in source_records(saved['source'])}
    new = {r['key']: r['properties'] for r in source_records(current['source'])}
    if old.keys() != new.keys():
        raise ValueError('Reopened source has different record identities')
    clean = parse_source(current['source'], saved['document'], 'sch')
    changes, order = [], defaultdict(list)
    materialized, companions = set(), set()
    for r in clean['records']:
        if r['type'] != 'ATTR':
            continue
        aid = r['id']
        a, b = old['ATTR', aid], r['properties']
        owner, key = a.get('parentId'), a.get('key')
        if owner not in owners or key not in owners[owner]:
            continue
        if fingerprint(a) != fingerprint(b):
            # The host emits these hidden grouping fields with no text style.
            companion = (key in {'Group ID', 'Channel ID', 'Reuse Block'} and 'strikeout' not in b
                         and all(a.get(f) is None for f in ('x', 'y', 'value', 'keyVisible', 'valueVisible')))
            default = 'strikeout' not in a and b.get('strikeout') is False
            if key == 'Relevance' and (a.get('value') != '[]' or a.get('x') is not None or a.get('y') is not None):
                raise ValueError('Unexpected marker linkage attribute')
            if (not (default or companion) or type(a.get('zIndex')) is not int or type(b.get('zIndex')) is not int
                    or not 0 <= b['zIndex'] <= 100000 or not _disk_match(a, disk['ATTR'].get(aid, {}))):
                raise ValueError('Unexpected attribute change on first reload')
            changes.append(dict(primitive_id=aid, parent_id=owner, key=key,
                                old_z=a['zIndex'], new_z=b['zIndex']))
            if default:
                materialized.add(owner)
                b.pop('strikeout')
            else:
                companions.add(owner)
            b['zIndex'] = a['zIndex']
        if key != 'Relevance' and (a.get('x') is not None or a.get('y') is not None):
            order[owner].append((a.get('zIndex'), new['ATTR', aid].get('zIndex'), aid))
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
        if layers(0) != layers(1):
            raise ValueError('Native attribute order changed on reload')
    return dict(saved_fingerprint=saved['fingerprint'], default_strikeout=False, attributes=changes)


async def compare(w, p, group, saved, current, owners):
    index = await w.service.cli_host.active_index(p)
    doc = p['document_id']
    docs = await asyncio.to_thread(embedded_devices._saved, index, group, doc, p.get('_page_cache'))
    return await asyncio.to_thread(serialized_defaults, saved, current, docs['SCH_PAGE'][doc], owners)

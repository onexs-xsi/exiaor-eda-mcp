"""Verify two native SCH loader defaults against measured contacts, without rewriting the page."""
from collections import Counter, defaultdict
from copy import deepcopy
import math

from . import embedded_devices, schematic_live_inventory, schematic_pose, schematic_wires, source_handoff
from .document_source import content_fingerprint, parse_source
from .store import fingerprint
from .text_patch import source_records


def _candidate(a, b):
    if a.get('key') == 'Relevance':
        return (a.get('value') == '[]' and a.get('zIndex', False) is None
                and all(a.get(k, False) is None for k in ('x','y','rotation','keyVisible','valueVisible'))
                and type(b.get('zIndex')) is int and b['zIndex'] == 0
                and fingerprint(dict(a, zIndex=0)) == fingerprint(b))
    return (a.get('key') == 'NET' and a.get('value') == '' and a.get('keyVisible') is False
            and a.get('valueVisible') is False and type(a.get('zIndex')) is int and a['zIndex'] > 0
            and all(type(a.get(k)) in (int, float) and math.isfinite(a[k]) for k in ('x','y'))
            and fingerprint(dict(a, valueVisible=True)) == fingerprint(b))


def candidates(expected, actual):
    """Only consider the two exact deltas. The complete source check remains mandatory."""
    old = {r['key']:r['properties'] for r in source_records(expected)}
    return [r['key'][1] for r in source_records(actual) if r['key'][0] == 'ATTR'
            and _candidate(old.get(r['key'], {}), r['properties'])]


def authenticate(expected, after, parts, pins, wires):
    rows = source_records(expected)
    observed = {r['key']:r['properties'] for r in source_records(after['source'])}
    model = schematic_live_inventory.verify(after['source'], after['document']['id'], parts, pins, wires)
    schematic_pose._wire_model(after, wires, allow_points=True)
    terms = schematic_wires.terminals(parts, pins)
    contacts = schematic_wires.contacts(after, terms, allow_points=True)['pins']
    native = {c['PrimitiveId']:c for c in parts}
    nets = {w['PrimitiveId']:w.get('Net') for w in wires}
    labels = defaultdict(list)
    links = Counter()
    for row in rows:
        a = row['properties']
        if row['key'][0] == 'ATTR':
            if a.get('key') == 'NET':
                labels[a['parentId']].append(a)
            elif a.get('key') == 'Relevance':
                links[a['parentId']] += 1
    grounds, blank = [], []
    for row in rows:
        kind, aid = row['key']
        a = row['properties']
        b = observed.get(row['key'], {})
        if kind != 'ATTR' or not _candidate(a, b):
            continue
        owner = a['parentId']
        if a['key'] == 'Relevance':
            part = native.get(owner, {})
            body = observed.get(('COMPONENT', owner), {})
            ref = part.get('Component') or {}
            if (links[owner] != 1 or part.get('ComponentType') != 'netflag'
                    or part.get('Net') != 'GND' or part.get('Name') != 'GND'
                    or ref.get('name') != 'Ground-GND' or not embedded_devices._device_cache(body, ref)
                    or not any(nets.get(wire) == 'GND'
                               and any(terms[t]['component_id'] == owner and terms[t]['no_connect'] is False
                                       for t in tids) for wire, tids in contacts.items())):
                raise ValueError('Unverified ground marker layer during source handoff')
            grounds.append(aid)
        else:
            name = model.get('resolved_wire_names', {}).get(owner)
            if (not name or len(labels[owner]) != 2 or not any(
                    v['value'] == name and v.get('valueVisible') is False and v.get('keyVisible') is False
                    for v in labels[owner])):
                raise ValueError('Unverified secondary NET visibility during source handoff')
            blank.append(aid)
        row['properties'] = deepcopy(b)
        source_handoff._replace(row)
    effective = source_handoff._text(rows)
    check_source(effective, after)
    return dict(ground_link_ids=sorted(grounds), empty_secondary_ids=sorted(blank))


def check_source(effective, after):
    if (source_handoff.display_repairs(effective, after['source'])
            or content_fingerprint(parse_source(effective, after['document'], 'sch')) != after['fingerprint']):
        raise ValueError('Unexpected source change after edit')


async def verify(w, p, expected, after, native):
    if not candidates(expected, after['source']):
        check_source(expected, after)
        return None
    pins, wires = await schematic_live_inventory.sample(w, p, native)
    return authenticate(expected, after, native, pins, wires)

"""Exact V4 marker templates and independently measured reload display changes."""
from collections import defaultdict
import math

from .embedded_devices import _device_cache
from .store import fingerprint


# (old z, refreshed z). No field additions or changes to visible values.
_PORT = {'Symbol': (1, 2), 'Name': (2, 3)}
_TEMPLATES = {
    'Netport-OUT': {**_PORT, 'Device': (11, 5)},
    'Netport-IN': {**_PORT, 'Device': (15, 5), 'Description': (16, 6), 'Footprint': (17, 7)},
    'Ground-GND': {'Symbol': (1, 5), 'Name': (3, 6), 'Global Net Name': (17, 7),
                   'Device': (18, 8), 'Relevance': (0, 9), 'Description': (19, 10),
                   '3D Model': (20, 11), '3D Model Title': (21, 12),
                   '3D Model Transform': (22, 13), 'Footprint': (23, 14)},
}


def marker(owner, fields, old, new, page, part):
    ref, symbol = part.get('Component') or {}, part.get('Symbol') or {}
    name = ref.get('name')
    template = _TEMPLATES.get(name)
    ground = name == 'Ground-GND'
    net = part.get('Net')
    prior, live = old['COMPONENT', owner], new['COMPONENT', owner]
    if (not template or set(template) != set(fields)
            or part.get('ComponentType') != ('netflag' if ground else 'netport')
            or not net or net != part.get('Name') or (ground and net != 'GND')
            or symbol.get('name') != name or symbol.get('libraryUuid') != ref.get('libraryUuid')
            or not symbol.get('uuid') or not part.get('SubPartName')
            or prior.get('partId') != part['SubPartName'] or not _device_cache(live, ref)
            or fingerprint(prior) != fingerprint(page['COMPONENT'][owner])
            or (prior.get('attrs') or {}).get('DeviceName') is not None
            or fingerprint(dict(live, attrs={**live['attrs'], 'DeviceName': None})) != fingerprint(prior)):
        raise ValueError('Reopened network template identity changed')
    values = {'Name': net, 'Device': ref['uuid'], 'Symbol': symbol['uuid'],
              'Global Net Name': 'GND', 'Relevance': '[]'}
    for key, (a, b) in fields.items():
        start, end = template[key]
        if (type(a.get('zIndex')) is not int or type(b.get('zIndex')) is not int
                or (a['zIndex'], b['zIndex']) != (start, end) or 'value' not in a
                or a['value'] != values.get(key)
                or a.get('keyVisible') or (key != 'Name' and a.get('valueVisible'))
                or (key not in ('Symbol', 'Name', 'Global Net Name')
                    and any(a.get(f) is not None for f in ('x','y','keyVisible','valueVisible')))):
            raise ValueError('Incomplete or conflicting network marker template')


def wire_changes(saved, current, page, parts, sample, old, new, added):
    """Require an exact empty secondary display or an entire two-pin NET/Relevance pair."""
    from . import schematic_live_inventory as live, schematic_pose, schematic_wires
    if not sample:
        raise ValueError('Need measured pins and wires for changed NET visibility')
    pins, wires = sample
    proof = live.verify(current['source'], current['document']['id'], parts, pins, wires)
    schematic_pose._wire_model(current, wires, allow_points=True)
    terms = schematic_wires.terminals(parts, pins)
    geo = schematic_wires.contacts(current, terms, allow_points=True)
    native = {w['PrimitiveId']: w.get('Net') for w in wires}
    fields = defaultdict(list)
    for (kind, aid), a in old.items():
        if kind == 'ATTR':
            fields[a.get('parentId')].append(aid)
    promoted, blank, links = [], [], set()
    for aid in sorted(added):
        a, b = old['ATTR', aid], new['ATTR', aid]
        wire = a.get('parentId')
        if (wire not in native or a.get('key') != 'NET' or a.get('keyVisible') is not False
                or a.get('valueVisible') is not False or b.get('valueVisible') is not True
                or type(a.get('zIndex')) is not int or type(b.get('zIndex')) is not int
                or any(type(a.get(k)) not in (int,float) or not math.isfinite(a[k]) for k in ('x','y'))):
            raise ValueError('Unexpected visibility change on reload')
        stored = page['ATTR'][aid]
        if a.get('value') == '':
            if (wire not in proof.get('resolved_wire_names', {}) or a['zIndex'] <= 0
                    or fingerprint(stored) != fingerprint(a)
                    or fingerprint(dict(a, valueVisible=True)) != fingerprint(b)):
                raise ValueError('Unverified secondary NET display')
            blank.append(aid)
            continue
        ids = fields[wire]
        contacts = [terms[t] for t in geo['pins'][wire]]
        if (not a.get('value') or a['value'] != native[wire] or len(ids) != 2
                or len(geo['lines'][wire]) != 1 or len(contacts) != 2
                or any(t['component_type'] != 'part' or t['no_connect'] is not False for t in contacts)
                or a['zIndex'] != 2 or fingerprint(dict(a, zIndex=None)) != fingerprint(stored)
                or fingerprint(dict(a, valueVisible=True, zIndex=1)) != fingerprint(b)):
            raise ValueError('Unverified visible wire name on reload')
        link, = [other for other in ids if other != aid]
        field = old['ATTR', link]
        if (field.get('key') != 'Relevance' or field.get('value') != '[]'
                or type(field.get('zIndex')) is not int or field['zIndex'] != 0
                or any(field.get(k, False) is not None for k in ('x','y','rotation','keyVisible','valueVisible'))
                or fingerprint(dict(field, zIndex=None)) != fingerprint(page['ATTR'][link])
                or fingerprint(dict(field, zIndex=2)) != fingerprint(new['ATTR', link])):
            raise ValueError('Incomplete wire visibility layer pair')
        links.add(link)
        promoted.append(dict(attribute_id=aid, wire_id=wire, net=a['value']))
    return links, dict(visible_names=promoted, empty_secondary_ids=blank, layout_review_required=bool(promoted))

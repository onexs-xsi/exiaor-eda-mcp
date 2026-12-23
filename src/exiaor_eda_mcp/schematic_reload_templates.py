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


_SWITCH_FIELDS = (
    'Add into BOM', 'Convert to PCB', 'Device', 'Footprint', 'PCB Layer', 'Symbol', 'Designator',
    'Unique ID', 'LCSC Part Name', 'Supplier Part', 'Manufacturer', 'Manufacturer Part', 'Supplier Footprint',
    'JLCPCB Part Class', 'Datasheet', 'Supplier', '3D Model', '3D Model Title', '3D Model Transform',
    'Circuit', 'Actuator Style', 'Operating Force', 'Mounting Type', 'Length', 'Width', 'Switch Height',
    'with Bracket', 'Contact Current', 'Voltage Rating', 'Actuator/Cap Color', 'With Lamp', 'IP Rating',
    'Termination Style', 'Life', 'Operating Temperature', 'Name', 'Description', 'Reuse Block', 'Group ID', 'Channel ID',
)
_SWITCH_EMPTY_LAYERS = {
    'Footprint': -1, '3D Model': 17, '3D Model Title': 18, '3D Model Transform': 19,
    'Reuse Block': 38, 'Group ID': 39, 'Channel ID': 40,
}


def switch_layers(fields, exported, part, uid):
    """Match the complete C2826937 template, including seven empty values in the archive."""
    from .switch_replacement import TARGET
    from .schematic_export_reload import _verified_uid
    if (not uid or not _verified_uid(part, uid) or set(fields) != set(_SWITCH_FIELDS)
            or (part.get('Component') or {}).get('name') != TARGET or part.get('ManufacturerId') != TARGET
            or fields['Supplier Part'][0].get('value') != 'C2826937'
            or fields['Manufacturer Part'][0].get('value') != TARGET):
        raise ValueError('Unknown switch template or receipt')
    for layer, key in enumerate(_SWITCH_FIELDS, 12):
        a, b = fields[key]
        stored = exported[key]
        # V4 keeps layers 12..18 and reverses 19..51. Only the archive uses
        # separate library layer indices for these seven empty, hidden fields.
        after = layer if layer < 19 else 70 - layer
        original = _SWITCH_EMPTY_LAYERS.get(key, layer)
        if (a.get('zIndex') != layer or b.get('zIndex') != after or stored.get('zIndex') != original
                or any(type(row.get('zIndex')) is not int for row in (a,b,stored))
                or fingerprint(dict(a, zIndex=original)) != fingerprint(stored)
                or fingerprint(dict(a, zIndex=after, **({'strikeout':False} if layer <= 19 else {}))) != fingerprint(b)):
            raise ValueError('Switch source, reload and export do not match the complete layer template')
        if key in _SWITCH_EMPTY_LAYERS and any(a.get(k, False) is not None for k in (
                'value', 'x', 'y', 'rotation', 'keyVisible', 'valueVisible')):
            raise ValueError('Expected a hidden empty switch attribute')
    return _SWITCH_EMPTY_LAYERS.keys()


def marker(owner, fields, old, new, page, part):
    ref, symbol = part.get('Component') or {}, part.get('Symbol') or {}
    name = ref.get('name')
    template = _TEMPLATES.get(name)
    ground = name == 'Ground-GND'
    net = part.get('Net')
    prior, live = old['COMPONENT', owner], new['COMPONENT', owner]
    cached = _device_cache(prior, ref)
    if (not template or set(template) != set(fields)
            or part.get('ComponentType') != ('netflag' if ground else 'netport')
            or not net or net != part.get('Name') or (ground and net != 'GND')
            or symbol.get('name') != name or symbol.get('libraryUuid') != ref.get('libraryUuid')
            or not symbol.get('uuid') or not part.get('SubPartName')
            or prior.get('partId') != part['SubPartName'] or not _device_cache(live, ref)
            or fingerprint(prior) != fingerprint(page['COMPONENT'][owner])
            or (cached and fingerprint(live) != fingerprint(prior))
            or (not cached and ((prior.get('attrs') or {}).get('DeviceName') is not None
                or fingerprint(dict(live, attrs={**live['attrs'], 'DeviceName': None})) != fingerprint(prior)))):
        raise ValueError('Reopened network template identity changed')
    values = {'Name': net, 'Device': '' if cached else ref['uuid'], 'Symbol': symbol['uuid'],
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

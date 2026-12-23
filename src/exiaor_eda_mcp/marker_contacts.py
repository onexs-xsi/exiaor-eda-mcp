"""Preflight and read back the exact pin and wire contacts of marker placements."""
from shapely.geometry import LineString, Point

from .connected_workflows import _segments
from .document_refresh import _plain
from .document_source import parse_source
from .schematic_live_inventory import measured_names
from .schematic_pose import _wire_model
from .schematic_wires import terminals
from .store import fingerprint
from .workflow_helpers import finite


def pin_axis(pin):
    """Native pin rotations are counterclockwise in API coordinates (+Y up)."""
    angle = finite(pin.get('Rotation'), 'pin rotation')
    if angle % 90:
        raise ValueError('A connecting lead requires a quarter-turn pin rotation')
    return ((1, 0), (0, 1), (-1, 0), (0, -1))[int(angle % 360) // 90]


def outward_lead(pin, length, bounds):
    from .visual import valid_box
    x, y = finite(pin['X'], 'pin x'), finite(pin['Y'], 'pin y')
    dx, dy = pin_axis(pin)
    if not valid_box(bounds):
        raise ValueError('Cannot verify the source symbol bounds for a pin lead')
    # Require the connection point on the outgoing side. Allow the outline
    # stroke to straddle the anchor by half a drawing unit.
    axis, pos, sign = ('X', x, dx) if dx else ('Y', y, dy)
    edge = bounds[('max' if sign > 0 else 'min') + axis]
    if (pos - edge) * sign < -0.5:
        raise ValueError('Pin rotation conflicts with the measured symbol bounds. Inspect the pin before placement')
    return [x, y, round(x + length * dx, 8), round(y + length * dy, 8)]


async def read(w, p, source, rows, parts):
    page = parse_source(source, {}, 'sch')
    if any('BUS' in r['key'][0] or r['key'][0] in ('NETLABEL', 'PORT', 'BLOCK') for r in rows):
        raise ValueError('Cannot establish marker contacts on this page')
    owners = [row['PrimitiveId'] for row in parts]
    wires = await w.api(p, 'sch_PrimitiveWire.getAll') if any(r['key'][0] == 'WIRE' for r in rows) else []
    _wire_model(page, wires, allow_points=True)
    pins = await w.api_reads(p, [('sch_PrimitiveComponent.getAllPinsByPrimitiveId', [pid]) for pid in owners]) if owners else []
    if any(not values and item.get('ComponentType') != 'sheet' for item, values in zip(parts, pins, strict=True)):
        raise ValueError('Incomplete pin coverage before evaluating marker contacts')
    pin_rows = dict(zip(owners, pins, strict=True))
    terms = terminals(parts, pin_rows)
    _, merged = measured_names(source, rows, parts, pin_rows, wires)
    if merged:
        from .embedded_devices import marker_pins
        marker_pins(rows, {part['PrimitiveId']: part for part in parts}, pin_rows)
    return dict(terms=terms, pins=dict(zip(owners, pins, strict=True)), wires={r['PrimitiveId']: r for r in wires},
                segments=_segments(page, allow_points=True))


def check(model, prepared, placements):
    occupied = []
    expected = []
    for item, (name, _, _, x, y, _, lead, _, _) in zip(placements, prepared, strict=True):
        shape = Point(x, y) if lead is None else LineString([lead[:2], lead[2:]])
        if any(shape.intersects(other) for other in occupied):
            raise ValueError('The requested markers or connecting leads intersect each other')
        occupied.append(shape)
        if any(s['shape'].geom_type == 'Point' and shape.intersects(s['shape']) for s in model['segments']):
            raise ValueError('A new marker or lead cannot contact an existing standalone wire point')
        wire_ids = {s['wire'] for s in model['segments'] if shape.intersects(s['shape'])}
        touched = {key: value for key, value in model['terms'].items() if shape.covers(Point(value['point']))}
        if lead:
            if wire_ids or len(touched) != 1 or not shape.length or lead[0] != x and lead[1] != y:
                raise ValueError('A new marker lead must be orthogonal and touch only its free source pin')
            pin = next(iter(touched.values()))
            if (pin['component_id'] != item['component_id'] or pin['component_type'] != 'part'
                    or str(pin['pin_number']) != str(item['pin_number']) or pin['no_connect'] is not False
                    or pin['point'] != lead[:2]):
                raise ValueError('The intended marker source pin changed or has an NC mark')
            rows = [r for r in model['pins'][pin['component_id']] if str(r['PinNumber']) == str(pin['pin_number'])]
            if len(rows) != 1 or sum(d * (b-a) for d, a, b in zip(pin_axis(rows[0]), lead[:2], lead[2:])) <= 0:
                raise ValueError('The measured pin direction changed before marker placement')
        elif touched or len(wire_ids) > 1 or any(model['wires'][key].get('Net') != name for key in wire_ids):
            raise ValueError('Place on one matching named wire or use a free position, away from coincident pins')
        expected.append(dict(point=[x, y], wire_ids=sorted(wire_ids), pin_ids=sorted(touched)))
    return expected


def verify(before, after, expected, created, leads):
    original = before['wires']
    added = [wire['PrimitiveId'] for wire in leads]
    if (set(added) & original.keys() or len(set(added)) != len(added)
            or after['wires'].keys() != original.keys() | set(added)
            or any(fingerprint(_plain(row)) != fingerprint(_plain(after['wires'][key])) for key, row in original.items())):
        raise ValueError('A prior wire changed or the new marker leads are incomplete')
    new = {item['PrimitiveId'] for item in created}
    prior = {k: pin for k, pin in after['terms'].items() if pin['component_id'] not in new}
    if prior != before['terms']:
        raise ValueError('A prior pin changed during marker placement')
    evidence = []
    for item, target in zip(created, expected, strict=True):
        key = item['PrimitiveId']
        pins = [(tid, pin) for tid, pin in after['terms'].items() if pin['component_id'] == key]
        if len(pins) != 1 or pins[0][1]['point'] != target['point'] or pins[0][1]['no_connect'] is not False:
            raise ValueError('A marker pin did not retain its requested anchor')
        wire_ids = sorted({s['wire'] for s in after['segments'] if s['shape'].covers(Point(target['point']))})
        if target['pin_ids']:
            if not added or wire_ids != [added.pop(0)]:
                raise ValueError('Marker did not contact its new lead')
            segments = [s['shape'] for s in after['segments'] if s['wire'] == wire_ids[0]]
            start = prior[target['pin_ids'][0]]['point']
            if len(segments) != 1 or not segments[0].equals(LineString([start, target['point']])):
                raise ValueError('The actual lead differs from the intended pin connection')
        elif wire_ids != target['wire_ids']:
            raise ValueError('Marker wire contacts changed')
        evidence.append(dict(primitive_id=key, pin_id=pins[0][0], point=target['point'],
                             wire_ids=wire_ids, lead_pin_ids=target['pin_ids']))
    if added:
        raise ValueError('Unexpected additional marker lead')
    return evidence

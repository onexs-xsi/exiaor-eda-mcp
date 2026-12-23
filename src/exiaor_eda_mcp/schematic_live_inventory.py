"""Independent electrical measurements for the active editor, without a disk claim."""
from collections import defaultdict
import math

from . import embedded_devices
from .engineering_values import close_angle, close_coordinate
from .text_patch import source_records


def _identity(records, parts, expected):
    heads = [r['properties'] for r in records if r['key'][0] == 'DOCHEAD']
    if len(heads) != 1 or heads[0].get('docType') != 'SCH_PAGE' or heads[0].get('uuid') != expected:
        raise ValueError('Active document identity does not match the schematic source')
    live = {r['key'][1]: r['properties'] for r in records if r['key'][0] == 'COMPONENT'}
    if live.keys() != parts.keys():
        raise ValueError('Native component identities differ from the active source')
    return live


def _pose(row, part):
    values = (part.get('X'), part.get('Y'), part.get('Rotation'), row.get('x'), row.get('y'), row.get('rotation', 0))
    return (all(type(x) in (int, float) and math.isfinite(x) for x in values)
            and part.get('SubPartName') and row.get('partId') == part['SubPartName']
            and close_coordinate(part.get('X'), row.get('x'))
            and close_coordinate(-part['Y'], row['y'])
            and close_angle(part.get('Rotation'), row.get('rotation', 0))
            and type(part.get('Mirror')) is bool and part['Mirror'] is row.get('isMirror', False))


def frames(records, native, pin_rows, expected):
    """Sheet frames are never targets. Exclude one only after a real empty pin read."""
    keys = {key for key, c in native.items() if c.get('ComponentType') == 'sheet'}
    if not keys:
        return []
    if len(keys) != 1:
        raise ValueError('Ambiguous schematic frame ownership')
    key = next(iter(keys))
    part = native[key]
    live = _identity(records, native, expected)[key]
    ref = part.get('Component') or {}
    symbol = part.get('Symbol') or {}
    attrs = embedded_devices._attributes((r['properties'] for r in records if r['key'][0] == 'ATTR'), keys)[key]
    if (pin_rows.get(key) != [] or not str(ref.get('name') or '').startswith('Sheet-Symbol_')
            or not _pose(live, part) or not symbol.get('uuid') or attrs.get('Symbol') != symbol['uuid']
            or not embedded_devices._device_cache(live, ref) or attrs.get('Device') not in ('', ref['uuid'])):
        raise ValueError('Sheet frame lacks verified identity, placement or zero-pin readback')
    return [key]


def wire_names(records, native, *, anchored=(), resolved=None):
    """A second display label may be empty even on a named V4 wire."""
    labels = defaultdict(list)
    if native.keys() != {r['key'][1] for r in records if r['key'][0] == 'WIRE'}:
        raise ValueError('Incomplete native wire coverage')
    for row in records:
        props = row['properties']
        if row['key'][0] == 'ATTR' and props.get('key') == 'NET':
            key = props.get('parentId')
            if key not in native:
                raise ValueError('Unresolved NET attribute owner')
            labels[key].append(props.get('value'))
    from .schematic_net_display import merged_candidates
    merged = merged_candidates(records, native)
    count = 0
    for key, values in labels.items():
        net = native[key].get('Net')
        if key in merged and merged[key][0] in anchored:
            net = merged[key][1]
            if resolved is not None:
                resolved[key] = net
        if net not in values or any(v != net and not (net and v == '') for v in values):
            raise ValueError('Native wire network name disagrees with its source attributes')
        if net:
            count += values.count('')
    return count


def measured_names(source, records, parts, pins, wires):
    """Return only measured exceptions, leaving native wire objects intact."""
    from .schematic_net_display import anchored, merged_candidates
    native = embedded_devices._unique(wires, 'PrimitiveId', 'wire identity')
    ids = anchored(source, parts, pins, wires) if merged_candidates(records, native) else ()
    resolved = {}
    empty = wire_names(records, native, anchored=ids, resolved=resolved)
    return empty, resolved


def verify(source, document_id, components, pin_rows, wires):
    records = source_records(source)
    native = embedded_devices._unique(components, 'PrimitiveId', 'component identity')
    if any(c.get('ComponentType') not in {'part','sheet'} | embedded_devices.MARKERS for c in components):
        raise ValueError('Unsupported component type in electrical inventory')
    live = _identity(records, native, document_id)
    frame_ids = frames(records, native, pin_rows, document_id)
    markers = embedded_devices.marker_pins(records, native, pin_rows)
    parts = set(native) - set(frame_ids) - markers
    attrs = embedded_devices._attributes((r['properties'] for r in records if r['key'][0] == 'ATTR'), parts)
    uids = set()
    if pin_rows.keys() != native.keys():
        raise ValueError('Incomplete native pin inventory')
    for key in parts:
        c = native[key]
        device = c.get('Component') or {}
        symbol = c.get('Symbol') or {}
        uid = c.get('UniqueId')
        expected = {'Device':device.get('uuid'), 'Symbol':symbol.get('uuid'),
                    'Designator':c.get('Designator'), 'Unique ID':uid}
        if (attrs[key].get('Device') == '' and device.get('libraryUuid') == symbol.get('libraryUuid')
                and embedded_devices._library_cache(live[key], c, (
                    r['properties'] for r in records if r['key'][0] == 'ATTR'))):
            attrs[key]['Device'] = device['uuid']
        if (not _pose(live[key], c) or uid in uids or not all(isinstance(v, str) and v for v in expected.values())
                or attrs[key] != expected):
            raise ValueError('An ordinary component differs from the current schematic source')
        uids.add(uid)
        pins = embedded_devices._unique(pin_rows.get(key), 'PrimitiveId', 'pin identity')
        if not pins or any(not k.startswith(key + '-') or not pin.get('PinNumber')
                           or type(pin.get('NoConnected')) is not bool for k, pin in pins.items()):
            raise ValueError('Incomplete pin identity or NC measurement')
    empty, resolved = measured_names(source, records, components, pin_rows, wires)
    return dict(frame_ids=frame_ids, empty_secondary_labels=empty,
                **({'resolved_wire_names': resolved} if resolved else {}),
                pin_count=sum(len(values) for values in pin_rows.values()), wire_count=len(wires))


async def sample(w, p, components):
    ids = [part['PrimitiveId'] for part in components]
    if len(ids) > 500:
        raise ValueError('At most 500 native components including frames per inventory')
    pins = await w.api_reads(p, [('sch_PrimitiveComponent.getAllPinsByPrimitiveId', [pid]) for pid in ids])
    wires = await w.api(p, 'sch_PrimitiveWire.getAll')
    return dict(zip(ids, pins, strict=True)), wires


async def measure(w, p, source, components):
    """Choose the evidence source explicitly. Never fall back on a failed disk check."""
    from .schematic_save_scope import storage
    if await storage(w, p) == 'folder':
        proof, pins, wires = await embedded_devices.measure(w, p, source, components)
        return {**proof, 'disk_identity_verified': True}, pins, wires
    pins, wires = await sample(w, p, components)
    proof = verify(source, p['document_id'], components, pins, wires)
    return {**proof, 'disk_identity_verified': False}, pins, wires

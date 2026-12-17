"""Compile inspected catalog parts into a reviewable, bounded folder-project request."""
from collections import defaultdict
from math import ceil
import re
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from .schematic_rules import Rule, assess
from . import project_delivery
from .copy_steps import Ref, Net
from .mcp_models import Contract, Finite, Identifier
from .project_checks import Endpoint
from .project_edit_session import CopyError


class Part(Contract):
    ref: Ref
    supplier: Annotated[str, Field(pattern='^C[0-9]{1,15}$')]
    footprint: str | None = Field(default=None, min_length=1, max_length=256)
    position: list[Finite] | None = Field(default=None, min_length=2, max_length=2)


class Sheet(Contract):
    document_id: Identifier
    parts: list[Part] = Field(min_length=1, max_length=32)


class Network(Contract):
    name: Net
    kind: Literal['signal', 'ground', 'power', 'wire']
    ends: list[Endpoint] = Field(min_length=2, max_length=512)
    directions: dict[Endpoint, Literal['IN', 'OUT', 'BI']] = Field(default_factory=dict, max_length=512)


class Circuit(Contract):
    schematic_id: Identifier
    pages: list[Sheet] = Field(min_length=1, max_length=16)
    catalog: dict[str, dict] = Field(min_length=1, max_length=512)
    nets: list[Network] = Field(default_factory=list, max_length=512)
    rules: list[Rule] = Field(default_factory=list, max_length=128)
    no_connect: list[Endpoint] = Field(default_factory=list, max_length=24)
    native_drc: Literal['off', 'report', 'clean'] = 'report'


def inspected(part, item):
    """Use identity and geometry from the same component_inspect, never pick search result zero."""
    try:
        properties = item['property']
        extra = properties['otherProperty']
        sub, = item['subparts']
        if (part.supplier != item['supplierId'] or extra['Supplier Part'] != part.supplier
                or properties['supplierId'] != part.supplier
                or not re.fullmatch('[a-f0-9]{64}', item['source_sha256'])
                or not all(item[field]['uuid'] and item[field]['uuid'] == extra[field.title()]
                           for field in ('symbol', 'footprint'))):
            raise ValueError
        x1, y1, x2, y2 = sub['bbox']
        pins = sub['pins']
        coords = [x1,y1,x2,y2] + [p[k] for p in pins for k in ('x','y')]
        if (any(type(c) not in (int, float) or not -5000 <= c <= 5000 for c in coords)
                or x1 >= x2 or y1 >= y2 or not 1 <= len(pins) <= 512):
            raise ValueError
        data = {}
        for pin in pins:
            number = pin['number']
            if not re.fullmatch(r'[^.\s]{1,64}', number) or number in data or not isinstance(pin['name'], str):
                raise ValueError
            data[number] = pin
        expected = dict(supplier=part.supplier, bom=True, pin_names={k: v['name'] for k,v in data.items()})
        for field, value in [('manufacturer_part', properties.get('manufacturerId')),
                             ('footprint', part.footprint), ('value', extra.get('Value'))]:
            if value:
                expected[field] = value
        identity = dict(uuid=item['uuid'], libraryUuid=item['libraryUuid'], designator=part.ref,
                        supplierId=part.supplier, rotation=0, addIntoBom=True, addIntoPcb=True)
        evidence = dict(device=item['uuid'], library=item['libraryUuid'], symbol=item['symbol']['uuid'],
                        footprint=item['footprint']['uuid'], source_sha256=item['source_sha256'])
        return identity, expected, data, evidence, (
            min(x1, *(p['x'] for p in pins)), min(y1, *(p['y'] for p in pins)),
            max(x2, *(p['x'] for p in pins)), max(y2, *(p['y'] for p in pins)))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise CopyError(f'{part.ref}: need one complete, consistent component_inspect with unique pins') from None


def overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def layout(bounds, fixed, occupied):
    # Page-local units are 10 mil. Reserve horizontal lead space and vertical label space.
    l, bottom, r, top = bounds
    def box(x, y):
        return (x+l-155, y+bottom-55, x+r+155, y+top+65)
    if fixed:
        positions = [fixed]
    else:
        left = ceil((180-l)/10)*10
        positions = ((x, y) for y in range(700, 50, -20) for x in range(left, 1150, 20))
    for x,y in positions:
        area = box(x,y)
        if (area[0] >= 0 and area[1] >= 0 and area[2] <= 1200 and area[3] <= 800
                and not any(overlap(area, other) for other in occupied.values())):
            return x,y,area
    raise CopyError('Insufficient schematic clearance. Split the sheet or adjust fixed positions')


def terminal(name):
    ref, pin = name.split('.')
    return dict(ref=ref, pin=pin)


def compile_design(data):
    try:
        circuit = Circuit.model_validate(data)
    except ValidationError:
        raise CopyError('Invalid design. Check parts, page IDs, inspection catalog and net endpoints') from None
    hosts, pins, parts, devices, proof, boxes = {}, {}, {}, {}, {}, {}
    geometries = {}
    for page in circuit.pages:
        doc = page.document_id
        if doc in parts:
            raise CopyError('Use one placement group per sheet')
        parts[doc], boxes[doc] = [], {}
        for part in sorted(page.parts, key=lambda p: p.position is None):
            if part.ref in devices:
                raise CopyError('Each device requires a distinct designator')
            placement, requirement, items, evidence, bounds = inspected(part, circuit.catalog.get(part.supplier))
            x,y,area = layout(bounds, part.position, boxes[doc])
            boxes[doc][part.ref] = area
            parts[doc].append(dict(placement, x=x, y=y))
            devices[part.ref], proof[part.ref] = requirement, evidence
            for number, pin in items.items():
                k = f'{part.ref}.{number}'
                hosts[k], pins[k] = doc, ''
                geometries[k] = (x+pin['x'], y+pin['y'], pin['rotation'])
    names, markers, wires, nc = set(), defaultdict(list), defaultdict(list), defaultdict(list)
    for net in circuit.nets:
        if (not re.fullmatch('[A-Z][A-Z0-9_]{0,63}', net.name) or net.name in names
                or net.directions and (net.kind != 'signal' or net.directions.keys() - set(net.ends))):
            raise CopyError('Use unique uppercase nets and explicit directions only on matching signal endpoints')
        names.add(net.name)
        for k in net.ends:
            if k not in pins or pins[k]:
                raise CopyError('Unknown or multiply assigned pin')
            pins[k] = net.name
        if net.kind == 'wire':
            if len(net.ends) != 2 or len({hosts[k] for k in net.ends}) != 1:
                raise CopyError('A local wire requires two pins on one sheet')
            a,b = sorted(net.ends, key=geometries.get)
            x,y,ra = geometries[a]
            u,v,rb = geometries[b]
            if (y != v or u <= x or ra != 180 or rb != 0 or any(
                    overlap((x, y-1, u, y+1), box) for ref, box in boxes[hosts[a]].items()
                    if ref not in (a.split('.')[0], b.split('.')[0]))):
                raise CopyError('Use adjacent facing pins in one row or supply a reviewed wire path')
            wires[hosts[a]].append(dict(ends=[terminal(a), terminal(b)], net=net.name))
            continue
        for k in net.ends:
            m = dict(net=net.name, kind=net.kind, terminal=terminal(k), style='flag')
            if net.kind == 'signal':
                m.update(style='port', scope='boundary', direction=net.directions.get(k, 'BI'))
            markers[hosts[k]].append(m)
    for k in circuit.no_connect:
        if k not in pins or pins[k] or circuit.no_connect.count(k) != 1:
            raise CopyError('NC requires a unique, free terminal')
        nc[hosts[k]].append(dict(operation='no_connect', terminal=terminal(k), enabled=True))
    edits = []
    for doc, placements in parts.items():
        steps = [dict(operation='place', components=placements)]
        if wires[doc]:
            steps.append(dict(operation='connect', connections=wires[doc]))
        if markers[doc]:
            # Offset adjacent pins. The real host still measures marker text and contacts.
            adjacent = defaultdict(int)
            for m in markers[doc]:
                t = m['terminal']
                key = t['ref'] + '.' + t['pin']
                side = (t['ref'], geometries[key][2])
                m['lead_length'] = (40, 95, 65, 120)[adjacent[side] % 4]
                adjacent[side] += 1
            steps.append(dict(operation='markers', placements=markers[doc]))
        edits.append(dict(document_id=doc, steps=steps+nc[doc]))
    checks = dict(schematic_id=circuit.schematic_id, pins=pins, exact=True,
                  devices=devices, native_drc=circuit.native_drc)
    changes = project_delivery.validate(dict(edits=edits, checks=checks))
    results = assess(circuit.rules, devices, pins)
    ok = all(r['within_limits'] for r in results)
    return dict(state='draft' if ok else 'blocked', changes=changes if ok else None,
                calculations=results, inspected=proof, occupied=boxes,
                unassigned=sorted(k for k,v in pins.items() if not v and k not in circuit.no_connect),
                scope='New sheets only. Geometry is estimated. Review native placement, footprint, nets and labels.')

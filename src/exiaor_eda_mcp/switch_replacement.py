"""Explicitly reviewed four-contact replacement. Never infer switch pin functions."""
from .store import fingerprint

PAIRS = [['1', '2'], ['3', '4']]
PIN_MAP = {'1': '1', '2': '2', '3': '4', '4': '3'}
SOURCE_NC = {'1': False, '2': True, '3': False, '4': True}
TARGET_NC = {PIN_MAP[n]: v for n, v in SOURCE_NC.items()}
TARGET = '1TS026A-1400-0550-CT'


def validate(request):
    fields = {'designator', 'signal_net', 'source_supplier_id', 'target_supplier_id', 'equivalent_pairs', 'pin_map'}
    if (not isinstance(request, dict) or set(request) != fields or request['equivalent_pairs'] != PAIRS
            or request['pin_map'] != PIN_MAP or request['source_supplier_id'] != 'C87494'
            or request['target_supplier_id'] != 'C2826937' or request['signal_net'] == 'GND'
            or not all(isinstance(request[k], str) and request[k] and request[k] == request[k].strip()
                       for k in ('designator', 'signal_net'))):
        raise ValueError('Review both switch contact pairs, supply exact identities and map only 3/4 within their pair')


def plan(request, component, device, old_geometry, new_geometry, old, new, actual, nc):
    validate(request)
    props = device.get('property') or {}
    source = component.get('Component') or {}
    if (component.get('Designator') != request['designator'] or component.get('Rotation') != 0
            or component.get('Mirror') is not False or nc != SOURCE_NC or set(old) != PIN_MAP.keys()
            or component.get('SupplierId') != request['source_supplier_id']
            or component.get('ManufacturerId') != 'B3F-4000' or source.get('name') != 'B3F-4000'
            or props.get('supplierId') != request['target_supplier_id']
            or props.get('manufacturerId') != TARGET or device.get('name') != TARGET
            or not device.get('libraryUuid') or source.get('libraryUuid') != device['libraryUuid']
            or (component.get('Symbol') or {}).get('libraryUuid') != source['libraryUuid']
            or not all(type(component.get(k)) is bool for k in ('AddIntoBom', 'AddIntoPcb'))):
        raise ValueError('Reviewed switch requires the exact upright source, target and original NC on 2 and 4')
    x, y = component['X'], component['Y']
    if any(type(v) not in (float, int) for v in (x,y)) or len({tuple(v) for v in actual.values()}) != 4:
        raise ValueError('Invalid switch origin or duplicate terminals')
    a, b = old_geometry.get('bodyBBox'), new_geometry.get('bodyBBox')
    if (not a or not b or [a.get(k) for k in ('minX','minY','maxX','maxY')] !=
            [-b['maxX'], -b['maxY'], -b['minX'], -b['minY']]):
        raise ValueError('Switch symbol envelope would change')
    lengths = [{row['pinNumber']:row.get('length') for row in g['pins']} for g in (old_geometry,new_geometry)]
    for n, dest in PIN_MAP.items():
        u, v, angle = old[n]
        j, k, rotation = new[dest]
        if ([x+u, y+v] != actual[n] or [x-j, y-k] != actual[n] or (rotation+180)%360 != angle%360
                or not lengths[0][n] or lengths[0][n] != lengths[1][dest]):
            raise ValueError('Switch half-turn must preserve every anchor, lead length and pin orientation')
    return dict(request=request, rotation=180, source_device={k:source[k] for k in ('name','uuid','libraryUuid')},
                source_symbol=component['Symbol']['uuid'], source_part=component['SubPartName'],
                geometry_digest=fingerprint([a,b,lengths,old]), target_nc=TARGET_NC.copy(),
                target_nets={'1':'GND', '2':None, '3':None, '4':request['signal_net']})


def pin_positions(actual):
    return {PIN_MAP[n]:pos for n,pos in actual.items()}


def mapped_terminals(terminals, primitive):
    return {(pid, PIN_MAP[n] if pid == primitive else n):value for (pid,n),value in terminals.items()}


def verify_model(model, primitive, proof, *, replaced):
    expected = proof['target_nets']
    pin_rows = model['pins'][primitive]
    if len(pin_rows) != 4 or {p['PinNumber'] for p in pin_rows} != PIN_MAP.keys():
        raise ValueError('Incomplete switch pin readback')
    result = {}
    for row in pin_rows:
        n = row['PinNumber']
        dest = n if replaced else PIN_MAP[n]
        groups = [g for g, contacts in model['contacts'].items() if row['PrimitiveId'] in contacts]
        net = expected[dest]
        if (row['NoConnected'] is not (net is None)
                or [model['effective'][g] for g in groups] != ([] if net is None else [net])):
            raise ValueError('Switch pin net or NC differs from the explicit contact review')
        result[dest] = groups
    if replaced and result != proof['wire_groups']:
        raise ValueError('Replacement changed the original wire group identities')
    return result


async def check_networks(w, p, page, context, items, *, replaced=False):
    from . import marker_conversion
    from .workflow_helpers import plain
    parts = list(context['_independent_native_components'].values())
    wires = plain(await w.api(p, 'sch_PrimitiveWire.getAll'))
    model = marker_conversion.model(page, parts, context['all_component_pins'], wires)
    for primitive, proof in items.items():
        groups = verify_model(model, primitive, proof, replaced=replaced)
        if not replaced:
            proof['wire_groups'] = groups
    if (await w.capture(p))['fingerprint'] != page['fingerprint']:
        raise ValueError('Page changed during switch network verification')

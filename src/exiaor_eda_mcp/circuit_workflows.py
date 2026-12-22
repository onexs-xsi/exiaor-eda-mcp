"""Declarative, measured circuit assembly. Electrical intent is explicit, never inferred."""
from collections import Counter
from copy import deepcopy
import json
import math
import re
from uuid import uuid4

from shapely.geometry import LineString, Point, box
from .engineering_values import close_coordinate, close_angle, canonical_net, network_mapping, normalize_spec, drc_summary
from .schematic_fonts import font_units, check_font_readback
from .net_expression import assert_ports_only_source, wire_net_display_violations
from .text_patch import source_records
from .workflow_helpers import finite


READABLE_WIRING_POLICY = 'readable_local_v1'


async def set_created_part_rotation(workflows, target, component, rotation):
    """Use the current host's verified setter, not create()'s reversed angle.

    The caller has already retained the new primitive in its partial receipt.
    Each setter runs once; a missing acknowledgement never triggers a retry.
    """
    wanted = finite(rotation, 'rotation') % 360
    if not close_angle(component.get('Rotation'), wanted):
        await workflows.api(target, 'sch_PrimitiveComponent.modify',
                            [component['PrimitiveId'], {'rotation': wanted}])
    current = await workflows.api(target, 'sch_PrimitiveComponent.get', [component['PrimitiveId']])
    if (not current or current.get('PrimitiveId') != component['PrimitiveId']
            or not close_angle(current.get('Rotation'), wanted)
            or any(not close_coordinate(current.get(k), component.get(k)) for k in ['X', 'Y'])
            or any(current.get(k) != component.get(k) for k in ['Component', 'Symbol', 'Footprint', 'SupplierId', 'UniqueId'])):
        raise ValueError('Created part rotation or native identity did not verify; no write retry')
    return current


def normalize_wiring_policy(raw):
    """Normalize the optional local-first drawing policy.

    A block is an intentional visual unit: its anchor (usually the key IC) and
    nearby passive/protection parts must be joined by physical wires.  Nets
    that leave the block may still be represented by a port, but only when the
    caller explicitly lists them as boundary nets.
    """
    if raw is None:
        return {'policy': READABLE_WIRING_POLICY, 'mode': 'local_first', 'blocks': [], 'boundary_nets': [],
                'port_policy': 'boundary_only'}
    if not isinstance(raw, dict):
        raise ValueError('wiring_policy must be an object')
    mode = raw.get('mode', 'local_first')
    if mode not in {'local_first', 'explicit'}:
        raise ValueError('wiring_policy.mode must be local_first or explicit')
    boundary = raw.get('boundary_nets', [])
    if not isinstance(boundary, list) or any(not isinstance(v, str) or not v.strip() for v in boundary):
        raise ValueError('wiring_policy.boundary_nets must be a list of nonempty names')
    blocks = raw.get('blocks', [])
    if not isinstance(blocks, list) or len(blocks) > 100:
        raise ValueError('wiring_policy.blocks must contain at most 100 blocks')
    normalized = []
    seen = set()
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            raise ValueError(f'wiring_policy.blocks[{index}] must be an object')
        name = str(block.get('id', '')).strip()
        anchor = str(block.get('anchor', '')).strip()
        members = block.get('members', [])
        if not name or name in seen:
            raise ValueError('wiring_policy block ids must be unique and nonempty')
        if not anchor:
            raise ValueError(f'wiring_policy.blocks[{index}].anchor is required')
        if not isinstance(members, list) or any(not isinstance(v, str) or not v.strip() for v in members):
            raise ValueError(f'wiring_policy.blocks[{index}].members must be a list of references')
        seen.add(name)
        refs = list(dict.fromkeys([anchor, *[v.strip() for v in members]]))
        normalized.append({'id': name, 'anchor': anchor, 'members': refs[1:]})
    return {'policy': READABLE_WIRING_POLICY, 'mode': mode, 'blocks': normalized,
            'boundary_nets': list(dict.fromkeys(canonical_net(v.strip()) for v in boundary)),
            'port_policy': 'boundary_only'}


def _route_refs(route):
    return set(route.get('endpoint_refs', ())) | {
        value for value in route.get('points', []) if isinstance(value, str)}


def validate_local_wiring(routes, parts, policy):
    """Require explicit physical wires for declared local peripheral blocks."""
    policy = normalize_wiring_policy(policy)
    if policy['mode'] != 'local_first' or not policy['blocks']:
        return {'blocks': [], 'local_routes': 0, 'boundary_routes': len(routes)}
    boundary = set(policy['boundary_nets'])
    route_refs = [_route_refs(route) for route in routes]
    reports = []
    local_route_count = 0
    for block in policy['blocks']:
        refs = [block['anchor'], *block['members']]
        missing_refs = sorted(set(refs) - set(parts))
        if missing_refs:
            raise ValueError(f"wiring_policy block {block['id']} references unknown parts: {', '.join(missing_refs)}")
        pins_by_net = {}
        for ref in refs:
            for number, net in parts[ref]['intent'].items():
                if net and net not in boundary:
                    pins_by_net.setdefault(net, set()).add(f'{ref}.{number}')
        block_report = {'id': block['id'], 'local_nets': [], 'boundary_nets': sorted(boundary)}
        for net, pins in sorted(pins_by_net.items()):
            if len(pins) < 2:
                continue
            covered = {pin for route, refs_in_route in zip(routes, route_refs)
                       if route['net'] == net for pin in refs_in_route if pin in pins}
            missing = sorted(pins - covered)
            if missing:
                raise ValueError(
                    f"Local block {block['id']} requires physical wiring for {net}; "
                    f"missing endpoints: {', '.join(missing)}. Use a wire route or mark {net} as a boundary net."
                )
            local_route_count += sum(route['net'] == net for route in routes)
            block_report['local_nets'].append({'net': net, 'pins': sorted(pins), 'routes': sum(route['net'] == net for route in routes)})
        reports.append(block_report)
    return {'blocks': reports, 'local_routes': local_route_count,
            'boundary_routes': max(0, len(routes) - local_route_count)}


def local_layout_hints(parts, policy, tolerance=5):
    """Find avoidable bends before drawing a declared anchor's two-pin peripherals.

    These are geometry hints, not electrical rules. A deliberate placement can
    be accepted by the caller, but it should be reviewed in the native image.
    """
    policy = normalize_wiring_policy(policy)
    if policy['mode'] != 'local_first':
        return []
    findings = []
    for block in policy['blocks']:
        anchor = parts.get(block['anchor'])
        if not anchor or not anchor.get('bbox'):
            continue
        bounds = anchor['bbox']
        center_x = (bounds['minX'] + bounds['maxX']) / 2
        center_y = (bounds['minY'] + bounds['maxY']) / 2
        anchor_pins = {str(pin['PinNumber']): pin for pin in anchor['pins']}
        for ref in block['members']:
            member = parts.get(ref)
            if not member or len(member.get('pins', [])) != 2:
                continue
            member_pins = {str(pin['PinNumber']): pin for pin in member['pins']}
            pairs = []
            for an, ap in anchor_pins.items():
                net = anchor['intent'].get(an)
                if not net or net.upper() in {'GND', 'AGND', 'DGND'}:
                    continue
                for mn, mp in member_pins.items():
                    if member['intent'].get(mn) == net:
                        distance = abs(ap['X'] - mp['X']) + abs(ap['Y'] - mp['Y'])
                        pairs.append((distance, an, ap, mn, mp, net))
            if not pairs:
                continue
            _, an, ap, mn, mp, net = min(pairs, key=lambda pair: pair[0])
            horizontal = abs(ap['X'] - center_x) >= abs(ap['Y'] - center_y)
            axis = 'horizontal' if horizontal else 'vertical'
            offset = abs(ap['Y'] - mp['Y']) if horizontal else abs(ap['X'] - mp['X'])
            if offset > tolerance:
                findings.append({'code': 'peripheral_pin_misaligned', 'block': block['id'],
                                 'anchor': f"{block['anchor']}.{an}", 'member': f'{ref}.{mn}',
                                 'net': net, 'preferred_axis': axis, 'offset': round(offset, 3),
                                 'hint': 'Align the connected peripheral pin with the anchor pin before routing.'})
            if ref.upper().startswith('R'):
                other = next(pin for number, pin in member_pins.items() if number != mn)
                resistor_horizontal = abs(other['X'] - mp['X']) >= abs(other['Y'] - mp['Y'])
                if resistor_horizontal != horizontal:
                    findings.append({'code': 'resistor_axis_mismatch', 'block': block['id'],
                                     'anchor': f"{block['anchor']}.{an}", 'member': ref,
                                     'net': net, 'preferred_axis': axis,
                                     'hint': 'Rotate the resistor to follow the anchor pin direction, then realign its connected pin.'})
    return findings


def wire_layout_hints(routes):
    """Report avoidable route length or bends; obstacles may justify an override."""
    findings = []
    for index, route in enumerate(routes):
        points = route['points']
        length = sum(abs(a[0]-b[0]) + abs(a[1]-b[1]) for a,b in zip(points,points[1:]))
        minimum = abs(points[0][0]-points[-1][0]) + abs(points[0][1]-points[-1][1])
        bends = sum((a[0] == b[0]) != (b[0] == c[0])
                    for a,b,c in zip(points,points[1:],points[2:]))
        excess = length-minimum
        if excess > 20 and length > minimum*1.25:
            findings.append({'code':'route_detour', 'route_index':index, 'net':route['net'],
                             'length':round(length,3), 'minimum':round(minimum,3),
                             'hint':'Shorten this path or document the obstacle that requires the detour.'})
        elif bends > 2:
            findings.append({'code':'route_many_bends', 'route_index':index, 'net':route['net'],
                             'bends':bends, 'hint':'Review whether fewer orthogonal turns can connect these endpoints.'})
    return findings



def normalize_network_expression(value='ports_only'):
    if not isinstance(value,str) or value not in ('ports_only','explicit_labels'):
        raise ValueError('network_expression must be ports_only or explicit_labels')
    return value


def _network_expression_audit(snapshot,policy,components):
    """Audit source NET displays and independently observed native component types."""
    audit={'policy':policy,'passed':True,'state':'clear' if policy=='ports_only' else 'explicit_labels_allowed',
           'fingerprint':snapshot.get('fingerprint'),'violations':[],'native_components':[],
           'native_coverage_verified':False,
           'scope':'Current editor source and native components; saving and reopening are not verified'}
    raw=snapshot.get('source')
    try:
        if not isinstance(raw,str) or not raw.strip():raise ValueError('Network expression audit requires complete native source')
        rows=source_records(raw)
        heads=[r for r in rows if r['key'][0]=='DOCHEAD']
        document_id=snapshot.get('document',{}).get('id')
        if (not isinstance(document_id,str) or not document_id or len(heads)!=1
                or heads[0]['properties'].get('uuid')!=document_id
                or heads[0]['properties'].get('docType')!='SCH_PAGE'):
            raise ValueError('Network expression audit requires complete source for the exact schematic page')
        source_ids=[r['key'][1] for r in rows if r['key'][0]=='COMPONENT']
        if (any(not isinstance(key,str) or not key or len(key)>128 for key in source_ids)
                or len(source_ids)!=len(set(source_ids))):
            raise ValueError('Source COMPONENT identities are unknown or duplicate')
        audit['source_component_ids']=sorted(source_ids)
        if not isinstance(components,list) or len(components)>10000:
            raise ValueError('Complete native component readback is unavailable')
        ids=[];seen=set()
        known_types={'part','sheet','netflag','netport','nonElectrical_symbol','short_symbol',
                     'offPageConnector','diffPairsFlag','block_symbol'}
        for component in components:
            if not isinstance(component,dict):raise ValueError('Unreadable native component readback')
            key=component.get('PrimitiveId');kind=component.get('ComponentType')
            if not isinstance(key,str) or not key or len(key)>128 or key in seen:
                raise ValueError('Native component identities are unknown or duplicate')
            if not isinstance(kind,str) or kind not in known_types:
                raise ValueError(f'Unknown native component type for {key}')
            ids.append(key);seen.add(key)
            audit['native_components'].append({name:deepcopy(component.get(name))
                                               for name in ('PrimitiveId','ComponentType','Net')})
        audit['native_component_ids']=sorted(ids)
        if set(ids)!=set(source_ids):raise ValueError('Native/source COMPONENT coverage differs')
        audit['native_coverage_verified']=True
        if policy=='ports_only':
            audit['violations']=wire_net_display_violations(raw)
            flags=[component for component in components if component['ComponentType']=='netflag']
            audit['violations'].extend({'code':'native_netflag_forbidden','primitive_id':component['PrimitiveId'],
                                        'native_component':deepcopy(component)} for component in flags)
            assert_ports_only_source(raw)
            if flags:raise ValueError('ports_only forbids actual native netflag components')
    except ValueError as error:
        audit.update(passed=False,state='failed',error=str(error))
    return audit


def _network_expression_partial(workflow,snapshot,audit,stage,**details):
    assembly=details.pop('assembly',None)
    evidence={**deepcopy(assembly or {}),**details,'state':'partial','network_expression':audit,'source_snapshot':snapshot,
              'fingerprint':snapshot.get('fingerprint'),'stage':stage,'persistence_verified':False,
              'error':audit.get('error','Network expression audit failed')}
    key=workflow.store.save('circuit-partial',evidence)
    compact={name:evidence[name] for name in ('state','network_expression','fingerprint','stage','persistence_verified',
             'error','write_attempted','backup_id') if name in evidence}
    return {**compact,'artifact_id':key}


def validate_spec(spec):
    spec = deepcopy(spec)
    spec['network_expression'] = normalize_network_expression(spec.get('network_expression','ports_only'))
    parts = spec.get('parts', [])
    if not 1 <= len(parts) <= 100:
        raise ValueError('A circuit plan requires 1–100 parts')
    names = set()
    for part in parts:
        ref = part.get('ref', '')
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', ref) or ref in names:
            raise ValueError('Part references must be unique and nonempty')
        names.add(ref)
        for field in ['x', 'y', 'rotation']:
            value = part.get(field, 0)
            if isinstance(value, bool) or not isinstance(value, (int,float)) or not math.isfinite(value):
                raise ValueError(f'Invalid {field} for {ref}')
        if part.get('origin', 'lcsc') not in {'lcsc','custom-library'}:
            raise ValueError('origin must be lcsc or custom-library')
        required = ['uuid','libraryUuid','source_sha256'] if part.get('origin')=='custom-library' else ['uuid','libraryUuid','supplierId']
        if not part.get('existing_id') and not all(part.get(k) for k in required):
            raise ValueError(f'{ref} needs an explicit library identity and '+('verified source hash' if part.get('origin')=='custom-library' else 'supplier part'))
        if part.get('origin')=='custom-library':
            if not re.fullmatch('[a-f0-9]{64}',str(part.get('source_sha256',''))):raise ValueError('Invalid custom symbol source_sha256')
            part.setdefault('supplierId', None)
        if not isinstance(part.get('pins', {}), dict):
            raise ValueError('pins must map pin numbers to explicit net names or null (NC)')
        for number, net in part.get('pins', {}).items():
            if not isinstance(number, str) or net is not None and (not isinstance(net,str) or not net.strip()):
                raise ValueError('Invalid pin/net mapping')
    spec['wiring_policy'] = normalize_wiring_policy(spec.get('wiring_policy'))
    return deepcopy(spec)


def resolve_wires(wires, parts):
    """Reject shorts and body crossings before writing even one wire."""
    if not 1 <= len(wires) <= 500:
        raise ValueError('Provide 1–500 explicit wire paths')
    pins = {}
    bodies = []
    for ref, part in parts.items():
        for pin in part['pins']:
            key = ref+'.'+str(pin['PinNumber'])
            if key in pins:
                raise ValueError(f'Pin endpoint is ambiguous: {key}')
            pins[key] = pin
        b = part['bbox']; bodies.append((ref, box(b['minX'],b['minY'],b['maxX'],b['maxY'])))
    resolved = []
    shapes = []
    for wire in wires:
        net = wire.get('net')
        if not isinstance(net,str) or not net.strip(): raise ValueError('Every wire needs an explicit net')
        points = []
        for value in wire['points']:
            if isinstance(value, str):
                if value not in pins: raise ValueError(f'Unknown endpoint {value}')
                pin=pins[value]; point=[pin['X'],pin['Y']]
                ref, number = value.split('.',1)
                if parts[ref]['intent'].get(number) != net: raise ValueError(f'Wire violates intended net at {value}')
            else:
                if not isinstance(value,(list,tuple)) or len(value)!=2 or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in value):
                    raise ValueError('Invalid route point')
                point=list(value)
            if not points or point != points[-1]: points.append(point)
        if len(points)<2: raise ValueError('Wire has no length')
        for a,b in zip(points,points[1:]):
            if close_coordinate(a[0], b[0]): b[0] = a[0]
            elif close_coordinate(a[1], b[1]): b[1] = a[1]
            else: raise ValueError('Circuit routes must be orthogonal')
        shape=LineString(points)
        for ref, body in bodies:
            if shape.intersection(body).length > .01:
                raise ValueError(f'Wire {net} crosses body {ref}')
        for key,pin in pins.items():
            if shape.distance(Point(pin['X'],pin['Y']))<1e-6:
                ref,number=key.split('.',1)
                if parts[ref]['intent'].get(number) != net:
                    raise ValueError(f'Wire {net} touches unrelated/NC pin {key}')
        for other_net,other in shapes:
            if other_net != net and shape.intersects(other):
                raise ValueError(f'Different nets intersect: {net} / {other_net}')
        shapes.append((net,shape))
        resolved.append({**wire,'points':points,
                         'endpoint_refs':sorted(value for value in wire['points'] if isinstance(value,str))})
    return resolved


def _protect_existing_wires(records, routes, flags):
    """Incremental existing-part wiring must not merge with earlier owners."""
    segments = []
    for row in records:
        if row['type'] == 'LINE':
            line = row['properties']
            if line.get('lineGroup'):
                a, b = (line['startX'], -line['startY']), (line['endX'], -line['endY'])
                segments.append(Point(a) if a == b else LineString([a, b]))
    shapes = [LineString(route['points']) for route in routes] + [Point(f['x'], f['y']) for f in flags]
    if any(shape.distance(line) < .01 for shape in shapes for line in segments):
        raise ValueError('New wiring touches a previous wire. Use a separate route and a named marker')
    return {row['id'] for row in records if row['type'] == 'WIRE'}


def _check_existing_records(before, after):
    """Never approve a changed original part, identity attribute, or wire."""
    from .store import fingerprint

    def protected(snapshot):
        return {row['key']: fingerprint(row['properties']) for row in source_records(snapshot['source'])
                if row['key'][0] in ('COMPONENT', 'WIRE', 'LINE', 'ATTR')}

    if not protected(before).items() <= protected(after).items():
        raise ValueError('Existing part, attribute or wire changed during wiring. Review the backup')


def wire_name_groups(records, routes, scoped_ids=None, effective_nets=None):
    """Use current native owners: touching creates can merge IDs and retain ATTRs."""
    wires={r['id']: {'attributes':[], 'segments':[]} for r in records if r['type']=='WIRE'}
    for r in records:
        a=r['properties']
        if r['type']=='ATTR' and a.get('key')=='NET' and a.get('parentId') in wires:
            wires[a['parentId']]['attributes'].append(r)
        if r['type']=='LINE' and a.get('lineGroup') in wires:
            wires[a['lineGroup']]['segments'].append(LineString([
                (round(a['startX'],6),round(-a['startY'],6)),
                (round(a['endX'],6),round(-a['endY'],6))]))
    # Native coordinate serialization may differ by sub-picometre floating
    # noise. Normalize it without widening traces or accepting real offsets.
    shapes=[LineString([(round(x,6),round(y,6)) for x,y in r['points']]) for r in routes]
    scoped={}; covered=set()
    for wid,group in wires.items():
        if scoped_ids is not None and wid not in scoped_ids:continue
        indices=[i for i,shape in enumerate(shapes) if (not routes[i].get('wire_owner') or routes[i]['wire_owner']==wid)
                 and any(shape.intersection(s).length>.01 for s in group['segments'])]
        if not indices:
            # An incremental assembly shares its page with old wires outside
            # the planned routes. Leave those owners and attributes untouched.
            continue
        matched=[routes[i] for i in indices]; covered.update(indices)
        nets={r['net'] for r in matched}
        if len(nets)!=1:
            raise ValueError(f'Cannot uniquely identify physical wire {wid}')
        group['net']=nets.pop()
        if effective_nets is not None and effective_nets.get(wid)!=group['net']:
            raise ValueError(f'Native wire net differs from assembly intent: {wid}')
        if not group['attributes']:
            if effective_nets is None or effective_nets.get(wid)!=group['net']:
                raise ValueError(f'Cannot uniquely identify physical wire {wid}')
            # The current host can omit redundant NET records after a marker
            # commit. Retain the verified effective native net without creating
            # a duplicate label which the host would immediately remove again.
            group['inherited_name']=True
        if any(a['properties'].get('value') not in ('',None,group['net']) for a in group['attributes']):
            raise ValueError(f'Unexpected competing network name on {wid}')
        group['route']=next((r for r in matched if r.get('label')),matched[0])
        scoped[wid]=group
    missing=set(range(len(routes)))-covered
    if missing: raise ValueError(f'No native wire for circuit routes: {sorted(missing)}')
    return scoped


def rebase_assembly_geometry(assembly, snapshot, components, netlist, original_snapshot=None, effective_nets=None):
    """Refresh user-moved geometry only after identity and all pin nets match."""
    from .transform_workflows import identity
    result=deepcopy(assembly)
    by_id={c['PrimitiveId']:c for c in components}
    for ref,part in assembly['parts'].items():
        current=by_id.get(part['id'])
        if not current or identity(current)!=identity(part['runtime']):
            raise ValueError(f'Assembly identity changed: {ref}')
        actual=netlist['components'].get(current['UniqueId'],{})
        if actual.get('props',{}).get('Designator')!=ref:
            raise ValueError(f'Assembly manufacturing identity changed: {ref}')
        for number,net in part['intent'].items():
            pin=actual.get('pinInfoMap',{}).get(number)
            if not pin or (pin.get('net') not in ('',None) if net is None else pin.get('net')!=net):
                raise ValueError(f'Assembly pin intent changed: {ref}.{number}')
        result['parts'][ref]['runtime']=current
    current_ids={r['id'] for r in snapshot['records'] if r['type']=='WIRE'}
    if original_snapshot is not None:
        if (original_snapshot.get('fingerprint')!=assembly['fingerprint']
                or original_snapshot.get('document')!=assembly.get('document')):
            raise ValueError('Historical geometry must match the exact saved assembly fingerprint/document')
        # create() can return a transient owner later merged by the host. Use
        # authoritative native groups from the exact original assembly snapshot,
        # then require those same owners in today's source. Never guess by names.
        historical=wire_name_groups(original_snapshot['records'],assembly['routes'])
        intents={key:group['net'] for key,group in historical.items()}
        wire_ids=set(intents)
    else:
        wire_ids=set(assembly.get('wires',[]));intents={}
        if len(assembly['wires'])!=len(assembly['routes']):raise ValueError('Assembly route correspondence changed')
        for key,route in zip(assembly['wires'],assembly['routes'],strict=True):
            if key in intents and intents[key]!=route['net']:raise ValueError('Conflicting wire owner intents')
            intents[key]=route['net']
    if not wire_ids or not wire_ids<=current_ids:
        raise ValueError('Assembly wire owners changed; cannot rebase automatically')
    routes=[];covered=set()
    for record in snapshot['records']:
        prop=record['properties'];owner=prop.get('lineGroup')
        if record['type']=='LINE' and owner in wire_ids:
            covered.add(owner)
            routes.append({'net':intents[owner],'wire_owner':owner,'points':[[prop['startX'],-prop['startY']],
                                                         [prop['endX'],-prop['endY']]]})
    if covered!=wire_ids:raise ValueError('Assembly wire geometry is incomplete')
    wire_name_groups(snapshot['records'],routes,wire_ids,effective_nets)
    result.update(routes=routes,scoped_wire_ids=sorted(wire_ids),fingerprint=snapshot['fingerprint'],
                  geometry_rebase={'previous_fingerprint':assembly['fingerprint'],
                      'current_fingerprint':snapshot['fingerprint'],
                      'identities_and_all_pin_intents_verified':True,'engineering_request_replayed':False})
    return result


def wire_name_visible(route, has_flag):
    """Keep the electrical name while showing text only for an intentional label."""
    return bool(route.get('label')) and not has_flag


def _verify_finalized_wire_source(before, after, requested):
    """Verify requested NET states and every unrequested wire source field.

    This is editor-source verification only. It cannot establish that a host
    will preserve hidden NET attributes after saving or reopening a page.
    """
    if before['document'] != after['document']:
        raise ValueError('Wire finalization readback belongs to another document')
    owners={r['id'] for snapshot in (before,after) for r in snapshot['records'] if r['type']=='WIRE'}
    def table(snapshot):
        rows=[r for r in snapshot['records'] if r['type'] in ('WIRE','LINE') or
              r['type']=='ATTR' and r['properties'].get('key')=='NET' and r['properties'].get('parentId') in owners]
        result={(r['type'],r['id']):r for r in rows}
        if len(result)!=len(rows):raise ValueError('Wire finalization source has ambiguous record identities')
        return result
    old,new=table(before),table(after)
    if old.keys()!=new.keys():raise ValueError('Wire finalization changed wire/line/NET record identities')
    if not {('ATTR',aid) for aid in requested} <= old.keys():
        raise ValueError('Requested wire NET attribute is missing from final source')
    requested_owners={old[('ATTR',aid)]['properties'].get('parentId') for aid in requested}
    source_fields={'x':'x','y':'y','rotation':'rotation','fontSize':'fontSize','alignMode':'align','bold':'fontWeight'}
    for key,left in old.items():
        expected=deepcopy(left);actual=deepcopy(new[key])
        if key[0]=='WIRE' and key[1] in requested_owners:
            # The derived NET can retain the primary name when a sibling is cleared.
            # Verify the original ATTR records individually, including empty values.
            expected.get('attributes',{}).pop('NET',None)
            actual.get('attributes',{}).pop('NET',None)
        if key[0]=='ATTR' and key[1] in requested:
            change=requested[key[1]];wanted=change['style'];props=actual['properties']
            if props.get('value')!=change['value']:
                raise ValueError(f'Wire NET {key[1]} value differs from finalization request')
            for field in ('keyVisible','valueVisible'):
                if props.get(field) is not wanted[field]:
                    raise ValueError(f'Wire NET {key[1]} {field} differs from finalization request')
            expected['properties'].update(value=change['value'],keyVisible=wanted['keyVisible'],valueVisible=wanted['valueVisible'])
            # These visual fields were explicitly requested and independently
            # checked by circuit_attribute_style where getter support exists.
            for field,source_field in source_fields.items():
                if field in wanted:
                    expected['properties'].pop(source_field,None)
                    actual['properties'].pop(source_field,None)
        if json.dumps(expected,sort_keys=True,separators=(',',':'))!=json.dumps(actual,sort_keys=True,separators=(',',':')):
            raise ValueError(f'Wire finalization changed an unrequested source field: {key[0]} {key[1]}')


def resolve_wire_effective_nets(snapshot, wires, markers):
    """Resolve merged native NET attributes and measured marker pins, never intent."""
    segments={w['PrimitiveId']:[] for w in wires}
    attributes={key:set() for key in segments}
    for record in snapshot['records']:
        prop=record['properties'];owner=prop.get('lineGroup')
        if record['type']=='LINE' and owner in segments:
            segments[owner].append(LineString([[prop['startX'],-prop['startY']],[prop['endX'],-prop['endY']]]))
        if (record['type']=='ATTR' and prop.get('key')=='NET'
                and prop.get('parentId') in attributes and prop.get('value') not in ('',None)):
            attributes[prop['parentId']].add(prop['value'])
    result={}
    for wire in wires:
        key=wire['PrimitiveId'];explicit=wire.get('Net')
        # V4 can return an empty first Name after native merging, while another
        # retained NET attribute still names this exact wire owner.
        names=set(attributes[key])
        if explicit not in ('',None):names.add(explicit)
        names.update(m['net'] for m in markers if m.get('net')
                     and any(s.distance(Point(m['anchor']))<1e-6 for s in segments[key]))
        if len(names)==1:result[key]=names.pop()
    return result


class CircuitWorkflows:
    async def circuit_repair_merged_wire_displays(self,p,assembly,snapshot,audit):
        """Hide only scoped names re-exposed by native merging, without changing nets."""
        if audit.get('passed') or audit.get('policy')!='ports_only':return snapshot,audit,None
        if not audit.get('native_coverage_verified') or not audit.get('violations'):
            return snapshot,audit,None
        if any(not v.get('attribute_id') or not v.get('wire_id') for v in audit['violations']):
            return snapshot,audit,None
        effective=await self.circuit_wire_effective_nets(p,snapshot)
        groups=wire_name_groups(snapshot['records'],assembly['routes'],assembly.get('scoped_wire_ids'),effective)
        attrs={a['id']:a for group in groups.values() for a in group['attributes']}
        violations=audit['violations']
        # Never repair unrelated labels, actual flags, or incomplete/unknown reads.
        if any(v.get('attribute_id') not in attrs or v.get('wire_id')!=attrs[v['attribute_id']]['properties'].get('parentId')
               for v in violations):return snapshot,audit,None
        requested={v['attribute_id']:{'value':attrs[v['attribute_id']]['properties'].get('value'),
                    'style':{'valueVisible':False,'keyVisible':False}} for v in violations}
        backup=await self.backup(p)
        for aid,change in requested.items():
            await self.circuit_attribute_style(p,aid,change['style'])
        after=await self.capture(p)
        _verify_finalized_wire_source(snapshot,after,requested)
        def protected(s):
            return {(r['type'],r['id']):r for r in s['records']
                    if r['type']!='DOCHEAD' and r.get('id') not in requested}
        if protected(snapshot)!=protected(after):raise ValueError('Merged-wire display repair changed protected content')
        audit=await self.circuit_network_expression_audit(p,after,'ports_only')
        return after,audit,{'backup_id':backup['backup_id'],'attributes':sorted(requested),
                           'values_and_geometry_preserved':True,'source_verified':audit['passed']}

    async def circuit_network_expression_audit(self,p,snapshot,policy):
        """Bind fresh public component types to the exact independently read source."""
        try:
            components=await self.api(p,'sch_PrimitiveComponent.getAll')
            audit=_network_expression_audit(snapshot,policy,components)
            latest=await self.capture(p)
            if latest['document']!=snapshot['document'] or latest['fingerprint']!=snapshot['fingerprint']:
                audit.update(passed=False,state='failed',error='Source changed during native component type audit',
                             changed_source_artifact_id=self.store.save('circuit-network-expression-readback',latest))
            return audit
        except (ValueError,RuntimeError,TypeError) as error:
            audit=_network_expression_audit(snapshot,policy,None)
            audit.update(passed=False,state='failed',error=str(error))
            return audit

    async def circuit_wire_effective_nets(self,p,snapshot):
        wires=await self.api(p,'sch_PrimitiveWire.getAll')
        markers=[c for c in await self.api(p,'sch_PrimitiveComponent.getAll')
                 if c.get('ComponentType') in ('netport','netflag') and c.get('Net')]
        pins=await self.api_reads(p,[('sch_PrimitiveComponent.getAllPinsByPrimitiveId',[c['PrimitiveId']]) for c in markers])
        anchors=[{'net':c['Net'],'anchor':[pin['X'],pin['Y']]}
                 for c,group in zip(markers,pins,strict=True) for pin in group if not pin.get('NoConnected')]
        return resolve_wire_effective_nets(snapshot,wires,anchors)

    async def schematic_component_fonts(self, p, component_id):
        """Normalize new instance labels, preserving larger sizes and metadata."""
        attrs = await self.api(p, 'sch_PrimitiveAttribute.getAll', [component_id])
        changes = {}
        for attr in attrs:
            if not (attr.get('Key') in ('Name', 'Designator', 'NET')
                    or attr.get('KeyVisible') or attr.get('ValueVisible')):
                continue
            current = attr.get('FontSize')
            wanted = font_units(current)
            if current != wanted:
                changes[attr['PrimitiveId']] = wanted
        for aid, wanted in changes.items():
            await self.api(p, 'sch_PrimitiveAttribute.modify', [aid, {'fontSize': font_units(wanted)}])
        if changes:
            observed = {a['PrimitiveId']: a for a in await self.api(p, 'sch_PrimitiveAttribute.getAll', [component_id])}
            for aid, wanted in changes.items():
                actual = observed.get(aid, {}).get('FontSize')
                check_font_readback(actual, wanted, aid)

    async def circuit_finalize(self,p):
        """Verify one effective native net per wire island and hide unrequested labels."""
        await self.check_target(p)
        assembly=self.store.get(p['assembly_id']);before=await self.capture(p)
        if before['document']!=assembly['document']:
            raise ValueError('Assembly belongs to another document')
        if before['fingerprint']!=assembly['fingerprint'] and p.get('geometry_rebase_fingerprint')==before['fingerprint'] and not p.get('replacement'):
            original=self.store.get(p['geometry_rebase_snapshot_id']) if p.get('geometry_rebase_snapshot_id') else assembly.get('source_snapshot')
            effective=await self.circuit_wire_effective_nets(p,before)
            assembly=rebase_assembly_geometry(assembly,before,await self.api(p,'sch_PrimitiveComponent.getAll'),await self.netlist(p),original,effective)
        if before['fingerprint']!=assembly['fingerprint']:
            raise ValueError('Assembly changed before finalization')
        if (await self.capture(p))['fingerprint']!=before['fingerprint']:
            raise ValueError('Document changed during assembly geometry reconciliation')
        policy=normalize_network_expression(assembly.get('spec',{}).get('network_expression','ports_only'))
        assembly.setdefault('spec',{})['network_expression']=policy
        assembly['network_expression']=policy
        audit=await self.circuit_network_expression_audit(p,before,policy)
        if (not audit['passed'] and p.get('repair_native_wire_names') is True
                and assembly.get('stage')=='wiring_after' and assembly.get('state')=='partial'):
            before,audit,repair=await self.circuit_repair_merged_wire_displays(p,assembly,before,audit)
            if repair:assembly.update(fingerprint=before['fingerprint'],merged_wire_display_repair=repair)
        if not audit['passed']:
            return _network_expression_partial(self,before,audit,'finalize_before',assembly=assembly,write_attempted=False)
        backup=await self.backup(p)
        try:
            replacement=p.get('replacement')
            if replacement:
                ref=replacement['ref'];old=assembly['parts'][ref]
                spec=next(v for v in assembly['spec']['parts'] if v['ref']==ref)
                if spec.get('existing_id'):raise ValueError('Cannot replace the preexisting target chip')
                obj=await self.api(p,'sch_PrimitiveComponent.create',[
                    {k:replacement[k] for k in ['uuid','libraryUuid']},old['runtime']['X'],old['runtime']['Y']])
                if not obj or obj.get('SupplierId')!=replacement['supplierId']:raise ValueError('Replacement identity mismatch')
                cid=obj['PrimitiveId'];newpins=await self.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[cid])
                oldpins={str(v['PinNumber']):v for v in old['pins']}
                if {str(v['PinNumber']) for v in newpins}!=set(oldpins):raise ValueError('Replacement pin numbers differ; inspect added component')
                shifts={(oldpins[str(v['PinNumber'])]['X']-v['X'],oldpins[str(v['PinNumber'])]['Y']-v['Y']) for v in newpins}
                if len(shifts)!=1:raise ValueError('Replacement requires rerouting; added component retained for inspection')
                dx,dy=shifts.pop()
                if dx or dy:await self.move_component(p,cid,obj['X']+dx,obj['Y']+dy)
                if not await self.api(p,'sch_PrimitiveComponent.delete',[old['id']]):raise ValueError('Old peripheral removal failed')
                attrs=await self.api(p,'sch_PrimitiveAttribute.getAll',[cid])
                for key,value in [('Designator',ref),('Unique ID',old['runtime']['UniqueId'])]:
                    a=next(a for a in attrs if a['Key']==key)
                    await self.api(p,'sch_PrimitiveAttribute.modify',[a['PrimitiveId'],{'value':value}])
                old.update(id=cid,runtime=await self.api(p,'sch_PrimitiveComponent.get',[cid]),
                           pins=await self.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[cid]),
                           bbox=await self.api(p,'sch_Primitive.getPrimitivesBBox',[[cid]]),
                           attributes=await self.api(p,'sch_PrimitiveAttribute.getAll',[cid]))
                spec.update({k:replacement[k] for k in ['uuid','libraryUuid','supplierId']})
                spec.pop('display_name',None)
                await self.schematic_component_fonts(p,cid)
                old['attributes']=await self.api(p,'sch_PrimitiveAttribute.getAll',[cid])
            for item in assembly['spec']['parts']:
                ref=item['ref'];part=assembly['parts'][ref]
                self.service.jobs.checkpoint(p.get('_job_id'),stage='library_metadata',ref=ref)
                if not item.get('existing_id') and item.get('display_name'):
                    device=await self.api(p,'lib_Device.get',[item['uuid'],item['libraryUuid']])
                    name=((device.get('property') or {}).get('otherProperty') or device.get('otherProperty') or {}).get('Name')
                    if name is None:raise ValueError(f'No authoritative library name for {ref}')
                    attrs=await self.api(p,'sch_PrimitiveAttribute.getAll',[part['id']])
                    aid=next(a['PrimitiveId'] for a in attrs if a['Key']=='Name')
                    await self.api(p,'sch_PrimitiveAttribute.modify',[aid,{'value':name}])
                    part['runtime']=await self.api(p,'sch_PrimitiveComponent.get',[part['id']])
                    part['attributes']=await self.api(p,'sch_PrimitiveAttribute.getAll',[part['id']])
                    item.pop('display_name',None)
            current=await self.capture(p)
            effective=await self.circuit_wire_effective_nets(p,current)
            groups=wire_name_groups(current['records'],assembly['routes'],assembly.get('scoped_wire_ids'),effective)
            flags=[c for c in await self.api(p,'sch_PrimitiveComponent.getAll') if c['PrimitiveId'] in assembly.get('flags',[])]
            requested={}
            for wid,group in groups.items():
                self.service.jobs.checkpoint(p.get('_job_id'),stage='wire_names',wire=wid)
                route=group['route'];attrs=group['attributes']
                if not attrs:continue
                keeper=next((a for a in attrs if a['properties'].get('valueVisible') and a['properties'].get('value')),attrs[0])
                hasflag=any(s.distance(Point(f['X'],f['Y']))<.01 for s in group['segments'] for f in flags)
                for attr in attrs:
                    value=group['net'] if attr is keeper else ''
                    if attr['properties'].get('value')!=value:
                        await self.api(p,'sch_PrimitiveAttribute.modify',[attr['id'],{'value':value}])
                    visible=attr is keeper and wire_name_visible(route, hasflag)
                    style={'valueVisible':visible,'keyVisible':False}
                    if visible:
                        from .label_layout import plan_label_pose
                        label=plan_label_pose(route['points'],route.get('label'))
                        size=max(font_units(label.get('fontSize')),font_units(attr['properties'].get('fontSize')))
                        style.update(x=label['x'],y=label['y'],rotation=label['rotation'],fontSize=size,alignMode=label['alignMode'])
                    requested[attr['id']]={'value':value,'style':deepcopy(style)}
                    await self.circuit_attribute_style(p,attr['id'],style)
            after=await self.capture(p)
            audit=await self.circuit_network_expression_audit(p,after,policy)
            if not audit['passed']:
                return _network_expression_partial(self,after,audit,'finalize_after',assembly=assembly,write_attempted=True,**backup)
            _verify_finalized_wire_source(current,after,requested)
            effective=await self.circuit_wire_effective_nets(p,after)
            for group in wire_name_groups(after['records'],assembly['routes'],assembly.get('scoped_wire_ids'),effective).values():
                if group['attributes'] and sum(bool(a['properties'].get('value')) for a in group['attributes'])!=1:
                    raise ValueError('Host did not retain exactly one network name per physical wire')
            assembly.update(fingerprint=after['fingerprint'],finalization_backup=backup,network_expression_audit=audit)
            key=self.store.save('circuit-finalized',assembly)
            return {'state':'finalized_needs_verification','assembly_id':key,**backup,'fingerprint':after['fingerprint'],'wire_islands':len(groups),'network_expression':policy,'network_expression_audit':audit,'persistence_verified':False}
        except Exception as error:
            current=await self.capture(p)
            assembly['fingerprint']=current['fingerprint']
            audit=await self.circuit_network_expression_audit(p,current,policy)
            key=self.store.save('circuit-partial',{**assembly,'source_snapshot':current,'network_expression_audit':audit})
            return {'state':'partial','artifact_id':key,**backup,'error':str(error),'network_expression':audit,'persistence_verified':False}

    async def circuit_attribute_style(self,p,aid,style):
        if set(style)-{'x','y','rotation','fontSize','alignMode','bold','keyVisible','valueVisible'}:
            raise ValueError('Only visual attribute fields may change')
        if any(field in style and not isinstance(style[field],bool) for field in ('keyVisible','valueVisible','bold')):
            raise ValueError('Attribute visibility/bold must be explicit booleans')
        if any(field in style and (isinstance(style[field],bool) or not isinstance(style[field],(int,float))
               or not math.isfinite(style[field])) for field in ('x','y')):
            raise ValueError('Attribute coordinates must be finite numbers')
        # Current EDA 4.1.99 writes and reads schematic drawing font units.
        # SCH_PrimitiveText.create uses drawing units directly; do not scale that API.
        native=dict(style)
        if 'fontSize' in native:native['fontSize']=font_units(native['fontSize'])
        result=await self.api(p,'sch_PrimitiveAttribute.modify',[aid,native])
        if any(field in native for field in ('fontSize','rotation','alignMode','keyVisible','valueVisible','x','y','bold')):
            observed=await self.api(p,'sch_PrimitiveAttribute.get',[aid])
            if not isinstance(observed,dict):raise RuntimeError(f'Attribute {aid} has no independent readback')
            for field,getter in [('keyVisible','KeyVisible'),('valueVisible','ValueVisible'),('bold','Bold')]:
                if field in native and observed.get(getter) is not native[field]:
                    raise RuntimeError(f'Attribute {aid} {field} readback differs from requested style')
            for field,getter in [('x','X'),('y','Y')]:
                if field in native and not close_coordinate(observed.get(getter),native[field]):
                    raise RuntimeError(f'Attribute {aid} {field} readback differs from requested style')
            if 'fontSize' in native:check_font_readback((observed or {}).get('FontSize'),native['fontSize'],aid)
            for field,getter in [('rotation','Rotation'),('alignMode','AlignMode')]:
                if field not in native:continue
                actual=(observed or {}).get(getter)
                if not isinstance(actual,(float,int)) or isinstance(actual,bool) or not math.isfinite(actual) or not math.isclose(actual%360 if field=='rotation' else actual,native[field]%360 if field=='rotation' else native[field],abs_tol=1e-6):
                    raise RuntimeError(f'Attribute {aid} {field} readback differs from requested style')
        return result

    async def circuit_refine(self,p):
        """Refine measured unwired parts and remeasure; never reuse stale geometry."""
        await self.check_target(p)
        assembly=self.store.get(p['assembly_id'])
        before=await self.capture(p)
        if before['document']!=assembly['document'] or before['fingerprint']!=assembly['fingerprint']:
            raise ValueError('Assembly is stale; inspect external changes')
        if any(r['type']=='WIRE' for r in before['records']) and (p.get('moves') or p.get('rotations')):
            raise ValueError('Part refinement requires an unwired assembly')
        for style in p.get('attributes',{}).values():
            if 'fontSize' in style:font_units(style['fontSize'])
        backup=await self.backup(p)
        try:
            if not p.get('moves') and not p.get('rotations'):
                existing={r['id'] for r in before['records'] if r['type']=='ATTR'}
                for aid,style in p.get('attributes',{}).items():
                    if aid not in existing:raise ValueError('Text style target is not an existing attribute')
                    await self.circuit_attribute_style(p,aid,style)
                after=await self.capture(p)
                old={(r['type'],r['id']):r['properties'] for r in before['records'] if r['type']!='DOCHEAD'}
                new={(r['type'],r['id']):r['properties'] for r in after['records'] if r['type']!='DOCHEAD'}
                if old.keys()!=new.keys():raise ValueError('Styling changed the object set')
                visual_fields={'x','y','rotation','fontSize','align','fontWeight','keyVisible','valueVisible'}
                for key,a in old.items():
                    b=new[key]
                    changed={field for field in a.keys()|b.keys() if a.get(field)!=b.get(field)}
                    if changed and (key[0]!='ATTR' or key[1] not in p.get('attributes',{}) or changed-visual_fields):
                        raise ValueError('Styling changed non-visual content')
                assembly.update(fingerprint=after['fingerprint'],refinement_backup=backup)
                key=self.store.save('circuit-assembly',assembly)
                return {'state':'styled','assembly_id':key,**backup,'fingerprint':after['fingerprint']}
            for ref,part in assembly['parts'].items():
                self.service.jobs.checkpoint(p.get('_job_id'),stage='refine',ref=ref)
                move=p.get('moves',{}).get(ref)
                if move: await self.move_component(p,part['id'],move['x'],move['y'])
                rotation=p.get('rotations',{}).get(ref)
                if rotation is not None:
                    if any(v.get('existing_id')==part['id'] for v in assembly['spec']['parts']):
                        raise ValueError('Rotation of a preexisting device is not supported here')
                    obj=await self.api(p,'sch_PrimitiveComponent.get',[part['id']])
                    if not obj or obj.get('PrimitiveId') != part['id']:
                        raise ValueError('Rotation target identity changed before modification')
                    # Match the creation path. Only the requested angle goes to the setter.
                    changed = await set_created_part_rotation(self, p, obj, rotation)
                    ignored={'$handle','Rotation'}
                    if {k:v for k,v in obj.items() if k not in ignored}!={k:v for k,v in changed.items() if k not in ignored}:
                        raise ValueError('Rotation changed effective device identity')
                for attr in part['attributes']:
                    style=p.get('attributes',{}).get(attr['PrimitiveId'])
                    if style:
                        await self.circuit_attribute_style(p,attr['PrimitiveId'],style)
                part['runtime']=await self.api(p,'sch_PrimitiveComponent.get',[part['id']])
                part['pins']=await self.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[part['id']])
                part['bbox']=await self.api(p,'sch_Primitive.getPrimitivesBBox',[[part['id']]])
                part['attributes']=await self.api(p,'sch_PrimitiveAttribute.getAll',[part['id']])
            after=await self.capture(p)
            assembly.update(fingerprint=after['fingerprint'],refinement_backup=backup)
            key=self.store.save('circuit-assembly',assembly)
            return {'state':'parts_ready','assembly_id':key,**backup,'fingerprint':after['fingerprint'],
                    'layout_hints':local_layout_hints(assembly['parts'], assembly['spec'].get('wiring_policy'))}
        except Exception as error:
            key=self.store.save('circuit-partial',assembly)
            return {'state':'partial','artifact_id':key,'error':str(error),**backup}

    async def circuit_plan(self, p):
        if isinstance(p.get('spec'), dict) and p['spec'].get('mode') in ('convert_named_wires', 'verify_named_wires'):
            from .marker_conversion_job import preview
            return await preview(self, p)
        spec = normalize_spec(validate_spec(p['spec']))
        before = await self.capture(p)
        policy=spec['network_expression'];audit=await self.circuit_network_expression_audit(p,before,policy)
        if not audit['passed']:
            return _network_expression_partial(self,before,audit,'plan_before',write_attempted=False)
        references = {r.get('attributes',{}).get('Designator'): r['id'] for r in before.get('component',[])}
        for part in spec['parts']:
            if part.get('existing_id'):
                if references.get(part['ref']) != part['existing_id']:
                    raise ValueError('Existing reference identity does not match')
            elif part['ref'] in references:
                raise ValueError(f'Reference already exists: {part["ref"]}')
        preflight = await self.preflight_spec(p, spec)
        after=await self.capture(p)
        if after['fingerprint'] != before['fingerprint']:
            raise ValueError('Document changed during pin preflight; no plan was published')
        audit=await self.circuit_network_expression_audit(p,after,policy)
        if not audit['passed']:
            return _network_expression_partial(self,after,audit,'plan_after',write_attempted=False)
        data = {'spec':spec,'document':before['document'],'fingerprint':before['fingerprint'], 'preflight':preflight,
                'network_expression':policy,'network_expression_audit':audit}
        key = self.store.save('circuit-plan',data)
        return {'plan_id':key,'fingerprint':before['fingerprint'],'parts':len(spec['parts']), 'preflight':preflight,
                'net_policy':spec['net_policy'], 'net_normalizations':spec['net_normalizations'],'network_expression':policy,
                'groups':dict(Counter(c.get('group','') for c in spec['parts'])),
                'state':'planned','next':'Apply parts; measure actual pins before planning wires'}

    async def circuit_apply(self, p):
        if p.get('phase') == 'convert_named_wires':
            from .marker_conversion_job import apply
            return await apply(self, p)
        if p.get('phase','parts') in ('wiring','annotations'):
            return await self.circuit_wiring(p)
        await self.check_target(p)
        plan=self.store.get(p['plan_id'])
        before=await self.capture(p)
        if before['document'] != plan['document'] or before['fingerprint'] != plan['fingerprint']:
            raise ValueError('Circuit plan is stale or belongs to another document')
        spec=validate_spec(plan['spec'])
        # Recheck the whole batch before the first placement, including existing
        # identities; symbol cache is invalidated when the native session changes.
        preflight = await self.preflight_spec({**p, 'refresh': True}, spec)
        if plan.get('preflight') is not None and preflight != plan['preflight']:
            raise ValueError('Symbol or native pin preflight changed; regenerate the plan')
        backup=await self.backup(p)
        parts={}
        job=p.get('_job_id')
        if job: self.service.jobs.update(job,backup=backup)
        try:
            for index,item in enumerate(spec['parts']):
                self.service.jobs.checkpoint(job,stage='parts',done=index,total=len(spec['parts']),ref=item['ref'])
                await self.check_target(p)
                if item.get('existing_id'):
                    obj=await self.api(p,'sch_PrimitiveComponent.get',[item['existing_id']])
                    if (obj.get('PrimitiveId') != item['existing_id'] or obj.get('Designator') != item['ref']
                            or not isinstance(obj.get('UniqueId'), str) or not obj['UniqueId'].strip()):
                        raise ValueError(f'Existing device identity is missing or changed: {item["ref"]}')
                    if any(not (close_angle if k == 'Rotation' else close_coordinate)(obj.get(k),item.get(k.lower(),obj.get(k))) for k in ['X','Y','Rotation']):
                        raise ValueError('Existing device position is fixed in circuit assembly; use verified layout first')
                else:
                    obj=await self.api(p,'sch_PrimitiveComponent.create',[
                        {'uuid':item['uuid'],'libraryUuid':item['libraryUuid']},item['x'],item['y'],
                        item.get('sub_part'),0])
                if not obj or not obj.get('PrimitiveId'): raise RuntimeError('No created component ID')
                cid=obj['PrimitiveId']
                # Keep the new identity in a partial receipt before later writes/readbacks.
                parts[item['ref']]={'id':cid,'runtime':obj,'pins':[],'bbox':None,'attributes':[],'intent':item['pins']}
                if not item.get('existing_id'):
                    obj = await set_created_part_rotation(self, p, obj, item.get('rotation', 0))
                if obj.get('SupplierId') != item['supplierId']:
                    raise ValueError(f'Supplier identity mismatch for {item["ref"]}')
                if not item.get('existing_id'):
                    attrs=await self.api(p,'sch_PrimitiveAttribute.getAll',[cid])
                    attrs_by_key={a['Key']:a for a in attrs}
                    changes={'Designator':item['ref'],'Unique ID':obj.get('UniqueId') or 'exiaor_eda_mcp_'+uuid4().hex}
                    for key,value in changes.items():
                        if key not in attrs_by_key: raise ValueError(f'{item["ref"]} lacks {key} attribute')
                        await self.api(p,'sch_PrimitiveAttribute.modify',[attrs_by_key[key]['PrimitiveId'],{'value':value}])
                    await self.schematic_component_fonts(p,cid)
                    obj=await self.api(p,'sch_PrimitiveComponent.get',[cid])
                pins=await self.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[cid])
                bbox=await self.api(p,'sch_Primitive.getPrimitivesBBox',[[cid]])
                actual={str(pin['PinNumber']) for pin in pins}
                if not set(item['pins']) <= actual:
                    raise ValueError(f'{item["ref"]} pin map differs from library: actual {sorted(actual)}')
                attrs=await self.api(p,'sch_PrimitiveAttribute.getAll',[cid])
                parts[item['ref']]={'id':cid,'runtime':obj,'pins':pins,'bbox':bbox,'attributes':attrs,'intent':item['pins']}
            after=await self.capture(p)
            if all(item.get('existing_id') for item in spec['parts']) and after['fingerprint'] != before['fingerprint']:
                raise ValueError('Page changed while measuring existing parts')
            assembly={**backup,'document':after['document'],'fingerprint':after['fingerprint'],'parts':parts,'spec':spec,'plan_id':p['plan_id']}
            key=self.store.save('circuit-assembly',assembly)
            return {'state':'parts_ready','assembly_id':key,**backup,'fingerprint':after['fingerprint'],
                    'parts':len(parts), 'layout_hints':local_layout_hints(parts, spec.get('wiring_policy')),
                    'note':'Measured parts only; wires and electrical acceptance are still required'}
        except Exception as error:
            key=self.store.save('circuit-partial',{'parts':parts,'spec':spec,**backup})
            return {'state':'partial','artifact_id':key,**backup,'error':str(error),'note':'No automatic replay; inspect current document before recovery'}

    async def circuit_wiring(self,p):
        await self.check_target(p)
        assembly=self.store.get(p['assembly_id'])
        before=await self.capture(p)
        resume=p.get('phase')=='annotations'
        expected=p.get('expected_fingerprint') if resume else assembly['fingerprint']
        if before['document']!=assembly['document'] or before['fingerprint']!=expected:
            raise ValueError('Measured assembly is stale; regenerate measured data before wiring')
        p = deepcopy(p)
        policy=normalize_network_expression(assembly.get('spec',{}).get('network_expression','ports_only'))
        assembly.setdefault('spec',{})['network_expression']=policy
        for wire in p.get('wires',[]):
            if policy=='ports_only' and wire.get('label') is not None:
                raise ValueError('ports_only forbids wire.label; explicitly select explicit_labels to request labels')
        for flag in p.get('flags',[]):
            style=flag.get('style','port')
            if style not in ('port','flag'):raise ValueError('Network marker style must be port or flag')
            if policy=='ports_only' and style=='flag':
                raise ValueError('ports_only forbids flag style; explicitly select explicit_labels to request flags')
            direction=flag.get('direction','BI' if str(flag.get('net','')).upper()=='GND' else 'IN')
            if not isinstance(direction,str) or direction not in ('IN','OUT','BI'):
                raise ValueError('Network port direction must be IN, OUT or BI')
            for field in ('x','y','rotation'):
                value=flag.get(field,0) if field=='rotation' else flag.get(field)
                if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
                    raise ValueError(f'Network marker {field} must be finite')
            flag.update(style=style,direction=direction)
        # Validate the complete batch before creating any wire or annotation.
        for wire in p.get('wires', []):
            if wire.get('label'):
                wire['label']['fontSize'] = font_units(wire['label'].get('fontSize'))
        for text in p.get('texts', []):
            text['fontSize'] = font_units(text.get('fontSize'))
        # New inputs use one documented policy; detect case collisions across
        # caller-supplied names before changing any stored intent or host wire.
        raw_names = [w.get('net') for w in p.get('wires', [])] + [f.get('net') for f in p.get('flags', [])]
        raw_names += [v for pins in p.get('pin_intents', {}).values() for v in pins.values()]
        mapping = network_mapping(raw_names, p.get('net_aliases', assembly.get('spec', {}).get('net_aliases')))
        for wire in p.get('wires', []): wire['net'] = mapping[wire['net']]
        for flag in p.get('flags', []): flag['net'] = mapping[flag['net']]
        for ref,pins in p.get('pin_intents', {}).items(): p['pin_intents'][ref] = {n:canonical_net(net) for n,net in pins.items()}
        for ref,part in assembly['parts'].items():
            intent=p.get('pin_intents',{}).get(ref,{n:canonical_net(net) for n,net in part['intent'].items()})
            if set(intent) != {str(pin['PinNumber']) for pin in part['pins']}:
                raise ValueError(f'Complete measured pin intent required for {ref}')
            if any(net is not None and (not isinstance(net,str) or not net.strip()) for net in intent.values()):
                raise ValueError('Invalid electrical intent')
            part['intent']=intent
        routes=resolve_wires(p['wires'],assembly['parts'])
        protected = set()
        items = assembly['spec'].get('parts', [])
        existing_only = not resume and bool(items) and all(item.get('existing_id') for item in items)
        if existing_only:
            protected = _protect_existing_wires(before['records'], routes, p.get('flags', []))
        wiring_review=validate_local_wiring(routes, assembly['parts'], assembly['spec'].get('wiring_policy'))
        layout_policy=normalize_wiring_policy(assembly['spec'].get('wiring_policy'))
        layout_hints=(local_layout_hints(assembly['parts'], assembly['spec'].get('wiring_policy'))
                      + wire_layout_hints(routes))
        if (layout_hints and layout_policy['mode']=='local_first' and layout_policy['blocks']
                and not resume and not p.get('accept_layout_warnings', False)):
            return {'state':'needs_layout_review', 'assembly_id':p['assembly_id'],
                    'fingerprint':before['fingerprint'], 'layout_hints':layout_hints,
                    'network_expression':policy,'note':'No wires were written. Refine the measured parts and retry, or explicitly accept these placement warnings.'}
        if resume:
            current={w['PrimitiveId']:w for w in await self.api(p,'sch_PrimitiveWire.getAll')}
            if set(current)!=set(assembly.get('wires',[])) or len(assembly['wires'])!=len(routes):
                raise ValueError('Annotation resume requires the exact completed wire set')
            for wid,route in zip(assembly['wires'],routes):
                if current[wid]['Net']!=route['net']:raise ValueError('Wire net changed before annotation resume')
            if assembly.get('flags') or assembly.get('texts'):
                raise ValueError('Partial decorations need explicit recovery; no duplicate annotations')
        audit=await self.circuit_network_expression_audit(p,before,policy)
        if not audit['passed']:
            return _network_expression_partial(self,before,audit,'wiring_before',assembly=assembly,write_attempted=False)
        backup=await self.backup(p)
        report={**assembly,'network_expression':policy,'network_expression_audit':audit,
                'wiring_backup':backup,'wires':assembly['wires'] if resume else [],'texts':[],'flags':[],
                'wiring_policy': assembly['spec'].get('wiring_policy'), 'wiring_review': wiring_review,
                'layout_hints':layout_hints,'routes':deepcopy(routes)}
        expected_markers={}
        job=p.get('_job_id')
        if job: self.service.jobs.update(job,backup=backup)
        try:
            for i,route in enumerate([] if resume else routes):
                self.service.jobs.checkpoint(job,stage='wires',done=i,total=len(routes))
                obj=await self.api(p,'sch_PrimitiveWire.create',[[v for xy in route['points'] for v in xy],route['net']])
                if not obj or obj.get('Net')!=route['net']: raise RuntimeError('Wire creation/explicit net failed')
                report['wires'].append(obj['PrimitiveId'])
                if obj['PrimitiveId'] in protected:
                    raise ValueError('Host reused an existing wire. Inspect backup before further edits')
                label=route.get('label')
                attrs=await self.api(p,'sch_PrimitiveAttribute.getAll',[obj['PrimitiveId']])
                # V3 serializes this attribute as NET, but exposes Key='Name' in the API.
                netattr=next((a for a in attrs if a.get('Key') in ('NET','Name') and a.get('Value')==route['net']),None)
                if not netattr: raise ValueError('Host does not expose the wire network-name attribute')
                if label:
                    from .label_layout import plan_label_pose
                    label=plan_label_pose(route['points'],label)
                    changed=await self.circuit_attribute_style(p,netattr['PrimitiveId'],{
                        'valueVisible':True,'keyVisible':False,'x':label['x'],'y':label['y'],
                        'rotation':label['rotation'],'fontSize':font_units(label.get('fontSize')),'alignMode':label['alignMode']})
                    if not changed: raise RuntimeError('Wire label was not created')
                else:
                    await self.circuit_attribute_style(p,netattr['PrimitiveId'],{'valueVisible':False,'keyVisible':False})
            for ref,part in assembly['parts'].items():
                self.service.jobs.checkpoint(job,stage='pin_annotations',ref=ref)
                for pin in part['pins']:
                    if part['intent'][str(pin['PinNumber'])] is None:
                        result=await self.service.call(p['session'],'pin.no_connect',{
                            'document_id':p['document_id'],'component_id':part['id'],'pin_number':str(pin['PinNumber']),
                            'x':pin['X'],'y':pin['Y'],'value':True})
                        if not result or not result.get('NoConnected'): raise RuntimeError('NC marking did not verify')
            for i,flag in enumerate(p.get('flags',[])):
                self.service.jobs.checkpoint(job,stage='network_ports',done=i,total=len(p.get('flags',[])))
                style=flag['style']
                path='sch_PrimitiveComponent.createNetPort' if style=='port' else 'sch_PrimitiveComponent.createNetFlag'
                kind=flag['direction'] if style=='port' else flag.get('kind','Ground' if flag['net']=='GND' else 'Power')
                obj=await self.api(p,path,[kind,flag['net'],flag['x'],flag['y'],flag.get('rotation',0)])
                if not isinstance(obj,dict) or not isinstance(obj.get('PrimitiveId'),str) or not obj['PrimitiveId']:
                    raise RuntimeError('Network marker did not return an actual primitive identity')
                marker_id=obj['PrimitiveId'];expected_type='netport' if style=='port' else 'netflag'
                report['flags'].append(marker_id)
                if marker_id in expected_markers or marker_id in audit['native_component_ids']:
                    raise RuntimeError('Network marker returned an existing or duplicate identity')
                expected_markers[marker_id]={'ComponentType':expected_type,'Net':flag['net']}
                if obj.get('Net')!=flag['net'] or obj.get('ComponentType')!=expected_type:
                    raise RuntimeError('Network marker did not return the requested net and actual component type')
                await self.schematic_component_fonts(p,marker_id)
            for text in p.get('texts',[]):
                obj=await self.api(p,'sch_PrimitiveText.create',[text['x'],text['y'],text['text'],0,
                    text.get('color'),None,text['fontSize'],text.get('bold',False),False,False,1])
                if not obj: raise RuntimeError('Functional block annotation failed')
                report['texts'].append(obj['PrimitiveId'])
            after=await self.capture(p)
            if existing_only:
                _check_existing_records(before, after)
                report['scoped_wire_ids'] = sorted(r['id'] for r in after['records']
                                                   if r['type'] == 'WIRE' and r['id'] not in protected)
            audit=await self.circuit_network_expression_audit(p,after,policy)
            if not audit['passed'] and policy=='ports_only':
                after,audit,repair=await self.circuit_repair_merged_wire_displays(p,report,after,audit)
                if repair:report['merged_wire_display_repair']=repair
            if not audit['passed']:
                return _network_expression_partial(self,after,audit,'wiring_after',assembly=report,write_attempted=True,**backup)
            native={component['PrimitiveId']:component for component in audit['native_components']}
            for marker_id,wanted in expected_markers.items():
                if marker_id not in native or any(native[marker_id].get(field)!=value for field,value in wanted.items()):
                    raise RuntimeError('Independent native marker readback differs from requested type or net')
            texts={r['id']:r['properties'] for r in after['records'] if r['type']=='TEXT'}
            for tid,text in zip(report['texts'],p.get('texts',[]),strict=True):
                check_font_readback(texts.get(tid,{}).get('fontSize'),text['fontSize'],tid)
            report.update(fingerprint=after['fingerprint'],routes=routes,network_expression_audit=audit)
            key=self.store.save('circuit-wired',report)
            return {'state':'wired_needs_verification','assembly_id':key,'fingerprint':after['fingerprint'],
                    'wires':len(routes),'backup_id':backup['backup_id'], 'layout_hints':layout_hints,'network_expression':policy,
                    'network_expression_audit':audit,'persistence_verified':False}
        except Exception as error:
            try:
                observed=await self.capture(p)
                report.update(source_snapshot=observed,network_expression_audit=await self.circuit_network_expression_audit(p,observed,policy))
            except Exception as read_error:
                report['source_readback_error']=str(read_error)
            key=self.store.save('circuit-partial',report)
            return {'state':'partial','artifact_id':key,'backup_id':backup['backup_id'],'error':str(error),
                    'network_expression':report.get('network_expression_audit',{'policy':policy,'passed':False}),
                    'persistence_verified':False,'note':'No write was replayed. Inspect backup and partial objects before recovery'}

    async def circuit_verify(self,p):
        assembly=self.store.get(p['assembly_id'])
        before=await self.capture(p)
        if before['document'] != assembly['document']: raise ValueError('Different target document')
        policy=normalize_network_expression(assembly.get('spec',{}).get('network_expression','ports_only'))
        expression_before=await self.circuit_network_expression_audit(p,before,policy)
        netlist=await self.netlist(p)
        errors=[]; checked=0; checked_nc=0
        for ref,part in assembly['parts'].items():
            actual=netlist['components'].get(part['runtime']['UniqueId'])
            if not actual or actual.get('props',{}).get('Designator')!=ref:
                errors.append({'ref':ref,'error':'Component missing from manufacturing netlist'});continue
            for number,net in part['intent'].items():
                pin=actual.get('pinInfoMap',{}).get(number)
                if not pin: errors.append({'ref':ref,'pin':number,'error':'Pin missing from netlist'});continue
                if net is not None:
                    checked+=1
                    if pin.get('net')!=net: errors.append({'ref':ref,'pin':number,'expected':net,'actual':pin.get('net')})
                else:
                    checked_nc+=1
                    if pin.get('net') not in ('',None):errors.append({'ref':ref,'pin':number,'expected':'unconnected','actual':pin.get('net')})
        drc=await self.api(p,'sch_Drc.check',[False,False,True])
        native=drc_summary(drc)
        if (native['errors'] or 0)>0 or any(native[name][level]>0 for name in ('observed_counts','reported_counts') for level in ('fatal','error')):
            errors.append({'error':'Native DRC reports electrical errors','drc':drc})
        after=await self.capture(p)
        if before['fingerprint'] != after['fingerprint']: raise ValueError('Document changed during verification')
        expression=await self.circuit_network_expression_audit(p,after,policy)
        if not expression_before['passed']:
            expression.update(passed=False,before=expression_before)
        electrical_state='electrical_failed' if errors else 'incomplete' if not native['complete'] else 'electrical_pass'
        state='electrical_failed' if errors else 'network_expression_failed' if not expression['passed'] else electrical_state
        result={'state':state,'electrical_state':electrical_state,'network_expression':expression,'persistence_verified':False,
                'requires_attention':not expression['passed'],
                'checked_pins':checked,'checked_nc_pins':checked_nc,'errors':errors,
                'drc':drc,'drc_summary':native,'fingerprint':after['fingerprint'],'assembly_id':p['assembly_id'],'netlist':netlist,
                'scope':'Explicit pin-to-net comparison; geometry and native images require separate acceptance'}
        key=self.store.save('circuit-verification',result)
        return {k:v for k,v in result.items() if k!='netlist'} | {'artifact_id':key}

"""Bounded connected-part translation, retaining junctions and electrical identity.

The native Wire.Line getter may flatten branches. Read native LINE records and
submit independent orthogonal segments to the official Wire.modify API instead.
No page autorouter, geometry guessing for buses, or unconfirmed write replay.
"""
from collections import Counter, defaultdict
from copy import deepcopy
import math
import json

from shapely import STRtree
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from .layout_workflows import translated_properties
from .native_workflows import connectivity_signature
from .source_verify import effective_component_values, materialization_overrides
from .transform_workflows import identity
from .updates import version
from .jobs import JobCancelled


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Connected translation coordinates must be finite numbers')
    return float(value)


def _point(x, y):
    # Current native source reload leaves residues up to a few nanounits.
    # Canonicalize geometry to a millionth of one 10mil drawing unit;
    # unrelated source records retain their exact original coordinates.
    return (round(_number(x),6), round(_number(y),6))


def _rows(snapshot):
    return {(r['type'], r.get('id')): deepcopy(r['properties']) for r in snapshot['records'] if r['type'] != 'DOCHEAD'}


async def ensure_save_scope(w,p,tab_id):
    """SCH_Document.save can save all editors; unrelated edits must stay dirty."""
    from .document_persistence import _current_save_scope
    group, opened = await _current_save_scope(w, p)
    if not group or opened != [(p['document_id'], tab_id)]:
        raise ValueError('Only the exact target schematic tab can be editable during connected layout')


def _segments(snapshot, *, allow_points=False):
    wires = {r['id'] for r in snapshot['records'] if r['type'] == 'WIRE'}
    segments = []
    for r in snapshot['records']:
        p = r['properties']
        if r['type'] != 'LINE' or p.get('lineGroup') not in wires:
            continue
        a, b = _point(p.get('startX'), -_number(p.get('startY'))), _point(p.get('endX'), -_number(p.get('endY')))
        point = allow_points and a == b and (p['startX'], p['startY']) == (p['endX'], p['endY'])
        if not point and (a == b or a[0] != b[0] and a[1] != b[1]):
            raise ValueError('Only nonzero orthogonal native wire segments are supported')
        segments.append({'wire': p['lineGroup'], 'id': r['id'], 'a': a, 'b': b,
                         'shape': Point(a) if point else LineString([a,b])})
    if allow_points:
        counts = Counter(s['wire'] for s in segments)
        if any(s['a'] == s['b'] and counts[s['wire']] != 1 for s in segments):
            raise ValueError('Only a standalone wire point can be measured')
    if wires - {s['wire'] for s in segments} or len(segments) > 1000:
        raise ValueError('Every wire requires parsed geometry; at most 1000 segments are supported')
    return segments


def _path(a, b, horizontal):
    if a == b:
        raise ValueError('Translation collapses a wire edge; choose a different position')
    if a[0] == b[0] or a[1] == b[1]:
        return [a,b]
    if horizontal:
        middle = (a[0]+b[0])/2
        return [a,(middle,a[1]),(middle,b[1]),b]
    middle = (a[1]+b[1])/2
    return [a,(a[0],middle),(b[0],middle),b]


def _chains(edges, anchors):
    """Remove incidental bends from the graph, preserving terminals/junctions."""
    result=[]
    for wire in sorted({e['wire'] for e in edges}):
        group=[e for e in edges if e['wire']==wire]; adj=defaultdict(list)
        for i,e in enumerate(group):
            adj[e['a']].append(i);adj[e['b']].append(i)
        stops={p for p,ids in adj.items() if len(ids)!=2 or p in anchors}
        used=set()
        for start in sorted(stops):
            for index in adj[start]:
                if index in used:continue
                points=[start];current=start
                while index not in used:
                    used.add(index);edge=group[index]
                    current=edge['b'] if current==edge['a'] else edge['a'];points.append(current)
                    if current in stops:break
                    index=next(i for i in adj[current] if i not in used)
                result.append({'wire':wire,'a':start,'b':current,'points':points})
        # A closed wire loop has no leaf to move. Retain its edges verbatim.
        result.extend({**e,'points':[e['a'],e['b']]} for i,e in enumerate(group) if i not in used)
    return result


def _compact(points):
    result=[]
    for point in points:
        if result and point==result[-1]:continue
        while len(result)>1 and (result[-2][0]==result[-1][0]==point[0] or result[-2][1]==result[-1][1]==point[1]):
            result.pop()
        result.append(point)
    return result


def _route_chains(edges, anchors, node_moves, affected, tails, path_penalty=None):
    paths=_chains(edges,anchors);options={}
    for i,path in enumerate(paths):
        a,b=node_moves.get(path['a'],path['a']),node_moves.get(path['b'],path['b'])
        if a==path['a'] and b==path['b']:continue
        candidates=[_path(a,b,True),_path(a,b,False),[a,(b[0],a[1]),b],[a,(a[0],b[1]),b]]
        # Keep measured escape lanes as candidates. Giving neighboring signal
        # chains the same midpoint creates overlapping parallel fan-out routes.
        for lane in sorted({point[0] for point in path['points'][1:-1]}):
            candidates.append([a,(lane,a[1]),(lane,b[1]),b])
        for lane in sorted({point[1] for point in path['points'][1:-1]}):
            candidates.append([a,(a[0],lane),(b[0],lane),b])
        options[i]=[_compact(p) for p in candidates]
        path['points']=options[i][0]
    paths.extend(tails)
    def score(index,points):
        geom=LineString(points);bad=0;path=paths[index]
        for j,other in enumerate(paths):
            if j==index:continue
            hit=geom.intersection(LineString(other['points']))
            allowed={node_moves.get(n,n) for n in {path['a'],path['b']} & {other['a'],other['b']}}
            if not hit.is_empty and (hit.geom_type!='Point' or tuple(hit.coords[0]) not in allowed):bad+=1
        # Existing fixed pin anchors are obstacles even without a wire.
        for anchor in anchors:
            future=node_moves.get(anchor,anchor)
            if geom.covers(Point(future)) and anchor not in (path['a'],path['b']):bad+=1
        penalty = path_penalty(path['wire'], geom) if path_penalty else ()
        return (bad, *penalty, geom.length+20*max(0,len(points)-2))
    for _ in range(3):
        changed=False
        for i,candidates in options.items():
            chosen=min(candidates,key=lambda points:score(i,points))
            if chosen!=paths[i]['points']:paths[i]['points']=chosen;changed=True
        if not changed:break
    return paths


def build_connected_geometry(snapshot, components, pins, changes, *, routing='tails'):
    """Keep all graph nodes fixed except exclusively selected leaf pin anchors."""
    if snapshot.get('kind') not in ('sch','schematic') or snapshot.get('warnings'):
        raise ValueError('A completely parsed schematic page is required')
    if routing not in ('tails','chains'):raise ValueError('routing must be tails or chains')
    if any('BUS' in r['type'] for r in snapshot['records']):
        raise ValueError('Pages containing bus geometry need a bus-aware workflow')
    if not isinstance(changes,list) or not 1 <= len(changes) <= 20:
        raise ValueError('Provide 1..20 distinct ordinary part x/y translations')
    selected = set(); moves = []; pin_moves = []
    locked = {r['id'] for r in snapshot['records'] if r['properties'].get('locked')}
    for change in changes:
        if not isinstance(change,dict) or set(change) != {'primitive_id','x','y'}:
            raise ValueError('Connected translation requires primitive_id, x and y; rotation/mirror are unsupported')
        key = change['primitive_id']; part = components.get(key, {})
        if key in selected or part.get('ComponentType') != 'part':
            raise ValueError('Select distinct existing ordinary parts')
        if key in locked or any(r['properties'].get('locked') and (r['properties'].get('parentId') == key or str(r['properties'].get('parentId') or '').startswith(key+'-')) for r in snapshot['records']):
            raise ValueError('Selected component or attribute is locked')
        for row in snapshot['records']:
            owner=str(row['properties'].get('parentId') or '')
            if owner!=key and owner.startswith(key) and (owner in components or not owner.startswith(key+'-')):
                raise ValueError('Ambiguous source parent prefix cannot use verified component translation')
        selected.add(key)
        x,y = _number(change['x']),_number(change['y'])
        ox,oy = _point(part.get('X'),part.get('Y'))
        dx,dy = x-ox, y-oy
        if dx == dy == 0:
            raise ValueError('Each selected component must have a nonzero translation')
        if not pins.get(key):
            raise ValueError('Every selected part requires measured pins')
        numbers = [str(pin.get('PinNumber')) for pin in pins[key]]
        if len(set(numbers)) != len(numbers) or 'None' in numbers:
            raise ValueError('Ambiguous pin identities; multi-unit edits are unsupported')
        moves.append({'primitive_id':key, 'before':{'x':part['X'],'y':part['Y']}, 'after':{'x':x,'y':y}, 'delta':[dx,dy]})
        for pin in pins[key]:
            old = _point(pin.get('X'), pin.get('Y'))
            pin_moves.append({'primitive_id':key,'pin_number':str(pin['PinNumber']),'before':list(old),'after':[old[0]+dx,old[1]+dy]})
    return route_pin_moves(snapshot, pins, moves, pin_moves, routing=routing, require_wires=True)


def route_pin_moves(snapshot, pins, moves, pin_moves, *, routing, require_wires, path_penalty=None,
                    preserve_points=False):
    """Route measured terminal moves. Supports changes that leave some pins stationary."""
    selected = {m['primitive_id'] for m in moves}
    locked = {r['id'] for r in snapshot['records'] if r['properties'].get('locked')}
    measured = _segments(snapshot, allow_points=preserve_points)
    # A standalone point has no routable edge. Only the source transform
    # path checks its native owner and coordinates before AND after the edit.
    fixed = STRtree([s['shape'] for s in measured if s['a'] == s['b']])
    source = [s for s in measured if s['a'] != s['b']]
    anchors = defaultdict(list)
    for key, items in pins.items():
        for pin in items:
            anchors[_point(pin.get('X'),pin.get('Y'))].append((key,str(pin.get('PinNumber'))))
    cuts = set(anchors) | {p for s in source for p in (s['a'],s['b'])}
    index = STRtree([s['shape'] for s in source])
    touching_groups = set()
    for i, a in enumerate(source):
        for j in index.query(a['shape'], predicate='intersects'):
            if j <= i:
                continue
            b = source[j]
            if a['wire'] != b['wire']:
                touching_groups.update([a['wire'], b['wire']])
            contact = a['shape'].intersection(b['shape'])
            if contact.geom_type == 'Point':
                cuts.add(tuple(contact.coords[0]))
            elif a['wire'] == b['wire']:
                raise ValueError('Overlapping native wire segments are ambiguous')

    def owners_at(xy):
        return {source[i]['wire'] for i in index.query(Point(xy), predicate='intersects')}

    edges=[]; degree=Counter()
    positions = sorted(cuts)
    markers = [Point(xy) for xy in positions]
    marker_index = STRtree(markers)
    for s in source:
        hits = marker_index.query(s['shape'], predicate='covers')
        points = [positions[i] for i in sorted(hits, key=lambda j: s['shape'].project(markers[j]))]
        for a,b in zip(points,points[1:]):
            edge={'wire':s['wire'],'a':a,'b':b,'horizontal':a[1]==b[1]};edges.append(edge)
            degree[(s['wire'],a)]+=1;degree[(s['wire'],b)]+=1
    node_moves={};tails=[];affected=set()
    for move in pin_moves:
        old,new=tuple(move['before']),tuple(move['after'])
        if old == new:
            continue
        if any(fixed.query(Point(pt), predicate='intersects').size for pt in (old, new)):
            raise ValueError('Cannot move a terminal from or onto a standalone wire point')
        owners=sorted(owners_at(old))
        if not owners:
            # Direct pin-to-pin contacts cannot be left behind by translation.
            if len(anchors[old]) > 1:raise ValueError('Direct pin-to-pin contact has no supported wire geometry')
            continue
        affected.update(owners)
        if any(w in locked for w in owners) or any(r['type']=='LINE' and r['properties'].get('lineGroup') in owners and r['properties'].get('locked') for r in snapshot['records']):
            raise ValueError('Affected wire is locked')
        exclusively_moved=all(key in selected for key,number in anchors[old])
        coincident_moves={tuple(m['after']) for m in pin_moves if tuple(m['before'])==old}
        if len(owners)==1 and degree[(owners[0],old)]==1 and exclusively_moved and len(coincident_moves)==1:
            node_moves[old]=new
        else:
            # A branch/junction remains at its original coordinate. Add only a
            # local pin tail, retaining every existing branch and fixed pin.
            tail={'wire':owners[0],'a':('pin',move['primitive_id'],move['pin_number']),'b':old,'points':_path(new,old,True)}
            if not any(t['points']==tail['points'] and t['wire']==tail['wire'] for t in tails):tails.append(tail)
    if require_wires and not affected:
        raise ValueError('No selected pin has a supported wire connection; use the unwired transform workflow')
    if affected & touching_groups:
        # Splitting a crossing into submitted endpoints may create a junction.
        raise ValueError('Existing cross-group wire contact has unsupported junction semantics')
    if any(s['wire'] in affected and fixed.query(s['shape'], predicate='intersects').size for s in source):
        raise ValueError('Affected wire touches a standalone wire point')
    for wire in affected:
        adjacency=defaultdict(set)
        for edge in edges:
            if edge['wire']==wire:
                adjacency[edge['a']].add(edge['b']);adjacency[edge['b']].add(edge['a'])
        visited=set();pending=[next(iter(adjacency))]
        while pending:
            node=pending.pop()
            if node in visited:continue
            visited.add(node);pending.extend(adjacency[node]-visited)
        if visited!=set(adjacency):raise ValueError('Affected native wire has disconnected islands')
    if routing=='chains':
        paths=_route_chains(edges,anchors,node_moves,affected,tails,path_penalty)
    else:
        paths=[]
        for e in edges:
            a,b=node_moves.get(e['a'],e['a']),node_moves.get(e['b'],e['b'])
            paths.append({**e,'points':_path(a,b,e['horizontal'])})
        paths.extend(tails)
    # Compare path intersections to original graph adjacency. Adjacent segments
    # may meet at their original (possibly translated) node, never at a new
    # crossing or overlap. Existing separate wire groups keep exact contacts.
    shapes = [LineString(path['points']) for path in paths]
    paths_index = STRtree(shapes)
    for i, a in enumerate(paths):
        if a['wire'] in affected and fixed.query(shapes[i], predicate='intersects').size:
            raise ValueError('Local route touches a standalone wire point')
        for j in paths_index.query(shapes[i], predicate='intersects'):
            if j <= i:
                continue
            b = paths[j]
            if a['wire'] not in affected and b['wire'] not in affected:continue
            hit=shapes[i].intersection(shapes[j])
            if hit.is_empty:continue
            shared={a['a'],a['b']} & {b['a'],b['b']}
            allowed={node_moves.get(n,n) for n in shared}
            if hit.geom_type!='Point' or tuple(hit.coords[0]) not in allowed:
                raise ValueError('Local route creates a new wire contact/crossing; choose another translation')
    future_anchors=defaultdict(set)
    moving={(m['primitive_id'],m['pin_number']):tuple(m['after']) for m in pin_moves}
    for old, identities in anchors.items():
        for terminal in identities:future_anchors[moving.get(terminal,old)].add(terminal)
    original_positions = {terminal: xy for xy, rows in anchors.items() for terminal in rows}
    for pt, terminals in future_anchors.items():
        old_points = {original_positions[terminal] for terminal in terminals}
        if len(old_points) > 1:
            raise ValueError('Translation introduces a new pin-to-pin contact')
        old_wires = owners_at(next(iter(old_points)))
        for i in paths_index.query(Point(pt), predicate='intersects'):
            if paths[i]['wire'] not in old_wires:
                raise ValueError('Local route introduces a new wire-to-pin contact')
    wires=[]
    for key in sorted(affected):
        line=[[a[0],a[1],b[0],b[1]] for p in paths if p['wire']==key for a,b in zip(p['points'],p['points'][1:])]
        old=unary_union([s['shape'] for s in source if s['wire']==key])
        new=unary_union([LineString([[l[0],l[1]],[l[2],l[3]]]) for l in line])
        if not old.equals(new):wires.append({'primitive_id':key,'line':line})
    return {'changes':moves,'wires':wires,'pin_moves':pin_moves,'fixed_junctions':[list(n) for (w,n),d in degree.items() if w in affected and d>2]}


def _pin_signature(pins, *, positions=True):
    fields=('PinNumber','PinName','PinLength','PinShape','NoConnected','pinType','Rotation')+ (('X','Y') if positions else ())
    def canonical(pin,field):
        value=pin.get(field)
        if field in ('X','Y','PinLength','Rotation') and value is not None:
            value=_number(value)
            if field=='Rotation':value%=360
            return format(round(value,6),'.6f')
        return str(value) if field=='PinNumber' else json.dumps(value,sort_keys=True)
    return sorted([tuple(canonical(p,f) for f in fields) for p in pins])


async def connected_plan(w, p):
    """Inputs: explicit session/project/document and changes[{primitive_id,x,y}]."""
    await w.check_target(p)
    if version(w.service.extensions[p['session']].get('version','0')) < (0,1,19):
        raise ValueError('Connected translation requires runtime 0.1.19 or newer')
    before=await w.capture(p)
    components=await w.api(p,'sch_PrimitiveComponent.getAll')
    if not isinstance(components,list) or len(components)>200:
        raise ValueError('Connected planning supports at most 200 measured page components')
    by_id={c['PrimitiveId']:c for c in components}
    pins={key:await w.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[key]) for key in by_id}
    geometry=build_connected_geometry(before,by_id,pins,deepcopy(p.get('changes')),routing=p.get('routing','tails'))
    netlist=await w.netlist(p);connectivity=connectivity_signature(netlist)
    details={}
    for move in geometry['changes']:
        key=move['primitive_id'];c=by_id[key];uid=c.get('UniqueId')
        native=netlist['components'].get(uid,{})
        if not uid or sum(part.get('UniqueId')==uid for part in components)!=1 or native.get('props',{}).get('Designator')!=c.get('Designator'):
            raise ValueError('Missing/ambiguous manufacturing identity; multi-unit components are unsupported')
        if set(native.get('pinInfoMap',{})) != {str(pin['PinNumber']) for pin in pins[key]} or any(not isinstance(pin.get('NoConnected'),bool) for pin in pins[key]):
            raise ValueError('Incomplete manufacturing pin mapping or no-connect state')
        details[key]={'runtime':c,'pins':pins[key],'attributes':await w.api(p,'sch_PrimitiveAttribute.getAll',[key]),'manufacturing_props':deepcopy(native.get('props',{}))}
    wire_details={change['primitive_id']:await w.api(p,'sch_PrimitiveWire.get',[change['primitive_id']]) for change in geometry['wires']}
    if any(not value for value in wire_details.values()):raise ValueError('Affected wire runtime identity is unavailable')
    if (await w.capture(p))['fingerprint']!=before['fingerprint']:raise ValueError('Document changed during connected planning')
    saved={'workflow':'connected-translation',**geometry,'document':before['document'],'fingerprint':before['fingerprint'],'source':before,'components':by_id,'pins':pins,'details':details,'wire_details':wire_details,'connectivity':connectivity}
    key=w.store.save('connected-translation-plan',saved)
    return {'state':'planned','plan_id':key,'fingerprint':before['fingerprint'],**geometry,
            'scope':'Ordinary parts; local orthogonal wire tails; fixed branches and non-target pins retained; no page rerouting'}


def verify_connected_source(saved, after):
    """Allow native LINE ID regeneration only inside exact planned wire geometry."""
    expected=translated_properties(saved['source'],saved['changes']);actual=_rows(after)
    from .layout_workflows import normalize_translation_readback, normalize_wire_attribute_order
    normalize_translation_readback(expected,actual,saved['changes'])
    empty_names=[]
    wire_ids={wire['primitive_id'] for wire in saved['wires']}
    for key,props in actual.items():
        owner=props.get('parentId')
        if (key not in expected and key[0]=='ATTR' and owner in wire_ids and props.get('key')=='NET'
                and props.get('value')=='' and props.get('keyVisible') is False
                and saved['wire_details'][owner].get('Net')==''
                and not any(k[0]=='ATTR' and v.get('parentId')==owner and v.get('key')=='NET' for k,v in expected.items())):
            # A previously unnamed wire gets one empty native NET slot on
            # modify. Empty value + hidden key draws no text and binds no net.
            expected[key]=deepcopy(props);empty_names.append(key[1])
    normalize_wire_attribute_order(expected,actual,wire_ids)
    for wire in saved['wires']:
        key=wire['primitive_id']
        old_lines=[(k,v) for k,v in expected.items() if k[0]=='LINE' and v.get('lineGroup')==key]
        new_lines=[(k,v) for k,v in actual.items() if k[0]=='LINE' and v.get('lineGroup')==key]
        if not new_lines:raise ValueError('Planned wire geometry is missing in source readback')
        ignored={'startX','startY','endX','endY','zIndex'}
        styles=[{k:v for k,v in row.items() if k not in ignored} for _,row in old_lines]
        for _,row in new_lines:
            if {k:v for k,v in row.items() if k not in ignored} not in styles:
                raise ValueError('Wire style/identity changed outside the planned geometry')
        wanted=unary_union([LineString([[l[0],l[1]],[l[2],l[3]]]) for l in wire['line']])
        observed=unary_union([LineString([_point(r['startX'],-r['startY']),_point(r['endX'],-r['endY'])]) for _,r in new_lines])
        if not wanted.equals(observed):raise ValueError('Wire source geometry differs from the connected plan')
        for k,_ in old_lines:expected.pop(k)
        for k,_ in new_lines:actual.pop(k)
    attrs={a['PrimitiveId']:a for d in saved['details'].values() for a in d['attributes']}
    from .layout_workflows import translation_values
    values={key:translation_values(d['runtime'],d.get('manufacturing_props',{}),expected,actual) for key,d in saved['details'].items()}
    materialized=materialization_overrides(expected,actual,values,attrs)
    return {'source_changes_bounded':True,'materialized_defaults':len(materialized),'native_empty_wire_names':empty_names}


async def connected_apply(w, p):
    await w.check_target(p)
    saved=w.store.get(p['plan_id'])
    if saved.get('workflow')!='connected-translation' or saved['document'].get('id')!=p['document_id'] or saved['document'].get('project_id')!=p['project_id']:
        raise ValueError('Connected plan belongs to another workflow/document/project')
    receipt='connected-translation:'+p['plan_id']
    prior=w.store.operation_receipt(receipt)
    if prior:return {**prior,'replayed':False,'current_state_verified':False}
    before=await w.capture(p)
    if before['fingerprint']!=saved['fingerprint']:raise ValueError('Connected plan is stale; regenerate before applying')
    if connectivity_signature(await w.netlist(p))!=saved['connectivity']:raise ValueError('Project connectivity changed since connected planning')
    await ensure_save_scope(w,p,saved['document'].get('tab_id'))
    backup=await w.backup(p)
    if backup.get('fingerprint')!=saved['fingerprint']:raise ValueError('Document changed during connected backup')
    result={'state':'applying','plan_id':p['plan_id'],**backup,'steps':[],'current_state_verified':False,
            'recovery':'No automatic replay or rollback; inspect this receipt and backup before a fresh plan'}
    w.store.operation_receipt(receipt,result)
    async def step(path,args,callback):
        await w.check_target(p)
        item={'path':path,'args':args,'state':'attempting'};result['steps'].append(item);w.store.operation_receipt(receipt,result)
        value=await callback()
        item['state']='returned';w.store.operation_receipt(receipt,result)
        return value
    try:
        for change in saved['changes']:
            key=change['primitive_id']
            await step('component.translation',[key,change['after']],lambda: w.move_component(p,key,**change['after'],wire_ids=[wire['primitive_id'] for wire in saved['wires']],reference_properties=saved['details'][key].get('manufacturing_props',{})))
        for change in saved['wires']:
            key=change['primitive_id'];original=saved['wire_details'][key]
            # Current V4 defaults an omitted net to empty instead of retaining
            # it. Always preserve the exact captured explicit wire name.
            args=[key,{'line':change['line'],'net':original.get('Net','')}]
            updated=await step('sch_PrimitiveWire.modify',args,lambda: w.api(p,'sch_PrimitiveWire.modify',args))
            if not isinstance(updated,dict) or updated.get('PrimitiveId')!=key:raise ValueError('Wire modification was not confirmed')
            current=await w.api(p,'sch_PrimitiveWire.get',[key])
            if not current or any(current.get(f)!=original.get(f) for f in ('PrimitiveId','Net','Color','LineWidth','LineType')):raise ValueError('Wire identity/net/style changed')
        # Wire.modify also writes its net into redundant empty NET siblings.
        # Restore exactly the captured names, including intentionally empty
        # duplicates, without changing their pose/visibility or electrical net.
        after_wires=await w.capture(p);observed=_rows(after_wires)
        affected={wire['primitive_id'] for wire in saved['wires']}
        for row in saved['source']['records']:
            prop=row['properties'];owner=prop.get('parentId')
            if row['type']!='ATTR' or prop.get('key')!='NET' or owner not in affected:continue
            current=observed.get(('ATTR',row['id']))
            if not current or current.get('parentId')!=owner or current.get('key')!='NET':raise ValueError('Wire name attribute identity changed')
            if current.get('value')==prop.get('value'):continue
            if not isinstance(prop.get('value'),str) or current.get('value')!=saved['wire_details'][owner].get('Net'):
                raise ValueError('Unrecognized wire name change; no restoration attempted')
            args=[row['id'],{'value':prop['value']}]
            await step('sch_PrimitiveAttribute.modify',args,lambda: w.api(p,'sch_PrimitiveAttribute.modify',args))
        current=await w.api(p,'sch_PrimitiveComponent.getAll')
        from .layout_workflows import resolved_identity
        def compared(c):return identity(resolved_identity(c,saved['details'].get(c['PrimitiveId'],{}).get('manufacturing_props',{})))
        if {c['PrimitiveId']:compared(c) for c in current}!={key:compared(c) for key,c in saved['components'].items()}:raise ValueError('Page component identity changed')
        moves={m['primitive_id']:m for m in saved['changes']}
        for key,original_pins in saved['pins'].items():
            observed=await w.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[key]);wanted=deepcopy(original_pins)
            if key in moves:
                dx,dy=moves[key]['delta']
                for pin in wanted:pin['X']+=dx;pin['Y']+=dy
            if _pin_signature(observed)!=_pin_signature(wanted):raise ValueError('Pin identity, no-connect state or planned electrical anchor differs')
        verified=verify_connected_source(saved,await w.capture(p))
        if connectivity_signature(await w.netlist(p))!=saved['connectivity']:raise ValueError('Manufacturing pin/net connectivity changed')
        await ensure_save_scope(w,p,saved['document'].get('tab_id'))
        accepted=await step('sch_Document.save',[],lambda: w.api(p,'sch_Document.save'))
        if accepted is not True:raise ValueError('Document save was not confirmed')
        after=await w.capture(p);verified.update(verify_connected_source(saved,after))
        if connectivity_signature(await w.netlist(p))!=saved['connectivity']:raise ValueError('Saved manufacturing pin/net connectivity changed')
        result.update(state='applied',fingerprint=after['fingerprint'],current_state_verified=True,verification={**verified,'project_connectivity_preserved':True,'pin_anchors_verified':True},persistence='Saved and read back; close/reopen not performed')
        try:result['native_image']={k:v for k,v in (await w.visual_image(p)).items() if k!='base64'}
        except JobCancelled:raise
        except Exception as error:result.update(state='needs_review',image_warning=str(error))
    except BaseException as error:
        result.update(state='partial',error=str(error),current_state_verified=False)
        w.store.operation_receipt(receipt,result)
        if isinstance(error,JobCancelled) or not isinstance(error,Exception):raise
    w.store.operation_receipt(receipt,result)
    return {**result,'artifact_id':w.store.save('connected-translation-result',result)}

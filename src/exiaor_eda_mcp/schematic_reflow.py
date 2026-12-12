"""Transactional translation of complete wired functional blocks.

Unlike leaf-tail movement, block reflow carries existing markers, every wire
segment and attached text with their parts. No components or nets are created.
The native source is prepared offline and checked against a fresh fingerprint.
"""
from copy import deepcopy
import json
import math

from shapely.geometry import LineString, Point

from .document_source import parse_source, content_fingerprint
from .text_patch import source_records
from .native_workflows import connectivity_signature
from .connected_workflows import _pin_signature
from .transform_workflows import identity
from . import visual


def number(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or abs(value)>10000:
        raise ValueError('Reflow coordinates must be finite drawing units within +/-10000')
    return value


def block_plan(snapshot, scene, blocks, text_updates=None):
    if snapshot.get('kind') not in ('sch','schematic') or snapshot.get('warnings') or scene.get('warnings'):
        raise ValueError('Reflow requires fully parsed and measured schematic geometry')
    if snapshot['fingerprint']!=scene['fingerprint']:raise ValueError('Source and measured scene differ')
    if not isinstance(blocks,list) or not 1<=len(blocks)<=32:raise ValueError('Declare 1..32 complete blocks')
    records=source_records(snapshot['source']);runtime={c['PrimitiveId']:c for c in snapshot['components_runtime']}
    rows={r['key'][1]:r for r in records};moves={};text_moves={};block_by_component={}
    for block in blocks:
        if set(block)-{'id','component_ids','dx','dy','text_ids'} or not block.get('id'):raise ValueError('Invalid block contract')
        ids=block.get('component_ids');delta=(number(block.get('dx')),number(block.get('dy')))
        if not isinstance(ids,list) or not ids or len(ids)!=len(set(ids)):raise ValueError('Block components must be explicit and distinct')
        for key in ids:
            if key in moves or runtime.get(key,{}).get('ComponentType') not in ('part','netport','netflag'):
                raise ValueError('Blocks must be disjoint existing parts/markers, never the sheet')
            if rows[key]['properties'].get('locked'):raise ValueError('A selected component is locked')
            moves[key]=delta;block_by_component[key]=block['id']
        for key in block.get('text_ids',[]):
            if key in text_moves or rows.get(key,{}).get('key',(None,))[0]!='TEXT':raise ValueError('Select distinct existing TEXT records')
            text_moves[key]=delta
    if len(moves)>200:raise ValueError('At most 200 components/markers per reflow')
    wires={r['key'][1] for r in records if r['key'][0]=='WIRE'}
    segments={wire:[] for wire in wires}
    for row in records:
        p=row['properties']
        if row['key'][0]=='LINE' and p.get('lineGroup') in wires:
            a=(number(p['startX']),-number(p['startY']));b=(number(p['endX']),-number(p['endY']))
            if abs(a[0]-b[0])>1e-6 and abs(a[1]-b[1])>1e-6:raise ValueError('Reflow requires orthogonal wires')
            segments[p['lineGroup']].append(LineString([a,b]))
    pins=[o for o in scene['objects'] if o['kind']=='pin']
    wire_moves={}
    for wire,lines in segments.items():
        owners={pin['parent_id'] for pin in pins if any(line.distance(Point(pin['points'][0]))<1e-5 for line in lines)}
        selected=owners & moves.keys()
        if not selected:continue
        if selected!=owners or len({block_by_component[k] for k in owners})!=1:
            raise ValueError('A moved wire crosses block ownership; include its full connected circuit')
        if rows[wire]['properties'].get('locked'):raise ValueError('A moved wire is locked')
        if not lines:raise ValueError('Wire has no native geometry')
        wire_moves[wire]=moves[next(iter(selected))]
    expected=deepcopy(snapshot);changed=[]
    updates=text_updates or {}
    if not isinstance(updates,dict) or len(updates)>100:raise ValueError('At most 100 explicit text refinements')
    for key,props in updates.items():
        if rows.get(key,{}).get('key',(None,))[0]!='TEXT' or set(props)-{'x','y','fontSize'}:raise ValueError('Text refinements only accept x/y/fontSize')
        for field,value in props.items():
            number(value)
            if field=='fontSize' and value<10:raise ValueError('Schematic text must retain the 10-unit font floor')
    by_parent=lambda owner: moves.get(owner) or next((delta for key,delta in moves.items() if str(owner).startswith(key+'-')),None)
    for row in records:
        kind,key=row['key'];old=row['properties'];p=deepcopy(old);owner=p.get('parentId');delta=None
        if kind=='COMPONENT':delta=moves.get(key)
        elif kind=='ATTR':delta=by_parent(owner) or wire_moves.get(owner)
        elif kind=='TEXT':delta=text_moves.get(key)
        if delta:
            if p.get('locked'):raise ValueError('A selected attribute/text is locked')
            dx,dy=delta
            if isinstance(p.get('x'),(int,float)):p['x']+=dx
            if isinstance(p.get('y'),(int,float)):p['y']-=dy
        if kind=='LINE' and p.get('lineGroup') in wire_moves:
            if p.get('locked'):raise ValueError('A moved line is locked')
            dx,dy=wire_moves[p['lineGroup']]
            for field in ('startX','endX'):p[field]+=dx
            for field in ('startY','endY'):p[field]-=dy
        if kind=='TEXT' and key in updates:
            for field,value in updates[key].items():p[field]=-value if field=='y' else value
        if p!=old:
            row['properties']=p;row['raw']=row['header_text']+'||'+json.dumps(p,ensure_ascii=False,separators=(',',':'))
            changed.append({'type':kind,'id':key,'fields':[f for f in old.keys()|p.keys() if old.get(f)!=p.get(f)]})
    source='|\n'.join(r['raw'] for r in records)+'|\n'
    planned=parse_source(source,snapshot['document'],'sch');planned['fingerprint']=content_fingerprint(planned)
    objects=deepcopy(scene['objects'])
    for obj in objects:
        delta=moves.get(obj['id']) or by_parent(obj.get('parent_id')) or wire_moves.get(obj.get('parent_id')) or text_moves.get(obj['id'])
        if obj['kind']=='wire':delta=wire_moves.get(obj['id'].split(':')[0])
        if delta:
            dx,dy=delta
            if 'bbox' in obj:
                for field in ('minX','maxX'):obj['bbox'][field]+=dx
                for field in ('minY','maxY'):obj['bbox'][field]+=dy
            if 'x' in obj:obj['x']+=dx;obj['y']+=dy
            if 'points' in obj:obj['points']=[[x+dx,y+dy] for x,y in obj['points']]
        if obj['id'] in updates:
            original=rows[obj['id']]['properties'];wanted=updates[obj['id']]
            old_props=next(r['properties'] for r in snapshot['records'] if r['id']==obj['id'])
            ox,oy=old_props['x']+(delta or (0,0))[0],-old_props['y']+(delta or (0,0))[1]
            nx,ny=original['x'],-original['y'];scale=original['fontSize']/old_props['fontSize']
            obj['bbox']={f:(nx if f.endswith('X') else ny)+(v-(ox if f.endswith('X') else oy))*scale for f,v in obj['bbox'].items()}
            if 'x' in obj:obj['x']=nx;obj['y']=ny
    preview={**scene,'objects':objects,'conflicts':visual.conflicts(objects)}
    # Translation can create shorts across formerly separate blocks even when
    # body/text spacing is clear. Check the original and proposed contact graph.
    def contacts(items):
        entries=[o for o in items if o['kind'] in ('wire','pin')];result=set()
        for i,a in enumerate(entries):
            for b in entries[i+1:]:
                if a['kind']==b['kind']=='pin':continue
                if LineString(a['points']).distance(LineString(b['points']))<1e-6:
                    result.add(tuple(sorted((a['id'],b['id']))))
        return result
    introduced=contacts(objects)-contacts(scene['objects'])
    if introduced:raise ValueError('Reflow introduces wire/pin contacts between previously separate objects')
    return {'workflow':'schematic-block-reflow','document':snapshot['document'],'fingerprint':snapshot['fingerprint'],
            'target_fingerprint':planned['fingerprint'],'source':source,'before':snapshot,'blocks':blocks,
            'moves':{k:list(v) for k,v in moves.items()},'wire_moves':{k:list(v) for k,v in wire_moves.items()},
            'changes':changed,'preview':preview,'connectivity':connectivity_signature(snapshot['project_netlist'])}


def _native_equal(left, right):
    """Accept JSON integer/float serialization only, never numeric coercion."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isfinite(left) and math.isfinite(right) and left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_native_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_native_equal(a, b) for a, b in zip(left, right))
    return left == right


def verify_reflow(plan, after):
    if after['document']['id']!=plan['document']['id'] or after['document']['project_id']!=plan['document']['project_id']:
        raise ValueError('Reflow readback belongs to another page/project')
    # V4 serializes integral coordinates such as 2420.0 as 2420. That changes
    # the JSON hash without changing geometry. Compare every native field;
    # exempt only the three observed editor bookkeeping fields in DOCHEAD.
    def rows(source):
        result = {}
        for row in source_records(source):
            props = deepcopy(row['properties'])
            if row['key'][0] == 'DOCHEAD':
                for field in ('updateTime', 'version', 'client'):
                    props.pop(field, None)
            result[row['key']] = {'header': row['header'], 'properties': props}
        return result
    if not _native_equal(rows(plan['source']), rows(after['source'])):
        raise ValueError('Complete native source differs from the reflow plan')
    if connectivity_signature(after['project_netlist'])!=plan['connectivity']:raise ValueError('Reflow changed manufacturing connectivity')
    before_identity={c['PrimitiveId']:identity(c) for c in plan['before']['components_runtime']}
    after_identity={c['PrimitiveId']:identity(c) for c in after['components_runtime']}
    if before_identity != after_identity:raise ValueError('Component manufacturing identity changed')
    old={c['PrimitiveId']:c for c in plan['before']['devices']};new={c['PrimitiveId']:c for c in after['devices']}
    if old.keys()!=new.keys():raise ValueError('Actual component set changed')
    for key,part in old.items():
        expected=deepcopy(part['pins']);dx,dy=plan['moves'].get(key,(0,0))
        for pin in expected:pin['X']+=dx;pin['Y']+=dy
        if _pin_signature(expected)!=_pin_signature(new[key]['pins']):raise ValueError('Pin geometry/identity differs from planned translation')
    return {'complete_source_verified':True,'component_set_preserved':True,'component_identity_preserved':True,
            'planned_pins_verified':True,'connectivity_preserved':True,
            'source_comparison':'all native fields; equivalent JSON numbers; DOCHEAD updateTime/version/client excluded'}

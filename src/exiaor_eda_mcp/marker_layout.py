"""Whole-page-capable marker orientation and strictly centered network names.

Use the current host's transactional native source writer so flags and ports
share one path. Every unrelated native field and every electrical anchor is
verified; marker rotation is the only permitted change to pin orientation.
"""
from copy import deepcopy
import json
import math
import re

from . import visual, embedded_devices, source_handoff
from .port_layout import SIDES, axis, rotate
from .text_patch import source_records, _object, _constant
from .schematic_reflow import _native_equal
from .connected_workflows import _pin_signature
from .document_persistence import prepare_schematic_save, save_prepared_schematic
from .native_workflows import connectivity_signature
from .transform_workflows import identity
from .jobs import JobCancelled
from .net_expression import wire_net_display_violations
from shapely.geometry import LineString, Point


def network_expression_review(source, components):
    """Keep wire-label evidence separate from electrical connectivity."""
    displays=wire_net_display_violations(source)
    rows=source_records(source)
    source_ids=[r['key'][1] for r in rows if r['key'][0]=='COMPONENT']
    native_ids=[];flags=[];port_names=set();valid=isinstance(components,list) and len(components)<=10000
    source_names={r['properties'].get('parentId'):r['properties'].get('value') for r in rows
                  if r['key'][0]=='ATTR' and r['properties'].get('key')=='Name'}
    wire_ids={r['key'][1] for r in rows if r['key'][0]=='WIRE'}
    for c in components if valid else []:
        if not isinstance(c,dict):valid=False;continue
        key=c.get('PrimitiveId');kind=c.get('ComponentType')
        if not isinstance(key,str) or not key or len(key)>128 or not isinstance(kind,str) or not kind:
            valid=False;continue
        native_ids.append(key)
        if kind=='netflag':flags.append(key)
        if kind=='netport':
            name=c.get('Net') or c.get('Name')
            if isinstance(name,str) and name and source_names.get(key)==name:port_names.add(name)
    coverage=(valid and all(isinstance(key,str) and key and len(key)<=128 for key in source_ids)
              and len(source_ids)==len(set(source_ids)) and len(native_ids)==len(set(native_ids))
              and set(source_ids)==set(native_ids))
    # V4 may recreate text for named wires with no real port on reopening,
    # even when current getters report their NET attribute hidden. Blank and
    # host-generated local node names do not render a user network boundary.
    unported=[]
    for r in rows:
        a=r['properties'];name=a.get('value')
        if (r['key'][0]=='ATTR' and a.get('key')=='NET' and a.get('parentId') in wire_ids
                and isinstance(name,str) and name and not re.fullmatch(r'\$\d+N\d+',name)
                and name not in port_names):
            unported.append({'attribute_id':r['key'][1],'wire_id':a['parentId'],'value':name})
    return {'state':'violations_found' if displays or flags or unported or not coverage else 'clear',
            'wire_net_displays':displays,'netflags':flags,'native_coverage_verified':coverage,
            'unported_wire_nets':unported,
            'source_component_ids':source_ids,'native_component_ids':native_ids,
            'scope':'Complete native source/component coverage; close/reopen is a separate acceptance'}


def _expression_policy(value):
    if value not in ('preserve','ports_only'):
        raise ValueError('network_expression must be preserve or ports_only')
    return value


def _require_ports_only(review):
    if review['state']!='clear':
        names=[v['attribute_id'] for v in review['wire_net_displays']]+review['netflags']
        names.extend(v['value'] for v in review.get('unported_wire_nets',[]))
        reason=', '.join(names) or 'native/source component coverage differs'
        raise ValueError('Ports-only network expression violated: '+reason)


def move_leaf_anchors(scene, components, selected, moves):
    """Extend/shorten one straight terminal segment; never move a junction."""
    scene=deepcopy(scene);components=deepcopy(components);objects=scene['objects'];changes=[]
    if not isinstance(moves,list) or len(moves)>20 or len({m.get('primitive_id') for m in moves})!=len(moves):raise ValueError('Provide at most 20 distinct marker anchor moves')
    def contacts(items):
        entries=[o for o in items if o['kind'] in ('wire','pin')];result=set()
        for i,a in enumerate(entries):
            for b in entries[i+1:]:
                if a['kind']==b['kind']=='pin':continue
                if LineString(a['points']).distance(LineString(b['points']))<1e-6:result.add(tuple(sorted((a['id'],b['id']))))
        return result
    before_contacts=contacts(objects) if moves else set()
    for move in moves:
        key=move.get('primitive_id')
        if set(move)!={'primitive_id','x','y'} or key not in selected:raise ValueError('Anchor moves require selected marker IDs and absolute x/y')
        pin=next((o for o in objects if o['kind']=='pin' and o.get('parent_id')==key),None)
        if not pin:raise ValueError('Marker anchor is unmeasured')
        a=pin['points'][0];target=[move['x'],move['y']]
        if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in target) or not 1e-6<math.dist(a,target)<=200:raise ValueError('Marker anchor move must be finite and within 200 units')
        wires=[o for o in objects if o['kind']=='wire' and LineString(o['points']).distance(Point(a))<1e-6]
        foreign=[o for o in objects if o['kind']=='pin' and o.get('parent_id')!=key and math.dist(o['points'][0],a)<1e-6]
        if len(wires)!=1 or foreign:raise ValueError('Only a single straight leaf wire may move with a marker')
        wire=wires[0]
        ends=[i for i,pt in enumerate(wire['points']) if math.dist(pt,a)<1e-6]
        if len(wire['points'])!=2 or len(ends)!=1:raise ValueError('Marker must terminate its wire, never sit on a junction')
        index=ends[0];other=wire['points'][1-index]
        if abs((target[0]-other[0])*(a[1]-other[1])-(target[1]-other[1])*(a[0]-other[0]))>1e-5 or (target[0]-other[0])*(a[0]-other[0])+(target[1]-other[1])*(a[1]-other[1])<=0:
            raise ValueError('Move along the existing terminal axis without crossing the fixed endpoint. '
                             'For an inverted lead, preview the marker alone with '
                             'schematic_component_transform_plan and routing=tails')
        dx,dy=target[0]-a[0],target[1]-a[1]
        for obj in objects:
            if obj['id']==key or obj.get('parent_id')==key:
                if obj.get('locked'):raise ValueError('Moved marker is locked')
                if 'bbox' in obj:
                    for f in ('minX','maxX'):obj['bbox'][f]+=dx
                    for f in ('minY','maxY'):obj['bbox'][f]+=dy
                if 'x' in obj:obj['x']+=dx;obj['y']+=dy
                if 'points' in obj:obj['points']=[[x+dx,y+dy] for x,y in obj['points']]
        component=next(c for c in components if c['PrimitiveId']==key);component['X']+=dx;component['Y']+=dy
        wire['points'][index]=target
        changes.append({'primitive_id':key,'dx':dx,'dy':dy,'line_id':wire['id'].split(':',1)[1],'end':index,'target':target})
    if moves and contacts(objects)!=before_contacts:raise ValueError('Marker tail movement changes wire/pin contact topology')
    return scene,components,changes


def marker_geometry(scene, components, selected, body_sides=None, gap=5, font_size=10):
    if not isinstance(selected,list) or not 1 <= len(selected) <= 200 or len(set(selected)) != len(selected):
        raise ValueError('Select 1..200 distinct existing marker components')
    if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in (gap,font_size)) or not 2 <= gap <= 10 or font_size < 10:
        raise ValueError('Marker gap must be 2..10 and font size at least 10 drawing units')
    sides=body_sides or {}
    if set(sides)-set(selected) or any(v not in SIDES for v in sides.values()):
        raise ValueError('Body sides must refer to selected markers and left/right/up/down')
    runtime={c['PrimitiveId']:c for c in components}
    if any(runtime.get(k,{}).get('ComponentType') not in ('netport','netflag') for k in selected):
        raise ValueError('Markers mode accepts existing net flags and net ports only')
    objects=deepcopy(scene['objects']);by_id={o['id']:o for o in objects}
    changes=[];unresolved=[]
    for key in selected:
        body=by_id.get(key);original=runtime[key]
        pins=[o for o in objects if o['kind']=='pin' and o.get('parent_id')==key]
        names=[o for o in objects if o['kind']=='text' and o.get('attribute_key')=='Name' and o.get('parent_id')==key]
        try:
            if not body or body.get('locked') or len(pins)!=1 or len(names)>1 or any(n.get('locked') for n in names):
                raise ValueError('Need an unlocked measured marker, one pin and at most one visible Name')
            pin=pins[0];anchor=pin['points'][0];b=body['bbox']
            direction=axis((pin['points'][-1][0]-anchor[0],pin['points'][-1][1]-anchor[1]))
            incoming=set()
            for obj in objects:
                if obj['kind']=='wire':
                    for a,z in zip(obj['points'],obj['points'][1:]):
                        for start,end in ((a,z),(z,a)):
                            if math.dist(start,anchor)<1e-6:incoming.add(axis((start[0]-end[0],start[1]-end[1])))
                elif obj['kind']=='pin' and obj.get('parent_id')!=key and math.dist(obj['points'][0],anchor)<1e-6:
                    end=obj['points'][-1];incoming.add(axis((anchor[0]-end[0],anchor[1]-end[1])))
            # Preserve a deliberate perpendicular branch (for example a
            # horizontal port on a vertical tail). Reverse only an inward body.
            approach=next(iter(incoming)) if len(incoming)==1 else direction
            preferred=approach if direction[0]*approach[0]+direction[1]*approach[1]<0 else direction
            wanted=SIDES[sides[key]] if key in sides else preferred
            angle=round(math.degrees(math.atan2(wanted[1],wanted[0])-math.atan2(direction[1],direction[0])))%360
            origin=rotate([original['X'],original['Y']],anchor,angle)
            pose={'x':origin[0],'y':origin[1],'rotation':(original['Rotation']+angle)%360}
            corners=[rotate([x,y],anchor,angle) for x in (b['minX'],b['maxX']) for y in (b['minY'],b['maxY'])]
            newbox={f:fn(p[i] for p in corners) for f,fn,i in [('minX',min,0),('maxX',max,0),('minY',min,1),('maxY',max,1)]}
            body['bbox']=newbox;pin['points']=[rotate(p,anchor,angle) for p in pin['points']]
            change={'primitive_id':key,'pose':pose,'anchor':anchor,'body_side':next(k for k,v in SIDES.items() if v==wanted),'rotated':bool(angle),'ambiguous_approach':len(incoming)>1}
            if names:
                name=names[0];nb=name['bbox'];w=nb['maxX']-nb['minX'];h=nb['maxY']-nb['minY']
                if name.get('rotation',0)%360 not in (0,90,180,270):raise ValueError('Name rotation must be orthogonal')
                if name.get('rotation',0)%360 in (90,270):w,h=h,w
                size=name.get('font_size') or name.get('fontSize') or h
                # Font enlargement is measured using the current text envelope.
                scale=max(1,font_size/size);w*=scale;h*=scale
                x=anchor[0];y=anchor[1]
                if wanted[0]:x=newbox['maxX']+gap+w/2 if wanted[0]>0 else newbox['minX']-gap-w/2
                else:y=newbox['maxY']+gap+h/2 if wanted[1]>0 else newbox['minY']-gap-h/2
                name.update(x=x,y=y,rotation=0,alignMode=5,bbox={'minX':x-w/2,'maxX':x+w/2,'minY':y-h/2,'maxY':y+h/2})
                change.update(name_id=name['id'],name_pose={'x':x,'y':y,'rotation':0,'alignMode':5},font_size=max(size,font_size))
            changes.append(change)
        except ValueError as error:unresolved.append({'primitive_id':key,'reason':str(error)})
    conflicts=visual.conflicts(objects)
    affected=set(selected)|{c['name_id'] for c in changes if 'name_id' in c}
    unresolved.extend(c for c in conflicts if c['a'] in affected or c['b'] in affected)
    return {'changes':changes,'unresolved':unresolved,'objects':objects,'remaining_conflicts':conflicts}


def prepare_source(before, geometry):
    rows=source_records(before['source']);edits={};changed=[]
    for c in geometry['changes']:
        edits[('COMPONENT',c['primitive_id'])]={**c['pose'],'y':-c['pose']['y']}
        if 'name_id' in c:
            pose=c['name_pose'];edits[('ATTR',c['name_id'])]={'x':pose['x'],'y':-pose['y'],'rotation':0,'align':'CENTER_MIDDLE','fontSize':c['font_size']}
    for move in geometry.get('anchor_moves',[]):
        prefix='start' if move['end']==0 else 'end'
        edits[('LINE',move['line_id'])]={prefix+'X':move['target'][0],prefix+'Y':-move['target'][1]}
    for row in rows:
        if row['key'] not in edits:continue
        props=row['properties'];patch=edits[row['key']]
        if props.get('locked'):raise ValueError('A marker source record is locked')
        if any(not _native_equal(props.get(k),v) for k,v in patch.items()):
            props.update(patch);row['raw']=row['header_text']+'||'+json.dumps(props,ensure_ascii=False,separators=(',',':'))
            changed.append({'type':row['key'][0],'id':row['key'][1]})
    if set(edits)-{r['key'] for r in rows}:raise ValueError('Measured marker/name missing from native source')
    return '|\n'.join(r['raw'] for r in rows)+'|\n',changed


def verify_source(expected, actual):
    def rows(source):
        result={}
        for row in source_records(source):
            props=deepcopy(row['properties'])
            if row['key'][0]=='DOCHEAD':
                for key in ('updateTime','version','client'):props.pop(key,None)
            result[row['key']]={'header':row['header'],'properties':props}
        return result
    if not _native_equal(rows(expected),rows(actual)):raise ValueError('Full native source differs from the marker plan')


def _verify_marker_source(expected,actual,before_components,components,selected):
    """Authenticate only V4's observed null -> DeviceName cache readback.

    The requested source and default verifier stay strict. Only a private copy
    of an explicitly planned marker's independently identified cache may differ.
    """
    wanted=source_records(expected);observed=source_records(actual)
    if not _native_equal([r['header'] for r in wanted],[r['header'] for r in observed]):
        raise ValueError('Marker readback changed ordered native record headers')
    before={c['PrimitiveId']:c for c in before_components};after={c['PrimitiveId']:c for c in components}
    if len(before)!=len(before_components) or len(after)!=len(components) or before.keys()!=after.keys():
        raise ValueError('Marker readback native component coverage changed')
    selected=set(selected);defaults=[]
    for old,new in zip(wanted,observed):
        kind,pid=old['key'];attrs=old['properties'].get('attrs');current=new['properties'].get('attrs')
        if (kind!='COMPONENT' or pid not in selected or not isinstance(attrs,dict)
                or 'DeviceName' not in attrs or attrs['DeviceName'] is not None
                or not isinstance(current,dict) or not isinstance(current.get('DeviceName'),str)):
            continue
        previous=before.get(pid,{});native=after.get(pid,{})
        reference=previous.get('Component')
        if (previous.get('ComponentType') not in ('netflag','netport')
                or native.get('ComponentType')!=previous['ComponentType']
                or not isinstance(reference,dict) or reference!=native.get('Component')
                or not isinstance(reference.get('uuid'),str)
                or not re.fullmatch(r'(?:[a-f0-9]{16}|[a-f0-9]{32})',reference['uuid'])
                or not isinstance(reference.get('name'),str) or not reference['name']):
            raise ValueError('Marker DeviceName cache has no verified native identity')
        cache=json.loads(current['DeviceName'],object_pairs_hook=_object,parse_constant=_constant)
        if (not isinstance(cache,dict) or set(cache)!={'name','source','uuid'}
                or cache!={'name':reference['name'],'source':'','uuid':reference['uuid']}):
            raise ValueError('Marker DeviceName cache differs from its verified native identity')
        device_rows=[[r for r in rows if r['key'][0]=='ATTR' and r['properties'].get('parentId')==pid
                      and r['properties'].get('key')=='Device'] for rows in (wanted,observed)]
        if any(len(rows)!=1 or rows[0]['properties'].get('value')!=reference['uuid'] for rows in device_rows):
            raise ValueError('Marker DeviceName cache differs from the native source Device attribute')
        defaults.append({'primitive_id':pid,'field':'attrs.DeviceName','expected':None,
                         'actual':current['DeviceName'],'native_reference':deepcopy(reference),
                         'device_attribute_id':device_rows[0][0]['key'][1]})
        current['DeviceName']=None
        new['raw']=new['header_text']+'||'+json.dumps(new['properties'],ensure_ascii=False,separators=(',',':'))
    verify_source(expected,'|\n'.join(r['raw'] for r in observed)+'|\n')
    return defaults


async def plan(w,p):
    policy=_expression_policy(p.get('network_expression','preserve'))
    await w.check_target(p);before=await w.capture(p)
    if before.get('kind') not in ('sch','schematic') or before.get('warnings'):raise ValueError('Need a fully parsed schematic')
    if p.get('expected_fingerprint') and before['fingerprint']!=p['expected_fingerprint']:raise ValueError('Marker plan fingerprint is stale')
    scene=await w.visual_scene({**p,'primitive_ids':[],'max_objects':1000})
    if scene['fingerprint']!=before['fingerprint'] or scene['warnings']:raise ValueError('Need complete stable marker measurements')
    components=await w.api(p,'sch_PrimitiveComponent.getAll')
    if policy=='ports_only':_require_ports_only(network_expression_review(before['source'],components))
    moved_scene,moved_components,moves=move_leaf_anchors(scene,components,p['primitive_ids'],p.get('anchor_moves',[]))
    geometry=marker_geometry(moved_scene,moved_components,p['primitive_ids'],p.get('body_sides'),p.get('gap',5),p.get('font_size',10));geometry['anchor_moves']=moves
    source,changes=prepare_source(before,geometry)
    embedded=await embedded_devices.capture(w,p,before['source'],components)
    source,hydrations=source_handoff._hydrate(source,components,(embedded or {}).get('embedded_ids',()))
    from .local_cleanup_workflows import _anchors
    anchors=await _anchors(w,p)
    # Fixed-anchor layout has no electrical delta: the complete source writer
    # changes only marker pose and Name presentation, and all native pins are
    # independently verified below. Do not invoke project-wide annotation / Save
    # All merely to arrange graphics. Tail moves still require the manufacturing
    # netlist in addition to their contact-topology checks.
    connectivity_mode='native_netlist' if moves else 'fixed_anchor_source'
    # The supplied fingerprint describes this page. The manufacturing export
    # proves a different, whole-schematic scope and checks its own source set.
    # Keep the page checks above/below; never reinterpret their hash as that of
    # the manufacturing scope.
    netlist_target={k:v for k,v in p.items() if k!='expected_fingerprint'}
    connectivity=connectivity_signature(await w.netlist(netlist_target)) if moves else None
    if (await w.capture(p))['fingerprint']!=before['fingerprint']:raise ValueError('Page changed during marker planning')
    saved={'workflow':'marker-cleanup','document':before['document'],'fingerprint':before['fingerprint'],'source':source,'before':before,
           'geometry':geometry,'changes':changes,'components':components,'anchors':anchors,'connectivity':connectivity,'connectivity_mode':connectivity_mode,'primitive_ids':p['primitive_ids'],
           'network_expression':policy,'device_cache_hydrations':hydrations,'embedded':embedded}
    key=w.store.save('marker-cleanup-plan',saved)
    return {'state':'blocked' if geometry['unresolved'] else 'planned','plan_id':key,'fingerprint':before['fingerprint'],'mode':'markers','changes':changes,'network_expression':policy,
            'marker_changes':geometry['changes'],'anchor_moves':moves,'unresolved':geometry['unresolved'],'preview':w.save_visual({**scene,'objects':geometry['objects'],'conflicts':geometry['remaining_conflicts']}),
            'scope':'Explicit netflags/netports; anchors fixed unless explicit leaf-tail moves; horizontal Names centered on the outward body axis'}


async def apply(w,p,saved):
    await w.check_target(p)
    if saved['document'].get('id')!=p['document_id'] or saved['document'].get('project_id')!=p['project_id']:raise ValueError('Marker plan belongs to another page/project')
    receipt='marker-cleanup:'+p['plan_id'];prior=w.store.operation_receipt(receipt)
    if prior:return {**prior,'replayed':False,'current_state_verified':False}
    if saved['geometry']['unresolved']:raise ValueError('Resolve marker geometry before applying')
    policy=_expression_policy(saved.get('network_expression','preserve'))
    if policy=='ports_only':_require_ports_only(network_expression_review(saved['before']['source'],saved['components']))
    if (await w.capture(p))['fingerprint']!=saved['fingerprint']:raise ValueError('Marker plan is stale')
    connectivity_mode=saved.get('connectivity_mode','native_netlist')
    if connectivity_mode not in ('native_netlist','fixed_anchor_source'):raise ValueError('Unknown marker connectivity proof')
    embedded=saved.get('embedded')
    if embedded:
        await embedded_devices.recheck(w,p,saved['before']['source'],embedded)
    if connectivity_mode=='fixed_anchor_source':
        if saved['geometry'].get('anchor_moves'):raise ValueError('Fixed-anchor proof cannot accept tail moves')
        expected,_=prepare_source(saved['before'],saved['geometry'])
        expected,_=source_handoff._hydrate(expected,saved['components'],(embedded or {}).get('embedded_ids',()))
        verify_source(expected,saved['source'])
        for change in saved['geometry']['changes']:
            pins=saved['anchors'].get(change['primitive_id'],[])
            if len(pins)!=1 or math.dist([pins[0]['X'],pins[0]['Y']],change['anchor'])>1e-6:
                raise ValueError('Fixed-anchor plan does not match the measured pin')
    elif connectivity_signature(await w.netlist(p))!=saved['connectivity']:raise ValueError('Project connectivity changed')
    save_scope_proof=await prepare_schematic_save(w,p)
    backup=await w.backup(p)
    if backup['fingerprint']!=saved['fingerprint']:raise ValueError('Page changed during marker backup')
    result={'state':'applying',**backup,'plan_id':p['plan_id'],'current_state_verified':False,'write_attempted':False,
            'network_expression':policy,'persistence_verified':False,'recovery':'Inspect backup and actual page; never replay an uncertain source write'}
    try:
        result['write_attempted']=True;w.store.operation_receipt(receipt,result)
        if await w.api(p,'sys_FileManager.setDocumentSource',[saved['source']]) is not True:raise ValueError('Native source write not confirmed')
        async def verify():
            after=await w.capture(p)
            components=await w.api(p,'sch_PrimitiveComponent.getAll')
            observed_proof=None
            if embedded:
                observed_proof=await embedded_devices.capture(w,p,after['source'],components)
                allowed={'component_digest','pin_digest'}
                if connectivity_mode=='native_netlist':allowed.add('wire_digest')
                if (not observed_proof or observed_proof.keys()!=embedded.keys() or
                        any(observed_proof[key]!=value for key,value in embedded.items() if key not in allowed)):
                    raise ValueError('Marker cleanup changed a device binding, wire or project')
            selected=saved['primitive_ids'] or [c['primitive_id'] for c in saved['geometry']['changes']]
            after,handoff,effective=await source_handoff.finish(w,p,saved['source'],after,
                lambda expected,actual:_verify_marker_source(expected,actual,saved['components'],components,selected),
                references=saved.get('device_cache_hydrations',[]),embedded=observed_proof)
            result.setdefault('source_handoff_checks',[]).append(handoff)
            if policy=='ports_only':
                result['network_expression_review']=network_expression_review(after['source'],components)
                result['network_expression_snapshot_id']=w.store.save('marker-network-expression-readback',after)
                _require_ports_only(result['network_expression_review'])
            if {c['PrimitiveId']:identity(c) for c in components}!={c['PrimitiveId']:identity(c) for c in saved['components']}:raise ValueError('Marker cleanup changed component identity')
            result['source_defaults']=_verify_marker_source(effective,after['source'],saved['components'],components,selected)
            from .local_cleanup_workflows import _anchors
            observed=await _anchors(w,p)
            if observed.keys()!=saved['anchors'].keys():raise ValueError('Component set changed')
            for key,pins in observed.items():
                old=deepcopy(saved['anchors'][key]);pins=deepcopy(pins)
                move=next((m for m in saved['geometry'].get('anchor_moves',[]) if m['primitive_id']==key),None)
                if move:
                    for pin in old:pin['X']+=move['dx'];pin['Y']+=move['dy']
                if key in saved['primitive_ids']:
                    for pin in old+pins:pin.pop('Rotation',None)
                if _pin_signature(old)!=_pin_signature(pins):raise ValueError('Electrical pin anchor or identity changed')
            if connectivity_mode=='native_netlist' and connectivity_signature(await w.netlist(p))!=saved['connectivity']:raise ValueError('Manufacturing connectivity changed')
            return after
        verified=await verify()
        result['save_attempted']=True;w.store.operation_receipt(receipt,result)
        result['save_scope_proof']=await save_prepared_schematic(w,p,save_scope_proof,verified['fingerprint'])
        after=await verify();review=await w.visual_review({**p,'primitive_ids':[],'max_objects':1000})
        result.update(state='completed' if review['state']=='clear' else 'needs_review',fingerprint=after['fingerprint'],current_state_verified=True,visual_review=review,
                      verification={'complete_native_source':True,'component_identity':True,'electrical_anchors':True,
                                    'connectivity_preserved':True,'connectivity_proof':connectivity_mode,
                                    'manufacturing_connectivity':connectivity_mode=='native_netlist'},persistence='Saved and read back; close/reopen still required')
    except BaseException as error:
        result.update(state='partial',error=str(error),current_state_verified=False)
        w.store.operation_receipt(receipt,result)
        if isinstance(error,JobCancelled) or not isinstance(error,Exception):raise
    w.store.operation_receipt(receipt,result)
    return {**result,'artifact_id':w.store.save('marker-cleanup-result',result)}

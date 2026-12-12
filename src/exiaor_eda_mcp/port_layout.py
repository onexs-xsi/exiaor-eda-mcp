"""Anchor-preserving net-port layout from measured geometry, with a reviewable plan."""
from copy import deepcopy
import math
from . import visual
from .transform_workflows import identity, TransformWorkflows

SIDES = {'right': (1,0), 'up': (0,1), 'left': (-1,0), 'down': (0,-1)}
ALIGN_MODES = {name:i+1 for i,name in enumerate(('LEFT_TOP','LEFT_MIDDLE','LEFT_BOTTOM','CENTER_TOP','CENTER','CENTER_BOTTOM','RIGHT_TOP','RIGHT_MIDDLE','RIGHT_BOTTOM'))}
SOURCE_ALIGN_MODES = {**ALIGN_MODES, 'CENTER_MIDDLE': ALIGN_MODES['CENTER']}
EMPTY_PORT_FIELDS = ('Designator','UniqueId','Manufacturer','ManufacturerId','Supplier','SupplierId')
EMPTY_PORT_KEYS = ('Designator','Unique ID','Manufacturer','Manufacturer Part','Supplier','Supplier Part')


def port_identity(component):
    result=identity(component)
    if component.get('ComponentType')=='netport':
        for field in EMPTY_PORT_FIELDS:
            if result.get(field) in (None,''):result[field]=''
    return result


def name_patch(xy, original, source):
    result={**xy,'rotation':original['Rotation']}
    # V3's runtime getter enum may differ from the public modify enum. Native
    # source alignment names are stable; map those to the documented API enum.
    if source.get('align') in SOURCE_ALIGN_MODES:result['alignMode']=SOURCE_ALIGN_MODES[source['align']]
    return result


def verify_source(saved, after, *, netlist_verified=False):
    from .source_verify import effective_component_values
    plan={**saved,'details':deepcopy(saved['details']),'source':deepcopy(saved['source'])}
    removed=[];normalized=[]
    observed={(r['properties'].get('parentId'),r['properties'].get('key')):r['properties']
              for r in after['records'] if r['type']=='ATTR'}
    right={(r['type'],r.get('id')) for r in after['records']}
    lines=[r['properties'] for r in saved['source']['records'] if r['type']=='LINE']
    for r in saved['source']['records']:
        if not netlist_verified or r['type']!='ATTR' or (r['type'],r.get('id')) in right:continue
        a=r['properties']
        if a.get('key')!='NET' or a.get('keyVisible') is not False or a.get('valueVisible') is not False:continue
        # V4 commits clear duplicate hidden NET records on wire groups touching
        # a changed marker, including an anchor inside a merged segment. Require
        # that exact same-net anchor and whole-project netlist equality; every
        # LINE geometry and visible label remains strict.
        segments=[l for l in lines if l.get('lineGroup')==a.get('parentId')]
        from shapely.geometry import LineString,Point
        matched=any(a.get('value')==saved['details'][c['primitive_id']]['runtime'].get('Net') and
                    any(LineString([[l['startX'],-l['startY']],[l['endX'],-l['endY']]]).distance(Point(c['anchor']))<1e-6 for l in segments)
                    for c in saved.get('changes',[]))
        if matched:removed.append({'primitive_id':r['id'],'parent_id':a['parentId'],'key':'NET','native_removed_redundant_hidden_net':True})
    removed_ids={r['primitive_id'] for r in removed}
    plan['source']['records']=[r for r in plan['source']['records'] if not(r['type']=='ATTR' and r.get('id') in removed_ids)]
    affected_owners={r['parent_id'] for r in removed}
    after_ids={r.get('id'):r for r in after['records']}
    for record in plan['source']['records']:
        prop=record['properties'];actual=after_ids.get(record.get('id'),{}).get('properties',{})
        changed={k for k in prop.keys()|actual.keys() if prop.get(k)!=actual.get(k)}
        removed_before=sum(1 for original in saved['source']['records']
            if original.get('id') in removed_ids and original['properties'].get('parentId')==prop.get('parentId')
            and isinstance(original['properties'].get('zIndex'),(int,float))
            and isinstance(prop.get('zIndex'),(int,float))
            and original['properties']['zIndex']<prop['zIndex'])
        if (record['type']=='ATTR' and prop.get('key')=='NET' and prop.get('parentId') in affected_owners
                and prop.get('keyVisible') is False and changed=={'zIndex'}
                and removed_before and actual.get('zIndex')==prop.get('zIndex')-removed_before):
            # Removing a duplicate hidden name reindexes the remaining hidden
            # sibling. Geometry, text, visibility and net remain byte-for-byte.
            prop['zIndex']=actual.get('zIndex')
            normalized.append({'primitive_id':record['id'],'key':'NET',
                               'native_sibling_reindex_after_hidden_removal':True})
    old_ids={r.get('id') for r in plan['source']['records']}
    for record in after['records']:
        prop=record['properties'];detail=plan['details'].get(prop.get('parentId'),{})
        native=next((a for a in detail.get('attributes',[]) if a.get('PrimitiveId')==record.get('id')),None)
        if (record['type']=='ATTR' and record.get('id') not in old_ids
                and detail.get('runtime',{}).get('ComponentType')=='netport'
                and prop.get('key')=='Relevance' and prop.get('value')==''
                and prop.get('keyVisible') in (None,False) and prop.get('valueVisible') in (None,False)
                and native and native.get('Key')=='Relevance' and native.get('Value')==''
                and native.get('KeyVisible') is False):
            # The public getter already exposed this exact virtual attribute ID.
            # Committing a marker serializes it, including harmless positions
            # of an empty hidden value. It is not a new relationship/reference.
            plan['source']['records'].append(deepcopy(record))
            normalized.append({'primitive_id':record['id'],'key':'Relevance',
                               'native_inherited_empty_attribute':True})
    for key,detail in plan['details'].items():
        # V4 getters and source commits represent absent marker metadata as
        # either null or empty. Match the observed representation only for six
        # originally-empty fields, preserving every nonempty identity.
        port=detail['runtime'].get('ComponentType')=='netport'
        if port:
            for attribute in detail['attributes']:
                actual=observed.get((key,attribute.get('Key')), {})
                if (attribute.get('Key') in EMPTY_PORT_KEYS and attribute.get('Value') in (None,'')
                        and actual.get('value') in (None,'')):
                    attribute['Value']=actual.get('value')
            for record in plan['source']['records']:
                prop=record['properties'];actual=observed.get((key,prop.get('key')), {})
                if (record['type']=='ATTR' and prop.get('parentId')==key and prop.get('key') in EMPTY_PORT_KEYS
                        and prop.get('value') in (None,'') and actual.get('value') in (None,'')
                        and prop.get('value')!=actual.get('value')):
                    normalized.append({'primitive_id':record['id'],'key':prop['key'],
                                       'native_empty_marker_representation':True})
                    prop['value']=actual.get('value')
        known={a['Key'] for a in detail['attributes']}
        # Native marker commits materialize hidden BOM/manufacturer fields that
        # getAll(parent) omits. Accept only the captured effective runtime values.
        for name,value in effective_component_values(detail['runtime']).items():
            actual=observed.get((key,name),{})
            if port and name in EMPTY_PORT_KEYS and value in (None,'') and actual.get('value') in (None,''):
                value=actual.get('value')
            if name not in known:
                detail['attributes'].append({'PrimitiveId':f'{key}:effective:{name}','Key':name,'Value':value})
    return TransformWorkflows._verify_transform_source(plan,after)+removed+normalized


def rotate(point, anchor, angle):
    a = math.radians(angle); x,y = point[0]-anchor[0], point[1]-anchor[1]
    return [round(anchor[0]+x*math.cos(a)-y*math.sin(a),6), round(anchor[1]+x*math.sin(a)+y*math.cos(a),6)]


def axis(vector):
    x,y=vector
    if abs(x)<1e-6 and abs(y)>1e-6:return (0,1 if y>0 else -1)
    if abs(y)<1e-6 and abs(x)>1e-6:return (1 if x>0 else -1,0)
    raise ValueError('Port needs measured orthogonal geometry')


def plan_geometry(scene, details, selected=None, body_sides=None, gap=5):
    if isinstance(gap,bool) or not isinstance(gap,(float,int)) or not math.isfinite(gap) or not 2 <= gap <= 10:
        raise ValueError('Name gap must be 2..10 drawing units')
    objects=deepcopy(scene['objects']); by_id={o['id']:o for o in objects}
    sides=body_sides or {}; chosen=list(details) if selected is None else selected
    if not chosen or len(chosen)>200 or len(set(chosen))!=len(chosen) or set(chosen)-details.keys():
        raise ValueError('Select 1..200 distinct measured net ports')
    if set(sides)-set(chosen) or any(v not in SIDES for v in sides.values()):raise ValueError('Body side overrides must select left/right/up/down for selected ports')
    changes=[];unresolved=[]
    for key in chosen:
        original=details[key]['runtime'];body=by_id.get(key)
        pins=[o for o in objects if o['kind']=='pin' and o.get('parent_id')==key]
        names=[o for o in objects if o.get('port_name') and o.get('parent_id')==key]
        try:
            if not body or body.get('locked') or len(pins)!=1 or len(names)!=1 or names[0].get('locked'):
                raise ValueError('Need unlocked body, one measured pin and one visible Name')
            pin=pins[0];name=names[0];anchor=pin['points'][0];b=body['bbox']
            direction=axis(((b['minX']+b['maxX'])/2-anchor[0],(b['minY']+b['maxY'])/2-anchor[1]))
            incoming=set()
            for wire in objects:
                if wire['kind']!='wire':continue
                for a,z in zip(wire['points'],wire['points'][1:]):
                    for start,end in [(a,z),(z,a)]:
                        if math.dist(start,anchor)<1e-5:
                            incoming.add(axis((start[0]-end[0],start[1]-end[1])))
            preferred=next(iter(incoming)) if len(incoming)==1 else direction
            directions=[SIDES[sides[key]]] if key in sides else [preferred,*[d for d in SIDES.values() if d!=preferred]]
            nb=name['bbox'];w=nb['maxX']-nb['minX'];h=nb['maxY']-nb['minY']
            affected={body['id'],pin['id'],name['id']}
            from shapely.geometry import Point
            neighborhood=[o for o in objects if o['id'] not in affected and visual.shape(o).distance(Point(anchor))<max(w,h)+80]
            picked=None
            for wanted in directions:
                angle=round(math.degrees(math.atan2(wanted[1],wanted[0])-math.atan2(direction[1],direction[0])))%360
                origin=rotate([original['X'],original['Y']],anchor,angle)
                pose={'x':origin[0],'y':origin[1],'rotation':(original['Rotation']+angle)%360}
                corners=[rotate([x,y],anchor,angle) for x in [b['minX'],b['maxX']] for y in [b['minY'],b['maxY']]]
                newbox={'minX':min(p[0] for p in corners),'maxX':max(p[0] for p in corners),'minY':min(p[1] for p in corners),'maxY':max(p[1] for p in corners)}
                newbody={**body,'bbox':newbox};newpin={**pin,'points':[rotate(p,anchor,angle) for p in pin['points']]}
                if wanted[0]:
                    tx=newbox['maxX']+gap if wanted[0]>0 else newbox['minX']-gap-w;ty=anchor[1]-h/2
                else:
                    tx=anchor[0]-w/2;ty=newbox['maxY']+gap if wanted[1]>0 else newbox['minY']-gap-h
                # Bounded local name alternatives keep the label attached while
                # allowing nearby wires, rather than imposing a page template.
                shifts=[(0,0)]  # A name must never evade an obstacle by losing its centerline.
                for dx,dy in shifts:
                    label=visual.shift(name,tx+dx-nb['minX'],ty+dy-nb['minY'])
                    collisions=visual.conflicts([newbody,newpin,label,*neighborhood])
                    if not any(c['a'] in affected or c['b'] in affected for c in collisions):
                        picked=(angle,pose,newbody,newpin,label);break
                if picked:break
            if picked is None:raise ValueError('No clear body/name placement at this anchor; coordinated layout required')
            angle,pose,newbody,newpin,label=picked
            if angle or math.dist([name['x'],name['y']],[label['x'],label['y']])>1e-6:
                changes.append({'primitive_id':key,'pose':pose,'rotate':bool(angle),'anchor':anchor,
                                'name_id':name['id'],'name_xy':{'x':label['x'],'y':label['y']}})
            body.update(newbody);pin.update(newpin);name.update(label)
        except ValueError as e:unresolved.append({'primitive_id':key,'reason':str(e)})
    return {'changes':changes,'unresolved':unresolved,'objects':objects,'remaining_conflicts':visual.conflicts(objects)}


async def plan(wf,p):
    from .updates import version
    if version(wf.service.extensions[p['session']].get('version','0.0.0'))<(0,1,62):raise ValueError('Port geometry requires EDA runtime 0.1.62 or newer')
    await wf.check_target(p)
    before=await wf.capture(p);scene=await wf.visual_scene({**p,'max_objects':1000,'primitive_ids':[]})
    if scene['fingerprint']!=before['fingerprint']:raise ValueError('Document changed during port planning')
    components=await wf.api(p,'sch_PrimitiveComponent.getAll')
    ports={c['PrimitiveId']:c for c in components if c.get('ComponentType')=='netport'}
    chosen=p.get('primitive_ids') or list(ports)
    if set(chosen)-ports.keys():raise ValueError('Only existing net ports may be selected')
    details={}
    for key in chosen:
        details[key]={'runtime':ports[key],'pins':await wf.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[key]),
                      'attributes':await wf.api(p,'sch_PrimitiveAttribute.getAll',[key])}
    geometry=plan_geometry(scene,details,chosen,p.get('body_sides'),p.get('gap',5))
    if (await wf.capture(p))['fingerprint']!=before['fingerprint']:raise ValueError('Document changed during port planning')
    after_scene={**scene,'objects':geometry['objects'],'conflicts':geometry['remaining_conflicts']}
    # Incomplete measurement is visible and cannot be called a layout pass.
    baseline={(c['a'],c['b'],c['type']) for c in scene['conflicts']}
    introduced=[c for c in geometry['remaining_conflicts'] if (c['a'],c['b'],c['type']) not in baseline]
    data={**geometry,'document':before['document'],'fingerprint':before['fingerprint'],'source':before,
          'details':details,'netlist':await wf.netlist(p),'warnings':scene['warnings'],'introduced_conflicts':introduced}
    if (await wf.capture(p))['fingerprint']!=before['fingerprint']:raise ValueError('Document changed during netlist capture')
    key=wf.store.save('netport-layout-plan',data)
    return {'state':'blocked' if geometry['unresolved'] or introduced else 'planned','plan_id':key,
            'change_count':len(geometry['changes']),'changes':geometry['changes'],'unresolved':geometry['unresolved'],
            'introduced_conflicts':introduced,'warnings':scene['warnings'],'visual_review':wf.save_visual(after_scene),
            'scope':'Preserve pin anchors, direction/net identity and wires; measured body orientation and Name placement only'}


async def apply(wf,p):
    from .updates import version
    if version(wf.service.extensions[p['session']].get('version','0.0.0'))<(0,1,62):raise ValueError('Port geometry requires EDA runtime 0.1.62 or newer')
    await wf.check_target(p);saved=wf.store.get(p['plan_id']);before=await wf.capture(p)
    if before['document']!=saved['document'] or before['fingerprint']!=saved['fingerprint']:raise ValueError('Port layout plan is stale or belongs to another document')
    if saved['unresolved'] or saved['introduced_conflicts']:raise ValueError('Resolve ambiguous ports/new collisions before applying')
    # Unknown graphic coverage is kept as a limitation, never hidden. Applying
    # selected ports still verifies their exact geometry and all electrical nets.
    receipt_id='netport-layout:'+p['plan_id']
    prior=wf.store.operation_receipt(receipt_id)
    if prior:return prior
    result={'state':'applying','plan_id':p['plan_id'],**await wf.backup(p),'steps':[]}
    wf.store.operation_receipt(receipt_id,result)
    try:
        for change in saved['changes']:
            key=change['primitive_id'];original=saved['details'][key]['runtime']
            original_name=next(a for a in saved['details'][key]['attributes'] if a['PrimitiveId']==change['name_id'])
            source_name=next((r['properties'] for r in saved['source']['records'] if r.get('id')==change['name_id']),{})
            name_style=name_patch(change['name_xy'],original_name,source_name)
            for path,args in ([('netport.geometry',[key,change['pose']])] if change['rotate'] else [])+[
                    ('sch_PrimitiveAttribute.modify',[change['name_id'],name_style])]:
                step={'path':path,'args':args,'state':'attempting'};result['steps'].append(step);wf.store.operation_receipt(receipt_id,result)
                if path=='netport.geometry':
                    await wf.service.call(p['session'],path,{'document_id':p['document_id'],'project_id':p['project_id'],'primitive_id':key,'pose':change['pose']})
                else:await wf.api(p,path,args)
                step['state']='returned';wf.store.operation_receipt(receipt_id,result)
            current=await wf.api(p,'sch_PrimitiveComponent.get',[key])
            if port_identity(current)!=port_identity(original):raise ValueError('Port identity changed')
            for field,native in [('x','X'),('y','Y'),('rotation','Rotation')]:
                delta=current[native]-change['pose'][field]
                if field=='rotation':delta=(delta+180)%360-180
                if abs(delta)>1e-5:raise ValueError('Port pose differs from plan')
            pins=await wf.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[key])
            oldpins=saved['details'][key]['pins']
            if len(pins)!=1 or len(oldpins)!=1 or math.dist([pins[0]['X'],pins[0]['Y']],change['anchor'])>1e-5:raise ValueError('Port electrical anchor moved')
            for field in ('PinNumber','PinName','NoConnected','PinShape','PinLength','pinType'):
                if pins[0].get(field)!=oldpins[0].get(field):raise ValueError('Port pin identity changed')
            name=await wf.api(p,'sch_PrimitiveAttribute.get',[change['name_id']])
            if any(name.get(f)!=original_name.get(f) for f in ('Rotation','AlignMode','FontSize','Value','ValueVisible','KeyVisible')):raise ValueError('Port Name style or content changed')
            if math.dist([name['X'],name['Y']],[change['name_xy']['x'],change['name_xy']['y']])>1e-5:raise ValueError('Port Name position differs from plan')
        if await wf.api(p,'sch_Document.save') is not True:raise ValueError('Save not confirmed')
        after=await wf.capture(p)
        if await wf.netlist(p)!=saved['netlist']:raise ValueError('Native project netlist changed')
        result['native_source_effects']=verify_source(saved,after,netlist_verified=True)
        review=await wf.visual_review({**p,'max_objects':1000})
        result.update(state='applied',fingerprint=after['fingerprint'],visual_review=review,
                      verification='Saved/read back; pin anchors, pin identity, netlist and bounded source changes verified',
                      persistence='Close/reopen not performed')
    except Exception as e:result.update(state='partial',error=str(e))
    wf.store.operation_receipt(receipt_id,result)
    return {**result,'artifact_id':wf.store.save('netport-layout-result',result)}

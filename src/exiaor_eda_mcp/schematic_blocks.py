"""Bounded functional-block relaxation for already wired schematic parts."""
from copy import deepcopy
from collections import defaultdict
import asyncio
import math

from . import visual
from .connected_workflows import build_connected_geometry, connected_plan
from .circuit_workflows import local_layout_hints


def projected_scene(scene, geometry):
    moves={m['primitive_id']:m['delta'] for m in geometry['changes']}
    wires={w['primitive_id']:w for w in geometry['wires']};objects=[]
    for original in scene['objects']:
        if original['kind']=='wire' and original['id'].split(':')[0] in wires:continue
        obj=deepcopy(original);delta=moves.get(obj['id'],moves.get(obj.get('parent_id')))
        if delta:
            dx,dy=delta
            if 'bbox' in obj:
                for k in ('minX','maxX'):obj['bbox'][k]+=dx
                for k in ('minY','maxY'):obj['bbox'][k]+=dy
            if 'x' in obj:obj['x']+=dx;obj['y']+=dy
            if 'points' in obj:obj['points']=[[x+dx,y+dy] for x,y in obj['points']]
        objects.append(obj)
    for wire in wires.values():
        for i,(x1,y1,x2,y2) in enumerate(wire['line']):
            objects.append({'id':wire['primitive_id']+':planned:'+str(i),'kind':'wire','points':[[x1,y1],[x2,y2]]})
    return {**scene,'objects':objects,'conflicts':visual.conflicts(objects)}


def optimize_blocks(snapshot, scene, components, pins, blocks, *, step=20, passes=2, max_evaluations=24):
    if not isinstance(blocks,list) or not 1<=len(blocks)<=4:raise ValueError('Declare 1..4 functional blocks')
    if isinstance(step,bool) or not isinstance(step,(int,float)) or not math.isfinite(step) or not 5<=step<=100:raise ValueError('Block step must be 5..100 units')
    if type(passes)!=int or not 1<=passes<=5 or type(max_evaluations)!=int or not 1<=max_evaluations<=100:raise ValueError('Invalid bounded block search budget')
    by_ref={c.get('Designator'):key for key,c in components.items() if c.get('ComponentType')=='part'}
    refs=[]
    for block in blocks:
        if not isinstance(block,dict) or set(block)!={'id','anchor','members'} or not isinstance(block['members'],list):raise ValueError('Blocks require id, anchor and members')
        group=[block['anchor'],*block['members']]
        if not group or len(group)!=len(set(group)) or any(ref not in by_ref for ref in group):raise ValueError('Block references must identify distinct existing ordinary parts')
        refs.extend(group)
    if len(refs)!=len(set(refs)) or not 1<=len(refs)<=20:raise ValueError('Blocks must be disjoint and contain at most 20 parts')
    netlist=snapshot['project_netlist']['components'];original={by_ref[ref]:components[by_ref[ref]] for ref in refs}
    body={o['id']:o['bbox'] for o in scene['objects'] if o['kind']=='body'}
    def evaluate(geometry, preview):
        positions={m['primitive_id']:m['delta'] for m in geometry['changes']};parts={}
        for ref in refs:
            key=by_ref[ref];c=components[key];dx,dy=positions.get(key,(0,0));mapped=netlist[c['UniqueId']]['pinInfoMap']
            parts[ref]={'bbox':{k:v+(dx if k.endswith('X') else dy) for k,v in body[key].items()},
                        'pins':[{**p,'X':p['X']+dx,'Y':p['Y']+dy} for p in pins[key]],
                        'intent':{str(n):p.get('net') for n,p in mapped.items()}}
        hints=local_layout_hints(parts,{'mode':'local_first','blocks':blocks,'boundary_nets':[]})
        length=sum(math.dist(*o['points']) for o in preview['objects'] if o['kind']=='wire')
        directions=defaultdict(list)
        for obj in preview['objects']:
            if obj['kind']!='wire':continue
            a,b=obj['points'];axis=a[0]==b[0]
            for point in (a,b):directions[(obj['id'].split(':')[0],tuple(point))].append(axis)
        bends=sum(len(axes)==2 and axes[0]!=axes[1] for axes in directions.values())
        displacement=sum(dx*dx+dy*dy for dx,dy in positions.values())
        cost=length+15*bends+.02*displacement+10*sum(h.get('offset',0) for h in hints)+10000*len(preview['conflicts'])
        return {'cost':round(cost,3),'wire_length':round(length,3),'bends':bends,'conflicts':len(preview['conflicts']),'alignment_hints':hints,'displacement_squared':displacement}
    def defect(c):return (tuple(sorted((c['a'].split(':')[0],c['b'].split(':')[0]))),c['type'])
    baseline_defects={defect(c) for c in scene['conflicts']}
    empty={'changes':[],'wires':[]};best_geometry=empty;best_scene=scene;baseline=evaluate(empty,scene);best=baseline;used=0;rejected=[]
    # Anchors participate in every pass; there is no wired-part fixed list.
    for _ in range(passes):
        improved=False
        for ref in refs:
            key=by_ref[ref];current={m['primitive_id']:m['after'] for m in best_geometry['changes']}
            start=current.get(key,{'x':original[key]['X'],'y':original[key]['Y']})
            for dx,dy in [(0,step),(0,-step),(-step,0),(step,0)]:
                if used>=max_evaluations:break
                used+=1;candidate={**current,key:{'x':start['x']+dx,'y':start['y']+dy}}
                changes=[{'primitive_id':k,**v} for k,v in candidate.items() if (v['x'],v['y'])!=(original[k]['X'],original[k]['Y'])]
                if not changes:continue
                try:
                    geometry=build_connected_geometry(snapshot,components,pins,changes,routing='chains')
                    preview=projected_scene(scene,geometry);metrics=evaluate(geometry,preview)
                    # All candidates go through the same full visual contract.
                    if any(defect(c) not in baseline_defects for c in preview['conflicts']):continue
                    if metrics['cost']<best['cost']-1e-6:
                        best_geometry,best_scene,best=geometry,preview,metrics;improved=True
                except ValueError as error:rejected.append({'ref':ref,'reason':str(error)})
            if used>=max_evaluations:break
        if not improved or used>=max_evaluations:break
    return {'geometry':best_geometry,'scene':best_scene,'before':baseline,'after':best,'evaluations':used,'rejected':rejected,
            'blocks':blocks,'scope':'Bounded translations of declared existing parts; fixed electrical junctions, no new components or rotation'}


async def block_plan(w,p):
    await w.check_target(p)
    snapshot=await w.semantic_snapshot({**p,'kind':'sch','semantic':True,'include_pins':True})
    scene=await w.visual_scene({**p,'primitive_ids':[],'max_objects':1000})
    if scene['warnings'] or scene['fingerprint']!=snapshot['fingerprint']:raise ValueError('Block planning needs complete stable geometry')
    components={c['PrimitiveId']:c for c in snapshot['components_runtime']}
    pins={key:value for key,value in zip(components,await w.api_reads(p,[('sch_PrimitiveComponent.getAllPinsByPrimitiveId',[key]) for key in components]),strict=True)}
    result=await asyncio.to_thread(optimize_blocks,snapshot,scene,components,pins,p['blocks'],step=p.get('step',20),passes=p.get('passes',2),max_evaluations=p.get('max_evaluations',24))
    if (await w.capture(p))['fingerprint']!=snapshot['fingerprint']:raise ValueError('Document changed during block optimization')
    geometry=result.pop('geometry');preview=w.save_visual(result.pop('scene'))
    if not geometry['changes']:return {'state':'no_improvement',**result,'preview':preview}
    plan=await connected_plan(w,{**p,'changes':[{'primitive_id':m['primitive_id'],**m['after']} for m in geometry['changes']],'routing':'chains'})
    return {**plan,**result,'preview':preview,'apply_tool':'schematic_connected_apply'}

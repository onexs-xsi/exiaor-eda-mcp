"""Explicitly scoped text/port cleanup with a physical font floor and evidence."""
import asyncio
from copy import deepcopy
import math

from . import visual
from .connected_workflows import _pin_signature, _rows, ensure_save_scope
from .jobs import JobCancelled
from .native_workflows import connectivity_signature
from .schematic_fonts import font_units, check_font_readback
from .source_verify import materialization_overrides


def _selection(value):
    if not isinstance(value,list) or not 1 <= len(value) <= 200 or any(not isinstance(key,str) or not key or len(key)>128 for key in value) or len(set(value))!=len(value):
        raise ValueError('Local cleanup requires 1..200 explicit, distinct primitive_ids')
    return value


async def _anchors(w,p):
    components=await w.api(p,'sch_PrimitiveComponent.getAll')
    if not isinstance(components,list) or len(components)>1000:raise ValueError('Local cleanup supports at most 1000 measured page components')
    pins=await w.api_reads(p,[('sch_PrimitiveComponent.getAllPinsByPrimitiveId',[c['PrimitiveId']]) for c in components])
    if len(pins)!=len(components):raise ValueError('Complete native pin coverage is required')
    return {c['PrimitiveId']:values for c,values in zip(components,pins,strict=True)}


class _ScopedPortSave:
    """Keep the reused port workflow's internal Save All under the same guard."""
    def __init__(self,w,tab_id):self.w=w;self.tab_id=tab_id
    def __getattr__(self,name):return getattr(self.w,name)
    async def api(self,p,path,args=None):
        if path=='sch_Document.save':await ensure_save_scope(self.w,p,self.tab_id)
        return await self.w.api(p,path,args)


async def local_cleanup_plan(w,p):
    """Explicit ATTR/TEXT/component targets; mode text (default) or ports."""
    chosen=_selection(p.get('primitive_ids'));mode=p.get('mode','text')
    if mode=='markers':
        from .marker_layout import plan
        return await plan(w,p)
    if p.get('network_expression', 'preserve') != 'preserve':
        raise ValueError('Non-preserve network_expression requires markers mode')
    if p.get('body_sides') and mode!='ports':raise ValueError('body_sides requires markers or ports mode; labels mode cannot rotate bodies')
    if p.get('anchor_moves'):raise ValueError('anchor_moves requires markers mode')
    if mode not in ('text','ports','labels'):raise ValueError('Cleanup mode must be text, ports or labels')
    floor=font_units(p.get('font_size'))
    await w.check_target(p)
    before=await w.capture(p)
    if before.get('kind') not in ('sch','schematic'):raise ValueError('Local cleanup requires a schematic page')
    if p.get('expected_fingerprint') and before['fingerprint']!=p['expected_fingerprint']:raise ValueError('Local cleanup source fingerprint is stale')
    source={r.get('id'):r for r in before['records']}
    if set(chosen)-source.keys():raise ValueError('Cleanup target is absent from the current page')
    if any(source[key]['type'] not in ('ATTR','TEXT','COMPONENT') for key in chosen):raise ValueError('Select explicit text/attribute/component primitives')
    scene=await w.visual_scene({**p,'primitive_ids':[],'max_objects':1000})
    if scene['fingerprint']!=before['fingerprint'] or scene['warnings']:raise ValueError('Local cleanup needs complete, stable measured geometry')
    objects=deepcopy(scene['objects']);targets=[];attrs={};font_changes={}
    for obj in objects:
        if obj['kind']!='text' or not (obj['id'] in chosen or obj.get('parent_id') in chosen):continue
        if mode=='labels':
            parent=next((o for o in objects if o['id']==obj.get('parent_id')), {})
            if not obj.get('net_label') and not (obj.get('attribute_key')=='Name' and parent.get('component_type') in ('netport','netflag')):continue
        key=obj['id'];row=source.get(key)
        if not row or row['type'] not in ('ATTR','TEXT'):raise ValueError('Selected text lacks supported source identity')
        props=row['properties']
        if obj.get('locked') or props.get('locked') or source.get(props.get('parentId'),{}).get('properties',{}).get('locked'):raise ValueError('Selected text or parent is locked')
        targets.append(key)
        if row['type']=='ATTR':
            runtime=await w.api(p,'sch_PrimitiveAttribute.get',[key])
            if not isinstance(runtime,dict) or runtime.get('PrimitiveId')!=key:raise ValueError('Selected attribute readback is unavailable')
            attrs[key]=runtime
            size=runtime.get('FontSize')
            if isinstance(size,bool) or not isinstance(size,(float,int)) or not math.isfinite(size) or size<=0:raise ValueError('Selected text has no measured effective font size')
            old=size
        else:
            old=props.get('fontSize')
            if isinstance(old,bool) or not isinstance(old,(float,int)) or not math.isfinite(old) or old<=0:raise ValueError('Selected TEXT has no measured source font size')
            # Free TEXT uses the existing transactional TEXT source workflow.
            if isinstance(props.get('x'),(int,float)) and isinstance(props.get('y'),(int,float)):
                obj.update(x=props['x'],y=-props['y'],movable=True)
        wanted=max(old,floor)
        if wanted>old+1e-9:
            font_changes[key]={'fontSize':wanted}
            ratio=wanted/old;b=obj['bbox'];x=obj.get('x',b['minX']);y=obj.get('y',b['minY'])
            # Scale the measured text envelope around its native text anchor.
            obj['bbox']={f:(x if f.endswith('X') else y)+(v-(x if f.endswith('X') else y))*ratio for f,v in b.items()}
    if not targets:raise ValueError('Explicit cleanup scope contains no visible supported text')
    covered={key for obj in objects if obj['id'] in targets for key in (obj['id'],obj.get('parent_id'))}
    if set(chosen)-covered:raise ValueError('Every requested target must resolve to visible supported text')
    port_id=None;port_summary=None;unresolved=[]
    if mode=='ports':
        from .port_layout import plan_geometry
        from .updates import version
        if version(w.service.extensions[p['session']].get('version','0'))<(0,1,62):raise ValueError('Port cleanup requires runtime 0.1.62 or newer')
        components=await w.api(p,'sch_PrimitiveComponent.getAll');ports={c['PrimitiveId']:c for c in components if c.get('ComponentType')=='netport'}
        if set(chosen)-ports.keys():raise ValueError('Ports mode requires explicit net-port component IDs')
        details={key:{'runtime':ports[key],'pins':await w.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[key]),'attributes':await w.api(p,'sch_PrimitiveAttribute.getAll',[key])} for key in chosen}
        geometry=plan_geometry({**scene,'objects':objects},details,chosen,p.get('body_sides'),p.get('gap',5))
        baseline={(c['a'],c['b'],c['type']) for c in scene['conflicts']}
        introduced=[c for c in geometry['remaining_conflicts'] if (c['a'],c['b'],c['type']) not in baseline]
        port_saved={**geometry,'document':before['document'],'fingerprint':before['fingerprint'],'source':before,'details':details,'netlist':await w.netlist(p),'warnings':[],'introduced_conflicts':introduced}
        port_id=w.store.save('netport-layout-plan',port_saved);unresolved=geometry['unresolved']+introduced
        port_summary=geometry['changes']
        position_changes={}
    elif mode=='labels':
        from .label_layout import plan_network_labels
        geometry=await asyncio.to_thread(plan_network_labels,{**scene,'objects':objects},targets,
            gap=p.get('gap',5),grid=p.get('grid',5),max_shift=p.get('max_shift',100),clearance=p.get('clearance',2))
        unresolved=geometry['unresolved']+geometry['introduced_conflicts']
        position_changes={c['primitive_id']:c['after'] for c in geometry['changes']}
    else:
        geometry=await asyncio.to_thread(visual.text_plan,{**scene,'objects':objects},targets,p.get('clearance',2),p.get('grid',5),p.get('max_shift',100))
        unresolved=geometry['unresolved']
        position_changes={c['primitive_id']:c['after'] for c in geometry['changes']}
    changes=[{'primitive_id':key,'type':source[key]['type'],'after':{**position_changes.get(key,{}),**font_changes.get(key,{})}}
             for key in targets if key in position_changes or key in font_changes]
    anchors=await _anchors(w,p);netlist=await w.netlist(p)
    if (await w.capture(p))['fingerprint']!=before['fingerprint']:raise ValueError('Document changed during local cleanup planning')
    data={'workflow':'local-cleanup','mode':mode,'document':before['document'],'fingerprint':before['fingerprint'],'source':before,'target_ids':targets,'primitive_ids':chosen,
          'changes':changes,'attributes':attrs,'anchors':anchors,'connectivity':connectivity_signature(netlist),'unresolved':unresolved,'port_plan_id':port_id,'port_changes':port_summary}
    key=w.store.save('local-cleanup-plan',data)
    preview=w.save_visual({**scene,'objects':geometry['objects'],'conflicts':geometry['remaining_conflicts']})
    return {'state':'blocked' if mode in ('ports','labels') and unresolved else 'planned','plan_id':key,'fingerprint':before['fingerprint'],'mode':mode,'target_ids':targets,'changes':changes,
            'port_changes':port_summary,'unresolved':unresolved,'preview':preview,'font_minimum_inches':floor/100,
            'scope':'Only explicit visible text/port targets; text content, identities, wires and electrical anchors remain unchanged'}


def _verify_source(w,saved,after):
    # The delegated port workflow already verifies its pose/name changes. Use
    # that verified source as the exact baseline for subsequent font-only edits.
    expected=_rows(saved.get('port_applied_source',saved['source']));actual=_rows(after)
    for change in saved['changes']:
        props=expected[(change['type'],change['primitive_id'])]
        for field,value in change['after'].items():
            if field=='alignMode':
                from .port_layout import ALIGN_MODES
                props['align']='CENTER_MIDDLE' if value==5 else next(name for name,number in ALIGN_MODES.items() if number==value)
            else:props[field]=-value if field=='y' else value
    effects=materialization_overrides(expected,actual,{},saved['attributes'])
    return {'source_changes_bounded':True,'materialized_defaults':len(effects)}


async def local_cleanup_apply(w,p):
    await w.check_target(p);saved=w.store.get(p['plan_id'])
    if saved.get('workflow')=='marker-cleanup':
        from .marker_layout import apply
        return await apply(w,p,saved)
    if saved.get('workflow')!='local-cleanup' or saved['document'].get('id')!=p['document_id'] or saved['document'].get('project_id')!=p['project_id']:
        raise ValueError('Cleanup plan belongs to another workflow/document/project')
    receipt='local-cleanup:'+p['plan_id'];prior=w.store.operation_receipt(receipt)
    if prior:return {**prior,'replayed':False,'current_state_verified':False}
    before=await w.capture(p)
    if before['fingerprint']!=saved['fingerprint']:raise ValueError('Local cleanup plan is stale')
    if saved['mode'] in ('ports','labels') and saved['unresolved']:raise ValueError('Resolve blocked network label/port geometry before applying cleanup')
    if connectivity_signature(await w.netlist(p))!=saved['connectivity']:raise ValueError('Project connectivity changed since cleanup planning')
    await ensure_save_scope(w,p,saved['document'].get('tab_id'))
    backup=await w.backup(p)
    if backup.get('fingerprint')!=saved['fingerprint']:raise ValueError('Document changed during cleanup backup')
    result={'state':'applying',**backup,'plan_id':p['plan_id'],'target_ids':saved['target_ids'],'steps':[],'current_state_verified':False,
            'recovery':'No automatic replay or rollback; inspect the receipt and backup before a fresh plan'}
    w.store.operation_receipt(receipt,result)
    async def step(path,args,call):
        await w.check_target(p)
        item={'path':path,'args':args,'state':'attempting'};result['steps'].append(item);w.store.operation_receipt(receipt,result)
        value=await call();item['state']='returned';w.store.operation_receipt(receipt,result)
        return value
    try:
        if saved['port_plan_id']:
            from .port_layout import apply
            port=await step('visual.port.apply',{'plan_id':saved['port_plan_id']},lambda: apply(_ScopedPortSave(w,saved['document'].get('tab_id')),{**p,'plan_id':saved['port_plan_id']}))
            result['port_result']=port
            if port['state']!='applied':raise ValueError('Port cleanup did not verify; no dependent font edits were attempted')
            saved['port_applied_source']=await w.capture(p)
        texts=[]
        for change in saved['changes']:
            key=change['primitive_id'];props=change['after']
            if change['type']=='TEXT':texts.append({'primitive_id':key,**props});continue
            await step('sch_PrimitiveAttribute.modify',[key,props],lambda: w.circuit_attribute_style(p,key,props))
            current=await w.api(p,'sch_PrimitiveAttribute.get',[key]);original=saved['attributes'][key]
            if not current or any(current.get(f)!=original.get(f) for f in ('PrimitiveId','Key','Value','KeyVisible','ValueVisible')):raise ValueError('Selected attribute identity/content/visibility changed')
            if 'fontSize' in props:check_font_readback(current.get('FontSize'),props['fontSize'],key)
            for f,native in [('x','X'),('y','Y')]:
                if f in props and (not isinstance(current.get(native),(int,float)) or not math.isclose(current[native],props[f],abs_tol=1e-8)):raise ValueError('Selected attribute position differs from cleanup plan')
        if texts:
            from .text_patch import apply_text_patch
            current=await w.capture(p)
            patch_args={**p,'updates':texts,'delete_ids':[],'expected_fingerprint':current['fingerprint']}
            patched=await step('document.text.patch',texts,lambda: apply_text_patch(w,patch_args));result['text_result']=patched
            if patched['state'] not in ('patched','unchanged'):raise ValueError('TEXT source cleanup did not verify')
        after=await w.capture(p)
        if connectivity_signature(await w.netlist(p))!=saved['connectivity']:raise ValueError('Cleanup changed manufacturing pin/net connectivity')
        observed=await _anchors(w,p)
        if set(observed)!=set(saved['anchors']):raise ValueError('Cleanup changed component identities')
        for key,pins in observed.items():
            # Port orientation may change around its fixed electrical anchor.
            original=saved['anchors'][key]
            if saved['mode']=='ports' and key in saved['primitive_ids']:
                pins=deepcopy(pins);original=deepcopy(original)
                for pin in pins+original:pin.pop('Rotation',None)
            if _pin_signature(pins)!=_pin_signature(original):raise ValueError('Cleanup moved an electrical anchor or changed pin identity')
        verified=_verify_source(w,saved,after)
        await ensure_save_scope(w,p,saved['document'].get('tab_id'))
        if await step('sch_Document.save',[],lambda: w.api(p,'sch_Document.save')) is not True:raise ValueError('Cleanup save was not confirmed')
        after=await w.capture(p);verified.update(_verify_source(w,saved,after))
        if connectivity_signature(await w.netlist(p))!=saved['connectivity']:raise ValueError('Saved cleanup changed manufacturing pin/net connectivity')
        review=await w.visual_review({**p,'primitive_ids':[],'max_objects':1000})
        result.update(state='completed' if review['state']=='clear' else 'needs_review',fingerprint=after['fingerprint'],visual_review=review,current_state_verified=True,
                      verification={**verified,'electrical_anchors_preserved':True,'project_connectivity_preserved':True},persistence='Saved and read back; close/reopen not performed')
        try:result['native_image']={k:v for k,v in (await w.visual_image(p)).items() if k!='base64'}
        except JobCancelled:raise
        except Exception as error:result.update(state='needs_review',image_warning=str(error))
    except BaseException as error:
        result.update(state='partial',error=str(error),current_state_verified=False)
        w.store.operation_receipt(receipt,result)
        if isinstance(error,JobCancelled) or not isinstance(error,Exception):raise
    w.store.operation_receipt(receipt,result)
    return {**result,'artifact_id':w.store.save('local-cleanup-result',result)}

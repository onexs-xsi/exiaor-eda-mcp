"""PCB capture, rectangular board outline and measured translation-only placement."""
from . import pcb_geometry as geometry
import asyncio
from .pcb_optimize import optimize
from .pcb_routing_workflows import PCBRoutingWorkflows


def clean(value):
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        return {k: clean(v) for k,v in value.items() if k != '$handle'}
    return value


def outline_records(snapshot):
    return [r for r in snapshot['records'] if r.get('properties', {}).get('layerId') == 11
            and r['type'] not in ('LAYER', 'LAYER_PHYS', 'ACTIVE_LAYER')]


class PCBWorkflows(PCBRoutingWorkflows):
    async def pcb_visual_review(self,p):
        if p.get('mode') == 'saved_layout':
            from .pcb_saved_view import saved_layout
            return await saved_layout(self, p)
        if 'mode' in p:
            raise ValueError('Unknown PCB review mode')
        summary=await self.pcb_scene(p)
        scene=self.store.get(summary['snapshot_id'])
        boxes={f'body:{c["Designator"]}':{k:v*.0254 for k,v in c['bbox'].items()} for c in scene['devices']}
        attrs=clean(await self.api(p,'pcb_PrimitiveAttribute.getAll'))
        visible=[a for a in attrs if a.get('ValueVisible') or a.get('KeyVisible')]
        bounds=clean(await self.api_reads(p, [
            ('pcb_Primitive.getPrimitivesBBox', [[a['PrimitiveId']]]) for a in visible]))
        for a,b in zip(visible,bounds,strict=True):
            boxes[f'text:{a["Value"]}:{a["PrimitiveId"]}']={k:v*.0254 for k,v in b.items()}
        if (await self.pcb_capture(p))['fingerprint']!=scene['fingerprint']:raise ValueError('PCB changed during visual review')
        issues=geometry.placement_issues(boxes,geometry.rectangle(**p['board']),.2,.2)
        result={'state':'clear' if not issues else 'needs_review','document':scene['document'],'fingerprint':scene['fingerprint'],
                'snapshot_id':summary['snapshot_id'],'footprints':len(scene['devices']),'visible_texts':len(visible),'issues':issues,
                'coverage':'Host footprint and visible attribute envelopes only; does not certify other graphics, copper DRC, silk manufacture or routing'}
        key=self.store.save('pcb-visual-review',result)
        return {'artifact_id':key,**result}

    async def pcb_placement_optimize(self,p):
        if p.get('mode') == 'compact_board':
            from .pcb_compact import plan_compact
            return await plan_compact(self, p)
        if any(k in p for k in ('allow_staging','half_turn_refs','left_edge_refs','placement_plan_id')):
            raise ValueError('Compaction parameters require compact_board')
        if 'on_board_refs' in p and p.get('mode') != 'preserve_fixed':
            raise ValueError('on_board_refs requires preserve_fixed')
        if 'keep_outline' in p and p.get('mode') != 'preserve_fixed':
            raise ValueError('keep_outline requires preserve_fixed')
        if p.get('mode') == 'preserve_fixed':
            from .pcb_partial import plan_partial
            return await plan_partial(self, p)
        if 'mode' in p:
            raise ValueError('Unknown placement mode')
        scene=self.store.get(p['snapshot_id'])
        if scene.get('kind')!='pcb':raise ValueError('Use a PCB snapshot')
        board=geometry.rectangle(**p['board'])
        optimized=await asyncio.to_thread(optimize,scene['devices'],p['placements'],board,p.get('critical_connections',[]),
                                         p.get('fixed_refs',[]),p.get('max_shift_mm',2.5),p.get('passes',4),
                                         p.get('gap_mm',.25),p.get('edge_margin_mm',.25))
        key=self.store.save('pcb-optimization',optimized)
        fixed=set(p.get('fixed_refs',[])) | {c['Designator'] for c in scene['devices'] if c.get('PrimitiveLock')}
        result=await self.pcb_placement_plan({**p,'placements':[v for v in optimized['placements'] if v['ref'] not in fixed]})
        return {**result,'optimization_id':key,'method':optimized['method'],'evaluations':optimized['evaluations']}

    async def pcb_capture(self, p):
        snapshot = await self.capture({**p, 'kind': 'pcb'})
        if snapshot['dochead'][0]['properties']['docType'] != 'PCB':
            raise ValueError('Active document is not a PCB')
        return snapshot

    async def pcb_scene(self, p):
        ids=p.get('mechanical_ids',[])
        if not isinstance(ids,list) or len(ids)>100:raise ValueError('Provide at most 100 known mechanical object IDs')
        before = await self.pcb_capture(p)
        components = clean(await self.api(p, 'pcb_PrimitiveComponent.getAll'))
        calls=[]
        for c in components:
            calls.append(('pcb_Primitive.getPrimitivesBBox', [[c['PrimitiveId']]]))
            if p.get('include_pads', False):
                calls.append(('pcb_PrimitiveComponent.getAllPinsByPrimitiveId', [c['PrimitiveId']]))
        measurements=iter(clean(await self.api_reads(p,calls)))
        for c in components:
            c['bbox'] = next(measurements)
            # The host returns null for the pad table of an NPTH-only footprint.
            if c.get('Pads') is None:
                c['Pads'] = []
            if p.get('include_pads', False):
                c['pad_geometry'] = next(measurements)
                if c['pad_geometry'] is None:
                    if c['Pads']:
                        raise ValueError(f"Missing pad geometry for {c['Designator']} with assigned pads")
                    c['pad_geometry'] = []
                known={q['PrimitiveId'] for q in c['pad_geometry']}
                c['internal_vias']=[]
                for entry in c.get('Pads',[]):
                    key=c['PrimitiveId']+entry['primitiveId']
                    if key in known:continue
                    via=clean(await self.api(p,'pcb_PrimitiveVia.get',[key]))
                    if via and via.get('PrimitiveType')=='Via' and via.get('Net')==entry['net']:
                        c['internal_vias'].append(via)
        if p.get('include_pads', False):
            pads = [pad for c in components for pad in c['pad_geometry']
                    if pad.get('Hole') or (pad.get('Pad') or [None])[0] in ('OVAL','ELLIPSE')]
            if pads:
                keys = [pad['PrimitiveId'] for pad in pads]
                if len(keys)!=len(set(keys)):
                    raise ValueError('Duplicate pad identity during independent measurement')
                measured = await self.api_reads(p,[('pcb_Primitive.getPrimitivesBBox',[[key]]) for key in keys])
                before['pad_bounds'] = boxes = dict(zip(keys,clean(measured),strict=True))
                before['slot_bounds'] = {p['PrimitiveId']:boxes[p['PrimitiveId']] for p in pads
                                         if (p.get('Hole') or [None])[0]=='SLOT'}
        if (await self.pcb_capture(p))['fingerprint'] != before['fingerprint']:
            raise ValueError('PCB changed during capture')
        before['mechanical_obstacles']=[]
        bounds=clean(await self.api_reads(p,[('pcb_Primitive.getPrimitivesBBox',[[key]]) for key in ids]))
        for key,bbox in zip(ids,bounds,strict=True):
            if not bbox or bbox['maxX']<=bbox['minX'] or bbox['maxY']<=bbox['minY']:raise ValueError('Invalid mechanical object bounds')
            before['mechanical_obstacles'].append(dict(id=key,bbox=bbox,clearance_mm=.3))
        if ids and (await self.pcb_capture(p))['fingerprint'] != before['fingerprint']:raise ValueError('PCB changed during mechanical capture')
        before.update(devices=components, api_units='mil', dimension_units='mm',
                      rules_scope='Native RULE/RULE_SELECTOR records; not a DRC result',
                      coordinate_system='PCB source and API X/Y use the same data axes; no schematic Y inversion')
        key = self.store.save('pcb-snapshot', before)
        return {'snapshot_id': key, 'fingerprint': before['fingerprint'], 'document': before['document'],
                'devices': len(components), 'pad_assignments': sum(len(c.get('Pads', [])) for c in components),
                'counts': before['record_counts'], 'outline_primitives': len(outline_records(before)),
                'sections': list(before), 'warnings': before['warnings']}

    async def pcb_outline_plan(self, p):
        before = await self.pcb_capture(p)
        board = geometry.rectangle(p['width_mm'], p['height_mm'], p.get('x_mm', 0), p.get('y_mm', 0))
        if outline_records(before):
            raise ValueError('Existing outline found; this create-only tool preserves existing board geometry')
        plan = {'kind': 'pcb-outline-plan', 'document': before['document'], 'fingerprint': before['fingerprint'],
                'board': board, 'layer': 11, 'line_width_mm': 0.1}
        key = self.store.save('pcb-outline-plan', plan)
        return {'plan_id': key, **plan}

    async def pcb_plan_target(self, p, kind):
        await self.check_target(p)
        plan = self.store.get(p['plan_id'])
        if plan.get('kind') != kind:
            raise ValueError('Wrong PCB plan type')
        if plan['document']['id'] != p['document_id'] or plan['document']['project_id'] != p['project_id']:
            raise ValueError('PCB plan belongs to another document/project')
        before = await self.pcb_capture(p)
        if before['fingerprint'] != plan['fingerprint']:
            raise ValueError('PCB changed since plan; regenerate the plan')
        return plan, before

    async def pcb_outline_apply(self, p):
        plan, before = await self.pcb_plan_target(p, 'pcb-outline-plan')
        backup = await self.backup({**p, 'kind': 'pcb'})
        created = []
        try:
            for edge in plan['board']['edges']:
                await self.check_target(p)
                line = clean(await self.api(p, 'pcb_PrimitiveLine.create', ['', 11, *edge, geometry.mil(.1), False]))
                if not line or not line.get('PrimitiveId'):
                    raise ValueError('Host did not return a created outline ID')
                created.append(line['PrimitiveId'])
            actual = clean(await self.api(p, 'pcb_PrimitiveLine.getAll', [{'$undefined': True}, 11]))
            verification = geometry.verify_rectangle(actual, plan['board'])
            after = await self.pcb_capture(p)
            if len(outline_records(after)) != 4:
                raise ValueError('Native source has unexpected outline objects')
            old = {(r['type'],r['id']):r['properties'] for r in before['records'] if r['type'] != 'DOCHEAD'}
            new = {(r['type'],r['id']):r['properties'] for r in after['records']
                   if r['type'] != 'DOCHEAD' and r['id'] not in created}
            if old != new:
                raise ValueError('Unplanned document changes detected')
            saved = await self.api(p, 'pcb_Document.save')
            result = {'state': 'completed' if saved is True else 'save_failed', **backup,
                      'outline_ids': created, 'board': plan['board'], 'verification': verification,
                      'saved': saved, 'after_fingerprint': after['fingerprint']}
        except Exception as error:
            result = {'state': 'partial' if created else 'failed', **backup, 'outline_ids': created, 'error': str(error),
                      'recovery': 'Inspect returned IDs and native backup; no automatic replay or whole-document restore'}
        key = self.store.save('pcb-outline-result', result)
        return {'artifact_id': key, **result}

    async def pcb_placement_plan(self, p):
        scene = self.store.get(p['snapshot_id'])
        if scene.get('kind') != 'pcb' or 'devices' not in scene:
            raise ValueError('Use a measured PCB snapshot')
        board = geometry.rectangle(**p['board'])
        # A placement plan needs an actual matching board, not just a proposed size.
        lines = clean(await self.api(p, 'pcb_PrimitiveLine.getAll', [{'$undefined': True}, 11]))
        geometry.verify_rectangle(lines, board)
        current = await self.pcb_capture(p)
        if current['document'] != scene['document'] or current['fingerprint'] != scene['fingerprint']:
            raise ValueError('PCB snapshot is stale or belongs to another document')
        if len(outline_records(current)) != 4:
            raise ValueError('Additional outline geometry is not supported')
        # Moving routed components needs a connectivity-preserving router, outside this initial placer.
        if any(r['type'] in ('LINE','ARC','VIA','POUR','FILL','REGION','POLY') and
               r.get('properties', {}).get('layerId') != 11 for r in scene['records']):
            raise ValueError('Initial placement supports unrouted boards only')
        devices = {c['Designator']: c for c in scene['devices']}
        if len(devices) != len(scene['devices']) or not all(devices):
            raise ValueError('PCB references must be unique and nonempty')
        placements = p['placements']
        if not placements or len({v['ref'] for v in placements}) != len(placements):
            raise ValueError('Provide unique placement references')
        boxes = {ref: {k:v*.0254 for k,v in c['bbox'].items()} for ref,c in devices.items()}
        changes = []
        for item in placements:
            if set(item)-{'ref','x_mm','y_mm','rotation'} or not {'ref','x_mm','y_mm'} <= set(item):
                raise ValueError('Placement accepts ref, x_mm, y_mm and optional quarter-turn rotation')
            c = devices[item['ref']]
            if c.get('PrimitiveLock'):
                raise ValueError(f'Locked component: {item["ref"]}')
            x, y = geometry.number(item['x_mm']), geometry.number(item['y_mm'])
            boxes[item['ref']] = geometry.transformed_box(c, item)
            identity = geometry.component_identity(c)
            rotation = geometry.number(item.get('rotation',c['Rotation'])) % 360
            identity['Rotation'] = rotation
            changes.append({'ref': item['ref'], 'primitive_id': c['PrimitiveId'], 'before': {'x': c['X'], 'y': c['Y'], 'rotation':c['Rotation']},
                            'after': {'x': geometry.mil(x), 'y': geometry.mil(y), 'rotation':rotation}, 'identity': identity})
        gap, margin = p.get('gap_mm', .25), p.get('edge_margin_mm', .25)
        issues = geometry.placement_issues(boxes, board, gap, margin)
        metrics = None
        if p.get('critical_connections'):
            metrics = {'before':geometry.electrical_metrics(scene['devices'],[],p['critical_connections']),
                       'after':geometry.electrical_metrics(scene['devices'],placements,p['critical_connections'])}
            issues += [{'rule':'critical_pad_distance','connection':c} for c in metrics['after']['critical_connections'] if not c['passed']]
        plan = {'kind': 'pcb-placement-plan', 'document': scene['document'], 'fingerprint': scene['fingerprint'],
                'board': board, 'changes': changes, 'boxes_mm': boxes, 'issues': issues,
                'gap_mm': gap, 'edge_margin_mm': margin,
                'metrics':metrics, 'critical_connections':p.get('critical_connections',[]),
                'coverage': 'Host footprint bounding boxes; does not certify courtyard, silk, routing, thermal or RF performance'}
        key = self.store.save('pcb-placement-plan', plan)
        return {'plan_id': key, 'state': 'ready' if not issues else 'blocked', 'changes': len(changes), 'issues': issues, 'metrics':metrics, 'coverage': plan['coverage']}

    async def pcb_placement_apply(self, p):
        plan, before = await self.pcb_plan_target(p, 'pcb-placement-plan')
        if plan.get('mode') == 'compact_board':
            from .pcb_compact import apply_compact
            return await apply_compact(self, p, plan, before)
        if p.get('mode') == 'compact_board' or any(k in p for k in (
                'allow_staging','half_turn_refs','left_edge_refs','placement_plan_id','confirm_outline')):
            raise ValueError('Use a reviewed compact_board plan')
        approved = (plan.get('spec') or {}).get('on_board_refs')
        if approved is not None or 'on_board_refs' in p:
            from .pcb_partial_geometry import confirmed_refs
            if (p.get('keep_outline') is not True or plan.get('mode') != 'preserve_fixed'
                    or confirmed_refs(p.get('on_board_refs')) != approved):
                raise ValueError('Repeat the reviewed on_board_refs and keep_outline=true')
        if 'keep_outline' in p and (p['keep_outline'] is not True or
                (plan.get('outline_proof') or {}).get('method') != 'fixed_native_rectangle'):
            raise ValueError('Use a reviewed keep_outline placement plan')
        if plan.get('mode') == 'verified_placement_save':
            from .pcb_placement_recovery import save_only
            return await save_only(self, p, plan, before)
        if plan.get('mode') == 'preserve_fixed':
            from .pcb_partial import apply_partial
            return await apply_partial(self, p, plan, before)
        if plan['issues']:
            raise ValueError('Placement has unresolved envelope conflicts')
        backup = await self.backup({**p, 'kind': 'pcb'})
        changed = []
        try:
            for c in plan['changes']:
                await self.check_target(p)
                await self.api(p, 'pcb_PrimitiveComponent.modify', [c['primitive_id'], c['after']])
                changed.append(c['primitive_id'])
                actual = clean(await self.api(p, 'pcb_PrimitiveComponent.get', [c['primitive_id']]))
                if geometry.component_identity(actual) != c['identity']:
                    raise ValueError(f'Identity or pad net changed for {c["ref"]}; stopped')
                if any(abs(actual[k.upper()]-c['after'][k])*.0254 > .0001 for k in ('x','y')):
                    raise ValueError(f'Position readback failed for {c["ref"]}')
            scene_info = await self.pcb_scene({**p,'include_pads':bool(plan.get('critical_connections'))})
            scene = self.store.get(scene_info['snapshot_id'])
            boxes = {c['Designator']: {k:v*.0254 for k,v in c['bbox'].items()} for c in scene['devices']}
            issues = geometry.placement_issues(boxes, plan['board'], plan['gap_mm'], plan['edge_margin_mm'])
            metrics = geometry.electrical_metrics(scene['devices'],[],plan['critical_connections']) if plan.get('critical_connections') else None
            if metrics:
                issues += [{'rule':'critical_pad_distance','connection':c} for c in metrics['critical_connections'] if not c['passed']]
            # Native pad assignments must be byte-equivalent after moving footprints.
            nets = lambda s: {(r['type'],r['id']):r['properties'] for r in s['records'] if r['type'] in ('PAD_NET','NET','RULE','RULE_SELECTOR')}
            if nets(before) != nets(scene):
                raise ValueError('Native pad/net/rule records changed')
            saved = await self.api(p, 'pcb_Document.save')
            result = {'state': 'completed' if not issues and saved is True else 'needs_review', **backup,
                      'changed_ids': changed, 'snapshot_id': scene_info['snapshot_id'], 'issues': issues,
                      'pad_nets_preserved': True, 'saved': saved, 'after_fingerprint': scene['fingerprint'],
                      'metrics':metrics,
                      'coverage': plan['coverage']}
        except Exception as error:
            result = {'state': 'partial' if changed else 'failed', **backup, 'changed_ids': changed, 'error': str(error),
                      'recovery': 'Inspect the partial result and backup; do not replay the stale plan'}
        key = self.store.save('pcb-placement-result', result)
        return {'artifact_id': key, **result}

    async def pcb_text_plan(self, p):
        scene_info = await self.pcb_scene(p)
        scene = self.store.get(scene_info['snapshot_id'])
        board = geometry.rectangle(**p['board'])
        lines = clean(await self.api(p, 'pcb_PrimitiveLine.getAll', [{'$undefined': True},11]))
        geometry.verify_rectangle(lines,board)
        if len(outline_records(scene)) != 4:
            raise ValueError('Additional outline geometry is not supported')
        attrs = clean(await self.api(p, 'pcb_PrimitiveAttribute.getAll'))
        texts = []
        preferred={}
        for item in p.get('preferred_positions',[]):
            if set(item)!={'ref','x_mm','y_mm'} or item['ref'] in preferred:raise ValueError('Provide unique preferred ref/x_mm/y_mm text positions')
            preferred[item['ref']]={k:geometry.number(item[k]) for k in ('x_mm','y_mm')}
        bodies = {c['PrimitiveId']:{k:v*.0254 for k,v in c['bbox'].items()} for c in scene['devices']}
        # Copper tracks/pours under solder mask do not block silk. Exposed vias,
        # free pads and existing silk artwork do, including on routed boards.
        for r in scene['records']:
            if r['type'] in ('VIA','PAD') or (r['type'] in ('LINE','ARC','FILL','POLY','STRING','TEXT') and r.get('properties',{}).get('layerId')==3):
                box=clean(await self.api(p,'pcb_Primitive.getPrimitivesBBox',[[r['id']]]))
                bodies[f'graphic:{r["id"]}']={k:v*.0254 for k,v in box.items()}
        for a in attrs:
            if not (a.get('ValueVisible') or a.get('KeyVisible')): continue
            box = clean(await self.api(p, 'pcb_Primitive.getPrimitivesBBox', [[a['PrimitiveId']]]))
            locked=a['PrimitiveLock'] or a['Key'] != 'Designator' or a['Layer'] != 3
            style={}
            original={'x':a['X'],'y':a['Y']}
            owner=bodies.get(a['ParentPrimitiveId'])
            if not locked:
                rotation=geometry.number(a['Rotation'])%360
                if rotation not in (0,90,180,270):raise ValueError('Text normalization requires quarter-turn rotations')
                width,height=box['maxX']-box['minX'],box['maxY']-box['minY']
                if rotation in (90,270):width,height=height,width
                if owner:
                    a['X']=geometry.mil((owner['minX']+owner['maxX'])/2)-width/2
                    a['Y']=geometry.mil((owner['minY']+owner['maxY'])/2)-height/2
                box=dict(minX=a['X'],minY=a['Y'],maxX=a['X']+width,maxY=a['Y']+height)
                style={'rotation':0,'alignMode':3}
            texts.append({'id':a['PrimitiveId'],'ref':a['Value'],'x':a['X'],'y':a['Y'],
                          'bbox_mm':{k:v*.0254 for k,v in box.items()},
                          'locked':locked,'style':style,'owner_box':owner,'original':original,'preferred':preferred.get(a['Value'])})
        if set(preferred)-{t['ref'] for t in texts if not t['locked']}:raise ValueError('Preferred label is missing or locked')
        changes, unresolved = geometry.text_positions(texts,bodies,board,p.get('max_shift_mm',6))
        if (await self.pcb_capture(p))['fingerprint'] != scene['fingerprint']:
            raise ValueError('PCB changed during text planning')
        plan = {'kind':'pcb-text-plan','document':scene['document'],'fingerprint':scene['fingerprint'],
                'changes':changes,'unresolved':unresolved,'board':board,'visible_texts':len(texts),
                'coverage':'Measured attribute and footprint envelopes; native image and final silk/pad DRC still required'}
        key = self.store.save('pcb-text-plan',plan)
        return {'plan_id':key,'state':'ready' if not unresolved else 'blocked',
                'changes':len(changes),'unresolved':unresolved,'visible_texts':len(texts)}

    async def pcb_text_apply(self, p):
        plan,before = await self.pcb_plan_target(p,'pcb-text-plan')
        if plan['unresolved']: raise ValueError('Text plan has unresolved labels')
        backup = await self.backup({**p,'kind':'pcb'})
        changed=[]
        try:
            for c in plan['changes']:
                await self.check_target(p)
                await self.api(p,'pcb_PrimitiveAttribute.modify',[c['primitive_id'],c['after']])
                changed.append(c['primitive_id'])
            after = await self.pcb_capture(p)
            old = {(r['type'],r['id']):dict(r['properties']) for r in before['records'] if r['type'] != 'DOCHEAD'}
            new = {(r['type'],r['id']):dict(r['properties']) for r in after['records'] if r['type'] != 'DOCHEAD'}
            for c in plan['changes']:
                key=('ATTR',c['primitive_id'])
                for axis in ('x','y'):
                    value=c['after'][axis]
                    if abs(new[key][axis]-value)*.0254 > .0001:
                        raise ValueError('Text position did not verify')
                    old[key][axis]=new[key][axis]
                if 'rotation' in c['after']:
                    if new[key]['angle']%360!=0 or new[key]['origin']!='LEFT_BOTTOM':raise ValueError('Text orientation did not verify')
                    old[key]['angle']=new[key]['angle'];old[key]['origin']=new[key]['origin']
            if old != new: raise ValueError('Unplanned change during text placement')
            saved = await self.api(p,'pcb_Document.save')
            result={'state':'completed' if saved is True else 'save_failed',**backup,'changed_ids':changed,
                    'after_fingerprint':after['fingerprint'],'saved':saved,'coverage':plan['coverage']}
        except Exception as error:
            result={'state':'partial' if changed else 'failed',**backup,'changed_ids':changed,'error':str(error)}
        key=self.store.save('pcb-text-result',result)
        return {'artifact_id':key,**result}

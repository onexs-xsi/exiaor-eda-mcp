"""Guarded copper writes and native PCB DRC evidence, using public EDA APIs."""
import asyncio

from .pcb_router import scene_objects, Router
from .pcb_geometry import rectangle, verify_rectangle
from .pcb_routing_geometry import EDGE_MM, GUARD, routing_domain, validate_edges
from .pcb_route_checks import audit_copper, review_plan, verify_measurements


def host_mm(value):
    # V3 copper connectivity requires common quantized endpoints even where the
    # rendered copper overlaps. Native source stores 4 decimal places in mil.
    return round(value/.0254,4)


def verify_tracks(before,after,lines,tolerance_mm=.00001):
    from collections import defaultdict
    from shapely.geometry import LineString,Point
    from shapely.ops import unary_union
    def source_shapes(snapshot):
        groups=defaultdict(list)
        for r in snapshot.get('line',[]):
            p=r['properties']
            if p['layerId']==11:continue
            groups[p['netName'],p['layerId']].append(LineString([(p['startX']*.0254,p['startY']*.0254),
                                                              (p['endX']*.0254,p['endY']*.0254)]).buffer(p['width']*.0254/2))
        return groups
    expected=source_shapes(before);actual=source_shapes(after)
    for line in lines:
        expected[line['net'],line['layer']].append(LineString([line['start_mm'],line['end_mm']]).buffer(line['width_mm']/2))
    if set(expected)!=set(actual):raise ValueError('Unexpected track net or layer')
    for record in after.get('via',[]):
        p=record['properties'];shape=Point(p['centerX']*.0254,p['centerY']*.0254).buffer(p['viaDiameter']*.0254/2)
        for layer in (1,2):
            group=(p['netName'],layer)
            if group in expected:
                expected[group].append(shape);actual[group].append(shape)
    for group in expected:
        left,right=unary_union(expected[group]),unary_union(actual[group])
        if left.difference(right.buffer(tolerance_mm)).area>1e-8 or right.difference(left.buffer(tolerance_mm)).area>1e-8:
            raise ValueError(f'Track copper does not match plan: {group}')


def drc_rows(value):
    from .drc import normalize_drc
    return normalize_drc(value, 'pcb')['findings']


class PCBRoutingWorkflows:
    async def pcb_ground_plan(self,p):
        from .pcb_ground import plan_ground
        scene=self.store.get(p['snapshot_id'])
        if scene.get('kind')!='pcb' or scene['document']['id']!=p['document_id']:raise ValueError('Wrong PCB snapshot')
        board=rectangle(**p['board'])
        outline=[dict(Layer=11,StartX=r['properties']['startX'],StartY=r['properties']['startY'],EndX=r['properties']['endX'],EndY=r['properties']['endY']) for r in scene.get('line',[]) if r['properties'].get('layerId')==11]
        verify_rectangle(outline,board)
        if any(r['properties'].get('netName')=='GND' and r['properties'].get('layerId')!=11 for r in scene.get('line',[])):
            raise ValueError('Ground already has traces; incremental fanout needs a reviewed edit')
        result=await asyncio.to_thread(plan_ground,scene,board)
        plan=dict(kind='pcb-routing-plan',document=scene['document'],fingerprint=scene['fingerprint'],board=board,
                  snapshot_id=p['snapshot_id'],clearance_mm=.1524,nets=['GND'],**result)
        plan['copper_proof']=review_plan(scene,plan)
        key=self.store.save('pcb-routing-plan',plan)
        return dict(plan_id=key,line_count=len(result['lines']),via_count=len(result['vias']),coverage=result['coverage'],failures=result['failures'],scope=result['scope'],copper_proof=plan['copper_proof'])

    async def pcb_copper_plan(self,p):
        from shapely.geometry import Polygon, box
        before=await self.pcb_capture(p)
        if before.get('pour'):raise ValueError('Existing pours require an explicit edit/rebuild workflow')
        board=rectangle(**p['board']);shapes=[]
        outline=[dict(Layer=11,StartX=r['properties']['startX'],StartY=r['properties']['startY'],EndX=r['properties']['endX'],EndY=r['properties']['endY']) for r in before.get('line',[]) if r['properties'].get('layerId')==11]
        verify_rectangle(outline,board)
        layer_count=await self.api(p,'pcb_Layer.getTheNumberOfCopperLayers')
        active_layers={1,2} if layer_count==2 else {1,2,15,16} if layer_count==4 else set()
        for item in p['areas']:
            if item['layer'] not in active_layers or not item.get('net'):raise ValueError('Specify copper layer and net')
            points=item['points_mm']
            if not 3<=len(points)<=100:raise ValueError('Provide 3..100 polygon vertices in mm')
            poly=Polygon(points)
            outer=box(board['x_mm']+.4,board['y_mm']+.4,board['x_mm']+board['width_mm']-.4,board['y_mm']+board['height_mm']-.4)
            if not poly.is_valid or poly.is_empty or not outer.covers(poly):raise ValueError('Invalid pour polygon or board-edge clearance')
            shapes.append(dict(net=item['net'],layer=item['layer'],points_mm=points))
        if not 1<=len(shapes)<=8:raise ValueError('Provide 1..8 copper areas')
        plan={'kind':'pcb-copper-plan','document':before['document'],'fingerprint':before['fingerprint'],'areas':shapes,'copper_layers':layer_count}
        key=self.store.save('pcb-copper-plan',plan)
        return {'plan_id':key,**plan,'scope':'Pour geometry only; actual ground connectivity requires rebuilt-copper DRC'}

    async def pcb_copper_apply(self,p):
        plan,before=await self.pcb_plan_target(p,'pcb-copper-plan')
        if await self.api(p,'pcb_Layer.getTheNumberOfCopperLayers')!=plan['copper_layers']:raise ValueError('Copper layer count changed')
        backup=await self.backup({**p,'kind':'pcb'});created=[]
        try:
            for area in plan['areas']:
                points=area['points_mm'];source=[*[v/.0254 for v in points[0]],'L',
                                               *[v/.0254 for point in [*points[1:],points[0]] for v in point]]
                polygon=await self.api(p,'pcb_MathPolygon.createPolygon',[source])
                if not polygon or not polygon.get('$handle'):raise ValueError('Polygon handle unavailable; runtime 0.1.12 required')
                pour=await self.api(p,'pcb_PrimitivePour.create',[area['net'],area['layer'],{'$handle':polygon['$handle']},
                                                               'solid',False,f'EXIAOR {area["net"]} L{area["layer"]}'])
                if not pour or not pour.get('PrimitiveId'):raise ValueError('Host returned no pour identity')
                created.append(pour['PrimitiveId'])
            rebuilt=await self.api(p,'pcb_PrimitivePour.rebuildCopperRegions',[created])
            after=await self.pcb_capture(p)
            if not set(created)<={r['id'] for r in after.get('pour',[])}:raise ValueError('Pours missing in source read-back')
            for key,area in zip(created,plan['areas']):
                fresh=await self.api(p,'pcb_PrimitivePour.get',[key])
                if fresh.get('Net')!=area['net'] or fresh.get('Layer')!=area['layer']:raise ValueError('Pour net/layer mismatch')
                from shapely.geometry import Polygon
                native=next(r['properties']['path'] for r in after['pour'] if r['id']==key)
                if len(native)!=1 or any(isinstance(v,str) and v!='L' for v in native[0]):raise ValueError('Unexpected pour polygon format')
                values=[v*.0254 for v in native[0] if isinstance(v,(int,float))]
                actual=Polygon(list(zip(values[::2],values[1::2])));expected=Polygon(area['points_mm'])
                if not actual.buffer(.00001).covers(expected) or not expected.buffer(.00001).covers(actual):raise ValueError('Pour polygon does not match the reviewed area')
            saved=await self.api(p,'pcb_Document.save');drc=await self.pcb_drc(p)
            result={'state':'poured_needs_review' if saved is True else 'save_failed',**backup,'pour_ids':created,
                    'rebuilt_regions':len(rebuilt or []),'drc':drc,'saved':saved,'after_fingerprint':after['fingerprint']}
        except Exception as error:
            result={'state':'partial' if created else 'failed',**backup,'pour_ids':created,'error':str(error)}
        key=self.store.save('pcb-copper-result',result)
        return {'artifact_id':key,**result}

    async def pcb_drc(self,p):
        from .drc_workflows import run_drc
        return await run_drc(self, {**p, 'kind': 'pcb'})

    async def pcb_routing_plan(self,p):
        scene=self.store.get(p['snapshot_id'])
        if scene.get('kind')!='pcb' or scene['document']['id']!=p['document_id']:raise ValueError('Wrong PCB snapshot')
        face,proof=routing_domain(scene,p['board'])
        nets=p['nets']
        if (not nets or len(nets)>100 or any(not isinstance(n,str) or not n.strip() for n in nets)
                or len(nets)!=len(set(nets))):raise ValueError('Provide 1..100 unique nets')
        # Connectivity-aware routing reuses exact existing same-net copper on its
        # physical layers, and only joins disconnected components.
        from .pcb_geometry import number
        clearance=number(p.get('clearance_mm',.1524))
        pads,obstacles,warnings=scene_objects(scene,clearance,selected_nets=nets)
        router=Router(pads,obstacles,p['board'],layers=p.get('layers',[1,2]),step=p.get('grid_mm',.05),
                      clearance=clearance,outline=face,edge_clearance=EDGE_MM+2*GUARD,
                      standard_pcb=True,escape_cells=2)
        if p.get('fanouts'):
            if len(router.layers)<2:raise ValueError('Fanout vias require two routing layers')
            if any(next((pad['net'] for pad in pads if pad['ref']==d['ref'] and pad['number']==str(d['pad'])),None) not in nets for d in p['fanouts']):
                raise ValueError('Fanout pads must belong to requested nets')
            await asyncio.to_thread(router.fanout,p['fanouts'])
        routes=await asyncio.to_thread(router.route_nets,nets,p.get('widths_mm'),p.get('top_only',[]))
        validate_edges(face,routes['lines'],routes['vias'])
        copper=audit_copper(obstacles,routes['lines'],routes['vias'],clearance)
        plan={'kind':'pcb-routing-plan','document':scene['document'],'fingerprint':scene['fingerprint'],
              'outline_proof':proof,'clearance_mm':clearance,'copper_proof':copper,
              'snapshot_id':p['snapshot_id'],'board':p['board'],'warnings':warnings,**routes}
        key=self.store.save('pcb-routing-plan',plan)
        return {'plan_id':key,'line_count':len(plan['lines']),'via_count':len(plan['vias']),
                'nets':plan['nets'],'failures':plan['failures'],'warnings':warnings,'scope':plan['scope'],
                'routing_stats':plan.get('routing_stats', {}),'outline_proof':proof,'clearance_mm':clearance,
                'copper_proof':copper}

    async def pcb_routing_apply(self,p):
        plan,before=await self.pcb_plan_target(p,'pcb-routing-plan')
        copper=plan.get('copper_proof')
        if not copper or copper.get('schema')!=1 or not plan.get('snapshot_id'):
            raise ValueError('Old routing plan lacks independent pad and drill clearance checks. Replan before apply.')
        original=self.store.get(plan['snapshot_id'])
        if review_plan(original,plan)!=copper:
            raise ValueError('Routing clearance evidence changed. Replan before apply.')
        if 'outline_proof' in plan:
            face,proof=routing_domain(before,plan['board'])
            if proof!=plan['outline_proof']:raise ValueError('Physical routing boundary changed')
            validate_edges(face,plan['lines'],plan['vias'])
        if plan['failures']:raise ValueError('Plan has unrouted terminals; regenerate a complete selected-net plan')
        if not plan['lines'] and not plan['vias']:
            return {'state':'already_connected','created':[],'fingerprint':before['fingerprint'],
                    'plan_id':p['plan_id'],'note':'Selected terminals are already joined in the supported copper model; no host write or save was needed'}
        active=await self.api(p,'pcb_Layer.getTheNumberOfCopperLayers')
        if active not in (2,4):
            raise ValueError('Outer-layer routing currently supports two- and four-layer boards')
        if any(l['layer'] not in (1,2) for l in plan['lines']):
            raise ValueError('Inner-layer apply requires physical-stackup validation')
        ids=[o['id'] for o in original.get('mechanical_obstacles',[])]
        measured=await self.pcb_scene({**p,'include_pads':True,'mechanical_ids':ids})
        live=self.store.get(measured['snapshot_id'])
        verify_measurements(original,live)
        if (copper['drilled_pads'] and 'pad_bounds' not in live) or review_plan(live,plan)!=copper:
            raise ValueError('Fresh pad or drill evidence changed. Replan before apply.')
        backup=await self.backup({**p,'kind':'pcb'})
        if not backup.get('backup_id') or backup.get('fingerprint')!=plan['fingerprint']:
            raise ValueError('PCB changed before routing backup')
        created=[]
        try:
            for line in plan['lines']:
                args=[line['net'],line['layer'],*[host_mm(v) for v in line['start_mm']],
                      *[host_mm(v) for v in line['end_mm']],host_mm(line['width_mm']),False]
                obj=await self.api(p,'pcb_PrimitiveLine.create',args)
                if not isinstance(obj,dict) or not obj.get('PrimitiveId'):raise ValueError('No created track identity')
                created.append({'type':'line','id':obj['PrimitiveId']})
            for via in plan['vias']:
                obj=await self.api(p,'pcb_PrimitiveVia.create',[via['net'],host_mm(via['x_mm']),host_mm(via['y_mm']),
                                                              host_mm(via['hole_mm']),host_mm(via['diameter_mm'])])
                if not isinstance(obj,dict) or not obj.get('PrimitiveId'):raise ValueError('No created via identity')
                created.append({'type':'via','id':obj['PrimitiveId']})
            after=await self.pcb_capture(p)
            if plan['vias']:
                # V3 does not refresh connectivity for previously created tracks
                # when a via is inserted. Reapply native coordinates to those nets.
                affected={v['net'] for v in plan['vias']}
                for record in after.get('line',[]):
                    q=record['properties']
                    if q['layerId']==11 or q['netName'] not in affected:continue
                    await self.api(p,'pcb_PrimitiveLine.modify',[record['id'],dict(net=q['netName'],layer=q['layerId'],startX=q['startX'],startY=q['startY'],endX=q['endX'],endY=q['endY'],lineWidth=q['width'],primitiveLock=q['locked'])])
                after=await self.pcb_capture(p)
            # V3 merges touching same-net lines and replaces returned IDs.
            # Verify copper geometry, widths, nets and layers instead of ID survival.
            verify_tracks(before,after,plan['lines'])
            for descriptor,via in zip(created[len(plan['lines']):],plan['vias']):
                fresh=next(r['properties'] for r in after.get('via',[]) if r['id']==descriptor['id'])
                if fresh.get('netName')!=via['net'] or any(abs(fresh[k]*.0254-v)>.00002 for k,v in
                        [('centerX',via['x_mm']),('centerY',via['y_mm']),('viaDiameter',via['diameter_mm']),('holeDiameter',via['hole_mm'])]):
                    raise ValueError('Via geometry or net differs from plan')
            old={(r['type'],r['id']):r['properties'] for r in before['records'] if r['type'] not in ('DOCHEAD','LINE') or r.get('properties',{}).get('layerId')==11}
            new={(r['type'],r['id']):r['properties'] for r in after['records'] if (r['type'],r['id']) in old}
            if old!=new:raise ValueError('Unplanned changes to preexisting PCB objects')
            saved=await self.api(p,'pcb_Document.save')
            drc=await self.pcb_drc(p)
            result={'state':'drawn_needs_review' if saved is True else 'save_failed',**backup,'created':created,
                    'drc':drc,'after_fingerprint':after['fingerprint'],'saved':saved}
        except Exception as error:
            result={'state':'partial' if created else 'failed',**backup,'created':created,'error':str(error),
                    'recovery':'Inspect created IDs and backup. No automatic replay.'}
        key=self.store.save('pcb-routing-result',result)
        return {'artifact_id':key,**result}

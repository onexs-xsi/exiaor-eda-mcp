"""Review, execute and independently receipt placement and outline reduction."""
from .document_close_control import require_exclusive_editor_control
from .pcb_compact_geometry import board_of, layout
from .pcb_compact_proof import check_native, check_placement, check_source, measure
from .pcb_outline_proof import fixed_outline
from .pcb_partial import verify_pose, verify_record_delta
from .pcb_partial_geometry import confirmed_refs, devices, inventory
from .workflow_helpers import plain


def _receipt(key):
    return 'pcb-compact:'+key


def _same_scene(before, now):
    a,b = devices(before),devices(now)
    if (before['fingerprint'] != now['fingerprint'] or inventory(before) != inventory(now)
            or a.keys()!=b.keys()):
        raise ValueError('PCB changed since compact layout review')
    for ref,c in a.items():
        verify_pose(c,b[ref],dict(x=c['X'],y=c['Y']),measured=True)


async def _outline(w,p,scene,uid,path):
    return await fixed_outline(w,p,scene,dict(outline_id=uid,board=board_of(path)))


def _placement(w,p,key,scene):
    proof = w.store.operation_receipt(_receipt(key))
    first = w.store.get(key)
    if (not proof or first.get('mode')!='compact_board' or first['stage']!='placement'
            or first['session']!=p['session'] or proof['plan_id']!=key or not proof.get('verified')
            or not proof.get('outline_unchanged') or proof['state']!='completed'
            or proof['after_fingerprint'] != scene['fingerprint']
            or proof['changed_ids'] != [m['primitive_id'] for m in first['review']['steps']]
            or proof['pending_id'] is not None or proof['save_attempted']
            or first['document']['id'] != p['document_id'] or first['document']['project_id'] != p['project_id']):
        raise ValueError('A fully verified placement from this PCB and session is required')
    return first,proof


async def _placed(w,p,key,scene):
    first,proof = _placement(w,p,key,scene)
    original = w.store.get(first['snapshot_id'])
    _same_scene(w.store.get(proof['snapshot_id']),scene)
    review = first['review']
    if review != layout(original,first['spec']) or review['issues']:
        raise ValueError('Original compaction plan changed')
    check_source(original,scene,review,first['spec']['outline_id'])
    pads = await measure(w,p,scene,review,final=True)
    check_placement(original,scene,review,first['bounds'],pads)
    return first,pads


async def plan_compact(w,p):
    await w.check_target(p)
    scene = w.store.get(p['snapshot_id'])
    now = await w.pcb_capture(p)
    if (scene.get('kind')!='pcb' or scene['document']['id']!=p['document_id']
            or scene['document']['project_id']!=p['project_id'] or scene.get('mechanical_obstacles')
            or scene['fingerprint']!=now['fingerprint'] or inventory(scene)!=inventory(now)
            or any(k in p for k in ('keep_outline','outline_job_id','placement_job_id'))
            or p.get('critical_connections') or p.get('gap_mm',.25)!=.25 or p.get('edge_margin_mm',.25)!=.25):
        raise ValueError('Require a fresh matching PCB snapshot and explicit compact_board targets')
    prior = p.get('placement_plan_id')
    if 'placement_plan_id' in p:
        if not prior or any(k in p for k in ('board','placements','fixed_refs','on_board_refs',
                'edge_refs','left_edge_refs','half_turn_refs','allow_staging','outline_id')):
            raise ValueError('Use only the verified placement_plan_id and its PCB snapshot for shrink')
        if w.store.operation_receipt('pcb-compact-shrink:'+prior) is not None:
            raise ValueError('Shrink was already attempted. Inspect the existing receipt')
        first,pads = await _placed(w,p,prior,scene)
        spec,review = first['spec'],first['review']
        stage = 'shrink'
    else:
        spec = {k:p[k] for k in ('outline_id','board','placements','fixed_refs','edge_refs',
                                  'left_edge_refs','on_board_refs')}
        spec.update(half_turn_refs=p.get('half_turn_refs',[]),allow_staging=p.get('allow_staging',False))
        review = layout(scene,spec)
        stage = 'placement'
    native = await _outline(w,p,scene,spec['outline_id'],review['before'])
    summary = dict(state='blocked',mode='compact_board',stage=stage,outline_proof=native,
                   resize_allowed=stage=='shrink',target_board=review['board'],
                   outline_id=spec['outline_id'],before=review['before'],after=review['after'],
                   allow_staging=spec['allow_staging'],issues=review['issues'],
                   fixed_refs=review['fixed_refs'],left_offsets_mm=review['left_offsets_mm'],
                   protected_fills=review['protected_fills'],on_board_refs=review['on_board_refs'],
                   half_turn_refs=review['half_turn_refs'],temporary_steps=review['temporary_steps'] if not prior else [],
                   targets=review['targets'] if not prior else [],changes=1 if prior else len(review['targets']),
                   step_refs=[t['ref'] for t in review['steps']] if not prior else [],
                   coverage='0.25 mm footprint and pad envelopes. No routing, silk, mechanical or DRC certification.')
    if review['issues']:
        return summary
    if not prior:
        pads = await measure(w,p,scene,review)
    plan = dict(kind='pcb-placement-plan',mode='compact_board',stage=stage,spec=spec,review=review,
                document=scene['document'],session=p['session'],fingerprint=scene['fingerprint'],
                snapshot_id=p['snapshot_id'],outline_proof=native,bounds=pads,placement_plan_id=prior)
    key = w.store.save('pcb-placement-plan',plan)
    return dict(summary,state='ready',plan_id=key,measured_pads=len(pads),placement_plan_id=prior)


def _authorize(p,plan):
    review = plan['review']
    if (p.get('mode')!='compact_board' or plan['session']!=p['session'] or p.get('stage')!=plan['stage']
            or review['issues'] or 'keep_outline' in p or type(p.get('save',False)) is not bool
            or any(k in p for k in ('board','placements','fixed_refs','outline_job_id','placement_job_id'))):
        raise ValueError('Confirm the reviewed compact_board mode, session and exact stage')
    if plan['stage']=='placement':
        turns = p.get('half_turn_refs',[])
        if (p.get('save') or 'placement_plan_id' in p or 'confirm_outline' in p
                or confirmed_refs(p.get('on_board_refs'))!=review['on_board_refs']
                or (confirmed_refs(turns) if turns!=[] else [])!=review['half_turn_refs']
                or p.get('allow_staging',False) is not plan['spec']['allow_staging']):
            raise ValueError('Repeat the exact placement and staging permissions. No save during placement')
    elif (plan['stage']!='shrink' or p.get('confirm_outline')!=review['after']
          or p.get('placement_plan_id')!=plan['placement_plan_id']
          or any(k in p for k in ('on_board_refs','allow_staging','half_turn_refs'))):
        raise ValueError('Confirm the exact reviewed outline path and original placement_plan_id')


async def apply_compact(w,p,plan,before):
    _authorize(p,plan)
    lease = require_exclusive_editor_control(w.service,p)['lease_id']
    spec,review = plan['spec'],plan['review']
    uid,stage,key = spec['outline_id'],plan['stage'],p['plan_id']
    original = w.store.get(plan['snapshot_id'])
    if inventory(original)!=inventory(before):
        raise ValueError('Source changed since compact plan')
    receipt_id = _receipt(key) if stage=='placement' else 'pcb-compact-shrink:'+plan['placement_plan_id']
    log = dict(state='preflight',stage=stage,plan_id=key,pending_id=None,changed_ids=[],saved=False,save_attempted=False)

    def journal(**fields):
        log.update(fields)
        w.store.operation_receipt(receipt_id,log)

    async def guard():
        await w.check_target(p)
        if require_exclusive_editor_control(w.service,p)['lease_id']!=lease:
            raise ValueError('PCB lease changed')

    async def read():
        await guard()
        snap = await w.pcb_scene({**p,'include_pads':True,'mechanical_ids':[]})
        return snap['snapshot_id'],w.store.get(snap['snapshot_id'])

    async def check_shrink(scene):
        verify_record_delta(original,scene,uid,review['after'],{})
        old,actual = devices(original),devices(scene)
        if old.keys()!=actual.keys():
            raise ValueError('Component inventory changed during shrink')
        for r,c in old.items():
            verify_pose(c,actual[r],dict(x=c['X'],y=c['Y']),measured=True)
        if await measure(w,p,scene,review,final=True)!=plan['bounds']:
            raise ValueError('Pad geometry changed during shrink')
        return await _outline(w,p,scene,uid,review['after'])

    await guard()
    if w.store.operation_receipt(receipt_id) is not None:
        raise ValueError('Compact plan already attempted. Inspect its receipt. Never replay')
    journal()
    try:
        _,live = await read()
        _same_scene(original,live)
        if await _outline(w,p,live,uid,review['before'])!=plan['outline_proof']:
            raise ValueError('Original board proof changed')
        if stage=='placement':
            if layout(live,spec)!=review or await measure(w,p,live,review)!=plan['bounds']:
                raise ValueError('Reviewed placement changed')
        else:
            first,pads = await _placed(w,p,plan['placement_plan_id'],live)
            if first['review']!=review or first['spec']!=spec or pads!=plan['bounds']:
                raise ValueError('Verified placement changed before shrink')
        await guard()
        backup = await w.backup({**p,'kind':'pcb'})
        if not backup.get('backup_id') or backup['fingerprint']!=before['fingerprint']:
            raise ValueError('Backup does not match reviewed PCB')
        journal(backup_id=backup['backup_id'])
        if stage=='placement':
            parts = devices(original)
            last = {}
            for step in review['steps']:
                pid,pos,c = step['primitive_id'],step['after'],parts[step['ref']]
                await guard()
                actual = plain(await w.api(p,'pcb_PrimitiveComponent.get',[pid]))
                check_native(c,actual,last.get(pid,dict(x=c['X'],y=c['Y'])))
                await guard()
                journal(state='editing',pending_id=pid,step=len(log['changed_ids'])+1)
                await w.api(p,'pcb_PrimitiveComponent.modify',[pid,pos])
                check_native(c,plain(await w.api(p,'pcb_PrimitiveComponent.get',[pid])),pos)
                last[pid] = pos
                journal(changed_ids=log['changed_ids']+[pid],pending_id=None)
        else:
            polygon = await w.api(p,'pcb_MathPolygon.createPolygon',[review['after']])
            if not polygon.get('$handle') or polygon['source']!=review['after']:
                raise ValueError('Native polygon differs from reviewed cut')
            await guard()
            if inventory(await w.pcb_capture(p))!=inventory(original):
                raise ValueError('PCB changed before shrink')
            await guard()
            journal(state='editing',pending_id=uid)
            await w.api(p,'pcb_PrimitivePolyline.modify',[uid,{'polygon':{'$handle':polygon['$handle']}}])
            journal(changed_ids=[uid],pending_id=None)
        sid,post = await read()
        journal(snapshot_id=sid,after_fingerprint=post['fingerprint'])
        if stage=='placement':
            hidden = check_source(original,post,review,uid)
            measured = await measure(w,p,post,review,final=True)
            check_placement(original,post,review,plan['bounds'],measured)
            if await _outline(w,p,post,uid,review['before'])!=plan['outline_proof']:
                raise ValueError('Outline changed during placement')
            journal(outline_unchanged=True,retained_hidden_designators=hidden,
                    moved_refs=review['on_board_refs'],half_turn_refs=review['half_turn_refs'])
        else:
            result = await check_shrink(post)
            journal(outline_verified=True,native_size_mm=result['native_size_mm'])
            if p.get('save'):
                await guard()
                if inventory(await w.pcb_capture(p))!=inventory(post):
                    raise ValueError('PCB changed before save')
                await guard()
                journal(save_attempted=True)
                if await w.api(p,'pcb_Document.save') is not True:
                    raise ValueError('Save was not acknowledged')
                journal(saved=True)
                saved_id,saved = await read()
                journal(saved_snapshot_id=saved_id,saved_fingerprint=saved['fingerprint'])
                await check_shrink(saved)
        journal(state='completed',verified=True,pad_nets_preserved=True,fixed_count=len(review['fixed_refs']))
    except Exception as exc:
        journal(state='needs_review' if log['state']=='editing' else 'failed',error=str(exc),
                recovery='Inspect backup, receipt and live PCB. Never replay unconfirmed operations.')
    return dict(log,receipt_id=receipt_id,artifact_id=w.store.save('pcb-placement-result',log))

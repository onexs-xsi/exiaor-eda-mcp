"""Two independently reviewed, single-use PCB stages for preserve_fixed."""
from .document_close_control import require_exclusive_editor_control
from .pcb_geometry import component_identity, number
from .pcb_partial_geometry import EPS, confirmed_refs, devices, evaluate, inventory
from .workflow_helpers import plain
from .pcb_outline_proof import check_normalization, fixed_outline, native_rectangle, recover_outline
from .pcb_pad_measurement import confirm_center, measure_translations, measure_drilled_pads


def verify_record_delta(before, after, outline_id, path, moves, *, proven_normal=False):
    old, new = inventory(before), inventory(after)
    retained_hidden = []
    if old.keys() != new.keys():
        raise ValueError('PCB object inventory changed')
    for (kind, uid), props in old.items():
        actual = new[kind, uid]
        expected = dict(props)
        if kind == 'POLY' and uid == outline_id:
            expected['path'] = path
            if props.get('polyType') != actual.get('polyType'):
                restored = (proven_normal and moves and props.get('polyType') == 'NORMAL'
                            and props.get('layerId') == 11 and props.get('path') == path
                            and actual.get('polyType') == 'BOARD_OUTLINE')
                if not restored:
                    check_normalization(old, new, uid, path, moves)
                expected['polyType'] = actual['polyType']
        if kind == 'COMPONENT' and uid in moves:
            expected.update(moves[uid])
        if kind == 'ATTR' and props.get('parentId') in moves:
            parent = props['parentId']
            # A hidden label may stay exactly where it was. Never infer an
            # arbitrary translation, tolerate one changed axis or alter silk.
            if (actual == props and props.get('key') == 'Designator' and props.get('layerId') == 3
                    and props.get('keyVisible') is False and props.get('valueVisible') is False
                    and props.get('x') is not None and props.get('y') is not None):
                retained_hidden.append(uid)
                continue
            for axis in 'xy':
                if props.get(axis) is not None:
                    expected[axis] += moves[parent][axis]-old['COMPONENT', parent][axis]
        if kind in ('ATTR', 'COMPONENT') and expected != props:
            for axis in 'xy':
                if expected.get(axis) is not None and abs(number(actual[axis])-expected[axis]) <= EPS:
                    expected[axis] = actual[axis]
        if expected != actual:
            raise ValueError(f'Unverified PCB source change: {kind} {uid}')
    return retained_hidden


def verify_pose(old, new, pos, measured=False, *, pad_bounds=None, prior_bounds=None):
    if (component_identity(old) != component_identity(new) or old['PrimitiveLock'] != new['PrimitiveLock']
            or any(abs(number(new[a])-pos[a.lower()]) > EPS for a in 'XY')):
        raise ValueError(f'Unexpected identity, pad assignments or pose: {old["Designator"]}')
    if not measured:
        return
    delta = {k: pos[k.lower()]-old[k] for k in 'XY'}
    if any(abs(new['bbox'][k]-v-delta[k[-1]]) > EPS for k, v in old['bbox'].items()):
        raise ValueError(f'Unexpected envelope: {old["Designator"]}')
    for group in ('pad_geometry', 'internal_vias'):
        previous = {a['PrimitiveId']: a for a in old[group]}
        current = {a['PrimitiveId']: a for a in new[group]}
        if (previous.keys() != current.keys() or len(previous) != len(old[group])
                or len(current) != len(new[group])):
            raise ValueError(f'Unexpected {group} inventory')
        for key, a in previous.items():
            b = current[key]
            aligned = all(abs(number(b[k])-number(a[k])-delta[k]) <= EPS for k in 'XY')
            if (not aligned or key in (prior_bounds or {})) and group == 'pad_geometry' and pad_bounds and key in pad_bounds:
                aligned = confirm_center(a, b, old['PrimitiveId'], delta, pad_bounds[key],
                                         prior=(prior_bounds or {}).get(key))
            if not aligned or {**a, 'X': b['X'], 'Y': b['Y']} != b:
                raise ValueError(f'Unexpected {group} change: {key}')


async def verify_outline(w, p, spec, path, width):
    uid = spec['outline_id']
    row = await w.api(p, 'pcb_PrimitivePolyline.get', [uid])
    if (not row or row.get('PrimitiveId') != uid or row.get('Layer') != 11
            or row.get('PrimitiveLock') is not False or row.get('Net')
            or row.get('LineWidth') != width or row['Polygon']['source'] != path):
        raise ValueError('Native outline differs from the reviewed rectangle')


async def plan_partial(w, p):
    await w.check_target(p)
    scene = w.store.get(p['snapshot_id'])
    current = await w.pcb_capture(p)
    if (scene.get('kind') != 'pcb' or current['fingerprint'] != scene['fingerprint']
            or scene['document'].get('id') != p['document_id']
            or scene['document'].get('project_id') != p['project_id']
            or inventory(current) != inventory(scene) or scene.get('mechanical_obstacles')):
        raise ValueError('Use a fresh, matching PCB snapshot without additional obstacles')
    if p.get('critical_connections') or p.get('gap_mm', .25) != .25 or p.get('edge_margin_mm', .25) != .25:
        raise ValueError('preserve_fixed supports explicit positions with 0.25 mm clearances only')
    keep = p.get('keep_outline', False)
    if 'on_board_refs' in p and keep is not True:
        raise ValueError('on_board_refs requires keep_outline=true')
    if type(keep) is not bool or (keep and ('placement_job_id' in p or 'outline_job_id' in p)):
        raise ValueError('Use keep_outline=true only with fresh placement coordinates and no recovery job')
    if 'placement_job_id' in p:
        from .pcb_placement_recovery import plan_save
        return await plan_save(w, p, scene)
    proof = None
    if 'outline_job_id' in p:
        spec, proof = await recover_outline(w, p, scene, p['outline_job_id'])
    else:
        spec = {k: p[k] for k in ('outline_id', 'fixed_refs', 'board', 'placements')}
        spec['edge_refs'] = p.get('edge_refs', [])
        if 'on_board_refs' in p:
            spec['on_board_refs'] = confirmed_refs(p['on_board_refs'])
        if keep:
            proof = await fixed_outline(w, p, scene, spec)
    review = evaluate(scene, spec, verified_outline=(proof or {}).get('outline_id'))
    if keep and (review['stage'] != 'placement' or review['before'] != review['after']):
        raise ValueError('A fixed board plan cannot alter the outline')
    await verify_outline(w, p, spec, review['before'], review['width'])
    result = {k: v for k, v in review.items() if k != 'changes'}
    if proof:
        result['outline_proof'] = proof
    if 'on_board_refs' in spec:
        result['on_board_refs'] = spec['on_board_refs']
    result.update(candidate_moves=len(review['changes']),
                  changes=1 if review['stage'] == 'outline' else len(review['changes']))
    if review['issues']:
        return dict(result, state='blocked')
    if keep:
        proof['drilled_pad_bounds'] = await measure_drilled_pads(w, p, scene, review['changes'])
        result.update(keep_outline=True, targets=review['changes'])
    plan = dict(kind='pcb-placement-plan', mode='preserve_fixed', session=p['session'],
                document=current['document'], fingerprint=current['fingerprint'], spec=spec,
                snapshot_id=p['snapshot_id'], review=review, outline_proof=proof)
    return dict(result, state='ready', plan_id=w.store.save('pcb-placement-plan', plan))


async def apply_partial(w, p, plan, before):
    spec, review = plan['spec'], plan['review']
    stage = review['stage']
    if (p.get('stage') != stage or p['session'] != plan['session'] or review['issues']
            or type(p.get('save', False)) is not bool or (p.get('save') and stage != 'placement')):
        raise ValueError('Confirm the exact session and stage. Only final placement may request a save')
    lease = require_exclusive_editor_control(w.service, p)['lease_id']
    original = w.store.get(plan['snapshot_id'])
    if inventory(before) != inventory(original):
        raise ValueError('Source records changed since review')
    parts = devices(original)
    receipt_id = 'pcb-preserve-fixed:'+p['plan_id']
    log = dict(stage=stage, plan_id=p['plan_id'], changed_ids=[], saved=False, save_attempted=False)

    def journal(**fields):
        log.update(fields)
        w.store.operation_receipt(receipt_id, log)

    async def guard():
        await w.check_target(p)
        if require_exclusive_editor_control(w.service, p)['lease_id'] != lease:
            raise ValueError('PCB lease changed')

    async def read_scene():
        info = await w.pcb_scene({**p, 'include_pads': True, 'mechanical_ids': []})
        return info['snapshot_id'], w.store.get(info['snapshot_id'])

    await guard()
    if w.store.operation_receipt(receipt_id) is not None:
        raise ValueError('Plan already attempted. Inspect the receipt and replan')
    journal(state='preflight')
    try:
        _, live = await read_scene()
        proof = plan.get('outline_proof')
        keep = (proof or {}).get('method') == 'fixed_native_rectangle'
        if keep:
            if stage != 'placement' or review['before'] != review['after']:
                raise ValueError('Expected an unchanged board and placement stage')
            fresh = await fixed_outline(w, p, live, spec)
            fresh['drilled_pad_bounds'] = await measure_drilled_pads(w, p, live, review['changes'])
            if fresh != proof:
                raise ValueError('Current board or drilled pad evidence changed')
            journal(keep_outline=True)
            if 'on_board_refs' in spec:
                journal(on_board_refs=spec['on_board_refs'])
        elif proof:
            recovered = await recover_outline(w, p, live, proof['job_id'])
            if recovered != (spec, proof) or stage != 'placement':
                raise ValueError('Outline recovery evidence changed')
        if (inventory(live) != inventory(before)
                or evaluate(live, spec, verified_outline=(proof or {}).get('outline_id')) != review):
            raise ValueError('PCB geometry changed since review')
        measured = devices(live)
        for ref, c in parts.items():
            verify_pose(c, measured[ref], dict(x=c['X'], y=c['Y']), measured=True)
        await verify_outline(w, p, spec, review['before'], review['width'])
        backup = await w.backup({**p, 'kind': 'pcb'})
        if not backup.get('backup_id') or backup['fingerprint'] != before['fingerprint']:
            raise ValueError('Backup does not match reviewed PCB')
        journal(backup_id=backup['backup_id'])
        moves = {}
        if stage == 'outline':
            uid = spec['outline_id']
            polygon = await w.api(p, 'pcb_MathPolygon.createPolygon', [review['after']])
            if not polygon.get('$handle') or polygon['source'] != review['after']:
                raise ValueError('Host did not construct the requested polygon')
            await guard()
            journal(state='editing', pending_id=uid)
            await w.api(p, 'pcb_PrimitivePolyline.modify', [uid, {'polygon': {'$handle': polygon['$handle']}}])
            await verify_outline(w, p, spec, review['after'], review['width'])
            journal(changed_ids=[uid], pending_id=None)
        else:
            for change in review['changes']:
                uid, pos, c = change['primitive_id'], change['after'], parts[change['ref']]
                actual = plain(await w.api(p, 'pcb_PrimitiveComponent.get', [uid]))
                verify_pose(c, actual, dict(x=c['X'], y=c['Y']))
                await guard()
                journal(state='editing', pending_id=uid)
                await w.api(p, 'pcb_PrimitiveComponent.modify', [uid, pos])
                verify_pose(c, plain(await w.api(p, 'pcb_PrimitiveComponent.get', [uid])), pos)
                moves[uid] = pos
                journal(changed_ids=list(moves), pending_id=None)
        await guard()
        key, post = await read_scene()
        journal(snapshot_id=key, after_fingerprint=post['fingerprint'])
        hidden = verify_record_delta(before, post, spec['outline_id'], review['after'], moves,
                                     proven_normal=bool(proof) and not keep)
        journal(retained_hidden_designators=hidden)
        await verify_outline(w, p, spec, review['after'], review['width'])
        if proof or inventory(post)['POLY', spec['outline_id']]['polyType'] == 'NORMAL':
            dims = await native_rectangle(w, p, spec['outline_id'], review['after'], review['width'])
            if inventory(await w.pcb_capture(p)) != inventory(post):
                raise ValueError('PCB changed during outline readback')
            journal(normalized_outline_verified=True, native_size_mm=dims)
        observed = devices(post)
        measured = await measure_translations(w, p, parts, post, moves,
                                              prior_bounds=proof['drilled_pad_bounds'] if keep else None)
        journal(rounded_pad_count=len(measured))
        if p.get('save'):
            await guard()
            if inventory(await w.pcb_capture(p)) != inventory(post):
                raise ValueError('PCB changed before save')
            await guard()
            journal(save_attempted=True)
            if await w.api(p, 'pcb_Document.save') is not True:
                raise ValueError('Save was not acknowledged')
            journal(saved=True)
            saved_key, saved = await read_scene()
            journal(saved_snapshot_id=saved_key, saved_fingerprint=saved['fingerprint'])
            saved_hidden = verify_record_delta(before, saved, spec['outline_id'], review['after'], moves,
                                               proven_normal=bool(proof) and not keep)
            if set(saved_hidden) != set(hidden):
                raise ValueError('Hidden designator pose changed during save')
            await verify_outline(w, p, spec, review['after'], review['width'])
            if proof:
                await native_rectangle(w, p, spec['outline_id'], review['after'], review['width'])
                if inventory(await w.pcb_capture(p)) != inventory(saved):
                    raise ValueError('PCB changed during saved board-size verification')
            persisted = devices(saved)
            if persisted.keys() != observed.keys():
                raise ValueError('Component inventory changed during save')
            for ref, c in observed.items():
                verify_pose(c, persisted[ref], dict(x=c['X'], y=c['Y']), measured=True)
        if keep:
            journal(outline_unchanged=True)
        journal(state='completed', verified=True, fixed_count=len(review['fixed_refs']), pad_nets_preserved=True)
    except Exception as exc:
        journal(state='needs_review' if log['state'] == 'editing' else 'failed', error=str(exc),
                recovery='Read back the current PCB and inspect the receipt and backup. Never replay this plan.')
    return dict(log, receipt_id=receipt_id, artifact_id=w.store.save('pcb-placement-result', log))

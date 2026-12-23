"""Two independently reviewed, single-use PCB stages for preserve_fixed."""
from .document_close_control import require_exclusive_editor_control
from .pcb_geometry import component_identity, number
from .pcb_partial_geometry import EPS, devices, evaluate, inventory
from .workflow_helpers import plain


def verify_record_delta(before, after, outline_id, path, moves):
    old, new = inventory(before), inventory(after)
    if old.keys() != new.keys():
        raise ValueError('PCB object inventory changed')
    for (kind, uid), props in old.items():
        actual = new[kind, uid]
        expected = dict(props)
        if kind == 'POLY' and uid == outline_id:
            expected['path'] = path
        if kind == 'COMPONENT' and uid in moves:
            expected.update(moves[uid])
        if kind == 'ATTR' and props.get('parentId') in moves:
            parent = props['parentId']
            for axis in 'xy':
                if props.get(axis) is not None:
                    expected[axis] += moves[parent][axis]-old['COMPONENT', parent][axis]
        if kind in ('ATTR', 'COMPONENT') and expected != props:
            for axis in 'xy':
                if expected.get(axis) is not None and abs(number(actual[axis])-expected[axis]) <= EPS:
                    expected[axis] = actual[axis]
        if expected != actual:
            raise ValueError(f'Unverified PCB source change: {kind} {uid}')


def verify_pose(old, new, pos, measured=False):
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
            if (any(abs(number(b[k])-number(a[k])-delta[k]) > EPS for k in 'XY')
                    or {**a, 'X': b['X'], 'Y': b['Y']} != b):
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
    spec = {k: p[k] for k in ('outline_id', 'fixed_refs', 'board', 'placements')}
    spec['edge_refs'] = p.get('edge_refs', [])
    review = evaluate(scene, spec)
    await verify_outline(w, p, spec, review['before'], review['width'])
    result = {k: v for k, v in review.items() if k != 'changes'}
    result.update(candidate_moves=len(review['changes']),
                  changes=1 if review['stage'] == 'outline' else len(review['changes']))
    if review['issues']:
        return dict(result, state='blocked')
    plan = dict(kind='pcb-placement-plan', mode='preserve_fixed', session=p['session'],
                document=current['document'], fingerprint=current['fingerprint'], spec=spec,
                snapshot_id=p['snapshot_id'], review=review)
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
        if inventory(live) != inventory(before) or evaluate(live, spec) != review:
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
        verify_record_delta(before, post, spec['outline_id'], review['after'], moves)
        await verify_outline(w, p, spec, review['after'], review['width'])
        observed = devices(post)
        if parts.keys() != observed.keys():
            raise ValueError('Component inventory changed')
        for ref, c in parts.items():
            pos = moves.get(c['PrimitiveId'], dict(x=c['X'], y=c['Y']))
            verify_pose(c, observed[ref], pos, measured=True)
        if p.get('save'):
            await guard()
            if (await w.pcb_capture(p))['fingerprint'] != post['fingerprint']:
                raise ValueError('PCB changed before save')
            journal(save_attempted=True)
            if await w.api(p, 'pcb_Document.save') is not True:
                raise ValueError('Save was not acknowledged')
            journal(saved=True)
            verify_record_delta(before, await w.pcb_capture(p), spec['outline_id'], review['after'], moves)
        journal(state='completed', verified=True, fixed_count=len(review['fixed_refs']), pad_nets_preserved=True)
    except Exception as exc:
        journal(state='needs_review' if log['state'] == 'editing' else 'failed', error=str(exc),
                recovery='Read back the current PCB and inspect the receipt and backup. Never replay this plan.')
    return dict(log, receipt_id=receipt_id, artifact_id=w.store.save('pcb-placement-result', log))

"""Read-only recovery of an acknowledged placement and one guarded save."""
from .document_close_control import require_exclusive_editor_control
from .pcb_outline_proof import native_rectangle, recover_outline
from .pcb_pad_measurement import measure_translations
from .pcb_partial import verify_outline, verify_pose, verify_record_delta
from .pcb_partial_geometry import devices, evaluate, inventory
from .store import fingerprint


def _save_key(job_id):
    # A new preview cannot grant a second save against the same placement.
    return 'pcb-placement-save:'+job_id


def _same_components(expected, scene):
    old, new = devices(expected), devices(scene)
    if old.keys() != new.keys():
        raise ValueError('PCB component inventory changed since placement')
    for ref, c in old.items():
        verify_pose(c, new[ref], dict(x=c['X'], y=c['Y']), measured=True)


def _original(w, p, job_id):
    job = w.store.job(job_id) or {}
    client = (w.service.coordinator.current() or {}).get('client') or p.get('_client') or {}
    result = job.get('result') or {}
    keys = ('session', 'project_id', 'document_id')
    if (not job_id or job.get('id') != job_id or job.get('state') != 'finished'
            or job.get('operation') != 'pcb.placement_apply' or result.get('stage') != 'placement'
            or any(not p.get(k) or job.get(k) != p[k] for k in keys)
            or not client.get('id') or client['id'] != (job.get('owner') or {}).get('id')):
        raise ValueError('Use the original placement job, caller, session, project and PCB')
    req = w.store.get(job['input_artifact_id'])
    args = req['parameters']
    plan_id = result['plan_id']
    if (req['operation'] != job['operation'] or args.get('stage') != 'placement'
            or args.get('plan_id') != plan_id or args.get('exclusive_editor_control') is not True
            or args.get('save') is not True or any(args.get(k) != p[k] for k in keys)):
        raise ValueError('Original placement did not request this save')
    key = 'pcb-preserve-fixed:'+plan_id
    receipt = w.store.operation_receipt(key)
    if (not receipt or result.get('receipt_id') != key
            or w.store.get(result['artifact_id']) != receipt
            or {k: v for k, v in result.items() if k not in ('receipt_id', 'artifact_id')} != receipt
            or receipt.get('pending_id', True) is not None or receipt.get('save_attempted') is not False
            or receipt.get('saved') is not False or receipt.get('state') != 'needs_review'
            or not str(receipt.get('error')).startswith('Unexpected pad_geometry change: ')
            or receipt.get('normalized_outline_verified') is not True):
        raise ValueError('Expected a completed translation with no save attempt or pending write')
    plan = w.store.get(plan_id)
    review = plan['review']
    if (plan.get('mode') != 'preserve_fixed' or plan['kind'] != 'pcb-placement-plan'
            or plan['session'] != p['session'] or not (plan.get('outline_proof') or {}).get('job_id')
            or review['stage'] != 'placement' or review['issues'] or not review['changes']
            or receipt['changed_ids'] != [x['primitive_id'] for x in review['changes']]):
        raise ValueError('Incomplete or unverified placement changes')
    return plan, receipt


async def _confirm(w, p, scene, job_id):
    plan, receipt = _original(w, p, job_id)
    original = w.store.get(plan['snapshot_id'])
    backup = w.store.get(receipt['backup_id'])
    post = w.store.get(receipt['snapshot_id'])
    if (any(s['document'] != scene['document'] for s in (original, backup, post, plan))
            or original['fingerprint'] != backup['fingerprint'] or original['fingerprint'] != plan['fingerprint']
            or inventory(original) != inventory(backup) or inventory(post) != inventory(scene)
            or post['fingerprint'] != receipt['after_fingerprint'] or scene['fingerprint'] != post['fingerprint']):
        raise ValueError('Placement backup, original readback or current PCB differs')
    _same_components(post, scene)
    spec, outline = await recover_outline(w, p, original, plan['outline_proof']['job_id'],
                                          current_placement=scene)
    uid = spec['outline_id']
    review = evaluate(original, spec, verified_outline=uid)
    if (outline != plan['outline_proof'] or spec != plan['spec'] or review != plan['review']
            or receipt.get('native_size_mm') != outline['native_size_mm']):
        raise ValueError('Original outline or placement plan no longer matches')
    await verify_outline(w, p, spec, review['after'], review['width'])
    moves = {r['primitive_id']: r['after'] for r in review['changes']}
    hidden = verify_record_delta(backup, scene, uid, review['after'], moves, proven_normal=True)
    if sorted(hidden) != sorted(receipt['retained_hidden_designators']):
        raise ValueError('Hidden designator state changed')
    boxes = await measure_translations(w, p, devices(original), scene, moves)
    failed_pad = receipt['error'].removeprefix('Unexpected pad_geometry change: ')
    if failed_pad not in boxes:
        raise ValueError('Original pad mismatch was not explained by native rounding')
    proof = dict(state='verified', job_id=job_id, original_state=receipt['state'],
                 translated=len(moves), fixed=len(review['fixed_refs']), rounded_pads=len(boxes),
                 pad_nets=scene['record_counts']['PAD_NET'], native_size_mm=outline['native_size_mm'],
                 saved=False, save_attempted=False, source_fingerprint=scene['fingerprint'],
                 evidence=fingerprint([receipt, review, sorted((k, {axis: round(box[axis], 8)
                    for axis in ('minX', 'maxX', 'minY', 'maxY')}) for k, box in boxes.items())]))
    return proof, plan, backup, moves


async def plan_save(w, p, scene):
    if any(k in p for k in ('outline_job_id', 'board', 'placements', 'fixed_refs', 'edge_refs', 'outline_id', 'save')):
        raise ValueError('Only the original placement job and a fresh measured snapshot are accepted')
    job_id = p['placement_job_id']
    proof, _, _, _ = await _confirm(w, p, scene, job_id)
    if w.store.operation_receipt(_save_key(job_id)) is not None:
        raise ValueError('A save against this placement was already attempted. Inspect its receipt')
    plan = dict(kind='pcb-placement-plan', mode='verified_placement_save', stage='save_only',
                session=p['session'], document=scene['document'], fingerprint=scene['fingerprint'],
                snapshot_id=p['snapshot_id'], proof=proof)
    return dict(state='ready', stage='save_only', placement_proof=proof, changes=0, issues=[],
                plan_id=w.store.save('pcb-placement-plan', plan))


async def save_only(w, p, plan, before):
    if (p.get('stage') != 'save_only' or plan.get('stage') != 'save_only' or p.get('save') is not True
            or p['session'] != plan['session'] or any(k in p for k in
                ('placements', 'fixed_refs', 'board', 'outline_job_id', 'placement_job_id'))):
        raise ValueError('Confirm only the verified save_only stage with save=true')
    lease_id = require_exclusive_editor_control(w.service, p)['lease_id']
    job_id = plan['proof']['job_id']
    key = _save_key(job_id)

    async def guard():
        await w.check_target(p)
        if require_exclusive_editor_control(w.service, p)['lease_id'] != lease_id:
            raise ValueError('PCB lease changed')
        if w.store.operation_receipt(key) is not None:
            raise ValueError('Save already attempted. Do not replay')

    async def read():
        info = await w.pcb_scene({**p, 'include_pads': True, 'mechanical_ids': []})
        return info['snapshot_id'], w.store.get(info['snapshot_id'])

    await guard()
    _, scene = await read()
    if inventory(scene) != inventory(before) or inventory(scene) != inventory(w.store.get(plan['snapshot_id'])):
        raise ValueError('PCB changed since save preview')
    proof, original, backup, moves = await _confirm(w, p, scene, job_id)
    if proof != plan['proof']:
        raise ValueError('Native placement evidence changed')
    snap = await w.backup({**p, 'kind': 'pcb'})
    if (not snap.get('backup_id') or snap['fingerprint'] != scene['fingerprint']
            or inventory(w.store.get(snap['backup_id'])) != inventory(scene)):
        raise ValueError('Pre-save backup does not match verified placement')
    await guard()
    log = dict(state='saving', stage='save_only', placement_job_id=job_id, changed_ids=[],
               plan_id=p['plan_id'], backup_id=snap['backup_id'], save_attempted=True, saved=False)
    w.store.operation_receipt(key, log)
    try:
        if await w.api(p, 'pcb_Document.save') is not True:
            raise ValueError('Save was not acknowledged')
        log.update(saved=True)
        w.store.operation_receipt(key, log)
        sid, saved = await read()
        log.update(saved_snapshot_id=sid, saved_fingerprint=saved['fingerprint'])
        spec, review = original['spec'], original['review']
        uid = spec['outline_id']
        hidden = verify_record_delta(backup, saved, uid, review['after'], moves, proven_normal=True)
        prior_hidden = verify_record_delta(backup, scene, uid, review['after'], moves, proven_normal=True)
        if sorted(hidden) != sorted(prior_hidden):
            raise ValueError('Hidden designator changed across save')
        _same_components(scene, saved)
        await verify_outline(w, p, spec, review['after'], review['width'])
        dims = await native_rectangle(w, p, uid, review['after'], review['width'])
        if dims != proof['native_size_mm'] or inventory(await w.pcb_capture(p)) != inventory(saved):
            raise ValueError('Board changed during save verification')
        log.update(state='completed', verified=True, pad_nets_preserved=True,
                   native_size_mm=dims, fixed_count=proof['fixed'])
    except Exception as exc:
        log.update(state='needs_review', error=str(exc),
                   recovery='Inspect save receipt and actual PCB. Never replay the save or placement')
    w.store.operation_receipt(key, log)
    return dict(log, receipt_id=key, artifact_id=w.store.save('pcb-placement-result', log))

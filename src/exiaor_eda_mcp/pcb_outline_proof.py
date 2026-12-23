"""Check a native outline role change against its original, single-use receipt."""
import base64
import re

from .pcb_geometry import number
from .pcb_partial_geometry import EPS, MM, devices, evaluate, inventory, rect


def check_normalization(old, new, uid, path, moves):
    """Permit just the host's role rewrite during an actual downward extension."""
    prev, post = old['POLY', uid], new['POLY', uid]
    x, top, width, height = rect(prev['path'])
    nx, ntop, nw, nh = rect(path)
    layers = [v for (kind, _), v in old.items() if kind == 'LAYER' and v.get('layerId') == 11]
    if (moves or (x, top, width) != (nx, ntop, nw) or nh <= height
            or prev.get('polyType') != 'BOARD_OUTLINE' or prev.get('layerId') != 11
            or post != {**prev, 'path': path, 'polyType': 'NORMAL'}
            or len(layers) != 1 or layers[0].get('layerType') != 'OUTLINE'
            or layers[0].get('use') is not True or layers[0].get('locked') is not False
            or sum(k[0] == 'POLY' for k in old) != 1):
        raise ValueError('Unverified PCB outline role change')


def board_dimensions(file, path):
    """Only trust the independent board-size field of the active PCB info report."""
    if not isinstance(file, dict) or file.get('kind') != 'file':
        raise ValueError('Missing native PCB information report')
    text = base64.b64decode(file['base64'], validate=True).decode('utf-8-sig')
    lines = [s.strip() for s in text.splitlines() if s.strip().startswith('板子尺寸')]
    match = len(lines) == 1 and re.fullmatch(
        r'板子尺寸[:：]\s*(\d+(?:\.\d+)?)mm\s*[x×]\s*(\d+(?:\.\d+)?)mm', lines[0])
    if not match:
        raise ValueError('Expected one native PCB board size in millimetres')
    measured = list(map(float, match.groups()))
    if any(abs(number(v)-dim*MM) > .00050001 for v, dim in zip(measured, rect(path)[2:], strict=True)):
        raise ValueError('Native PCB board size does not confirm the reviewed outline')
    return measured


async def native_rectangle(w, p, uid, path, width):
    """Layer geometry alone cannot establish how the editor treats the board."""
    await w.check_target(p)
    rows = await w.api(p, 'pcb_PrimitivePolyline.getAll', [{'$undefined': True}, 11])
    if (not isinstance(rows, list) or len(rows) != 1 or rows[0].get('PrimitiveId') != uid
            or rows[0].get('PrimitiveType') != 'Polyline' or rows[0].get('Layer') != 11
            or rows[0].get('Net') or rows[0].get('PrimitiveLock') is not False
            or rows[0]['Polygon']['source'] != path or rows[0]['LineWidth'] != width):
        raise ValueError('Expected a unique matching native outline polyline')
    x, top, w0, height = rect(path)
    d = number(width)/2
    bounds = await w.api(p, 'pcb_Primitive.getPrimitivesBBox', [[uid]])
    expected = dict(minX=x-d, maxX=x+w0+d, minY=top-height-d, maxY=top+d)
    if any(abs(number(bounds[k])-v) > EPS for k, v in expected.items()):
        raise ValueError('Native board bounds changed')
    dimensions = board_dimensions(await w.api(p, 'pcb_ManufactureData.getPcbInfoFile'), path)
    await w.check_target(p)
    return dimensions


async def fixed_outline(w, p, scene, spec):
    """Certify the current rectangle independently of any earlier resize job."""
    rows = inventory(scene)
    uid = spec['outline_id']
    layers = [v for (kind, _), v in rows.items() if kind == 'LAYER'
              and (v.get('layerId') == 11 or v.get('layerType') == 'OUTLINE')]
    if (len(layers) != 1 or layers[0].get('layerId') != 11 or layers[0].get('layerType') != 'OUTLINE'
            or layers[0].get('use') is not True or layers[0].get('locked') is not False):
        raise ValueError('Require exactly one enabled unlocked native outline layer')
    outline = rows.get(('POLY', uid), {})
    if (sum(k[0] == 'POLY' for k in rows) != 1 or outline.get('layerId') != 11
            or outline.get('polyType') not in ('NORMAL', 'BOARD_OUTLINE')
            or outline.get('locked') is not False or outline.get('groupId') != 0
            or outline.get('netName') or outline.get('partitionId') or number(outline['width']) <= 0):
        raise ValueError('Require a unique ungrouped outline rectangle with no net')
    path = outline['path']
    x, top, width, height = rect(path)
    actual = dict(x_mm=x*MM, y_mm=(top-height)*MM, width_mm=width*MM, height_mm=height*MM)
    requested = spec['board']
    if (not isinstance(requested, dict) or requested.keys() != actual.keys()
            or any(abs(number(requested[k])-v) > EPS*MM for k, v in actual.items())):
        raise ValueError('keep_outline requires the existing board dimensions and origin')
    dimensions = await native_rectangle(w, p, uid, path, outline['width'])
    if inventory(await w.pcb_capture(p)) != rows:
        raise ValueError('PCB changed during native outline verification')
    return dict(state='verified', method='fixed_native_rectangle', outline_id=uid,
                native_size_mm=dimensions, source_role=outline['polyType'], resize_allowed=False,
                manufacturing_verified=False)


async def recover_outline(w, p, scene, job_id, *, current_placement=None):
    from .pcb_partial import verify_pose, verify_record_delta
    job = w.store.job(job_id) or {}
    result = job.get('result') or {}
    target = ('session', 'project_id', 'document_id')
    client = (w.service.coordinator.current() or {}).get('client') or p.get('_client') or {}
    if (not job_id or job.get('id') != job_id or job.get('state') != 'finished'
            or job.get('operation') != 'pcb.placement_apply' or result.get('stage') != 'outline'
            or any(not p.get(k) or job.get(k) != p[k] for k in target)
            or not client.get('id') or (job.get('owner') or {}).get('id') != client['id']):
        raise ValueError('Use the original outline job, caller, window and PCB')
    req = w.store.get(job['input_artifact_id'])
    args = req['parameters']
    plan_id = result['plan_id']
    if (req['operation'] != job['operation'] or args.get('stage') != 'outline'
            or args.get('plan_id') != plan_id or args.get('exclusive_editor_control') is not True
            or args.get('save') or any(args.get(k) != p[k] for k in target)):
        raise ValueError('Original outline parameters differ')
    receipt_id = 'pcb-preserve-fixed:'+plan_id
    receipt = w.store.operation_receipt(receipt_id)
    if (not receipt or result.get('receipt_id') != receipt_id
            or w.store.get(result['artifact_id']) != receipt
            or {k: v for k, v in result.items() if k not in ('receipt_id', 'artifact_id')} != receipt
            or receipt.get('save_attempted') is not False or receipt.get('saved') is not False
            or receipt.get('pending_id', True) is not None):
        raise ValueError('Missing or inconsistent outline acknowledgement')
    plan = w.store.get(plan_id)
    spec, review = plan['spec'], plan['review']
    uid, path = spec['outline_id'], review['after']
    accepted = ((receipt['state'] == 'needs_review' and
                 receipt.get('error') == f'Unverified PCB source change: POLY {uid}')
                or (receipt['state'] == 'completed' and receipt.get('verified') is True and not receipt.get('error')))
    if (not accepted or receipt['changed_ids'] != [uid] or plan.get('mode') != 'preserve_fixed'
            or plan['kind'] != 'pcb-placement-plan' or plan['session'] != p['session']
            or review['stage'] != 'outline' or review['issues']
            or any(k in p and p[k] != v for k, v in spec.items())):
        raise ValueError('Expected the original confirmed rectangle change and reviewed placement')
    old = w.store.get(plan['snapshot_id'])
    backup = w.store.get(receipt['backup_id'])
    after = w.store.get(receipt['snapshot_id'])
    if (any(v['document'] != scene['document'] for v in (old, backup, after, plan))
            or old['fingerprint'] != plan['fingerprint'] or old['fingerprint'] != backup['fingerprint']
            or scene['fingerprint'] != receipt['after_fingerprint'] or scene['fingerprint'] != after['fingerprint']
            or inventory(old) != inventory(backup) or inventory(after) != inventory(scene)
            or evaluate(old, spec) != review):
        raise ValueError('Original plan, backup, receipt and current PCB must agree')
    verify_record_delta(backup, after, uid, path, {})
    if inventory(after)['POLY', uid]['polyType'] != 'NORMAL':
        raise ValueError('Only the documented board outline role transition can use this receipt')
    parts = devices(old)
    for observed in (devices(after), devices(scene)):
        if parts.keys() != observed.keys():
            raise ValueError('Outline edit changed component inventory')
        for ref, c in parts.items():
            verify_pose(c, observed[ref], dict(x=c['X'], y=c['Y']), measured=True)
    dimensions = await native_rectangle(w, p, uid, path, review['width'])
    expected = scene if current_placement is None else current_placement
    if inventory(await w.pcb_capture(p)) != inventory(expected):
        raise ValueError('PCB changed during native board-size verification')
    return spec, dict(job_id=job_id, outline_id=uid, state='verified', original_state=receipt['state'],
                      native_size_mm=dimensions, source_role='NORMAL', only_height_and_role_changed=True,
                      components=len(parts), saved=False, manufacturing_verified=False)

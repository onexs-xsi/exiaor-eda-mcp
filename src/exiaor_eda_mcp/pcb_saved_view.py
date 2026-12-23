"""Read the active PCB export and compare independent, unversioned native frames."""
import asyncio
import base64
from collections import Counter
from hashlib import sha256
from io import BytesIO

from PIL import Image

from .library_project_cleanup import project_manifest
from .pcb_geometry_preview import preview
from .pcb_partial import verify_record_delta
from .pcb_partial_geometry import devices, inventory
from .pcb_placement_recovery import _original, _same_components
from .store import fingerprint
from .visual_workflows import image_region


# Project archives include extra display configuration and allocation records.
# Only exclude known non-placement tables. Reject unexpected board objects.
DISPLAY = frozenset(('DOCHEAD', 'META', 'PRIMITIVE', 'LAYER_PHYS', 'LAYER', 'RULE_SELECTOR', 'ELE_PLACEHOLDER'))


def verify_export(scene, rows):
    live = inventory(scene)
    select = lambda entries: {k: v for k, v in entries.items() if k[0] not in DISPLAY}
    expected, exported = select(live), select(rows)
    if expected != exported:
        raise ValueError('Project export differs from current PCB objects or properties')
    layers = [v for (kind, _), v in rows.items() if kind == 'LAYER' and v.get('layerId') == 11]
    if len(layers) != 1 or layers[0].get('layerType') != 'OUTLINE':
        raise ValueError('Project export does not identify the board outline layer')
    counts = Counter(k[0] for k in exported)
    if not counts['COMPONENT'] or counts['POLY'] != 1 or counts['COMPONENT'] != len(devices(scene)):
        raise ValueError('Incomplete board export')
    return dict(state='verified', record_counts=dict(counts), excluded_tables=sorted(DISPLAY),
                projection_sha256=fingerprint(sorted(exported.items())),
                scope='Active PCB placement, board geometry and network records. Not cloud or disk confirmation.')


def _export(raw, scene, title):
    doc = scene['document']
    blocks = project_manifest(raw, doc['project_id'], title)['blocks']
    block = blocks.get(('PCB', doc['id']))
    if not block:
        raise ValueError('Project export lacks the exact active PCB')
    return verify_export(scene, {k: v['properties'] for k, v in block['rows'].items()})


def _samples(image, bounds, parts):
    left, right, top, bottom = image_region(bounds)
    width, height = image.size
    sx, sy = width/(right-left), height/(top-bottom)
    if not .01 <= sx <= 100 or abs(sx-sy) > sx*.01:
        raise ValueError('Unusable native camera bounds')
    hits, empty, seen = set(), 0, 0
    for c in parts:
        for pad in c['pad_geometry']:
            if (pad.get('Layer') != 1 or pad.get('Hole') or not pad.get('Pad')
                    or pad['Pad'][0] not in ('RECT', 'OVAL')):
                continue
            x, y = int((pad['X']-left)*sx), int((top-pad['Y'])*sy)
            radius = min(12, int(min(pad['Pad'][1:3])*min(sx, sy)*.35))
            if radius < 3 or min(x, y, width-x, height-y) < 22:
                continue
            seen += 1
            if seen > 30000:
                raise ValueError('Too many native sample points')
            red = 0
            for i in range(x-radius, x+radius+1):
                for j in range(y-radius, y+radius+1):
                    r, g, b, alpha = image.getpixel((i, j))
                    red += int(alpha > 160 and r >= 155 and g < 100 and b < 100)
            fraction = red/(2*radius+1)**2
            if fraction > .25:
                hits.add((c['PrimitiveId'], pad['PrimitiveId']))
            if fraction < .03:
                empty += 1
    return dict(sampled=seen, hits=len(hits), empty=empty, parts_with_hits=len({k[0] for k in hits}))


def inspect_frame(frame, old, scene, moved):
    if frame.get('document') != scene['document'] or frame.get('fingerprint') != scene['fingerprint']:
        raise ValueError('Frame belongs to another board or source revision')
    raw = base64.b64decode(frame['base64'], validate=True)
    result = dict(state='inconclusive', sha256=sha256(raw).hexdigest(), frame_verified=False)
    positioning = frame.get('positioning') or {}
    if (positioning.get('state') != 'bounds_cover_request' or not positioning.get('bounds_mil')
            or frame.get('mime') != 'image/png'):
        return result
    with Image.open(BytesIO(raw)) as native:
        if native.format != 'PNG' or native.width*native.height > 24_000_000:
            return result
        pixels = native.convert('RGBA')
    parts = scene['devices']
    bounds = positioning['bounds_mil']
    fixed = _samples(pixels, bounds, [c for c in parts if c['PrimitiveId'] not in moved])
    current = _samples(pixels, bounds, [c for c in parts if c['PrimitiveId'] in moved])
    previous = _samples(pixels, bounds, [c for c in old['devices'] if c['PrimitiveId'] in moved])
    result.update(fixed=fixed, current=current, previous=previous,
                  method='Top pad red pixel samples at reported bounds. Advisory only.')
    # Only flag gross contradictions on a calibrated field. A match is never
    # certification of the frame, nor evidence for changing a PCB.
    if (fixed['hits'] >= 8 and fixed['parts_with_hits'] >= 2 and fixed['hits'] >= fixed['sampled']*.8
            and current['sampled'] >= 12 and current['empty'] == current['sampled']
            and previous['hits'] >= 4 and previous['parts_with_hits'] >= 2):
        result['state'] = 'suspected_stale'
    return result


def frame_key(document, source, digest):
    return 'pcb-render-review:'+fingerprint([document, source, digest])


def _saved(w, p):
    job = w.store.job(p['save_job_id']) or {}
    result = job.get('result') or {}
    client = (w.service.coordinator.current() or {}).get('client') or p.get('_client') or {}
    if (job.get('id') != p['save_job_id'] or job.get('operation') != 'pcb.placement_apply'
            or job.get('state') != 'finished' or result.get('state') != 'completed'
            or result.get('stage') != 'save_only' or result.get('changed_ids') != []
            or not client.get('id') or client['id'] != (job.get('owner') or {}).get('id')
            or any(not p.get(k) or job.get(k) != p[k] for k in ('session', 'project_id', 'document_id'))
            or any(result.get(k) is not True for k in ('saved', 'verified', 'save_attempted', 'pad_nets_preserved'))):
        raise ValueError('Use the original caller and its verified PCB save-only job')
    receipt = w.store.operation_receipt('pcb-placement-save:'+result['placement_job_id'])
    if (not receipt or result.get('receipt_id') != 'pcb-placement-save:'+result['placement_job_id']
            or receipt != w.store.get(result['artifact_id'])
            or receipt != {k: v for k, v in result.items() if k not in ('receipt_id', 'artifact_id')}):
        raise ValueError('Inconsistent native save receipt')
    plan, _ = _original(w, p, result['placement_job_id'])
    saved = w.store.get(result['saved_snapshot_id'])
    old = w.store.get(plan['snapshot_id'])
    if (saved['fingerprint'] != result['saved_fingerprint'] or old['fingerprint'] != plan['fingerprint']
            or saved['document'] != old['document']):
        raise ValueError('Invalid saved placement snapshots')
    return old, saved, plan


async def saved_layout(w, p):
    ids = p.get('image_artifact_ids', [])
    if (not isinstance(ids, list) or len(ids) > 3 or not all(isinstance(key, str) and key for key in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('Provide up to three native PCB image artifacts')
    old, saved, plan = _saved(w, p)

    async def target():
        doc = await w.check_target(p)
        project = await w.api(p, 'dmt_Project.getCurrentProjectInfo')
        if (doc.get('documentType') != 3 or doc.get('tabId') != saved['document']['tab_id']
                or not project or project.get('uuid') != p['project_id'] or not project.get('friendlyName')):
            raise ValueError('Active PCB or project changed during export review')
        return project['friendlyName']

    title = await target()
    info = await w.pcb_scene({**p, 'kind': 'pcb', 'include_pads': True, 'mechanical_ids': []})
    scene = w.store.get(info['snapshot_id'])
    if (scene['document'] != saved['document'] or scene['fingerprint'] != saved['fingerprint']
            or inventory(scene) != inventory(saved)):
        raise ValueError('The current PCB differs from the saved source')
    _same_components(saved, scene)
    review = plan['review']
    moves = {item['primitive_id']: item['after'] for item in review['changes']}
    verify_record_delta(old, scene, plan['spec']['outline_id'], review['after'], moves, proven_normal=True)
    raw = await w.api(p, 'sys_FileManager.getProjectFileByProjectUuid',
                      [p['project_id'], 'exiaor_eda_mcp_pcb_check', {'$undefined': True}, 'epro2'])
    export = await asyncio.to_thread(_export, raw, scene, title)
    frames = []
    for key in ids:
        image = w.store.get(key, kind='pcb-image')
        evidence = await asyncio.to_thread(inspect_frame, image, old, scene, moves)
        frames.append(dict(artifact_id=key, **evidence))
    matches = []
    if frames:
        blob = await w.api(p, 'dmt_EditorControl.getCurrentRenderedAreaImage', [scene['document']['tab_id']])
        if isinstance(blob, dict) and blob.get('base64'):
            digest = sha256(base64.b64decode(blob['base64'], validate=True)).hexdigest()
            matches = [f['artifact_id'] for f in frames if f['sha256'] == digest]
    if title != await target() or inventory(await w.pcb_capture(p)) != inventory(scene):
        raise ValueError('Active PCB changed during project comparison')
    image = await preview(w, p, scene)
    result = dict(state='verified', verification_scope='saved PCB placement in project export only',
                  save_job_id=p['save_job_id'], snapshot_id=info['snapshot_id'],
                  fingerprint=scene['fingerprint'], project_export=export, frame_verified=False,
                  comparison_frames=frames, current_bitmap_matches=matches, moved=len(moves),
                  fixed=len(scene['devices'])-len(moves), geometry_preview={k: v for k, v in image.items() if k != 'base64'})
    key = w.store.save('pcb-saved-layout-review', result)
    for frame in frames:
        if frame['state'] == 'suspected_stale':
            w.store.operation_receipt(frame_key(scene['document'], scene['fingerprint'], frame['sha256']),
                                        dict(review_id=key, geometry_artifact_id=image['artifact_id']))
    return dict(result, artifact_id=key)

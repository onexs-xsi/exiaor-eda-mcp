"""Measured automatic layout with immutable plans and one-shot durable writes.

The dispatch layer owns the host/project lease and persistent apply job. Native
netlist generation can Save All: establish and back up its complete scope before
semantic capture, as well as before source submission. No failure triggers an
automatic replay, restore, second save, close, or open.
"""
import asyncio
import base64
from copy import deepcopy
import io
import math
from hashlib import sha256
from pathlib import Path

from PIL import Image

from .document_persistence import (prepare_schematic_save, save_prepared_schematic,
                                   _current_save_scope)
from .document_refresh import _plain
from .editor_inventory import compact_editor_tabs
from .native_workflows import verify_native, connectivity_signature
from .jobs import JobCancelled
from .schematic_auto_layout import (auto_layout_plan, verify_auto_layout,
                                    layout_metrics, _contacts, _wire_body_contacts)
from .store import fingerprint
from .visual_workflows import image_region
from .native_svg_render import projection
from .native_svg_capture import _typed, _host, capture_export_view


OPTIONS = ('region', 'gap', 'grid', 'candidate_limit', 'evaluation_budget')


def _target(saved, p):
    doc = saved.get('document') or {}
    if doc.get('id') != p.get('document_id') or doc.get('project_id') != p.get('project_id'):
        raise ValueError('Automatic layout plan belongs to another page/project')


def _scene_geometry(scene):
    if scene.get('warnings'):
        raise ValueError('Complete measured scene required; warnings prevent acceptance')
    objects = scene.get('objects')
    if not isinstance(objects, list) or not objects or len({o['id'] for o in objects}) != len(objects):
        raise ValueError('Complete unique measured geometry is required')
    return {o['id']: {k: deepcopy(o[k]) for k in ('kind', 'parent_id', 'bbox', 'points') if k in o}
            for o in objects}


def _near(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isfinite(left) and math.isfinite(right) and abs(left-right) <= 1e-6
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_near(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_near(a,b) for a,b in zip(left,right))
    return type(left) is type(right) and left == right


async def capture_scene(w, p, *, provisional_netlist=None):
    """Capture complete semantic source + host geometry, bracketing source drift.

    Caller must have prepared the Save All scope before invoking this helper,
    since the native manufacturing netlist getter may save editors.
    """
    await w.check_target(p)
    q = {**p, 'kind':'sch', 'semantic':True, 'include_pins':True}
    if provisional_netlist is None:
        before = await w.semantic_snapshot(q)
    else:
        # Native netlist generation may save editors. Read all source, identity,
        # pins and geometry first, using the baseline netlist only provisionally.
        # auto_apply must subsequently verify a fresh native project netlist.
        before = await w.capture(q)
        components = _plain(await w.api(q,'sch_PrimitiveComponent.getAll'))
        if not isinstance(components,list) or len(components)>250:
            raise ValueError('Complete bounded native components are required')
        before['components_runtime']=components
        before['devices']=[deepcopy(c) for c in components if c.get('ComponentType')=='part']
        for c in before['devices']:
            c['pins']=_plain(await w.api(q,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[c['PrimitiveId']]))
        before['project_netlist']=deepcopy(provisional_netlist)
    scene = await w.visual_scene({**q, 'primitive_ids':[], 'max_objects':1000})
    stable = await w.capture(q)
    _target(before, p); _target(scene, p)
    if before['fingerprint'] != stable['fingerprint'] or scene['fingerprint'] != before['fingerprint']:
        raise ValueError('Document changed while capturing automatic layout geometry')
    _scene_geometry(scene)
    if before.get('warnings'):
        raise ValueError('Complete semantic source required; warnings prevent acceptance')
    return before, scene


async def auto_plan(w, p):
    """Save all candidates/sources; return a bounded, reviewable plan summary."""
    await w.check_target(p)
    proof = await prepare_schematic_save(w, {**p,'kind':'sch'})
    before, scene = await capture_scene(w,p)
    if before['fingerprint'] != proof['source_fingerprints'][p['document_id']]:
        raise ValueError('Source changed during automatic layout preflight')
    result = await asyncio.to_thread(auto_layout_plan, before, scene, {k:p[k] for k in OPTIONS if k in p})
    saved = {'workflow':'schematic-auto-layout-plan', 'document':before['document'],
             'fingerprint':before['fingerprint'], 'before':before, 'scene':scene,
             'scene_geometry_digest':fingerprint(_scene_geometry(scene)),
             'save_scope':proof, 'result':result,
             'options':{k:p[k] for k in OPTIONS if k in p}}
    key = w.store.save('schematic-auto-layout-plan', saved)
    return {'state':result['state'], 'plan_id':key, 'document':before['document'],
            'fingerprint':before['fingerprint'], 'selected_candidate':result['selected_candidate'],
            'coverage':result['coverage'], 'metrics_before':result.get('before'),
            'metrics_after':result.get('after'), 'candidate_count':len(result['candidates']),
            'evaluations':result.get('evaluations',0), 'reasons':result.get('reasons',[])[:5],
            'candidates':[{'id':c['id'], 'family':c['family'], 'state':c['state'],
                           'score':c.get('score'), 'reasons':c.get('reasons',[])[:2]}
                          for c in result['candidates'][:12]],
            'acceptance':'Planning only; native images and persisted comparison remain required'}


def _verify_scene(plan, scene):
    if not _near(_scene_geometry(plan['preview']), _scene_geometry(scene)):
        raise ValueError('Measured geometry differs from the complete automatic layout plan')
    if _contacts(scene['objects']) != _contacts(plan['preview']['objects']):
        raise ValueError('Measured electrical contact graph differs from the layout plan')
    if _wire_body_contacts(scene['objects']) != _wire_body_contacts(plan['preview']['objects']):
        raise ValueError('Measured wire/body contacts differ from the layout plan')
    return {'complete_geometry_verified':True, 'contact_graph_preserved':True,
            'wire_body_contacts_verified':True}


def _baseline_plan(saved):
    return {'workflow':'schematic-auto-layout','document':saved['document'],
            'source':saved['before']['source'],'before':saved['before'],'moves':{},
            'connectivity':connectivity_signature(saved['before']['project_netlist'])}


async def _reopen_saved(w, p, proof, expected, step):
    """Close one already-open saved tab once, observe disappearance, open once.

    Saving happens outside this helper. Exact original scope and every page
    fingerprint are rechecked immediately before close. Acknowledgement alone
    does not establish closing or model readiness.
    """
    scope = (proof['schematic_id'], [tuple(v) for v in proof['opened']])
    if await _current_save_scope(w,p) != scope:
        raise ValueError('Saved editor scope changed before close/reopen')
    fingerprints = {**proof['source_fingerprints'], p['document_id']:expected}
    try:
        for doc, tab in scope[1]:
            await w.service.activate_target(p['session'],p['project_id'],doc,tab_id=tab)
            if (await w.capture({**p,'document_id':doc}))['fingerprint'] != fingerprints[doc]:
                raise ValueError('Saved source changed before close/reopen')
    finally:
        tab = next(tab for doc,tab in scope[1] if doc == p['document_id'])
        await w.service.activate_target(p['session'],p['project_id'],p['document_id'],tab_id=tab)
    await w.check_target(p)
    if await _current_save_scope(w,p) != scope or (await w.capture(p))['fingerprint'] != expected:
        raise ValueError('Saved target or editor scope changed before closing')

    async def management(path,args=None):
        return await w.service.call(p['session'],'api.call',{
            'project_id':p['project_id'], 'document_id':'', 'path':path, 'args':args or []})

    # The native split tree can contain bridge handles/deep editor state. Use
    # its validated compact projection, which refuses empty/partial inventories.
    tabs = await compact_editor_tabs(w.service,p)
    if (tabs.get(tab,{}).get('type') != 1 or tabs[tab].get('project_id') != p['project_id']
            or tabs[tab].get('document_id') != p['document_id']):
        raise ValueError('The exact saved target tab is no longer open')
    info=await w.check_target(p)
    if info.get('tabId') != tab or info.get('documentType') != 1:
        raise ValueError('The active editor differs from the exact saved target tab')
    accepted = await step('dmt_EditorControl.closeDocument', [tab],
                          lambda:management('dmt_EditorControl.closeDocument',[tab]))
    if accepted is not True:
        raise ValueError('Host did not confirm closing; no open was attempted')
    async with asyncio.timeout(8):
        for _ in range(60):
            if tab not in await compact_editor_tabs(w.service,p):
                break
            await asyncio.sleep(.1)
        else:
            raise TimeoutError('Closed tab remains visible; close was not retried')
    opened = await step('document.reopen',[p['document_id']],lambda:w.service.activate_target(
        p['session'],p['project_id'],p['document_id'],explicit=True))
    if (not isinstance(opened,dict) or opened.get('id') != p['document_id']
            or opened.get('project_id') != p['project_id'] or opened.get('type') != 1
            or not opened.get('tab_id')):
        raise ValueError('Host did not confirm the exact reopened schematic')
    prior = None
    async with asyncio.timeout(8):
        for _ in range(60):
            info = await w.check_target(p)
            values = await compact_editor_tabs(w.service,p)
            if (info.get('tabId') != opened['tab_id'] or opened['tab_id'] not in values
                    or values[opened['tab_id']].get('type') != 1
                    or values[opened['tab_id']].get('project_id') != p['project_id']
                    or values[opened['tab_id']].get('document_id') != p['document_id']
                    or info.get('documentType') != 1):
                raise ValueError('Reopened target has a different tab/project/type')
            current = await w.capture(p)
            if current['fingerprint'] != expected:
                raise ValueError('Reopened source differs from the saved source')
            parts = await w.api(p,'sch_PrimitiveComponent.getAll')
            if not isinstance(parts,list):
                raise ValueError('Reopened components are unreadable')
            observed = fingerprint({'source':current['fingerprint'], 'components':_plain(parts)})
            if observed == prior:
                return {'saved':True, 'reopened':True, 'tab_id':opened['tab_id'],
                        'stable_reads':2, 'fingerprint':expected}
            prior = observed
            await asyncio.sleep(.1)
        raise TimeoutError('Reopened model did not yield two stable reads')


async def auto_apply(w, p):
    """Apply the immutable selected candidate exactly once inside a job lease."""
    if not p.get('_job_id'):
        raise ValueError('Automatic layout apply requires a persistent job')
    saved = w.store.get(p['plan_id'])
    if saved.get('workflow') != 'schematic-auto-layout-plan':
        raise ValueError('Expected an automatic layout plan artifact')
    _target(saved,p)
    result = saved['result']; plan = result.get('plan')
    if result.get('state') != 'planned' or not plan:
        raise ValueError('Only an improved feasible automatic layout candidate is applicable')
    if p.get('candidate_id',result['selected_candidate']) != result['selected_candidate']:
        raise ValueError('Only the saved selected candidate may be applied; regenerate a plan to select another')
    receipt_key = 'schematic-auto-layout:'+p['plan_id']
    prior = w.store.operation_receipt(receipt_key)
    if prior:
        return {**prior, 'replayed':False, 'current_state_verified':False, 'requires_attention':True}
    await w.check_target(p)
    if (await w.capture(p))['fingerprint'] != saved['fingerprint']:
        raise ValueError('Automatic layout source is stale; no native netlist getter was invoked')
    proof = await prepare_schematic_save(w,{**p,'kind':'sch'})
    before,scene = await capture_scene(w,p)
    if before['fingerprint'] != saved['fingerprint']:
        raise ValueError('Automatic layout source is stale; regenerate the plan')
    verify_auto_layout(_baseline_plan(saved),before)
    if not _near(_scene_geometry(scene), _scene_geometry(saved['scene'])):
        raise ValueError('Automatic layout measured scene is stale; regenerate the plan')
    if proof['source_fingerprints'][p['document_id']] != saved['fingerprint']:
        raise ValueError('Source changed during automatic layout backup')
    if (await w.capture(p))['fingerprint'] != saved['fingerprint']:
        raise ValueError('Source changed immediately before automatic layout submission')
    receipt = {'state':'applying', 'plan_id':p['plan_id'], 'candidate_id':result['selected_candidate'],
               'job_id':p['_job_id'], 'document':saved['document'], 'steps':[],
               'backup_id':proof['backup_ids'][p['document_id']], 'save_scope_artifact_id':proof['artifact_id'],
               'current_state_verified':False, 'requires_attention':True,
               'recovery':'No automatic replay or rollback. Inspect this receipt, fresh source and backup before a new plan.'}
    def journal(): w.store.operation_receipt(receipt_key,receipt)
    journal()

    async def step(path,args,callback):
        w.service.jobs.checkpoint(p['_job_id'],stage=path)
        item = {'path':path, 'args':args, 'state':'attempting'}
        receipt['steps'].append(item); journal()
        value = await callback()
        item['state']='returned'; journal()
        return value

    try:
        await w.check_target(p)
        # The final scope check occurs before the single source submission.
        if await _current_save_scope(w,p) != (proof['schematic_id'],[tuple(v) for v in proof['opened']]):
            raise ValueError('Native save scope changed before layout submission')
        if (await w.capture(p))['fingerprint'] != saved['fingerprint']:
            raise ValueError('Source changed during the final save-scope check; layout was not submitted')
        accepted = await step('sys_FileManager.setDocumentSource',
            [{'plan_id':p['plan_id'],'target_fingerprint':plan['target_fingerprint']}],
            lambda:w.api(p,'sys_FileManager.setDocumentSource',[plan['source']]))
        if accepted is not True:
            raise ValueError('Native source write was not confirmed; no replay attempted')
        after,measured = await step('layout.geometry_readback',[],lambda:capture_scene(
            w,p,provisional_netlist=saved['before']['project_netlist']))
        verification = verify_auto_layout(plan,after)
        verification.update(_verify_scene(plan,measured))
        saved_proof = await step('sch_Document.save',[],lambda:save_prepared_schematic(
            w,{**p,'kind':'sch'},proof,after['fingerprint']))
        # Journal semantic capture too: native netlist generation may save all
        # already scoped/backed-up pages, even though its outward API is a getter.
        after,measured = await step('layout.saved_semantic_readback',[],lambda:capture_scene(w,p))
        verification.update(verify_auto_layout(plan,after))
        verification.update(_verify_scene(plan,measured))
        persistence = await _reopen_saved(w,p,proof,after['fingerprint'],step)
        reopened,measured = await step('layout.reopened_readback',[],lambda:capture_scene(w,p))
        verification.update(verify_auto_layout(plan,reopened))
        verification.update(_verify_scene(plan,measured))
        receipt.update(state='needs_visual_review',current_state_verified=True,
            verification=verification,persistence=persistence,save=saved_proof,
            fingerprint=reopened['fingerprint'],metrics_before=result['before'],metrics_after=layout_metrics(measured),
            after_snapshot_id=w.store.save('schematic-auto-layout-after',reopened),
            scene_artifact_id=w.store.save('schematic-auto-layout-after-scene',measured),
            visual_acceptance='Native same-viewport baseline/custom/native images and benefit review still required')
    except BaseException as error:
        receipt.update(state='partial',error=f'{type(error).__name__}: {error}',current_state_verified=False)
        journal()
        if isinstance(error,JobCancelled) or not isinstance(error,Exception):
            raise
    journal()
    return {**receipt,'artifact_id':w.store.save('schematic-auto-layout-result',receipt)}


async def capture_layout_view(w, p):
    """Save one explicit native viewport or SVG projection with measured metrics.

    Supply baseline_plan_id, variant and one explicit native image region.
    Native views additionally require native_plan_id and native_result_id proving
    both layout_and_routing stages returned from that baseline. This captures evidence; it never invokes native
    layout/routing, restores a trial or grants visual acceptance.
    """
    region = p.get('region')
    image_region(region)
    method = p.get('capture_method', 'viewport')
    if method not in ('viewport', 'native_svg_projection'):
        raise ValueError('Layout capture method must be viewport or native_svg_projection')
    width, height = p.get('pixel_width', 2048), p.get('pixel_height', 1536)
    if not isinstance(p.get('font_profile_id', ''), str):
        raise ValueError('Font profile must identify a saved artifact')
    if method == 'native_svg_projection':
        geometry = projection(region, width, height)
    elif width != 2048 or height != 1536 or p.get('font_profile_id'):
        raise ValueError('Pixel dimensions and font profile options require native_svg_projection')
    variant = p.get('variant')
    if variant not in ('baseline','custom','native'):
        raise ValueError('Layout view variant must be baseline, custom or native')
    saved = w.store.get(p['baseline_plan_id'])
    if saved.get('workflow') != 'schematic-auto-layout-plan':
        raise ValueError('Layout view requires an immutable automatic layout baseline plan')
    _target(saved,p)
    proof = await prepare_schematic_save(w,{**p,'kind':'sch'})
    snapshot,scene = await capture_scene(w,p)
    if snapshot['fingerprint'] != proof['source_fingerprints'][p['document_id']]:
        raise ValueError('Source changed during comparison save-scope preparation')
    host = await _host(w, p)
    errors=[]; verification={}
    metrics=layout_metrics(scene)
    bounds=metrics['bounds']
    if (region['left'] > bounds['minX']+1e-6 or region['right'] < bounds['maxX']-1e-6
            or region['bottom'] > bounds['minY']+1e-6 or region['top'] < bounds['maxY']-1e-6):
        errors.append('Comparison overview region does not contain the complete measured drawing')
    try:
        plan=saved['result'].get('plan')
        if variant == 'baseline':
            if snapshot['fingerprint'] != saved['fingerprint']:
                raise ValueError('Baseline view does not contain the immutable baseline source')
            verification=verify_auto_layout(_baseline_plan(saved),snapshot)
            if not _near(_scene_geometry(scene),_scene_geometry(saved['scene'])):
                raise ValueError('Baseline view measured geometry differs from the original baseline')
        elif variant == 'custom':
            if not plan:
                raise ValueError('Baseline has no applicable custom candidate')
            verification=verify_auto_layout(plan,snapshot)
            verification.update(_verify_scene(plan,scene))
            receipt=w.store.operation_receipt('schematic-auto-layout:'+p['baseline_plan_id'])
            if not receipt or not receipt.get('current_state_verified') or not receipt.get('persistence',{}).get('reopened'):
                raise ValueError('Custom trial has no verified saved/reopened application receipt')
        else:
            native=w.store.get(p['native_plan_id'])
            if native.get('kind') != 'sch-native-plan' or native.get('mode') != 'layout_and_routing':
                raise ValueError('Native comparison requires a native layout_and_routing plan')
            _target(native,p)
            if native.get('fingerprint') != saved['fingerprint'] or native['before']['fingerprint'] != saved['fingerprint']:
                raise ValueError('Native trial did not begin from the same immutable baseline')
            native_result = w.store.get(p['native_result_id'], kind='sch-native-result')
            if (native_result.get('plan_id') != p['native_plan_id']
                    or native_result.get('mode') != 'layout_and_routing'
                    or native_result.get('state') not in ('changed_needs_review','no_change')
                    or native_result.get('after_fingerprint') != snapshot['fingerprint']
                    or [r.get('path') for r in native_result.get('host_results',[])] !=
                       ['sch_Document.autoLayout','sch_Document.autoRouting']
                    or native_result.get('state') == 'changed_needs_review' and native_result.get('saved') is not True):
                raise ValueError('Native result does not establish both completed workers and matching saved readback')
            if not isinstance(native_result.get('source_lineage'), list) or not native_result['source_lineage']:
                raise ValueError('Native comparison requires the full immutable source lineage')
            if _typed(saved['before']['project_netlist']) != _typed(native['before']['project_netlist']):
                raise ValueError('Native trial full typed baseline netlist differs from the comparison baseline')
            snapshot = await w.native_measurements({**p, 'kind': 'sch'}, snapshot)
            verification=verify_native(saved['before'],snapshot,'layout_and_routing')
            from .native_lineage import verify_source_lineage
            verification.update(verify_source_lineage(w.store, native, native_result, snapshot, require_effects=True))
    except (KeyError,TypeError,ValueError) as error:
        errors.append(str(error))
    capture_metadata = {'capture_method':method, 'viewport_verified':method == 'viewport'}
    if method == 'native_svg_projection':
        captured = await capture_export_view(w, {**p, 'kind':'sch', 'schematic_id':proof['schematic_id'],
            'expected_fingerprint':snapshot['fingerprint'], 'pixel_width':width, 'pixel_height':height})
        if captured.get('state') != 'captured' or captured.get('current_state_verified') is not True:
            raise ValueError('Native SVG comparison capture was not verified; inspect artifact ' + captured['artifact_id'])
        _target(captured, p)
        if (captured.get('fingerprint') != snapshot['fingerprint'] or captured.get('host') != host
                or _typed(captured.get('projection')) != _typed(geometry)):
            raise ValueError('Native SVG evidence differs from the measured source, host or projection')
        image = deepcopy(captured['image'])
        raw = Path(image['path']).read_bytes()
        if len(raw) != image['bytes'] or sha256(raw).hexdigest() != image['sha256']:
            raise ValueError('Native SVG comparison image bytes changed')
        image['artifact_id'] = w.store.save('schematic-layout-image', {
            **image, 'export_capture_artifact_id':captured['artifact_id'],
            'render_metadata_artifact_id':captured['render_metadata_artifact_id']})
        capture_metadata.update({key:deepcopy(captured[key]) for key in (
            'projection', 'renderer', 'font_profile_id', 'font_profile_sha256', 'render_metadata_artifact_id')})
        capture_metadata['export_capture_artifact_id'] = captured['artifact_id']
    else:
        image=await w.visual_image({**p,'kind':'sch','region':region})
        if image.get('fingerprint') != snapshot['fingerprint'] or image.get('requested_region') != region:
            raise ValueError('Native viewport does not acknowledge the captured source and requested region')
        raw=base64.b64decode(image['base64'],validate=True)
    if (await w.capture(p))['fingerprint'] != snapshot['fingerprint']:
        raise ValueError('Source changed during comparison capture')
    if image.get('mime') not in ('image/png','image/jpeg','image/webp'):
        raise ValueError('A native raster image is required for layout comparison')
    try:
        with Image.open(io.BytesIO(raw)) as decoded:
            dimensions=list(decoded.size)
            decoded.verify()
        if min(dimensions) <= 0:
            raise ValueError('Empty native image')
        if method == 'native_svg_projection' and dimensions != [width, height]:
            raise ValueError('Rendered dimensions differ from the requested projection')
    except (KeyError,OSError,ValueError) as error:
        raise ValueError('Native comparison image bytes or dimensions are invalid') from error
    if await _host(w, p) != host:
        raise ValueError('Actual host/runtime identity changed during comparison capture')
    value={'workflow':'schematic-layout-comparison-view','variant':variant,
           'document':snapshot['document'],'fingerprint':snapshot['fingerprint'],
           'baseline_plan_id':p['baseline_plan_id'],'baseline_fingerprint':saved['fingerprint'],
           'native_plan_id':p.get('native_plan_id'),'native_result_id':p.get('native_result_id'),
           'snapshot':snapshot,'scene':scene,
           'metrics':metrics,'image':{k:v for k,v in image.items() if k!='base64'},
           'image_dimensions':dimensions,'region':deepcopy(region),
           'host':host, **capture_metadata,
           'eligible':not errors,'eligibility_errors':errors,'verification':verification,
           'save_scope_artifact_id':proof['artifact_id']}
    key=w.store.save('schematic-layout-comparison-view',value)
    return {k:value[k] for k in ('variant','fingerprint','baseline_fingerprint','metrics',
            'image_dimensions','region','eligible','eligibility_errors')} | capture_metadata | {
            'artifact_id':key,'image_artifact_id':image['artifact_id'],'image_path':image.get('path')}


def _view_contract_errors(view):
    """Missing evidence cannot compare equal merely because all trials omit it."""
    errors = []
    method = view.get('capture_method')
    if method not in ('viewport', 'native_svg_projection'):
        errors.append('Explicit supported capture method is required')
    document = view.get('document') if isinstance(view.get('document'), dict) else {}
    if any(not isinstance(document.get(key), str) or not document[key] for key in ('id', 'project_id')):
        errors.append('Complete page/project identity is required')
    if any(not isinstance(view.get(key), str) or not view[key]
           for key in ('baseline_plan_id', 'baseline_fingerprint')):
        errors.append('Complete trial baseline lineage is required')
    host = view.get('host') if isinstance(view.get('host'), dict) else {}
    if any(not isinstance(host.get(key), str) or not host[key] for key in
           ('session', 'instance_id', 'eda_version', 'runtime', 'shell', 'runtime_hash')):
        errors.append('Complete actual host/runtime/shell identity is required')
    dimensions = view.get('image_dimensions')
    try:
        image_region(view.get('region'))
        if (not isinstance(dimensions, list) or len(dimensions) != 2
                or any(type(value) is not int or value <= 0 for value in dimensions)):
            raise ValueError('Actual positive image dimensions are required')
        if method == 'native_svg_projection':
            expected = projection(view['region'], *dimensions)
            if _typed(view.get('projection')) != _typed(expected):
                errors.append('Projection does not establish the exact requested world transform and clip')
    except (TypeError, ValueError) as error:
        errors.append(str(error))
    if method == 'native_svg_projection':
        if not isinstance(view.get('font_profile_id'), str) or not view['font_profile_id']:
            errors.append('Shared frozen font profile artifact is required')
        digest = view.get('font_profile_sha256')
        if (not isinstance(digest, str) or len(digest) != 64
                or any(char not in '0123456789abcdef' for char in digest)):
            errors.append('Exact frozen font profile digest is required')
        renderer = view.get('renderer') if isinstance(view.get('renderer'), dict) else {}
        if (renderer.get('engine') != 'QtSvg' or not isinstance(renderer.get('version'), str)
                or not renderer['version'] or renderer.get('background') != '#ffffff'
                or type(renderer.get('antialiasing')) is not bool
                or type(renderer.get('text_antialiasing')) is not bool
                or renderer.get('font_discovery') != 'isolated_empty_directory'):
            errors.append('Complete supported Qt/font/background rendering identity is required')
        if view.get('viewport_verified') is not False:
            errors.append('Export projection must not claim a verified native viewport')
    elif method == 'viewport' and view.get('viewport_verified') is not True:
        errors.append('Native viewport acknowledgement is required')
    return errors


def compare_layout_views(w, p):
    """Assemble immutable trial evidence and reject unfair/ineligible comparisons."""
    views={variant:w.store.get(p[variant+'_view_id']) for variant in ('baseline','custom','native')}
    baseline=views['baseline']; reasons=[]; same=True
    for variant,view in views.items():
        if view.get('workflow') != 'schematic-layout-comparison-view' or view.get('variant') != variant:
            raise ValueError('Comparison artifact has the wrong workflow or trial variant')
        if view.get('eligible') is not True:
            reasons.extend(f'{variant}: {error}' for error in view.get('eligibility_errors',[]) or ['trial is ineligible'])
        contract_errors = _view_contract_errors(view)
        if contract_errors:
            same = False
            reasons.extend(f'{variant}: {error}' for error in contract_errors)
        if (view.get('baseline_plan_id') != baseline.get('baseline_plan_id')
                or view.get('baseline_fingerprint') != baseline.get('baseline_fingerprint')):
            reasons.append(f'{variant}: trial baseline lineage differs')
        document = view.get('document') if isinstance(view.get('document'), dict) else {}
        baseline_document = baseline.get('document') if isinstance(baseline.get('document'), dict) else {}
        if any(document.get(key) != baseline_document.get(key) for key in ('id', 'project_id')):
            same=False
            reasons.append(f'{variant}: trial target differs')
        fields = ('capture_method', 'region', 'image_dimensions', 'host')
        if view.get('capture_method') == 'native_svg_projection':
            fields += ('projection', 'renderer', 'font_profile_id', 'font_profile_sha256')
        if any(_typed(view.get(k)) != _typed(baseline.get(k)) for k in fields):
            same=False; reasons.append(f'{variant}: capture method, region, dimensions, host or rendering identity differ')
    method = baseline.get('capture_method')
    result={'state':'comparison_incomplete' if reasons else 'needs_visual_review',
            'requires_attention':True, 'capture_method':method,
            'same_view_verified':same,
            'same_projection_verified':same and method == 'native_svg_projection',
            'same_viewport_verified':same and method == 'viewport','reasons':reasons,
            'baseline_plan_id':baseline.get('baseline_plan_id'),'baseline_fingerprint':baseline.get('baseline_fingerprint'),
            'view_artifact_ids':{variant:p[variant+'_view_id'] for variant in views},
            'image_artifact_ids':{variant:view['image']['artifact_id'] for variant,view in views.items()},
            'image_paths':{variant:view['image'].get('path') for variant,view in views.items()},
            'metrics':{variant:view['metrics'] for variant,view in views.items()},
            'region':baseline.get('region'),'image_dimensions':baseline.get('image_dimensions'),
            'visual_acceptance':'Review native overview/detail images and metric tradeoffs; no automatic completion claim'}
    return {**result,'artifact_id':w.store.save('schematic-layout-comparison',result)}

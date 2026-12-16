"""Common preflight and single-dispatch handoff for reviewed schematic source changes."""
import re

from . import embedded_devices, schematic_persistence_job, schematic_project_evidence, source_handoff
from .document_persistence import _current_save_scope
from .document_source import content_fingerprint, parse_source
from .schematic_persistence_review import window_key
from .schematic_save_scope import approved_tabs


def _identity(service, p):
    key = window_key(service, p)
    owner = p.get('_client', {}).get('id')
    if not key or not owner:
        raise ValueError('An identified client and live official CLI session are required')
    return dict(window=key, owner=owner, project_id=p['project_id'], document_id=p['document_id'])


def load(service, p, workflow):
    key = p.get('plan_id')
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('Use a reviewed plan_id')
    if service.store.operation_receipt(workflow + ':' + key):
        raise ValueError('This edit was already attempted. Inspect its job and backup before further edits')
    plan = service.store.get(key)
    if (plan.get('workflow') != workflow or plan.get('identity') != _identity(service, p)
            or p.get('expected_fingerprint', plan['fingerprint']) != plan['fingerprint']):
        raise ValueError('Edit preview belongs to another window, client, page or fingerprint')
    return plan


def prepare(service, p, workflow):
    plan = load(service, p, workflow)
    if any(k in p for k in ('changes', 'text_patch_job_id', 'placement_job_id', 'replacement_job_id')):
        raise ValueError('Use only the reviewed plan and its exact active page')
    verification = schematic_project_evidence.mode(plan)
    if p.get('verification', verification) != verification:
        raise ValueError('Verification method differs from the reviewed plan')
    checked = schematic_persistence_job.prepare(service, {
        **p, 'verification': verification, 'expected_fingerprint': plan['fingerprint']})
    if [doc for doc, _ in approved_tabs(checked) if doc != p['document_id']] != plan.get('sibling_ids', []):
        raise ValueError('The plan requires the same open pages and a matching schematic_save_scope approval')
    checked['_reviewed_display'] = plan.get('net_visibility_differences', [])
    return checked


async def inspect(w, p):
    p = {**p, 'kind': 'sch', 'verification': schematic_project_evidence.mode(p)}
    identity = _identity(w.service, p)
    doc = p['document_id']
    group, opened = await _current_save_scope(w, p)
    if not group or (doc, f"{doc}@{p['project_id']}") not in opened:
        raise ValueError('Edit preview requires the active schematic page')
    before = await w.capture(p)
    if p.get('expected_fingerprint', before['fingerprint']) != before['fingerprint']:
        raise ValueError('Schematic changed before preview')
    components = await w.api(p, 'sch_PrimitiveComponent.getAll')
    p['_net_display'] = []
    proof, pins, wires = await embedded_devices.measure(w, p, before['source'], components, display=p['_net_display'])
    return p, identity, group, opened, before, components, proof, pins, wires


def preview_scope(p, opened, proof):
    return dict(verification=p['verification'],
                sibling_ids=[doc for doc, _ in opened if doc != p['document_id']],
                net_visibility_differences=p['_net_display'],
                anchored_hidden_net_ids=proof.get('anchored_hidden_net_ids', []))


async def check_preview(w, p, identity, group, opened, before):
    if (identity != _identity(w.service, p) or await _current_save_scope(w, p) != (group, opened)
            or (await w.capture(p))['fingerprint'] != before['fingerprint']):
        raise ValueError('Window, source or save scope changed during preview')


async def write(w, p, before, group, checkpoint, exact_scope, progress, source, workflow, stage, *, components, normalize=None):
    backup = await w.backup(p)
    job = p['_job_id']
    progress.update(edit_backup_id=backup['backup_id'], plan_id=p['plan_id'])
    w.service.jobs.update(job, **progress)
    from .schematic_net_display import differences
    stored = await schematic_project_evidence.page(w, p, group)
    reviewed = p['_reviewed_display']
    if differences(before['source'], stored) != reviewed:
        raise ValueError('Network label visibility changed since preview. Review the current page again')
    if reviewed:
        progress['net_visibility_differences'] = reviewed
    if (backup['fingerprint'] != before['fingerprint']
            or await exact_scope() != (group, approved_tabs(p))):
        raise ValueError('Target or scope changed during edit backup')
    live = await w.capture(p)
    if (live['fingerprint'] != before['fingerprint']
            or source_handoff.display_repairs(before['source'], live['source'])):
        raise ValueError('Schematic changed during edit preflight')
    await w.check_target(p)
    checkpoint('writing_' + stage)
    receipt = workflow + ':' + p['plan_id']
    w.store.operation_receipt(receipt, dict(job_id=job, state='attempting', **progress))
    if await w.api(p, 'sys_FileManager.setDocumentSource', [source]) is not True:
        raise ValueError('Source edit was not acknowledged. Inspect the document and backup before further edits')
    progress['source_acknowledged'] = True
    checkpoint('checking_' + stage)
    await w.check_target(p)
    after = await w.capture(p)
    progress['readback_artifact_id'] = w.store.save('schematic-' + stage + '-readback', after)
    checkpoint('checking_' + stage + '_source')
    if normalize:
        source = normalize(source, after['source'])
    effective, defaults = source_handoff._wire_defaults(source, after['source'])
    references = [dict(primitive_id=c['PrimitiveId'], reference=c['Component']) for c in components
                  if c.get('ComponentType') in embedded_devices.MARKERS | {'sheet'}]
    if references:
        native = await w.api(p, 'sch_PrimitiveComponent.getAll')
        effective, caches = source_handoff.effective_device_source(effective, after['source'], references, native)
        if caches:
            frames = {c['PrimitiveId'] for c in components if c.get('ComponentType') == 'sheet'}
            owners = {item['primitive_id'] for item in caches}
            if owners - frames:
                progress['verified_marker_caches'] = sorted(owners - frames)
            if owners & frames:
                progress['verified_frame_caches'] = sorted(owners & frames)
            checkpoint('checked_marker_caches')
    if (source_handoff.display_repairs(effective, after['source'])
            or content_fingerprint(parse_source(effective, after['document'], 'sch')) != after['fingerprint']):
        raise ValueError('Unexpected source change after edit')
    return after, defaults, receipt

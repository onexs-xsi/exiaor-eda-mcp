"""Bind a measured pose preview to one client, window, page and source transaction."""
import asyncio
import re

from . import embedded_devices, schematic_pose, schematic_persistence_job, source_handoff
from .document_persistence import _current_save_scope
from .document_source import content_fingerprint, parse_source
from .schematic_persistence_review import window_key
from .store import fingerprint


def _identity(service, p):
    key = window_key(service, p)
    owner = p.get('_client', {}).get('id')
    if not key or not owner:
        raise ValueError('An identified client and live official CLI session are required')
    return dict(window=key, owner=owner, project_id=p['project_id'], document_id=p['document_id'])


def _load(service, p):
    key = p.get('plan_id')
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('Use a schematic component transform plan_id')
    if service.store.operation_receipt('component-pose:' + key):
        raise ValueError('This transform was already attempted. Inspect its job and backup before further edits')
    plan = service.store.get(key)
    if (plan.get('workflow') != 'component-pose' or plan.get('identity') != _identity(service, p)
            or p.get('expected_fingerprint', plan['fingerprint']) != plan['fingerprint']):
        raise ValueError('Transform preview belongs to another window, client, page or fingerprint')
    return plan


def prepare(service, p):
    plan = _load(service, p)
    if any(k in p for k in ('changes', 'scope_id', 'sibling_fingerprints', 'text_patch_job_id')):
        raise ValueError('Use only the reviewed plan and its exact active page')
    return schematic_persistence_job.prepare(service, {**p, 'expected_fingerprint': plan['fingerprint']})


async def preview(w, p):
    p = {**p, 'kind': 'sch'}
    identity = _identity(w.service, p)
    doc = p['document_id']
    group, opened = await _current_save_scope(w, p)
    if not group or opened != [(doc, f"{doc}@{p['project_id']}")]:
        raise ValueError('Transform preview requires the only editable schematic page')
    before = await w.capture(p)
    if p.get('expected_fingerprint', before['fingerprint']) != before['fingerprint']:
        raise ValueError('Schematic changed before preview')
    components = await w.api(p, 'sch_PrimitiveComponent.getAll')
    proof, pins, wires = await embedded_devices.measure(w, p, before['source'], components)
    changes, routing = p.get('changes'), p.get('routing', 'chains')
    _, geometry, wanted, target = await asyncio.to_thread(
        schematic_pose.build, before, components, pins, wires, proof, changes, routing)
    if (identity != _identity(w.service, p) or await _current_save_scope(w, p) != (group, opened)
            or (await w.capture(p))['fingerprint'] != before['fingerprint']):
        raise ValueError('Window, source or save scope changed during preview')
    plan = dict(workflow='component-pose', identity=identity, fingerprint=before['fingerprint'],
                changes=changes, routing=routing, proof=proof, target_fingerprint=target,
                geometry=geometry, wanted=wanted)
    key = w.store.save('schematic-component-pose', plan)
    return dict(state='planned', plan_id=key, fingerprint=plan['fingerprint'], routing=routing,
                schematic_id=group, component_count=len(components), pin_count=proof['pin_count'],
                wire_count=len(wires), terminal_digest=wanted['terminals'], **geometry)


async def apply(w, p, before, components, group, checkpoint, exact_scope, progress):
    plan = _load(w.service, p)
    original, pins, wires = await embedded_devices.measure(w, p, before['source'], components)
    if plan['proof'] != original or plan['fingerprint'] != before['fingerprint']:
        raise ValueError('The native model or source changed since preview')
    source, geometry, wanted, target = await asyncio.to_thread(
        schematic_pose.build, before, components, pins, wires, original, plan['changes'], plan['routing'])
    if (plan['target_fingerprint'] != target or plan['wanted'] != wanted
            or fingerprint(plan['geometry']) != fingerprint(geometry)):
        raise ValueError('The reviewed transform cannot be reproduced exactly')
    backup = await w.backup(p)
    job, doc = p['_job_id'], p['document_id']
    progress.update(edit_backup_id=backup['backup_id'], plan_id=p['plan_id'])
    w.service.jobs.update(job, **progress)
    if (backup['fingerprint'] != before['fingerprint']
            or await exact_scope() != (group, [(doc, f"{doc}@{p['project_id']}")])):
        raise ValueError('Target or scope changed during transform backup')
    live = await w.capture(p)
    if (live['fingerprint'] != before['fingerprint']
            or source_handoff.display_repairs(before['source'], live['source'])):
        raise ValueError('Schematic changed during transform preflight')
    await w.check_target(p)
    checkpoint('writing_pose')
    receipt = 'component-pose:' + p['plan_id']
    w.store.operation_receipt(receipt, dict(job_id=job, state='attempting', **progress))
    if await w.api(p, 'sys_FileManager.setDocumentSource', [source]) is not True:
        raise ValueError('Transform was not acknowledged. Inspect the document and backup before further edits')
    progress['source_acknowledged'] = True
    checkpoint('checking_pose')
    await w.check_target(p)
    after = await w.capture(p)
    progress['readback_artifact_id'] = w.store.save('schematic-pose-readback', after)
    checkpoint('checking_pose_source')
    effective, defaults = source_handoff._wire_defaults(source, after['source'])
    if (source_handoff.display_repairs(effective, after['source'])
            or content_fingerprint(parse_source(effective, after['document'], 'sch')) != after['fingerprint']):
        raise ValueError('Unexpected source change after transform')
    current = await w.api(p, 'sch_PrimitiveComponent.getAll')
    proof, pins, wires = await embedded_devices.measure(w, p, after['source'], current)
    if any(proof[k] != original[k] for k in ('project_digest', 'binding_digest', 'pin_count', 'wire_count')):
        raise ValueError('Project, component binding or terminal coverage changed')
    by_id = {c['PrimitiveId']: c for c in current}
    if schematic_pose.evidence(after, by_id, pins, wires) != wanted:
        raise ValueError('Unexpected part pose, pin, wire style or electrical contact after transform')
    details = dict(plan_id=p['plan_id'], edit_backup_id=backup['backup_id'],
                   original_fingerprint=plan['fingerprint'], changed_components=[
                       m['primitive_id'] for m in geometry['changes']],
                   changed_wire_ids=[r['primitive_id'] for r in geometry['wires']],
                   empty_wire_attributes=defaults, terminal_digest=wanted['terminals'],
                   pin_anchors_verified=True, terminal_contacts_preserved=True)
    w.store.operation_receipt(receipt, dict(job_id=job, state='read_back', **details))
    return after, current, proof, details

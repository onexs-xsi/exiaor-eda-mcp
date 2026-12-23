"""Bind a measured pose preview to one client, window, page and source transaction."""
import asyncio

from . import embedded_devices, schematic_pose, schematic_source_job
from .schematic_source_job import _identity
from .store import fingerprint


def _load(service, p):
    return schematic_source_job.load(service, p, 'component-pose')


def prepare(service, p):
    return schematic_source_job.prepare(service, p, 'component-pose')


async def preview(w, p):
    p, identity, group, opened, before, components, proof, pins, wires = await schematic_source_job.inspect(w, p)
    changes, routing = p.get('changes'), p.get('routing', 'chains')
    _, geometry, wanted, target = await asyncio.to_thread(
        schematic_pose.build, before, components, pins, wires, proof, changes, routing)
    await schematic_source_job.check_preview(w, p, identity, group, opened, before)
    scope = schematic_source_job.preview_scope(p, opened, proof)
    plan = dict(**scope, workflow='component-pose', identity=identity, fingerprint=before['fingerprint'],
                changes=changes, routing=routing, proof=proof, target_fingerprint=target,
                geometry=geometry, wanted=wanted)
    key = w.store.save('schematic-component-pose', plan)
    return dict(state='planned', **scope, plan_id=key, fingerprint=plan['fingerprint'], routing=routing,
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
    after, defaults, receipt = await schematic_source_job.write(
        w, p, before, group, checkpoint, exact_scope, progress, source, 'component-pose', 'pose', components=components)
    current = await w.api(p, 'sch_PrimitiveComponent.getAll')
    proof, pins, wires = await embedded_devices.measure(w, p, after['source'], current)
    if any(proof[k] != original[k] for k in ('project_digest', 'binding_digest', 'pin_count', 'wire_count')):
        raise ValueError('Project, component binding or terminal coverage changed')
    by_id = {c['PrimitiveId']: c for c in current}
    if schematic_pose.evidence(after, by_id, pins, wires) != wanted:
        raise ValueError('Unexpected part pose, pin, wire style or electrical contact after transform')
    details = dict(plan_id=p['plan_id'], edit_backup_id=progress['edit_backup_id'],
                   original_fingerprint=plan['fingerprint'], changed_components=[
                       m['primitive_id'] for m in geometry['changes']],
                   changed_wire_ids=[r['primitive_id'] for r in geometry['wires']],
                   reversed_leads=geometry['reversed_leads'], device_cache_ids=geometry['device_cache_ids'],
                   empty_wire_attributes=defaults, terminal_digest=wanted['terminals'],
                   pin_anchors_verified=True, terminal_contacts_preserved=True)
    w.store.operation_receipt(receipt, dict(job_id=p['_job_id'], state='read_back', **details))
    return after, current, proof, details

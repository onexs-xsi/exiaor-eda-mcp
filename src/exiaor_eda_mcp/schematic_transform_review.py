"""Read-only proof for a single acknowledged, unsaved marker lead reversal."""
from copy import deepcopy

from . import (embedded_devices, schematic_handoff_defaults, schematic_pose, schematic_project_evidence,
               schematic_source_job, source_handoff)
from .document_persistence import _current_save_scope
from .document_source import content_fingerprint, parse_source
from .schematic_reopen import component_digest
from .text_patch import source_records


def eligible(job, params):
    progress = job.get('progress', {})
    return (job.get('operation') == 'component.transform_apply' and job.get('state') == 'failed'
            and params.get('verification') == 'project_export' and params.get('exclusive_editor_control') is True
            and set(params) == {'session','project_id','document_id','plan_id','expected_fingerprint',
                                'verification','exclusive_editor_control'}
            and progress.get('stage') == 'checked_marker_caches' and progress.get('source_acknowledged') is True
            and set(progress) == {'stage','plan_id','source_acknowledged','verified_marker_caches',
                                  'edit_backup_id','readback_artifact_id'}
            and job.get('edit_backup_id') and job['edit_backup_id'] == progress['edit_backup_id']
            and job.get('plan_id') == params['plan_id'] == progress['plan_id'] and not job.get('backup_id'))


def receipt(w, p, job, params, current):
    if (not eligible(job, params) or any(job[key] != p[key] or job[key] != params[key]
                                        for key in ('session','project_id','document_id'))):
        raise ValueError('Not an acknowledged unsaved transform')
    identity = schematic_source_job._identity(w.service, p)
    plan = w.store.get(params['plan_id'])
    receipt = w.store.operation_receipt('component-pose:' + params['plan_id'])
    if (identity['window'] != job['save_window_digest'] or identity['owner'] != job['owner']['id']
            or plan['identity'] != identity or plan['workflow'] != 'component-pose'
            or plan['verification'] != 'project_export' or plan['sibling_ids']
            or plan['routing'] != 'tails' or len(plan['geometry'].get('reversed_leads', [])) != 1
            or receipt != dict(job_id=job['id'], state='attempting', plan_id=params['plan_id'],
                               edit_backup_id=job['edit_backup_id'])):
        raise ValueError('Transform receipt, identity or scope mismatch')
    before = w.store.get(job['edit_backup_id'])
    after = w.store.get(job['progress']['readback_artifact_id'])
    if (before['fingerprint'] != plan['fingerprint'] or before['fingerprint'] != params['expected_fingerprint']
            or after['fingerprint'] != current['fingerprint'] or before['document'] != current['document']
            or after['document'] != current['document']):
        raise ValueError('Transform backup or live source differs from receipt')
    for snap in (before, after, current):
        if (snap.get('warnings') or snap['fingerprint'] != content_fingerprint(snap)
                or snap['fingerprint'] != content_fingerprint(parse_source(snap['source'], snap['document'], 'sch'))):
            raise ValueError('Invalid source evidence for transform')
    return before, after, plan


def verify(before, after, plan, progress, parts, pins, wires, proof):
    geometry = deepcopy(plan['geometry'])
    if (len(geometry['changes']) != 1 or len(geometry['wires']) != 1
            or geometry['added_line_ids'] or geometry['removed_line_ids'] or geometry['fixed_junctions']
            or proof.keys() != plan['proof'].keys() or not proof.get('all_parts_verified')
            or not proof.get('project_export_identity_verified')
            or any(v != plan['proof'][k] for k, v in proof.items()
                   if k not in ('component_digest','pin_digest','wire_digest'))):
        raise ValueError('Unverified scope, project or device bindings')
    native = {part['PrimitiveId']:part for part in parts}
    if schematic_pose.evidence(after, native, pins, wires) != plan['wanted']:
        raise ValueError('Current terminals, wires or components differ from the original plan')
    hydrated, refs = source_handoff._hydrate(before['source'], parts, proof['embedded_ids'])
    source = schematic_pose._rewrite(source_records(hydrated), geometry, '')
    if (geometry != plan['geometry'] or content_fingerprint(parse_source(source, before['document'], 'sch'))
            != plan['target_fingerprint']):
        raise ValueError('Unable to reconstruct the reviewed transform')
    effective, caches = source_handoff.effective_device_source(source, after['source'], refs, parts)
    cache_ids = sorted(c['primitive_id'] for c in caches)
    if (cache_ids != progress['verified_marker_caches'] or cache_ids != geometry['device_cache_ids']
            or any(native[c]['ComponentType'] not in embedded_devices.MARKERS for c in cache_ids)):
        raise ValueError('Marker cache evidence differs from the original job')
    defaults = schematic_handoff_defaults.authenticate(effective, after, parts, pins, wires)
    return dict(source_defaults=defaults, verified_marker_caches=cache_ids, reversed_leads=geometry['reversed_leads'],
                terminal_digest=plan['wanted']['terminals'], terminal_contacts_preserved=True,
                pin_count=proof['pin_count'], wire_count=proof['wire_count'], component_count=len(parts))


async def review(w, p, job, params, current):
    before, after, plan = receipt(w, p, job, params, current)
    target = dict(p, kind='sch', verification='project_export')
    group, opened = await _current_save_scope(w, target)
    if opened != [(p['document_id'], current['document']['tab_id'])]:
        raise ValueError('Transform review requires just the original editable schematic')
    parts = await w.api(target, 'sch_PrimitiveComponent.getAll')
    proof, pins, wires = await embedded_devices.measure(w, target, current['source'], parts)
    details = verify(before, after, plan, job['progress'], parts, pins, wires, proof)
    export = await schematic_project_evidence.compare_export(w, target, group, current['source'], parts)
    if (export['net_visibility_differences']
            or component_digest(parts) != component_digest(await w.api(target, 'sch_PrimitiveComponent.getAll'))
            or (await w.capture(target))['fingerprint'] != current['fingerprint']
            or await _current_save_scope(w, target) != (group, opened)):
        raise ValueError('Unstable transform readback or display mismatch')
    return dict(**details, state='verified_unsaved', current_export_verified=True, fingerprint=current['fingerprint'],
                exported_page_digest=export['exported_page_digest'], objects=export['objects'],
                save_acknowledged=False, reopen_verified=False, original_job_unchanged=True, replayed=False)

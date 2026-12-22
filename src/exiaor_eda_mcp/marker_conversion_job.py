"""Review, dispatch once and verify marker conversions through the existing circuit RPCs."""
import asyncio

from . import marker_conversion as conv, marker_conversion_defaults, marker_conversion_layout as layout
from . import marker_port_repair as repair
from . import native_scope, schematic_live_inventory
from .document_close_control import require_exclusive_editor_control
from .document_source import content_fingerprint
from .net_expression import wire_net_display_violations
from .schematic_replacement import _source_guard
from .schematic_source_job import _identity
from .store import fingerprint
from .workflow_helpers import plain


def _target(w, p):
    peer = w.service.extensions.get(p['session']) or {}
    return dict(session=p['session'], instance_id=peer.get('instance_id'), project_id=p['project_id'],
                document_id=p['document_id'], document_type=1, tab_id=p['document_id']+'@'+p['project_id'])


async def _measure(w, p):
    await w.check_target(p)
    page = await w.capture(p)
    parts = plain(await w.api(p, 'sch_PrimitiveComponent.getAll'))
    pins, wires = await schematic_live_inventory.sample(w, p, parts)
    keys = layout.measure_ids(page, parts)
    if p.get('_measure_out'):
        keys += [row['id'] for row in page['attr'] if row['properties'].get('key') == 'Name'
                 and row['properties'].get('valueVisible') is None and row['properties'].get('value')
                 and row['properties'].get('x') is not None and row['id'] not in keys]
    boxes = await w.api_reads(p, [('sch_Primitive.getPrimitivesBBox', [[k]]) for k in keys])
    last = await w.capture(p)
    if page['document'] != last['document'] or _source_guard(page['source']) != _source_guard(last['source']):
        raise ValueError('Schematic changed during marker measurement')
    return page, parts, plain(pins), plain(wires), dict(zip(keys, plain(boxes), strict=True))


def _prepared(measured, request=None):
    page, parts, pins, wires, boxes = measured
    value = conv.build(*measured) if request is None else repair.build(*measured, request)
    if value['state'] != 'planned':
        return value
    # Never accept source text from the request or dispatch an artifact as code.
    # Recompute from the live page and compare this exact edit at apply time.
    value['fingerprint'] = page['fingerprint']
    value['guard'] = _source_guard(page['source'])
    value['target_guard'] = _source_guard(value['source'])
    value['measurement'] = fingerprint([sorted(parts, key=lambda c: c['PrimitiveId']),
                                        {k: sorted(v, key=lambda pin: pin['PrimitiveId']) for k, v in pins.items()},
                                        sorted(wires, key=lambda row: row['PrimitiveId']), boxes])
    return value


def _review(value):
    return {key: item for key, item in value.items() if key != 'source'}


def _load(w, p, key):
    plan = w.store.get(key, kind=conv.WORKFLOW)
    if plan['identity'] != _identity(w.service, p):
        raise ValueError('Marker preview belongs to another caller, window or page')
    return plan


def _netlist(snapshot, page, model):
    """Only consume a caller-selected, already captured native snapshot. No Save All."""
    netlist = snapshot.get('project_netlist') or {}
    if (snapshot.get('document') != page['document'] or snapshot.get('fingerprint') != page['fingerprint']
            or content_fingerprint(snapshot) != page['fingerprint']
            or netlist.get('projectId') != page['document']['project_id']):
        raise ValueError('Netlist snapshot must cover the same project, page and current fingerprint')
    mapping, excluded = {}, []
    connected = {tid: model['effective'][key] for key, ids in model['contacts'].items() for tid in ids}
    for k, c in model['native'].items():
        if c['ComponentType'] != 'part':
            continue
        uid = c['UniqueId']
        entry = netlist['components'].get(uid)
        if entry is None and c.get('AddIntoPcb') is False:
            excluded.append(c['Designator'])
            continue
        if not entry or entry['props']['Designator'] != c['Designator']:
            raise ValueError('Missing or ambiguous manufacturing component mapping')
        pins = model['pins'][k]
        info = entry['pinInfoMap']
        if len(pins) != len(info) or {pin['PinNumber'] for pin in pins} != info.keys():
            raise ValueError('Incomplete manufacturing pin coverage')
        mapping[uid] = {}
        for pin in pins:
            number = pin['PinNumber']
            net = info[number]['net']
            name = connected.get(pin['PrimitiveId'])
            if not isinstance(net, str) or name and net != name:
                raise ValueError('Named wire or marker differs from its manufacturing net')
            mapping[uid][number] = net
    return dict(pin_nets=fingerprint(mapping), pin_count=sum(map(len, mapping.values())),
                excluded_non_pcb=sorted(excluded))


async def preview(w, p):
    spec = p['spec']
    verify = spec['mode'] == 'verify_named_wires'
    required = {'mode', 'project_id', 'plan_id' if verify else 'expected_fingerprint'}
    optional = {'netlist_snapshot_id', 'save_job_id'} if verify else {'netlist_snapshot_id', 'repair'}
    if not required <= spec.keys() <= required | optional or not all(
            isinstance(v, str) and v for k,v in spec.items() if k != 'repair'):
        raise ValueError('Use mode, project_id, expected_fingerprint or verification plan_id and optional netlist_snapshot_id')
    if 'repair' in spec:
        repair.validate_request(spec['repair'])
        p = dict(p, _measure_out=True)
    if p.get('project_id', spec['project_id']) != spec['project_id']:
        raise ValueError('Conflicting marker conversion projects')
    p = dict(p, project_id=spec['project_id'], kind='sch')
    target = _target(w, p)
    with native_scope.pin_target(w.service, target):
        if verify:
            saved = _load(w, p, spec['plan_id'])
            return await _readback(w, p, saved, spec['plan_id'], spec.get('netlist_snapshot_id'), spec.get('save_job_id'))
        identity = _identity(w.service, p)
        measured = await _measure(w, p)
        if measured[0]['fingerprint'] != spec['expected_fingerprint']:
            raise ValueError('Marker conversion needs the current geometry-only fingerprint')
        value = await asyncio.to_thread(_prepared, measured, spec['repair']) if 'repair' in spec else await asyncio.to_thread(_prepared, measured)
        native_scope.check_target(w.service, target)
        if value['state'] != 'planned':
            return {**value, 'fingerprint': measured[0]['fingerprint'], 'write_attempted': False}
        before = conv.model(*measured[:4], review_crossings=True) if 'repair' in spec else conv.model(*measured[:4])
        baseline = (_netlist(w.store.get(spec['netlist_snapshot_id'], kind='snapshot'), measured[0], before)
                    if spec.get('netlist_snapshot_id') else None)
        plan = dict(identity=identity, review=_review(value), before=before, netlist=baseline)
        key = w.store.save(conv.WORKFLOW, plan)
        return dict(state='planned', plan_id=key, fingerprint=value['fingerprint'], summary=value['summary'],
                    target_fingerprint=value['target_fingerprint'], write_attempted=False,
                    **(dict(port_direction='OUT', junctions=value['joins'], pin_contacts_verified=True)
                       if 'repair' in spec else dict(port_direction='IN')),
                    changes=value['tasks'], netlist_baseline=baseline, persistence_verified=False)


def _verify(saved, measured, backup, snapshot=None, pre_save=None):
    page, parts, pins, wires, boxes = measured
    review = saved['review']
    after = conv.model(page, parts, pins, wires)
    if 'repair' in review:
        repair.verify(saved['before'], after, review['joins'], review['tasks'])
    else:
        conv.verify(saved['before'], after, review['tasks'], review['retained'])
    if wire_net_display_violations(page['source']):
        raise ValueError('Visible wire NET labels remain')
    # A verified save job binds its own exact input and output. Compare the
    # reviewed source to its input, but always measure pins and bounds live.
    defaults = marker_conversion_defaults.compare(saved, backup, pre_save or page)
    outside = repair.layout_conflicts(page, after, boxes, review['tasks'], readback=True) if 'repair' in review else []
    for t in (() if 'repair' in review else review['tasks']):
        for key in [t['marker_id']] + ([t['name_id']] if t['kind'] == 'netport' else []):
            left, low, right, high = layout._bounds(boxes[key])
            x, y, xx, yy = t['envelope']
            if left < x or low < y or right > xx or high > yy:
                outside.append(key)
    report = None
    if snapshot is not None:
        report = _netlist(snapshot, page, after)
        if report != saved.get('netlist'):
            raise ValueError('Manufacturing pin networks differ or the preview lacks a baseline')
    return dict(state='needs_layout_review' if outside else 'verified', after_fingerprint=page['fingerprint'],
                summary=review['summary'], outside_envelopes=outside, source_verified=True,
                native_markers_verified=True, pin_contacts_verified=True, effective_names_verified=True,
                manufacturing_netlist_verified=report is not None, netlist_comparison=report,
                serialization_defaults=defaults, editor_roundtrip_verified=pre_save is not None,
                persistence_verified=False)


def _saved_input(w, p, saved, page, save_job_id):
    status = w.service.jobs.status(save_job_id)
    proof = status.get('result') or {}
    identity = saved['identity']
    if (status.get('state') != 'finished' or status.get('operation') != 'schematic.save_reopen_verify'
            or status.get('save_window_digest') != identity['window']
            or status.get('owner', {}).get('id') != identity['owner']
            or any(status.get(k) != p[k] for k in ('session', 'project_id', 'document_id'))
            or proof.get('state') != 'verified' or proof.get('verification') != 'project_export'
            or any(proof.get(k) is not True for k in ('current_state_verified', 'editor_roundtrip_verified',
                                                      'project_export_verified', 'reopened'))
            or proof.get('fingerprint') != page['fingerprint'] or proof.get('backup_id') != status.get('backup_id')
            or not proof.get('backup_id') or proof.get('scope_id')):
        raise ValueError('Require a verified single-page export roundtrip for this caller and current page')
    original = w.store.get(proof['backup_id'], kind='document-backup')
    if (original['document'] != page['document'] or original['fingerprint'] != proof.get('expected_fingerprint')
            or content_fingerprint(original) != original['fingerprint']):
        raise ValueError('Save backup differs from the verified input')
    return original


async def _review_reopened_wires(w, p, saved, page, status, receipt, *, marker_sample=None):
    """Independently review an acknowledged legacy save. Never update its result."""
    from . import schematic_persistence_review as review
    identity = saved['identity']
    if ('repair' not in saved['review'] or identity != _identity(w.service, p)
            or status.get('save_window_digest') != identity['window']
            or status.get('owner', {}).get('id') != identity['owner']
            or any(status.get(k) != p[k] for k in ('session', 'project_id', 'document_id'))
            or not status.get('input_artifact_id') or receipt.get('after_fingerprint') != page['fingerprint']):
        raise ValueError('Require the original junction plan, save caller and reopened page')
    params = w.store.get(status['input_artifact_id']).get('parameters', {})
    if (not review._export_review_allowed(status, params)
            or status['progress']['stage'] != 'checking_readback'
            or params['expected_fingerprint'] != page['fingerprint']):
        raise ValueError('No eligible acknowledged wire-order save receipt')
    original = w.store.get(status['backup_id'], kind='document-backup')
    proof = await review._review_export(w, p, status, params, page, marker_sample=marker_sample)
    joined = {item['retain'] for item in saved['review']['joins']}
    if not set(proof['wire_order_review']['reordered_wire_ids']) <= joined:
        raise ValueError('Wire order changed outside the reviewed junctions')
    return original, proof


async def _readback(w, p, saved, plan_id, snapshot_id=None, save_job_id=None):
    if 'repair' in saved['review']:
        p = dict(p, _measure_out=True)
    measured = await _measure(w, p)
    key = w.store.save('marker-conversion-readback', measured[0])
    try:
        receipt = w.store.operation_receipt(conv.WORKFLOW + ':' + plan_id) or {}
        if (receipt.get('plan_id') != plan_id or not receipt.get('backup_id')
                or receipt.get('source_acknowledged') is not True):
            raise ValueError('No acknowledged conversion with a backup for this plan')
        backup = w.store.get(receipt['backup_id'], kind='document-backup')
        snapshot = w.store.get(snapshot_id, kind='snapshot') if snapshot_id else None
        prior = recovered = None
        if save_job_id:
            status = w.service.jobs.status(save_job_id)
            if status.get('state') == 'failed':
                prior, recovered = await _review_reopened_wires(
                    w, p, saved, measured[0], status, receipt, marker_sample=measured[1:4])
            else:
                prior = _saved_input(w, p, saved, measured[0], save_job_id)
        result = await asyncio.to_thread(_verify, saved, measured, backup, snapshot, prior)
        if recovered:
            result.update(original_save_state='failed', recovered_save_review=recovered)
        result.update(conversion_job_id=receipt['job_id'], backup_id=receipt['backup_id'], save_job_id=save_job_id)
    except ValueError as exc:
        result = dict(state='needs_review', error=str(exc), after_fingerprint=measured[0]['fingerprint'],
                      persistence_verified=False)
    return dict(result, readback_artifact_id=key, write_attempted=False)


async def apply(w, p):
    job = p.get('_job_id')
    if not job or p.get('phase') != conv.MODE or not p.get('expected_fingerprint'):
        raise ValueError('Submit a marker conversion job with a reviewed fingerprint')
    target = _target(w, p)
    p = dict(p, kind='sch')
    with native_scope.pin_target(w.service, target, writing=True):
        lease = require_exclusive_editor_control(w.service, p)['lease_id']
        saved = _load(w, p, p['plan_id'])
        review = saved['review']
        key = conv.WORKFLOW + ':' + p['plan_id']
        if w.store.operation_receipt(key):
            raise ValueError('Marker conversion already attempted. Inspect the job and backup, never replay')
        if p['expected_fingerprint'] != review['fingerprint']:
            raise ValueError('Supplied fingerprint differs from the reviewed marker preview')
        w.service.jobs.checkpoint(job, stage='checking_marker_conversion')
        if 'repair' in review:
            p = dict(p, _measure_out=True)
        measured = await _measure(w, p)
        current = await asyncio.to_thread(_prepared, measured, review['repair']) if 'repair' in review else await asyncio.to_thread(_prepared, measured)
        if _review(current) != review:
            raise ValueError('Source, pin contacts, bounds or marker plan changed. Generate a new preview')
        backup = await w.backup(p)
        if (backup['fingerprint'] != review['fingerprint']
                or _source_guard(w.store.get(backup['backup_id'])['source']) != review['guard']
                or _identity(w.service, p) != saved['identity']
                or require_exclusive_editor_control(w.service, p)['lease_id'] != lease):
            raise ValueError('Marker target, source or lease changed before handoff')
        w.service.jobs.update(job, backup=backup)
        w.service.jobs.checkpoint(job, stage='writing_marker_conversion')
        result = dict(job_id=job, plan_id=p['plan_id'], backup_id=backup['backup_id'], state='attempting',
                      replayed=False, source_acknowledged=False, persistence_verified=False)
        w.store.operation_receipt(key, result)
        try:
            ok = await w.service.call(p['session'], 'api.call', {
                'project_id': p['project_id'], 'document_id': p['document_id'],
                'path': 'sys_FileManager.setDocumentSource', 'args': [current['source']],
                'marker_conversion': True, **review['guard']})
            if ok is not True:
                raise ValueError('Source handoff was not acknowledged')
            result['source_acknowledged'] = True
            w.store.operation_receipt(key, result)
            w.service.jobs.checkpoint(job, stage='checking_marker_readback')
            result.update(await _readback(w, p, saved, p['plan_id']))
            result['write_attempted'] = True
            if result['state'] == 'verified':
                result['state'] = 'converted'
        except Exception as exc:
            from .jobs import JobCancelled
            if isinstance(exc, JobCancelled):
                raise
            result.update(state='needs_review', error=str(exc))
        w.store.operation_receipt(key, result)
        return result

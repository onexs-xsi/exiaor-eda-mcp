"""Page-scoped official schematic automation with durable input and read-back.

V3's SCH_Document uuids parameter contains schematic PAGE UUIDs. Omitting it
can process every open page. The host RPC deliberately returns no result, even
after a successful run, so source and manufacturing connectivity are the evidence.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256

from .store import fingerprint, now
from . import native_topology as topology
from .check_recovery import _strict_source_comparison


NATIVE_MODES = ('routing', 'layout', 'layout_and_routing')
NATIVE_PATHS = ('sch_Document.autoLayout', 'sch_Document.autoRouting')


def connectivity_signature(netlist):
    """Keep named nets exact; compare generated $ net names by pin membership."""
    components = netlist.get('components') if isinstance(netlist, dict) else None
    if not isinstance(components, dict):
        raise ValueError('A manufacturing netlist is required for native automation')
    named, generated, identities = {}, defaultdict(list), {}
    for uid, part in sorted(components.items()):
        identities[uid] = part.get('props', {}).get('Designator')
        pins = part.get('pinInfoMap')
        if not isinstance(pins, dict):
            raise ValueError(f'Manufacturing pins unavailable for {uid}')
        for number, pin in sorted(pins.items()):
            terminal = (uid, str(number))
            net = pin.get('net') or ''
            if not isinstance(net, str):
                raise ValueError('Manufacturing net names must be strings')
            if net.startswith('$'):
                generated[net].append(terminal)
            else:
                named[terminal] = net
    return fingerprint({'identities': identities,
                        'named': sorted((uid, pin, net) for (uid, pin), net in named.items()),
                        'generated': sorted(sorted(terminals) for terminals in generated.values())})


def page_input(snapshot):
    """Project the current page by measured primitive and manufacturing identity."""
    if snapshot.get('kind') not in ('sch', 'schematic'):
        raise ValueError('Native schematic automation requires a schematic page')
    document = snapshot.get('document') or {}
    if not document.get('id') or not document.get('project_id'):
        raise ValueError('A complete page/project identity is required')
    netlist = snapshot.get('project_netlist') or {}
    connectivity_signature(netlist)
    devices = snapshot.get('devices') or []
    if not 1 <= len(devices) <= 100:
        raise ValueError('Native automation currently supports 1..100 devices on one page')
    source_ids = {r['id'] for r in snapshot['records'] if r['type'] == 'COMPONENT'}
    selected, identity, nc, seen_refs = {}, {}, {}, set()
    for component in devices:
        uid, pid, ref = (component.get(k) for k in ('UniqueId', 'PrimitiveId', 'Designator'))
        part = netlist['components'].get(uid)
        if not uid or not pid or pid not in source_ids or not ref or uid in selected or ref in seen_refs:
            raise ValueError('Missing or ambiguous page component identity; multi-unit parts need a reviewed workflow')
        if not part or part.get('props', {}).get('Designator') != ref:
            raise ValueError(f'Manufacturing identity mismatch for {ref}')
        measured = component.get('pins')
        if not isinstance(measured, list) or not measured:
            raise ValueError(f'Measured pins unavailable for {ref}')
        by_number = {str(pin.get('PinNumber')): pin for pin in measured}
        if len(by_number) != len(measured) or set(by_number) != set(part['pinInfoMap']):
            raise ValueError(f'Incomplete or ambiguous manufacturing pin mapping for {ref}')
        pins = {}
        for number, pin in part['pinInfoMap'].items():
            pins[number] = {'name': str(pin.get('name') or ''), 'number': str(number),
                            'net': pin.get('net') or '', 'props': {'Pin Number': str(number)}}
            if not isinstance(by_number[number].get('NoConnected'), bool):
                raise ValueError(f'Native no-connect state unavailable for {ref}.{number}')
            nc[f'{uid}:{number}'] = by_number[number]['NoConnected']
        selected[uid] = {'pinInfoMap': pins}
        identity[pid] = {key: deepcopy(component.get(key)) for key in
                         ('UniqueId', 'Designator', 'Component', 'SubPartName', 'Device', 'Symbol', 'Footprint', 'ComponentType', 'SupplierId')}
        seen_refs.add(ref)
    return {'props': {'uuids': [document['id']], 'netlist': {'component': selected}},
            'component_identity': identity, 'no_connects': nc,
            'connectivity': connectivity_signature(netlist),
            'device_count': len(selected),
            'named_nets': sorted({pin['net'] for part in selected.values() for pin in part['pinInfoMap'].values()
                                  if pin['net'] and not pin['net'].startswith('$')})}


def native_delta(before, after):
    def table(snapshot):
        return {(r['type'], r.get('id')): r.get('properties') for r in snapshot['records'] if r['type'] != 'DOCHEAD'}
    left, right = table(before), table(after)
    return {'added': dict(Counter(kind for kind, key in right.keys() - left.keys())),
            'removed': dict(Counter(kind for kind, key in left.keys() - right.keys())),
            'modified': dict(Counter(kind for kind, key in left.keys() & right.keys() if left[kind, key] != right[kind, key]))}


def _source_target(snapshot, p):
    document = snapshot.get('document') or {}
    if (snapshot.get('kind') not in ('sch', 'schematic')
            or document.get('id') != p['document_id']
            or document.get('project_id') != p['project_id']):
        raise ValueError('Native path source belongs to a different project/page')


def verify_native(before, after, mode):
    expected, actual = page_input(before), page_input(after)
    if after['document'].get('id') != before['document'].get('id') or after['document'].get('project_id') != before['document'].get('project_id'):
        raise ValueError('Native automation returned a different project/page')
    if expected['component_identity'] != actual['component_identity']:
        raise ValueError('Native automation changed component identities')
    if expected['no_connects'] != actual['no_connects']:
        raise ValueError('Native automation changed no-connect states')
    if expected['connectivity'] != actual['connectivity']:
        raise ValueError('Native automation changed manufacturing pin/net connectivity')
    if {r['id'] for r in before.get('component', [])} != {r['id'] for r in after.get('component', [])}:
        raise ValueError('Native automation added or removed page symbols')
    if mode == 'routing':
        old = {r['id']: r['properties'] for r in before['records'] if r['type'] == 'COMPONENT'}
        new = {r['id']: r['properties'] for r in after['records'] if r['type'] == 'COMPONENT'}
        if old != new:
            raise ValueError('Routing moved or altered schematic components')
    return {'component_identities_preserved': True, 'no_connects_preserved': True,
            'project_connectivity_preserved': True, 'delta': native_delta(before, after)}


class NativeWorkflows:
    async def native_measurements(self, p, snapshot, *, include_boxes=True):
        """Complete source-bracketed native pins; no export or SaveAll."""
        from .workflows import plain
        await self.check_target(p)
        first = await self.capture({**p, 'kind': 'sch'})
        same = lambda a, b: _strict_source_comparison(a['source'], p['document_id']) == _strict_source_comparison(b['source'], p['document_id'])
        if not same(first, snapshot) or first['fingerprint'] != snapshot['fingerprint']:
            raise ValueError('Full source changed before native topology measurement')
        raw_rows = await self.api(p, 'sch_PrimitiveComponent.getAll')
        rows = plain(raw_rows)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError('Native component identities are malformed or duplicate')
        native_ids = [row.get('PrimitiveId') for row in rows]
        if any(not isinstance(pid, str) or not pid for pid in native_ids) or len(set(native_ids)) != len(rows):
            raise ValueError('Native component identities are malformed or duplicate')
        source_ids = {row['id'] for row in first.get('component', [])}
        if not source_ids or set(native_ids) != source_ids:
            raise ValueError('Complete native component coverage differs from current schematic source')
        native = dict(zip(native_ids, rows, strict=True))
        ordinary = [pid for pid, c in native.items() if c.get('ComponentType') == 'part']
        box_ids = ordinary if include_boxes else []
        calls = [('sch_PrimitiveComponent.getAllPinsByPrimitiveId', [pid]) for pid in native]
        calls += [('sch_Primitive.getPrimitivesBBox', [[pid]]) for pid in box_ids]
        raw_values = await self.api_reads(p, calls)
        values = plain(raw_values)
        pins = dict(zip(native, values[:len(native)], strict=True))
        boxes = dict(zip(box_ids, values[len(native):], strict=True))
        await self.check_target(p)
        second = await self.capture({**p, 'kind': 'sch'})
        if not same(first, second) or second['fingerprint'] != snapshot['fingerprint']:
            raise ValueError('Full source changed during native topology measurement')
        value = {**snapshot, '_independent_native_components': deepcopy(native),
                 'all_component_pins': deepcopy(pins), '_independent_native_boxes': deepcopy(boxes),
                 '_native_capture_raw': {'components': deepcopy(raw_rows),
                     'pins': deepcopy(dict(zip(native, raw_values[:len(native)], strict=True))),
                     'boxes': deepcopy(dict(zip(box_ids, raw_values[len(native):], strict=True)))},
                 '_native_capture_source_before': first['source'], '_native_capture_source_after': second['source']}
        topology._bound(value)
        if 'components_runtime' in snapshot:
            runtime = {c['PrimitiveId']: c for c in snapshot['components_runtime']}
            if set(runtime) != set(native):
                raise ValueError('Semantic/native component coverage differs')
            for pid, component in native.items():
                if topology._json({key: runtime[pid].get(key) for key in component}) != topology._json(component):
                    raise ValueError('Semantic snapshot differs from full native component data')
                if ((pid in ordinary and topology._json(runtime[pid].get('pins')) != topology._json(pins[pid]))
                        or (pid in boxes and topology._json(runtime[pid].get('bbox')) != topology._json(boxes[pid]))):
                    raise ValueError('Semantic/native ordinary pins or BBox differ')
        return value

    async def native_auxiliary_source(self, p, result, phase, before, candidate):
        """One explicit bounded source submission, with durable independent trace."""
        entry = {'phase': phase, 'document': before['document'], 'session': p['session'],
            'job_id': p.get('_job_id'), 'plan_id': p['plan_id'], 'backup_id': result['backup_id'],
            'path': 'sys_FileManager.setDocumentSource', 'source_sha256': sha256(candidate['source'].encode()).hexdigest(),
            'state': 'prepared', 'host_returned': False, 'readback_verified': False,
            'before_snapshot_id': self.store.save('sch-native-aux-before', before),
            'before_fingerprint': before['fingerprint'],
            'candidate_artifact_id': self.store.save('sch-native-aux-candidate', candidate),
            'candidate_fingerprint': candidate['target_fingerprint']}
        result['auxiliary_trace'].append(entry)
        await self.check_target(p)
        immediate = await self.capture({**p, 'kind': 'sch'})
        if (_strict_source_comparison(immediate['source'], p['document_id'])
                != _strict_source_comparison(before['source'], p['document_id'])):
            raise ValueError('Full source changed immediately before auxiliary submission')
        self.service.jobs.checkpoint(p.get('_job_id'), stage=phase)
        entry.update(state='dispatched', dispatched_at=now())
        entry['dispatch_artifact_id'] = self.store.save('sch-native-aux-dispatch', entry)
        returned = await self.api(p, 'sys_FileManager.setDocumentSource', [candidate['source']])
        entry.update(state='host_returned', host_returned=True, host_result=returned, returned_at=now())
        entry['return_artifact_id'] = self.store.save('sch-native-aux-return', entry)
        if returned is not True:
            raise ValueError('Auxiliary source submission was not confirmed; no retry')
        after = await self.capture({**p, 'kind': 'sch'})
        entry['after_snapshot_id'] = self.store.save('sch-native-aux-after', after)
        entry['after_fingerprint'] = after['fingerprint']
        _source_target(after, p)
        defaults = topology.verify_materialization(candidate, after, phase)
        entry.update(state='observed', readback_verified=True, materialization_defaults=defaults,
            delta=native_delta(before, after), observed_at=now())
        entry['observation_artifact_id'] = self.store.save('sch-native-aux-observation', entry)
        result['source_lineage'].append({'kind': 'auxiliary', 'index': len(result['auxiliary_trace']) - 1,
            'phase': phase, 'before_snapshot_id': entry['before_snapshot_id'], 'after_snapshot_id': entry['after_snapshot_id']})
        return after

    async def native_capabilities(self, p):
        response = await self.service.call(p['session'], 'api.capabilities', {'paths': [
            *NATIVE_PATHS, 'pcb_Document.autoRouting', 'pcb_Document.autoLayout',
            'pcb_Document.getCalculatingRatlineStatus', 'pcb_Document.startCalculatingRatline',
            'pcb_Document.stopCalculatingRatline', 'sys_FileManager.setDocumentSource']})
        return {**response, 'scope': 'Read-only capability metadata. Callable does not mean verified on this document.',
                'ratline_policy': 'No automatic pause: a host-wide transaction with guaranteed resume and DRC is required.'}

    async def sch_native_plan(self, p):
        mode = p.get('mode', 'routing')
        if mode not in NATIVE_MODES:
            raise ValueError(f'mode must be one of {NATIVE_MODES}')
        await self.check_target(p)
        snapshot = await self.semantic_snapshot({**p, 'kind': 'sch', 'semantic': True, 'include_pins': True})
        prepared = page_input(snapshot)
        paths = list(NATIVE_PATHS) if mode == 'layout_and_routing' else [NATIVE_PATHS[0 if mode == 'layout' else 1]]
        capabilities = await self.native_capabilities(p)
        methods = {m['path']: m for m in capabilities.get('methods', [])}
        unavailable = [path for path in paths if not methods.get(path, {}).get('available')]
        if unavailable:
            return {'state': 'unsupported', 'document': snapshot['document'], 'unavailable': unavailable, 'capabilities': capabilities}
        snapshot = await self.native_measurements(p, snapshot)
        native_topology = topology.topology_input(snapshot)
        if mode == 'layout':
            nets = Counter(pin['net'] for part in prepared['props']['netlist']['component'].values()
                           for pin in part['pinInfoMap'].values() if pin['net'])
            if snapshot.get('wire') or any(count > 1 for count in nets.values()):
                raise ValueError('Native layout only moves symbols; use layout_and_routing to preserve wired connectivity')
        # Keep the host's default device classification. Ref prefixes alone do
        # not establish device type (and old V3 may default to otherDevice).
        plan = {'kind': 'sch-native-plan', 'document': snapshot['document'], 'fingerprint': snapshot['fingerprint'],
                'mode': mode, 'paths': paths, 'input': prepared, 'before': snapshot, 'capabilities': capabilities,
                # Current host mR traverses both parts and net markers. A
                # manufacturing UID override omits markers (which have no UID)
                # and gives them empty nets. Its explicit empty container selects
                # the host's pin-AST branch without exporting/saving between paths.
                'worker_props': {'uuids': [snapshot['document']['id']], 'netlist': {}},
                'worker_net_source': 'current_host_pin_ast', 'topology': native_topology,
                'scope': 'Exactly one schematic page; existing manufacturing connectivity is the intended netlist.'}
        key = self.store.save('sch-native-plan', plan)
        return {'state': 'planned', 'plan_id': key, 'document': plan['document'], 'mode': mode, 'paths': paths,
                'device_count': prepared['device_count'], 'named_nets': prepared['named_nets'],
                'page_uuids': prepared['props']['uuids'], 'fingerprint': plan['fingerprint'], 'scope': plan['scope'],
                'limitations': ['Official BETA worker may require network access or display progress UI.',
                                'Source and connectivity read-back determine the result; no automatic retry.',
                                'Backup restores source where supported; arbitrary host edits are not guaranteed reversible.']}

    async def sch_native_apply(self, p):
        from .native_lineage import (_measurement, layout_source_effect, routing_source_effect,
            verify_native_geometry, verify_source_lineage)
        await self.check_target(p)
        plan = self.store.get(p['plan_id'])
        if plan.get('kind') != 'sch-native-plan' or plan['document'].get('id') != p['document_id'] or plan['document'].get('project_id') != p['project_id']:
            raise ValueError('Native plan belongs to a different project/page')
        if (plan.get('worker_net_source') != 'current_host_pin_ast'
                or plan.get('worker_props') != {'uuids': [p['document_id']], 'netlist': {}}):
            raise ValueError('Native worker input must use exactly one page and the reviewed host pin AST')
        _measurement(plan['before'], plan['document'], raw_transport=True)
        before = await self.semantic_snapshot({**p, 'kind': 'sch', 'semantic': True, 'include_pins': True})
        before = await self.native_measurements(p, before)
        if before['fingerprint'] != plan['fingerprint'] or page_input(before) != plan['input']:
            raise ValueError('Schematic or manufacturing netlist changed after native planning')
        if (topology._json(topology.topology_input(before)) != topology._json(plan.get('topology'))
                or topology._json(before['project_netlist']) != topology._json(plan['before']['project_netlist'])):
            raise ValueError('Complete native topology or typed netlist changed after planning')
        if (_strict_source_comparison(before['source'], p['document_id'])
                != _strict_source_comparison(plan['before']['source'], p['document_id'])):
            raise ValueError('Full ordered source changed after native planning')
        backup = await self.backup({**p, 'kind': 'sch'})
        if backup['fingerprint'] != before['fingerprint']:
            raise ValueError('Schematic changed during native backup; no automation was invoked')
        result = {'state': 'failed', **backup, 'plan_id': p['plan_id'], 'mode': plan['mode'],
                  'session': p['session'], 'job_id': p.get('_job_id'),
                  'host_results': [], 'worker_trace': [], 'auxiliary_trace': [], 'source_lineage': [],
                  'worker_completion_verified': False, 'saved': False}
        expected_source = before['fingerprint']
        expected_snapshot = before
        handoff = None
        try:
            for path in plan['paths']:
                await self.check_target(p)
                self.service.jobs.checkpoint(p.get('_job_id'),stage=path)
                # Source-only reads here: manufacturing export can SaveAll and
                # change the temporary connections between layout and routing.
                path_before = await self.capture({**p, 'kind': 'sch'})
                entry = {'order': len(result['worker_trace']), 'path': path,
                         'document': plan['document'], 'session': p['session'],
                         'job_id': p.get('_job_id'), 'plan_id': p['plan_id'],
                         'backup_id': backup['backup_id'], 'page_uuids': plan['input']['props']['uuids'],
                         'api_args': [deepcopy(plan['worker_props'])],
                         'state': 'prepared', 'host_returned': False, 'readback_verified': False,
                         'before_snapshot_id': self.store.save('sch-native-path-before', path_before),
                         'before_fingerprint': path_before['fingerprint']}
                result['worker_trace'].append(entry)
                await self.check_target(p)
                _source_target(path_before, p)
                if (path_before['fingerprint'] != expected_source
                        or _strict_source_comparison(path_before['source'], p['document_id'])
                        != _strict_source_comparison(expected_snapshot['source'], p['document_id'])):
                    raise ValueError('Source changed before the next native path; no further automation invoked')
                path_before = await self.native_measurements(p, path_before)
                entry['before_snapshot_id'] = self.store.save('sch-native-path-before', path_before)
                self.service.jobs.checkpoint(p.get('_job_id'), stage=path)
                entry.update(state='dispatched', dispatched_at=now())
                entry['dispatch_artifact_id'] = self.store.save('sch-native-path-dispatch', entry)
                value = await self.api(p, path, entry['api_args'])
                result['host_results'].append({'path': path, 'result': value})
                entry.update(state='host_returned', host_returned=True, host_result=value, returned_at=now())
                entry['return_artifact_id'] = self.store.save('sch-native-path-return', entry)
                path_after = await self.capture({**p, 'kind': 'sch'})
                entry['after_snapshot_id'] = self.store.save('sch-native-path-after', path_after)
                entry['after_fingerprint'] = path_after['fingerprint']
                await self.check_target(p)
                _source_target(path_after, p)
                # A complete readback is not yet a bounded worker result. Check
                # its allowed source changes and full native identity before
                # any handoff, cleanup or subsequent worker can consume it.
                if path == NATIVE_PATHS[0]:
                    layout_source_effect(path_before, path_after, set(plan['input']['component_identity']))
                else:
                    routing_source_effect(path_before, path_after, before, plan['topology']['wire_bindings'])
                path_after = await self.native_measurements(p, path_after)
                entry['after_snapshot_id'] = self.store.save('sch-native-path-after', path_after)
                topology._same_native(before, path_after)
                if path == NATIVE_PATHS[1]:
                    verify_native_geometry(path_before, path_after)
                entry.update(state='observed', readback_verified=True,
                             delta=native_delta(path_before, path_after), observed_at=now())
                entry['observation_artifact_id'] = self.store.save('sch-native-path-observation', entry)
                result['source_lineage'].append({'kind': 'worker', 'index': entry['order'], 'path': path,
                    'before_snapshot_id': entry['before_snapshot_id'], 'after_snapshot_id': entry['after_snapshot_id']})
                expected_source = path_after['fingerprint']
                expected_snapshot = path_after
                if path == NATIVE_PATHS[0] and plan['mode'] == 'layout_and_routing' and plan['topology']['wire_bindings']:
                    placed = path_after
                    handoff = topology.anchor_source(before, placed, namespace='native:' + p['plan_id'])
                    pointed = await self.native_auxiliary_source(p, result, 'topology_handoff', placed, handoff)
                    measured = await self.native_measurements(p, pointed)
                    result['handoff_topology_verification'] = topology.verify_contacts(measured, handoff)
                    result['handoff_measurements_id'] = self.store.save('sch-native-handoff-measurements', measured)
                    expected_source = pointed['fingerprint']
                    expected_snapshot = pointed
            if NATIVE_PATHS[1] in plan['paths'] and plan['topology']['wire_bindings']:
                routed = path_after
                handoff = handoff or plan['topology']
                cleanup = topology.finish_source(routed, handoff)
                if (_strict_source_comparison(cleanup['source'], p['document_id'])
                        == _strict_source_comparison(routed['source'], p['document_id'])):
                    cleaned = routed
                    result['cleanup_not_needed'] = True
                else:
                    cleaned = await self.native_auxiliary_source(p, result, 'topology_cleanup', routed, cleanup)
                measured = await self.native_measurements(p, cleaned)
                result['topology_verification'] = topology.verify_contacts(measured, handoff)
                result['cleanup_measurements_id'] = self.store.save('sch-native-cleanup-measurements', measured)
                expected_source = cleaned['fingerprint']
                expected_snapshot = cleaned
            after = await self.semantic_snapshot({**p, 'kind': 'sch', 'semantic': True, 'include_pins': True})
            after = await self.native_measurements(p, after)
            result['after_fingerprint'] = after['fingerprint']
            if after['fingerprint'] != expected_source:
                raise ValueError('Final semantic source differs from the last observed native path; automatic save refused')
            original_lines = {r['id'] for r in before.get('line', [])}
            new_lines = {r['id'] for r in expected_snapshot.get('line', [])} - original_lines
            result['final_source_order_verification'] = topology.verify_line_order(expected_snapshot, after, new_line_ids=new_lines)
            result['verification'] = verify_native(before, after, plan['mode'])
            if topology._json(before['project_netlist']) != topology._json(after['project_netlist']):
                raise ValueError('Native automation changed the complete typed manufacturing netlist')
            result['complete_typed_netlist_preserved'] = True
            result['topology_verification'] = topology.verify_contacts(after, handoff or plan['topology'])
            result['after_snapshot_id'] = self.store.save('sch-native-after', after)
            result['source_lineage_verification'] = verify_source_lineage(
                self.store, plan, result, after, require_saved=False)
            if after['fingerprint'] == before['fingerprint']:
                result.update(state='no_change', explanation='The host made no observable source change; routing/layout success is not claimed.')
            else:
                result['drc'] = await self.api(p, 'sch_Drc.check', [False, False, True])
                await self.check_target(p)
                stable = await self.capture({**p, 'kind': 'sch'})
                if (stable['fingerprint'] != after['fingerprint']
                        or _strict_source_comparison(stable['source'], p['document_id'])
                        != _strict_source_comparison(after['source'], p['document_id'])):
                    raise ValueError('Schematic changed during native DRC; automatic save refused')
                result['saved'] = await self.api(p, 'sch_Document.save') is True
                if result['saved']:
                    saved_source = await self.capture({**p, 'kind': 'sch'})
                    result['saved_source_snapshot_id'] = self.store.save('sch-native-saved-source', saved_source)
                    result['saved_source_order_verification'] = topology.verify_line_order(after, saved_source, new_line_ids=new_lines)
                result['state'] = 'changed_needs_review' if result['saved'] else 'save_failed'
                if result['saved']:
                    result['saved_lineage_verification'] = verify_source_lineage(self.store, plan, result, after)
        except Exception as error:
            result.update(state='verification_failed', error=f'{type(error).__name__}: {error}',
                          recovery='Inspect backup and current source before another operation. No automatic replay or rollback.')
            try:
                observed = await self.capture({**p, 'kind': 'sch'})
                result['after_fingerprint'] = observed['fingerprint']
                result['after_snapshot_id'] = self.store.save('sch-native-failed-after', observed)
            except Exception as read_error:
                result['readback_error'] = str(read_error)
        key = self.store.save('sch-native-result', result)
        return {'artifact_id': key, **result}

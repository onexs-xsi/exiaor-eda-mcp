"""Revalidate immutable native/auxiliary source evidence without invoking EDA.

Every artifact is bound to its kind, context, exact source and preceding step.
Auxiliary candidates are regenerated; worker effects remain independently
observable. This establishes engineering evidence, not final image acceptance.
"""
from collections import Counter
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import math
import re

from . import native_topology as T
from .document_source import component_content, content_fingerprint, parse_source
from .native_attribute_position import _bound_source
from .native_workflows import NATIVE_PATHS, NATIVE_MODES, native_delta, page_input
from .check_recovery import _strict_source_comparison


def _same(a, b):
    return T._json(a) == T._json(b)


def _read(store, identity, kind):
    T._require(isinstance(identity, str) and re.fullmatch('[a-f0-9]{32}', identity), 'Malformed native lineage artifact reference')
    value = store.get(identity, kind=kind)
    T._require(isinstance(value, dict), 'Native lineage artifact must be an object')
    return value


def _source(snapshot, document):
    T._require(snapshot.get('document') == document and snapshot.get('kind') == 'sch'
        and not snapshot.get('warnings'), 'Native lineage source scope differs')
    _, canonical, rows = _bound_source(snapshot)
    T._require(content_fingerprint(parse_source(snapshot['source'], document, 'sch')) == snapshot.get('fingerprint'),
        'Native lineage full source/fingerprint differs')
    return canonical, rows


def _table(rows):
    return {(r['header']['type'], r['header'].get('id')): r for r in rows}


def _measurement(snapshot, document, *, raw_transport=False):
    canonical, _ = _source(snapshot, document)
    for field in ('_native_capture_source_before', '_native_capture_source_after'):
        T._require(_strict_source_comparison(snapshot[field], document['id']) == canonical,
            'Native measurement source bracket differs')
    if raw_transport or '_native_capture_raw' in snapshot:
        from .workflows import plain
        raw = snapshot.get('_native_capture_raw')
        T._require(isinstance(raw, dict) and set(raw) == {'components', 'pins', 'boxes'},
            'Complete raw native transport capture required')
        rows = plain(raw['components'])
        T._require(isinstance(rows, list) and all(isinstance(row, dict) and isinstance(row.get('PrimitiveId'), str) for row in rows),
            'Malformed raw native component transport capture')
        components = {row['PrimitiveId']: row for row in rows}
        T._require(len(components) == len(rows) and _same(components, snapshot['_independent_native_components'])
            and _same(plain(raw['pins']), snapshot['all_component_pins'])
            and _same(plain(raw['boxes']), snapshot['_independent_native_boxes']),
            'Raw native transport differs from its engineering projection')
    T._bound(snapshot)
    return canonical


def _changed(a, b):
    missing = object()
    return {k for k in a.keys() | b.keys() if k not in a or k not in b or not _same(a.get(k, missing), b.get(k, missing))}


def _component_payload(row, snapshot):
    attrs = next((r.get('attributes') for r in snapshot.get('component', []) if r['id'] == row['header']['id']), None)
    return component_content(row['properties'], attrs)


def _pose_effect(a, b):
    """Attribute effects to finite geometric changes, keeping raw source exact."""
    translations = [abs(T._finite(a[field]) - T._finite(b[field])) for field in ('x', 'y')]
    translation = any(delta > T.EPS for delta in translations)
    angle = (T._finite(a['rotation']) - T._finite(b['rotation']) + 180) % 360 - 180
    T._require(type(a['isMirror']) is bool and type(b['isMirror']) is bool, 'Native component mirror must be boolean')
    return translation or abs(angle) > T.EPS or a['isMirror'] is not b['isMirror']


def layout_source_effect(before, after, ordinary_ids):
    """Current native placement may transform symbols and their attribute pose."""
    _, left = _source(before, before['document'])
    _, right = _source(after, before['document'])
    old, new = _table(left), _table(right)
    T._require(_same([r['header'] for r in left], [r['header'] for r in right]), 'Native layout changed primitive identity/header/order')
    poses = []
    component_ids = {key[1] for key in old if key[0] == 'COMPONENT'}
    wire_ids = {key[1] for key in old if key[0] == 'WIRE'}
    for key, row in old.items():
        a, b = row['properties'], new[key]['properties']
        if _same(a, b):
            continue
        if key[0] == 'COMPONENT':
            a, b = _component_payload(row, before), _component_payload(new[key], after)
            fields = _changed(a, b)
            T._require(fields <= {'x', 'y', 'rotation', 'isMirror'}, 'Native layout changed unrelated component content')
            effect = _pose_effect(a, b)
            if key[1] in ordinary_ids and effect:
                poses.append(key[1])
        elif key[0] == 'ATTR':
            owner = a.get('parentId')
            part_owner = owner in component_ids or isinstance(owner, str) and owner.split('-', 1)[0] in component_ids
            fields = _changed(a, b)
            if part_owner:
                T._require(fields <= {'x', 'y', 'rotation', 'align', 'zIndex'}, 'Native layout changed attribute identity/value/style')
            else:
                # The retained actual placement also materializes each WIRE's
                # Relevance index0→3 and NET index2→4. All payload/ownership and
                # every other style remain exact; these are explicit observations.
                defaults = {'NET': '[2,4]', 'Relevance': '[0,3]'}
                T._require(owner in wire_ids and fields <= {'zIndex'}
                    and T._json([a.get('zIndex'), b.get('zIndex')]) == defaults.get(a.get('key')),
                    'Native layout changed an unrelated source attribute')
            for field in fields & {'x', 'y', 'rotation', 'zIndex'}:
                T._require(all(v is None or type(v) in (int, float) and math.isfinite(v) for v in (a.get(field), b.get(field))),
                    'Native layout produced invalid attribute coordinates/stacking')
            if 'align' in fields:
                choices = {x + '_' + y for x in ('LEFT', 'CENTER', 'RIGHT') for y in ('TOP', 'MIDDLE', 'BOTTOM')}
                T._require(all(v is None or v in choices for v in (a.get('align'), b.get('align'))), 'Native layout alignment is unsupported')
        else:
            raise ValueError('Native layout changed unrelated full source content: ' + key[0])
    return sorted(poses)


def routing_source_effect(before, after, baseline, bindings):
    """Current routing may reshape/split LINEs inside existing electrical groups."""
    _, left = _source(before, before['document'])
    _, right = _source(after, before['document'])
    _, original = _source(baseline, before['document'])
    old, new = _table(left), _table(right)
    original_lines = {key[1] for key in _table(original) if key[0] == 'LINE'}
    T._require(_same([r['header'] for r in left if r['header']['type'] != 'LINE'],
        [r['header'] for r in right if r['header']['type'] != 'LINE']), 'Native routing changed non-LINE source identity/header/order')
    for key, row in old.items():
        if key[0] == 'LINE':
            continue
        T._require(key in new, 'Native routing removed an unrelated source primitive')
        a, b = row['properties'], new[key]['properties']
        if key[0] == 'COMPONENT':
            a, b = _component_payload(row, before), _component_payload(new[key], after)
        T._require(_same(a, b), 'Native routing moved a symbol or changed unrelated source payload')
    wires = {b['wire_id']: b for b in bindings}
    coords = {'startX', 'startY', 'endX', 'endY'}
    styles = {}
    for key, row in old.items():
        if key[0] == 'LINE':
            p = row['properties']
            styles.setdefault(p.get('lineGroup'), []).append({k: v for k, v in p.items() if k not in coords})
    geometry_changed = False
    nonzero_after = False
    for key in old.keys() | new.keys():
        if key[0] != 'LINE':
            continue
        a, b = old.get(key), new.get(key)
        group = (a or b)['properties'].get('lineGroup')
        if group not in wires:
            T._require(a is not None and b is not None and _same(a, b), 'Native routing changed an unrelated graphic LINE')
            continue
        if wires[group]['net'] is None:
            T._require(a is not None and b is not None and _same(a, b), 'Native routing changed an unrelated floating LINE')
        if a is not None and b is not None:
            ah, bh = dict(a['header']), dict(b['header'])
            if key[1] not in original_lines:
                ah.pop('ticket', None)
                bh.pop('ticket', None)
            T._require(_same(ah, bh), 'Native routing changed an original LINE header')
            T._require(_changed(a['properties'], b['properties']) <= coords, 'Native routing changed LINE ownership/style')
        if b is not None:
            p = b['properties']
            T._require(any(_same({k: v for k, v in p.items() if k not in coords}, style) for style in styles.get(group, [])),
                'Native routing introduced unsupported LINE group/style')
            values = [T._finite(p[field]) for field in ('startX', 'startY', 'endX', 'endY')]
            nonzero_after |= math.dist(values[:2], values[2:]) > T.EPS
            if a is None:
                header = b['header']
                templates = [row['header'] for row in left if row['header']['type'] == 'LINE' and row['properties'].get('lineGroup') == group]
                clean = lambda h: {k: v for k, v in h.items() if k not in ('id', 'ticket')}
                T._require(type(header.get('ticket')) is int and any(_same(clean(header), clean(template)) for template in templates),
                    'Native routing introduced unsupported LINE header data')
        if a is None or b is None:
            p = (a or b)['properties']
            values = [T._finite(p[field]) for field in ('startX', 'startY', 'endX', 'endY')]
            geometry_changed |= math.dist(values[:2], values[2:]) > T.EPS
        else:
            geometry_changed |= any(abs(T._finite(a['properties'][field]) - T._finite(b['properties'][field])) > T.EPS
                for field in coords)
    # Existing non-removed originals retain relative order. Only the LINEs
    # created since the immutable baseline may acquire new serialization slots.
    keep = lambda r: r['header']['type'] != 'LINE' or r['header'].get('id') in original_lines and ('LINE', r['header']['id']) in old and ('LINE', r['header']['id']) in new
    T._require(_same([r['header'] for r in left if keep(r)], [r['header'] for r in right if keep(r)]),
        'Native routing reordered original source records')
    return geometry_changed and nonzero_after


def verify_native_geometry(before, after):
    """Keep raw captures; permit only known native position/BBox float roundoff."""
    _measurement(before, before['document'])
    _measurement(after, before['document'])
    _, _, left, pins_left = T._bound(before)
    _, _, right, pins_right = T._bound(after)
    T._require(set(left) == set(right) and set(pins_left) == set(pins_right), 'Full native geometry identity coverage differs')
    maximum = 0.0

    def points(a, b, fields):
        nonlocal maximum
        T._require(_same({k: v for k, v in a.items() if k not in fields}, {k: v for k, v in b.items() if k not in fields}),
            'Native geometry changed a non-position property')
        for field in fields:
            delta = abs(T._finite(a[field]) - T._finite(b[field]))
            T._require(delta <= T.EPS, 'Native geometry changed beyond the existing tolerance')
            maximum = max(maximum, delta)

    for key in left:
        points(left[key], right[key], {'X', 'Y'})
    for key in pins_left:
        points(pins_left[key], pins_right[key], {'X', 'Y'})
    boxes_left, boxes_right = before.get('_independent_native_boxes'), after.get('_independent_native_boxes')
    ordinary = {pid for pid, row in left.items() if row['ComponentType'] == 'part'}
    T._require(isinstance(boxes_left, dict) and isinstance(boxes_right, dict)
        and set(boxes_left) == set(boxes_right) == ordinary, 'Full native ordinary BBox coverage differs')
    for key in ordinary:
        points(boxes_left[key], boxes_right[key], {'minX', 'minY', 'maxX', 'maxY'})
    return {'native_geometry_verified': True, 'maximum_observed_position_delta': maximum, 'existing_geometry_eps': T.EPS}


def _entry(store, entry, kind, result, plan, index):
    worker = kind == 'worker'
    prefix = 'sch-native-path-' if worker else 'sch-native-aux-'
    base_fields = ('document', 'session', 'job_id', 'plan_id', 'backup_id', 'before_snapshot_id', 'before_fingerprint')
    extra = ('order', 'path', 'page_uuids', 'api_args') if worker else ('phase', 'path', 'source_sha256', 'candidate_artifact_id', 'candidate_fingerprint')
    common = {key: entry[key] for key in (*base_fields, *extra)}
    for key in ('document', 'session', 'job_id', 'plan_id', 'backup_id'):
        T._require(_same(common[key], result[key]), 'Native lineage context differs: ' + key)
    T._require(common['document'] == plan['document'] and entry['state'] == 'observed'
        and entry['host_returned'] is True and entry['readback_verified'] is True, 'Native lineage has an unknown/unobserved step')
    if worker:
        T._require(type(entry['order']) is int and entry['order'] == index
            and entry['path'] == plan['paths'][index]
            and entry['page_uuids'] == [plan['document']['id']]
            and _same(entry['api_args'], [plan['worker_props']]), 'Native lineage worker path/arguments differ')
    else:
        T._require(entry['path'] == 'sys_FileManager.setDocumentSource' and entry['host_result'] is True, 'Auxiliary source dispatch/ACK differs')
    dispatch = {**common, 'state': 'dispatched', 'host_returned': False, 'readback_verified': False,
        'dispatched_at': entry['dispatched_at']}
    T._require(_same(_read(store, entry['dispatch_artifact_id'], prefix + 'dispatch'), dispatch), 'Native lineage dispatch artifact differs')
    returned = {**dispatch, 'state': 'host_returned', 'host_returned': True,
        'host_result': entry['host_result'], 'returned_at': entry['returned_at'], 'dispatch_artifact_id': entry['dispatch_artifact_id']}
    T._require(_same(_read(store, entry['return_artifact_id'], prefix + 'return'), returned), 'Native lineage return artifact differs')
    observed = {**returned, 'state': 'observed', 'readback_verified': True,
        'after_snapshot_id': entry['after_snapshot_id'], 'after_fingerprint': entry['after_fingerprint'],
        'delta': entry['delta'], 'observed_at': entry['observed_at'], 'return_artifact_id': entry['return_artifact_id']}
    if not worker:
        observed['materialization_defaults'] = entry['materialization_defaults']
    T._require(_same(_read(store, entry['observation_artifact_id'], prefix + 'observation'), observed)
        and _same(entry, {**observed, 'observation_artifact_id': entry['observation_artifact_id']}), 'Native lineage observation artifact differs')
    times = [datetime.fromisoformat(entry[field]) for field in ('dispatched_at', 'returned_at', 'observed_at')]
    T._require(all(t.tzinfo is not None for t in times) and times == sorted(times), 'Native lineage dispatch/return/observation chronology differs')
    before = _read(store, entry['before_snapshot_id'], prefix + 'before')
    after = _read(store, entry['after_snapshot_id'], prefix + 'after')
    _source(before, plan['document'])
    _source(after, plan['document'])
    T._require(before['fingerprint'] == entry['before_fingerprint'] and after['fingerprint'] == entry['after_fingerprint']
        and _same(native_delta(before, after), entry['delta']), 'Native lineage source fingerprint/delta differs')
    return before, after


def _verify(store, plan, result, current, require_saved, require_effects):
    T._require(plan.get('kind') == 'sch-native-plan' and plan.get('mode') in NATIVE_MODES, 'Native lineage requires a current native plan')
    paths = list(NATIVE_PATHS) if plan['mode'] == 'layout_and_routing' else [NATIVE_PATHS[0 if plan['mode'] == 'layout' else 1]]
    T._require(plan['paths'] == paths and result['mode'] == plan['mode']
        and _same(_read(store, result['plan_id'], 'sch-native-plan'), plan), 'Native lineage plan identity/mode differs')
    T._require(plan['worker_props'] == {'uuids': [plan['document']['id']], 'netlist': {}}
        and plan['worker_net_source'] == 'current_host_pin_ast', 'Native lineage worker input differs')
    baseline = plan['before']
    start = _measurement(baseline, plan['document'], raw_transport=True)
    T._require(baseline['fingerprint'] == plan['fingerprint'] and _same(page_input(baseline), plan['input'])
        and _same(T.topology_input(baseline), plan['topology']), 'Native lineage complete baseline/topology differs')
    backup = _read(store, result['backup_id'], 'document-backup')
    T._require(_source(backup, plan['document'])[0] == start, 'Native lineage baseline backup differs')
    T._require(result['document'] == plan['document'] and isinstance(result['session'], str) and result['session']
        and 'job_id' in result, 'Native lineage result scope is incomplete')
    if require_saved:
        T._require(result['state'] in ('changed_needs_review', 'no_change')
            and (result['state'] == 'no_change' or result['saved'] is True), 'Native lineage has no verified saved result')
    workers, auxiliary, chain = result['worker_trace'], result['auxiliary_trace'], result['source_lineage']
    T._require(isinstance(workers, list) and len(workers) == len(paths)
        and isinstance(auxiliary, list) and len(auxiliary) <= 2 and isinstance(chain, list), 'Native lineage steps are incomplete')
    needs_handoff = plan['mode'] == 'layout_and_routing' and bool(plan['topology']['wire_bindings'])
    needs_cleanup = NATIVE_PATHS[1] in paths and bool(plan['topology']['wire_bindings'])
    expected = []
    aux_count = 0
    for index, path in enumerate(paths):
        expected.append(('worker', index, path))
        if path == NATIVE_PATHS[0] and needs_handoff:
            expected.append(('auxiliary', aux_count, 'topology_handoff'))
            aux_count += 1
    if needs_cleanup and result.get('cleanup_not_needed') is not True:
        expected.append(('auxiliary', aux_count, 'topology_cleanup'))
        aux_count += 1
    T._require(len(auxiliary) == aux_count and len(chain) == len(expected), 'Native lineage auxiliary chain is incomplete')
    previous, handoff, poses, route_effect = start, None, [], False
    last = baseline
    for event, (kind, index, name) in zip(chain, expected, strict=True):
        T._require(type(event['index']) is int and event['index'] == index and event['kind'] == kind, 'Native source chain order/index differs')
        entry = (workers if kind == 'worker' else auxiliary)[index]
        key = 'path' if kind == 'worker' else 'phase'
        T._require(event[key] == entry[key] == name and _same(event, {'kind': kind, 'index': index, key: name,
            'before_snapshot_id': entry['before_snapshot_id'], 'after_snapshot_id': entry['after_snapshot_id']}), 'Native source chain references differ')
        before, after = _entry(store, entry, kind, result, plan, index)
        T._require(_source(before, plan['document'])[0] == previous, 'Native source lineage has an unexplained gap')
        if kind == 'worker':
            _measurement(before, plan['document'], raw_transport=True)
            _measurement(after, plan['document'], raw_transport=True)
            T._same_native(baseline, after)
            T._require(_same(result['host_results'][index], {'path': name, 'result': entry['host_result']}), 'Native source worker result differs')
            if name == NATIVE_PATHS[0]:
                poses = layout_source_effect(before, after, set(plan['input']['component_identity']))
            else:
                route_effect = routing_source_effect(before, after, baseline, plan['topology']['wire_bindings'])
                verify_native_geometry(before, after)
        else:
            _measurement(before, plan['document'], raw_transport=True)
            candidate = _read(store, entry['candidate_artifact_id'], 'sch-native-aux-candidate')
            if name == 'topology_handoff':
                regenerated = T.anchor_source(baseline, before, namespace='native:' + result['plan_id'])
                handoff = candidate
            else:
                regenerated = T.finish_source(before, handoff or plan['topology'])
            T._require(_same(candidate, regenerated), 'Native auxiliary candidate does not regenerate from measured source')
            T._require(candidate['target_fingerprint'] == entry['candidate_fingerprint']
                and sha256(candidate['source'].encode()).hexdigest() == entry['source_sha256'], 'Native auxiliary candidate source/hash differs')
            T._require(_same(T.verify_materialization(candidate, after, name), entry['materialization_defaults']), 'Native auxiliary materialization proof differs')
        previous, _ = _source(after, plan['document'])
        last = after
    T._require(len(result['host_results']) == len(paths), 'Native source worker result coverage differs')
    topology = handoff or plan['topology']
    if needs_handoff:
        measured = _read(store, result['handoff_measurements_id'], 'sch-native-handoff-measurements')
        handoff_after = _read(store, auxiliary[0]['after_snapshot_id'], 'sch-native-aux-after')
        T._require(_measurement(measured, plan['document'], raw_transport=True) == _source(handoff_after, plan['document'])[0], 'Native handoff measurements source differs')
        T.verify_contacts(measured, topology)
    if needs_cleanup:
        measured = _read(store, result['cleanup_measurements_id'], 'sch-native-cleanup-measurements')
        T._require(_measurement(measured, plan['document'], raw_transport=True) == previous, 'Native cleanup measurements source differs')
        T.verify_contacts(measured, topology)
        if result.get('cleanup_not_needed') is True:
            proposed = T.finish_source(measured, topology)
            T._require(_source(parse_source(proposed['source'], plan['document'], 'sch') | {'fingerprint': proposed['target_fingerprint']}, plan['document'])[0] == previous,
                'Native cleanup incorrectly reported no change')
    final = _read(store, result['after_snapshot_id'], 'sch-native-after')
    _measurement(final, plan['document'], raw_transport=True)
    T._require(final['fingerprint'] == result['after_fingerprint']
        and _same(baseline['project_netlist'], final['project_netlist']), 'Native final full typed netlist/source differs')
    original_lines = {r['id'] for r in baseline.get('line', [])}
    new_lines = {r['id'] for r in last.get('line', [])} - original_lines
    T.verify_line_order(last, final, new_line_ids=new_lines)
    tip = final
    if result.get('saved') is True:
        saved = _read(store, result['saved_source_snapshot_id'], 'sch-native-saved-source')
        T.verify_line_order(final, saved, new_line_ids=new_lines)
        tip = saved
    _source(current, plan['document'])
    T.verify_line_order(tip, current, new_line_ids=new_lines)
    T._require(_same(baseline['project_netlist'], current['project_netlist']), 'Current complete typed netlist differs from native baseline')
    geometry = verify_native_geometry(final, current)
    T.verify_contacts(final, topology)
    contact = T.verify_contacts(current, topology)
    if require_effects:
        T._require(plan['mode'] == 'layout_and_routing' and poses and route_effect,
            'Both native workers need separate real ordinary placement/routing effects')
    return {'source_chain_verified': True, 'new_line_ids': sorted(new_lines),
        'native_layout_ordinary_pose_changes': len(poses), 'native_routing_geometry_changed': route_effect,
        'all_terminal_topology_verified': contact['full_terminal_topology_verified'],
        'complete_typed_netlist_preserved': True, **geometry, 'field_acceptance_complete': False}


def verify_source_lineage(store, plan, result, current, *, require_saved=True, require_effects=False):
    """Never read EDA or mutate artifacts; malformed/incomplete evidence refuses."""
    try:
        return _verify(store, plan, result, current, require_saved, require_effects)
    except (KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError('Incomplete or malformed native source lineage: ' + str(error)) from error


def verify_native_persistence(store, plan, result, before, after, *, attribute_position_proofs):
    """Verify native close/reopen without relaxing generic ATTR/order rules.

    The verified native chain establishes newly created LINE identities. Only
    their header/ticket permutation may differ; every payload remains exact.
    Both complete native ATTR proofs are independently rebuilt. Consequently
    no unpositioned/default exclusion is needed in the generic payload check.
    """
    from .native_attribute_position import attribute_position_proof
    from .lab_workflows import verify_saved_view
    T._require(isinstance(attribute_position_proofs, (tuple, list)) and len(attribute_position_proofs) == 2
        and all(isinstance(proof, dict) for proof in attribute_position_proofs), 'Both complete native attribute position proofs are required')
    left = verify_source_lineage(store, plan, result, before, require_effects=True)
    right = verify_source_lineage(store, plan, result, after, require_effects=True)
    T._require(left['new_line_ids'] == right['new_line_ids'], 'Native persistence source lineage differs')
    order = T.verify_line_order(before, after, new_line_ids=left['new_line_ids'])
    for snapshot, proof in zip((before, after), attribute_position_proofs, strict=True):
        rebuilt = attribute_position_proof(snapshot, proof.get('native_attributes'), proof.get('source_before'),
            proof.get('source_after'), native_pin_no_connects=proof.get('native_pin_no_connects'))
        T._require(_same(rebuilt, proof), 'Native persistence attribute position proof is stale or malformed')
    defaults = verify_saved_view(before, after)
    T._require(not defaults, 'Native persistence changed a payload beyond the verified source chain')
    geometry = verify_native_geometry(before, after)
    return {'native_attribute_position_proofs_verified': True, 'source_order_verification': order,
        'source_chain_verified': True, **geometry, 'saved_view_defaults': defaults,
        'complete_typed_netlist_preserved': True, 'all_terminal_topology_verified': True,
        'field_acceptance_complete': False}

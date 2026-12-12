"""Pair local geometry observations with independently acquired native evidence."""
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
import json
from math import dist

from shapely import STRtree

from ..drc import normalize_drc
from .adapters.jlceda_geometry import point
from .spatial import CONTACT_MM, COPPER_KINDS

_RATLINE_API = 'pcb_Document.getRatlines'
CONNECTIVITY_DIAGNOSTICS = ('via_in_pad_connectivity', 'poured_island_connectivity')


def _topology_digest(board):
    # Candidate branches retain the source fingerprint even after copper changes.
    topology = {
        'copper': [asdict(f) for f in sorted(board.features, key=lambda f: f.id) if f.kind in COPPER_KINDS],
        'pads': {net.name: sorted(net.pad_ids) for net in board.nets},
    }
    return sha256(json.dumps(topology, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def native_ratline_evidence(board, native):
    ratlines = native.get('ratlines')
    if (native.get('ratline_calculation_status') != 'active' or not isinstance(ratlines, dict)
            or ratlines.get('complete') is not True or ratlines.get('items') != []):
        return None
    return {'source_api': _RATLINE_API, 'source_fingerprint': board.source.source_fingerprint,
            'status': 'active', 'total': 0, 'topology_sha256': _topology_digest(board)}


def has_native_zero_ratlines(board):
    evidence = board.rules.get('native_ratlines')
    return (isinstance(evidence, dict) and evidence.get('source_api') == _RATLINE_API
            and evidence.get('status') == 'active' and evidence.get('total') == 0
            and evidence.get('source_fingerprint') == board.source.source_fingerprint
            and evidence.get('topology_sha256') == _topology_digest(board))


def connectivity_diagnostic(spatial, islands):
    """Describe the closest gap between two pad-bearing islands without joining copper."""
    if len(islands) != 2:
        return None
    copper = spatial.copper
    nearest = None
    for layer in spatial.layers:
        a, b = ([i for i in island.copper_indices if copper[i].layer == layer] for island in islands)
        if not a or not b:
            continue
        pairs, gaps = STRtree([copper[j].shape for j in b]).query_nearest(
            [copper[i].shape for i in a], return_distance=True)
        closest = min((float(gap), a[i], b[j]) for (i, j), gap in zip(pairs.T, gaps, strict=True))
        if nearest is None or closest < nearest:
            nearest = closest
    if nearest is None:
        return None
    gap, i, j = nearest
    first, second = sorted((copper[i], copper[j]), key=lambda item: item.feature.kind)
    a, b = first.feature, second.feature
    if a.kind == 'pad' and b.kind == 'via' and a.hole is None and b.plated:
        bore = spatial.holes.get(b.id)
        if (a.anchor_mm and b.anchor_mm and dist(a.anchor_mm, b.anchor_mm) <= CONTACT_MM
                and bore is not None and bore.covers(first.shape)
                and spatial.regions[b.id].covers(first.shape)):
            return 'via_in_pad_connectivity', first, second, gap
    if a.kind == 'poured' and a.id == b.id and a.provenance == 'native poured contours':
        return 'poured_island_connectivity', first, second, gap
    return None


def _slot_aliases(board, detail):
    """Resolve an expanded footprint slot ID using an itemized native location."""
    if not isinstance(detail, dict):
        return {}
    rows = detail.get('violations')
    if not isinstance(rows, list) or detail.get('failedItems') != 0 or detail.get('totalCount') != len(rows):
        return {}
    source_ids = board.source.object_ids
    outlines = {source_ids[f.id] for f in board.features if f.kind == 'outline' and not f.slot_region
                and f.id in source_ids}
    slots = [f for f in board.features if f.slot_region and f.anchor_mm and f.id in source_ids]
    aliases = defaultdict(set)
    for row in rows:
        if not isinstance(row, dict):
            continue
        pair = [(row.get('obj1Type'), row.get('obj1')), (row.get('obj2Type'), row.get('obj2'))]
        outline = next((uid for role, uid in pair if role == 'Board Outline'), None)
        slot = next((uid for role, uid in pair if role == 'Slot Region'), None)
        if not isinstance(outline, str) or outline not in outlines or not isinstance(slot, str) or not slot:
            continue
        try:
            position = point(row['position']['x'], row['position']['y'])
        except (KeyError, TypeError, ValueError):
            continue
        matches = [f for f in slots if dist(f.anchor_mm, position) <= CONTACT_MM]
        if len(matches) == 1:
            local_ids = tuple(sorted((outline, source_ids[matches[0].id])))
            aliases[local_ids].add(tuple(sorted((outline, slot))))
    unique = {local_ids: next(iter(native_ids)) for local_ids, native_ids in aliases.items() if len(native_ids) == 1}
    uses = Counter(unique.values())
    return {local_ids: native_ids for local_ids, native_ids in unique.items() if uses[native_ids] == 1}


def compare_native(board, local, native_evidence, rule_map):
    """Compare only an itemized native DRC of the same verified source revision.

    The code map defines which observed native labels correspond to local checks.
    Counts outside that mapping and records without identities remain visible.
    """
    fingerprint = board.source.source_fingerprint
    if native_evidence.get('source_before') != fingerprint or native_evidence.get('source_after') != fingerprint:
        raise ValueError('原生 DRC 缺少与基线一致的采集前后指纹')
    native = normalize_drc(native_evidence.get('raw'), 'pcb')
    result = {'source_fingerprint': fingerprint, 'native_state': native['state'],
              'native_counts': native['reported_counts'] if native['detail_level']=='summary_only'
              else native['observed_counts']}
    if not native['details_complete']:
        return {**result, 'comparison':'unavailable', 'reason':native['detail_reason']}
    source_ids=board.source.object_ids
    slot_aliases = _slot_aliases(board, native_evidence.get('detailed_result'))
    local_keys, native_keys, unmapped = Counter(), Counter(), Counter()
    wanted=set(rule_map.values())
    for row in local.findings:
        if row.code not in wanted:
            continue
        ids=tuple(sorted({source_ids[uid] for uid in row.feature_ids if uid in source_ids}))
        if row.code=='open' and len(row.nets)==1:
            local_keys[(row.code,(),row.nets[0])]+=1
        elif len(ids)==len(row.feature_ids) and ids:
            if row.code == 'board_outline_slot_clearance':
                ids = slot_aliases.get(ids, ids)
            local_keys[(row.code,ids,'')]+=1
        else:
            unmapped['local_identity']+=1
    for row in native['findings']:
        label=str(row.get('errorType') or row.get('rule'))
        groups = (row.get('errorObjType'), *reversed(row['groups']), label)
        code = next((rule_map[group] for group in groups if isinstance(group, str) and group in rule_map), None)
        if code is None:
            unmapped[label]+=1
            continue
        objects=row.get('objs') if isinstance(row.get('objs'),list) else []
        ids=tuple(sorted({uid for obj in objects if isinstance(uid:=obj.get('primitiveId') if isinstance(obj,dict) else obj,str) and uid}))
        if code=='open' and isinstance(row.get('net'),str) and row['net']:
            native_keys[(code,(),row['net'])]+=1
        elif ids and len(ids)==len(objects):
            native_keys[(code,ids,'')]+=1
        else:
            unmapped['native_identity']+=1

    def rows(counts):
        return [{'check':code,'native_object_ids':ids,'net':net,'count':value}
                for (code,ids,net), value in sorted(counts.items())]

    return {**result,'comparison':'mapped_findings','matched':rows(local_keys & native_keys),
            'local_only':rows(local_keys-native_keys),'native_only':rows(native_keys-local_keys),
            'unmapped':dict(unmapped)}

"""Recognize V4 LINE enumeration changes without weakening native wire proofs."""
from collections import defaultdict

from .document_refresh import _plain
from .store import fingerprint
from .text_patch import source_records


def _groups(source):
    records, groups = {}, defaultdict(list)
    for row in source_records(source):
        kind, key = row['key']
        props = row['properties']
        if kind != 'DOCHEAD':
            records[row['key']] = props
        if kind == 'LINE':
            groups[props['lineGroup']].append(key)
    return records, groups


def prior_order(before, after, wires):
    """Undo only the measured source permutation on a copy of the native sample.

    Use the native coordinate values verbatim. Never regenerate a missing
    segment, flip endpoints, collapse duplicates or discard style fields.
    """
    left, original = _groups(before)
    right, current = _groups(after)
    if (left.keys() != right.keys() or original.keys() != current.keys()
            or any(fingerprint(row) != fingerprint(right[k]) for k, row in left.items())):
        raise ValueError('Schematic records changed beyond wire order')
    changed = sorted(k for k in original if original[k] != current[k])
    native = _plain({row['PrimitiveId']: row for row in wires})
    if not changed or len(native) != len(wires) or native.keys() != current.keys():
        raise ValueError('No complete native wire permutation')
    for key in changed:
        line = native[key].get('Line')
        if not isinstance(line, list) or not line:
            raise ValueError('Missing native wire segments')
        nested = isinstance(line[0], list)
        segments = line if nested else [line[i:i+4] for i in range(0, len(line), 4)]
        if len(segments) != len(current[key]):
            raise ValueError('Native segment coverage changed')
        by_id = dict(zip(current[key], segments, strict=True))
        for lid, segment in by_id.items():
            row = right['LINE', lid]
            if (not isinstance(segment, list) or any(type(n) not in (int, float) for n in segment)
                    or segment != [row['startX'], -row['startY'], row['endX'], -row['endY']]):
                raise ValueError('Native segment order differs from the reopened source')
        ordered = [by_id[lid] for lid in original[key]]
        native[key]['Line'] = ordered if nested else [n for segment in ordered for n in segment]
    return changed, fingerprint(native)

"""Explicit EXIAOR name policy and bounded numerical comparison in native units."""
from copy import deepcopy
import math
import string

COORDINATE_EPSILON = 1e-6
NET_CASE_POLICY = 'exiaor-eda-mcp-ascii-uppercase-v1'
_UPPER = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)


def close_coordinate(a, b):
    return (not isinstance(a, bool) and not isinstance(b, bool)
            and isinstance(a, (int, float)) and isinstance(b, (int, float))
            and math.isfinite(a) and math.isfinite(b)
            and math.isclose(a, b, rel_tol=0, abs_tol=COORDINATE_EPSILON))


def close_angle(a, b):
    return close_coordinate(((float(a) - float(b) + 180) % 360) - 180, 0)


def canonical_net(value):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Network names must be nonempty strings or null for NC')
    if value != value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError('Network names cannot contain outer whitespace or control characters')
    return value.translate(_UPPER)


def network_mapping(values, aliases=None):
    aliases = aliases or {}
    if not isinstance(aliases, dict):
        raise ValueError('net_aliases must map explicit source names to canonical names')
    groups = {}
    mapping = {}
    for value in values:
        if value is None:
            continue
        canonical = canonical_net(value)
        if value in aliases and aliases[value] != canonical:
            raise ValueError('Only explicit case-equivalent network aliases are supported')
        mapping[value] = canonical
        groups.setdefault(canonical, set()).add(value)
    for canonical, originals in groups.items():
        if len(originals) > 1 and any(v != canonical and aliases.get(v) != canonical for v in originals):
            raise ValueError(f'Network names collide after normalization: {sorted(originals)} -> {canonical}; provide explicit net_aliases')
    return mapping


def normalize_spec(spec):
    result = deepcopy(spec)
    values = [net for part in result['parts'] for net in part.get('pins', {}).values()]
    mapping = network_mapping(values, result.get('net_aliases'))
    for part in result['parts']:
        part['pins'] = {n: mapping[net] if net is not None else None for n, net in part.get('pins', {}).items()}
    result['net_policy'] = NET_CASE_POLICY
    result['net_normalizations'] = [{'source': a, 'canonical': b} for a, b in mapping.items() if a != b]
    return result


def drc_summary(rows):
    from .drc import normalize_drc
    return {k:v for k,v in normalize_drc(rows).items() if k not in ('raw','findings')}

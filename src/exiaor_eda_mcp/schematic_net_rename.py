"""One reviewed, page-wide net rename, including connected one-pin anchors."""
from copy import deepcopy

from .document_source import content_fingerprint, parse_source
from .embedded_devices import MARKERS
from .engineering_values import canonical_net
from .schematic_reopen import component_digest
from .source_handoff import _replace, _text
from .store import fingerprint

FIELDS = {'action', 'primitive_id', 'terminal_ids', 'net', 'new_net'}


def _field(rows, owner, key, old, new):
    matches = [r for r in rows if r['key'][0] == 'ATTR' and r['properties'].get('parentId') == owner
               and r['properties'].get('key') == key]
    if key == 'NET' and old:
        matches = [r for r in matches if r['properties'].get('value') != '']
    if len(matches) != 1 or matches[0]['properties'].get('value') != old:
        raise ValueError(f'Expected exactly one matching {key} field on {owner}')
    matches[0]['properties']['value'] = new
    _replace(matches[0])


def _markers(parts, attached, old, new, rows):
    seen = set()
    for part in parts:
        if part['ComponentType'] not in MARKERS or canonical_net(part['Net']) != canonical_net(old):
            continue
        pid = part['PrimitiveId']
        if pid not in attached or part['Net'] != old or part['Name'] != old:
            raise ValueError('The same network includes a detached or ambiguous marker')
        _field(rows, pid, 'Name', old, new)
        part.update(Name=new, Net=new)
        seen.add(pid)
        if part['ComponentType'] == 'netflag':
            _field(rows, pid, 'Global Net Name', old, new)
            other = part.get('OtherProperty')
            if not isinstance(other, dict) or other.get('Global Net Name') != old:
                raise ValueError('Power flag name disagrees with its native global field')
            other['Global Net Name'] = new
    if seen != attached:
        raise ValueError('A contacted port or flag has a different network name')


def build(page, rows, components, terms, existing, before, wanted, changes):
    """Require every same-named wire and every contact. Never infer a net merge."""
    from .schematic_wires import _members
    if any(c['action'] != 'rename' or set(c) != FIELDS for c in changes):
        raise ValueError('Rename needs only primitive_id, net, new_net and all terminal_ids on each wire')
    old, new = changes[0]['net'], canonical_net(changes[0]['new_net'])
    if not old or new == canonical_net(old):
        raise ValueError('Choose different nonempty network names')
    if any(c['net'] != old or canonical_net(c['new_net']) != new for c in changes):
        raise ValueError('Review one complete network rename at a time')
    if any(r['key'][0] in ('NETLABEL', 'PORT', 'BLOCK') for r in rows):
        raise ValueError('Cannot verify all network name owners on this page')
    matches = {key for key, wire in existing.items() if wire.get('Net') and canonical_net(wire['Net']) == canonical_net(old)}
    requested = {c['primitive_id'] for c in changes}
    if matches != requested or len(requested) != len(changes):
        raise ValueError('Include every wire with the exact old name once')
    if any(canonical_net(item) == new for item in
           [w.get('Net') for w in existing.values()] + [t.get('marker_net') for t in terms.values()] if item):
        raise ValueError('The target name is already present on this page. Merging is not supported')
    for _, crossing in before['crossings']:
        if any(end for _, end in crossing) and len({key for key, _ in crossing} & requested) == 1:
            raise ValueError('A junction reaches a different wire network')
    changed, operations = set(), []
    for item in changes:
        key = item['primitive_id']
        ids = before['pins'][key]
        if existing[key]['Net'] != old or sorted(item['terminal_ids']) != ids:
            raise ValueError('Wire name or pin identities differ from the reviewed request')
        _members(rows, key)
        _field(rows, key, 'NET', old, new)
        wanted[key]['Net'] = new
        attached = {terms[i]['component_id'] for i in ids if terms[i]['component_type'] in MARKERS}
        changed.update(attached)
        operations.append(dict(primitive_id=key, action='rename', net=old, new_net=new,
                               terminal_ids=ids, marker_ids=sorted(attached), lines=before['lines'][key]))
    parts = deepcopy(components)
    if any((r['key'][1] in changed or r['properties'].get('parentId') in changed) and
           any(r['properties'].get(k) for k in ('locked', 'isLocked', 'groupId')) for r in rows):
        raise ValueError('Network anchor or attached field is locked or grouped')
    _markers(parts, changed, old, new, rows)
    result = _text(rows)
    expected = dict(wire_properties=fingerprint(wanted), contacts=fingerprint(before['pins']),
                    connectivity_changed=True, component_digest=component_digest(parts),
                    marker_ids=sorted(changed))
    return result, operations, expected, content_fingerprint(parse_source(result, page['document'], 'sch'))

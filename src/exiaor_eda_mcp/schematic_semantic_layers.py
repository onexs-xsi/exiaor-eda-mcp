"""Verify V4 layer allocation after a single-page manufacturing netlist call."""
from collections import Counter, defaultdict
import json
import math

from .check_recovery import _strict_source_comparison
from .document_source import content_fingerprint
from .schematic_reopen import component_digest
from .store import fingerprint


def verify(before, after, parts, pins, wires, netlist):
    """Only hidden GND links and paired wire attributes can acquire layers."""
    from . import schematic_live_inventory as live, schematic_wires, schematic_pose

    doc = before['document']['id']
    if (before.get('warnings') or after.get('warnings')
            or before['document'] != after['document'] or before['fingerprint'] != content_fingerprint(before)
            or after['fingerprint'] != content_fingerprint(after)):
        raise ValueError('Netlist layer evidence has inconsistent page identity or fingerprint')
    old, new = [json.loads(_strict_source_comparison(s['source'], doc)) for s in (before, after)]
    live.verify(after['source'], doc, parts, pins, wires)
    schematic_pose._wire_model(after, wires, allow_points=True)
    terms = schematic_wires.terminals(parts, pins)
    geometry = schematic_wires.contacts(after, terms, allow_points=True)
    instances = {c['PrimitiveId']: c for c in parts}
    nets = {wire['PrimitiveId']: wire.get('Net') for wire in wires}
    links = Counter(r['properties'].get('parentId') for r in old
                    if r['header']['type'] == 'ATTR' and r['properties'].get('key') == 'Relevance')
    fields = Counter(r['properties'].get('parentId') for r in old if r['header']['type'] == 'ATTR')
    pairs, grounds = defaultdict(set), set()
    if len(old) != len(new):
        raise ValueError('Record count changed during netlist capture')
    for prior, current in zip(old, new, strict=True):
        if fingerprint(prior) == fingerprint(current):
            continue
        a, b = prior['properties'], current['properties']
        owner, key, z = a.get('parentId'), a.get('key'), b.get('zIndex')
        if (prior['header']['type'] != 'ATTR' or fingerprint(prior['header']) != fingerprint(current['header'])
                or a.get('zIndex', False) is not None
                or type(z) is not int or fingerprint(a) != fingerprint(dict(b, zIndex=None))
                or links[owner] != 1):
            raise ValueError('Unexpected source change during semantic capture')
        if key == 'Relevance':
            if (z != 0 or a.get('value') != '[]' or any(a.get(k, False) is not None
                    for k in ('x', 'y', 'rotation', 'keyVisible', 'valueVisible'))):
                raise ValueError('Netlist changed a non-default linkage')
            if owner in instances:
                part = instances[owner]
                if (part.get('ComponentType') != 'netflag' or part.get('Net') != 'GND'
                        or (part.get('Component') or {}).get('name') != 'Ground-GND'
                        or not any(nets[w] == 'GND' and any(terms[t]['component_id'] == owner for t in tids)
                                   for w, tids in geometry['pins'].items())):
                    raise ValueError('Unverified GND linkage during semantic capture')
                grounds.add(owner)
                continue
        elif key == 'NET':
            net = a.get('value')
            if (not isinstance(net, str) or not net.strip() or nets.get(owner) != net
                    or a.get('keyVisible') is not False or a.get('valueVisible') is not False
                    or any(type(a.get(k)) not in (int, float) or not math.isfinite(a[k]) for k in ('x','y'))
                    or z != len(geometry['lines'].get(owner, ())) + 1):
                raise ValueError('Unconfirmed hidden NET layer during semantic capture')
            contacts = [terms[t] for t in geometry['pins'][owner]]
            if len(contacts) < 2 or not any(t['component_type'] == 'part' for t in contacts):
                raise ValueError('Hidden NET has insufficient terminal evidence')
            for t in contacts:
                part = instances[t['component_id']]
                if t['component_type'] == 'part':
                    component = netlist['components'].get(part['UniqueId'], {})
                    actual = component.get('pinInfoMap', {}).get(str(t['pin_number']), {}).get('net')
                else:
                    actual = t['marker_net']
                if actual != net or t['no_connect'] is not False:
                    raise ValueError('Hidden NET differs from native pin connectivity')
        else:
            raise ValueError('Unexpected attribute changed during semantic capture')
        if owner not in nets or fields[owner] != 2:
            raise ValueError('Unexpected network attribute owner')
        pairs[owner].add(key)
    if not (pairs or grounds) or any(keys != {'NET', 'Relevance'} for keys in pairs.values()):
        raise ValueError('Incomplete wire layer pair during semantic capture')
    return dict(document_id=doc, before_fingerprint=before['fingerprint'], after_fingerprint=after['fingerprint'],
                before_digest=fingerprint(old), after_digest=fingerprint(new), component_digest=component_digest(parts),
                ground_links=len(grounds), wire_pairs=len(pairs), attributes=len(grounds) + 2*len(pairs))


async def measure(w, p, backup_id, expected, observed, netlist):
    from .schematic_live_inventory import sample

    before = w.store.get(backup_id, kind='document-backup')
    after = await w.capture(p)
    if (before['fingerprint'] != expected or after['fingerprint'] != observed
            or after['document']['id'] != p['document_id'] or after['document']['project_id'] != p['project_id']):
        raise ValueError('Netlist layer check requires the exact original and observed page')
    parts = await w.api(p, 'sch_PrimitiveComponent.getAll')
    pins, wires = await sample(w, p, parts)
    return verify(before, after, parts, pins, wires, netlist)

"""Compare native schematic nets and independently measured local pin contacts."""
from .project_edit_session import CopyError
from .store import fingerprint


def _ordered(rows):
    return sorted(rows, key=fingerprint)


def _name(ref, number):
    if not ref or not number or '.' in ref or '.' in number:
        raise CopyError('Need distinct annotated references and pin numbers')
    return f'{ref}.{number}'


def netlist(data):
    """Extract the manufacturing pin map without disposable project and instance IDs."""
    result = {}
    for part in data['components'].values():
        ref = part['props']['Designator']
        for key, pin in part['pinInfoMap'].items():
            name = _name(ref, key)
            if name in result or pin['number'] != key or not isinstance(pin['net'], str):
                raise CopyError('Ambiguous native manufacturing pin')
            result[name] = pin['net']
    return result


def graph(inventory, components):
    if inventory.get('disk_identity_verified') is not True:
        raise CopyError('No independent disk identity for module terminals')
    ids, terminals, parts = {}, {}, {}
    for c in components:
        if c['ComponentType'] != 'part':
            continue
        ref = c.get('Designator')
        if not ref or ref in parts or '?' in ref:
            raise CopyError('Module steps require uniquely annotated components')
        parts[ref] = {k: c.get(k) for k in ('SupplierId', 'ManufacturerId', 'Name', 'X', 'Y', 'Rotation',
                                            'Mirror', 'AddIntoBom', 'AddIntoPcb')}
    for pid, t in inventory['terminals'].items():
        point = t['point']
        if t['component_type'] == 'part':
            if t['designator'] not in parts:
                raise CopyError('Terminal is missing its annotated component')
            name = _name(t['designator'], t['pin_number'])
        else:
            name = f"@{t['component_type']}:{t['marker_net']}:{point[0]},{point[1]}"
        if name in terminals or type(t['no_connect']) is not bool:
            raise CopyError('Duplicate terminal or unreadable NC state')
        ids[pid] = name
        terminals[name] = dict(point=point, nc=t['no_connect'], marker=t['marker_net'])
    wires = []
    contacts = {}
    for w in inventory['wires']:
        ends = sorted(ids[p] for p in w['terminal_ids'])
        nets = {n for n in [w['net'], *(terminals[t]['marker'] for t in ends)] if n}
        if len(nets) > 1:
            raise CopyError('Wire and marker net names conflict')
        name = next(iter(nets), '')
        for endpoint in ends:
            if terminals[endpoint]['nc'] or endpoint in contacts and contacts[endpoint] != name:
                raise CopyError('Inconsistent wire contacts or a connected NC pin')
            contacts[endpoint] = name
        lines = sorted(sorted([line[:2], line[2:]]) for line in w['lines'])
        wires.append(dict(net=name, ends=ends, lines=lines))
    return dict(parts=parts, terminals=terminals, wires=_ordered(wires), contacts=contacts)


def endpoint(item):
    return _name(item['ref'], item['pin'])


def check_step(step, before, after):
    """Reject unintended endpoint changes even if the host accepted the write."""
    op = step['operation']
    old, new = before['terminals'], after['terminals']
    expected = dict(before['contacts'])
    nc = {k: v['nc'] for k, v in old.items()}
    refs = set(before['parts'])
    if op == 'place':
        requested = {part['designator'] for part in step['components']}
        if refs & requested or len(requested) != len(step['components']):
            raise CopyError('Duplicate module designator')
        refs.update(requested)
        for part in step['components']:
            ref = part['designator']
            actual = after['parts'].get(ref, {})
            if (any(actual.get(field) != part[key] for key, field in
                    (('x', 'X'), ('y', 'Y'), ('supplierId', 'SupplierId'), ('addIntoBom', 'AddIntoBom'),
                     ('addIntoPcb', 'AddIntoPcb')) if key in part)
                    or actual.get('Rotation') is None or (actual['Rotation']-part.get('rotation', 0)) % 360
                    or not any(k.startswith(ref+'.') for k in new)):
                raise CopyError('Placed component identity, position or pins differ from the request')
    if refs != after['parts'].keys():
        raise CopyError('Unexpected component changes')
    for ref, part in before['parts'].items():
        if not (op == 'replace' and ref == step['ref']) and after['parts'][ref] != part:
            raise CopyError('Unrelated component changed')
    if op == 'no_connect':
        nc[endpoint(step['terminal'])] = step['enabled']
    for key, term in old.items():
        if (key not in new or nc[key] != new[key]['nc']
                or (term['point'] != new[key]['point'] and not
                    (op == 'replace' and key.startswith(step['ref']+'.')))):
            raise CopyError('Unexpected pin change after reopening')
    extra = set(new) - set(old)
    if op == 'connect':
        for wire in step['connections']:
            for pin in wire['ends']:
                key = endpoint(pin)
                if key in expected or key not in old or old[key]['nc']:
                    raise CopyError('Connections need two distinct free pins')
                expected[key] = wire['net']
    if op == 'markers':
        if len(extra) != len(step['placements']):
            raise CopyError('New marker count mismatch')
        for item in step['placements']:
            net = item['net']
            if 'terminal' in item:
                key = endpoint(item['terminal'])
                if key in expected or key not in old or old[key]['nc']:
                    raise CopyError('Marker lead needs a free terminal')
                expected[key] = net
            kind = 'netflag' if item['style'] == 'flag' else 'netport'
            matches = [k for k in extra if k.startswith('@'+kind+':') and new[k]['marker'] == net and
                       ('point' not in item or new[k]['point'] == item['point']) and
                       ('terminal' not in item or any(k in w['ends'] and key in w['ends'] for w in after['wires']))]
            if len(matches) != 1:
                raise CopyError('Expected one marker with its intended net and contact')
            extra.remove(matches[0])
            expected[matches[0]] = net
    if extra and (op != 'place' or any(k.split('.')[0] not in requested or new[k]['nc'] for k in extra)):
        raise CopyError('Unexpected new terminals')
    if expected != after['contacts']:
        raise CopyError('Measured contact changes differ from the requested wiring')


def compare(before, after, prior, current):
    """Report net changes for the active schematic, including non-target pages in that schematic."""
    local = {k for k in after['terminals'] if not k.startswith('@')}
    changed = []
    for key in sorted(prior.keys() | current.keys()):
        if key not in prior or key not in current or prior[key] != current[key]:
            if key not in local and not (key in before['terminals'] and key not in current):
                raise CopyError('Manufacturing net changed outside the target page')
            if (key in local and key in before['terminals'] and before['contacts'].get(key) == after['contacts'].get(key)
                    and before['terminals'][key]['nc'] == after['terminals'][key]['nc']):
                raise CopyError('Unexpected manufacturing net change on an untouched pin')
            changed.append(dict(terminal=key, before=prior.get(key), after=current.get(key)))
    for key in local:
        net = after['contacts'].get(key)
        included = after['parts'][key.split('.')[0]]['AddIntoPcb'] is True
        if included and (key not in current or net and current[key] != net):
            raise CopyError('Native netlist disagrees with the reopened page contacts')
    return dict(scope='Active schematic manufacturing netlist and target page contacts. Other sheets checked by hash.',
                before=prior, after=current, changed=changed, excluded=sorted(local-current.keys()),
                contact_digest=fingerprint(after['contacts']))

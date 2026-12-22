"""Identify hidden wire names tied to measured network markers."""
from collections import defaultdict

from .document_source import parse_source
from .text_patch import source_records


def hidden(rows):
    return {r['key'][1]: r['properties'] for r in rows
            if r['key'][0] == 'ATTR' and r['properties'].get('key') == 'NET'
            and r['properties'].get('value') and r['properties'].get('valueVisible') is False}


def merged_candidates(rows, native):
    """V4 can expose an empty secondary Name after merging hidden labels.

    This only identifies candidates. A measured marker must corroborate the
    one nonempty label before any caller may use its name.
    """
    labels = defaultdict(list)
    for row in rows:
        attr = row['properties']
        if row['key'][0] == 'ATTR' and attr.get('key') == 'NET':
            labels[attr.get('parentId')].append((row['key'][1], attr))
    result = {}
    for owner, fields in labels.items():
        if native.get(owner, {}).get('Net') != '' or len(fields) < 2:
            continue
        # V4 can turn on the value display of an *empty* secondary field
        # after reload. Never extend this exception to the actual name.
        if not all(a.get('keyVisible') is False and isinstance(a.get('value'), str)
                   and (a.get('valueVisible') is False or
                        (a['value'] == '' and a.get('valueVisible') is True and
                         type(a.get('zIndex')) is int and a['zIndex'] > 0))
                   for _, a in fields):
            continue
        nonempty = [(key, a['value']) for key, a in fields if a['value']]
        if len(nonempty) == 1 and nonempty[0][1].strip() == nonempty[0][1]:
            result[owner] = nonempty[0]
    return result


def anchored(source, components, pins, wires):
    """Only trust a single matching port or flag on the actual native wire."""
    rows = source_records(source)
    labels = hidden(rows)
    if not labels:
        return []
    from .schematic_wires import contacts, terminals
    from .schematic_pose import _wire_model
    page = parse_source(source, {}, 'sch')
    terms = terminals(components, pins)
    _wire_model(page, wires, allow_points=True)
    geometry = contacts(page, terms, allow_points=True)
    names = {wire['PrimitiveId']: wire.get('Net') for wire in wires}
    merged = merged_candidates(rows, {wire['PrimitiveId']: wire for wire in wires})
    confirmed = []
    for key, label in labels.items():
        wire = label.get('parentId')
        markers = [terms[tid] for tid in geometry['pins'].get(wire, [])
                   if terms[tid]['component_type'] in ('netflag', 'netport')]
        if (any(line[:2] != line[2:] for line in geometry['lines'].get(wire, ()))
                and len(markers) == 1 and markers[0]['no_connect'] is False and label.get('keyVisible') is False
                and label['value'] == markers[0]['marker_net']
                and (label['value'] == names.get(wire) or merged.get(wire) == (key, label['value']))):
            confirmed.append(key)
    return sorted(confirmed)


def guard(rows, proof):
    if hidden(rows).keys() - set(proof.get('anchored_hidden_net_ids', ())):
        raise ValueError('The host can expose a hidden wire name without a verified network marker on reload')


def differences(source, stored):
    """Materializing the live page can change a previous saved visibility preference."""
    result = []
    attrs = stored.get('ATTR', {})
    for row in source_records(source):
        kind, key = row['key']
        current = row['properties']
        if kind != 'ATTR' or current.get('key') != 'NET' or not current.get('value'):
            continue
        original = attrs.get(key, {})
        if (original.get('key') == 'NET' and original.get('parentId') == current.get('parentId')
                and original.get('value') == current['value']
                and type(current.get('valueVisible')) is bool and type(original.get('valueVisible')) is bool
                and original['valueVisible'] != current['valueVisible']):
            result.append(dict(attribute_id=key, wire_id=current['parentId'], net=current['value'],
                               stored_visible=original['valueVisible'], editor_visible=current['valueVisible']))
    return sorted(result, key=lambda item: item['attribute_id'])

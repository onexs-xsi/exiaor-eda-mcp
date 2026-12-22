"""Identify hidden wire names tied to measured network markers."""
from .document_source import parse_source
from .text_patch import source_records


def hidden(rows):
    return {r['key'][1]: r['properties'] for r in rows
            if r['key'][0] == 'ATTR' and r['properties'].get('key') == 'NET'
            and r['properties'].get('value') and r['properties'].get('valueVisible') is False}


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
    confirmed = []
    for key, label in labels.items():
        wire = label.get('parentId')
        markers = [terms[tid] for tid in geometry['pins'].get(wire, [])
                   if terms[tid]['component_type'] in ('netflag', 'netport')]
        if (any(line[:2] != line[2:] for line in geometry['lines'].get(wire, ()))
                and len(markers) == 1 and markers[0]['no_connect'] is False and label.get('keyVisible') is False
                and label['value'] == names.get(wire) == markers[0]['marker_net']):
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

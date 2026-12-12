"""Validate native wire NET displays without changing connectivity or source."""
from copy import deepcopy

from .text_patch import source_records


def wire_net_display_violations(source):
    """Return evidence for visible NET attributes owned by native WIRE records.

    A missing/null valueVisible is the native visible default for nonempty text.
    An empty value does not draw a label unless its NET key itself is visible.
    The original header and properties are retained, including field presence.
    """
    records = source_records(source)
    by_id = {}
    for row in records:
        kind, identity = row['key']
        if kind in {'WIRE', 'ATTR'} and (
                not isinstance(identity, str) or not identity.strip() or len(identity) > 128):
            raise ValueError(f'{kind} requires an explicit bounded native identity: {identity!r}')
        if identity is None:
            continue
        if identity in by_id:
            raise ValueError(f'Ambiguous native source identity {identity!r} belongs to multiple record types')
        by_id[identity] = row

    violations = []
    for row in records:
        if row['key'][0] != 'ATTR' or row['properties'].get('key') != 'NET':
            continue
        props = row['properties']
        identity = row['key'][1]
        parent = props.get('parentId')
        if not isinstance(parent, str) or not parent or parent not in by_id:
            raise ValueError(f'NET attribute {identity!r} has unknown native owner {parent!r}')
        if by_id[parent]['key'][0] != 'WIRE':
            continue
        value = props.get('value')
        if value is not None and not isinstance(value, str):
            raise ValueError(f'WIRE {parent!r} NET attribute {identity!r} has an unknown text value')
        if not ((value not in (None, '') and props.get('valueVisible') is not False)
                or props.get('keyVisible') is True):
            continue
        violations.append({
            'attribute_id': identity, 'wire_id': parent, 'value': value,
            'valueVisible': props.get('valueVisible'), 'keyVisible': props.get('keyVisible'),
            'record': {'header': deepcopy(row['header']), 'properties': deepcopy(props)},
        })
    return violations


def assert_ports_only_source(source):
    """Reject every visible wire NET display; never clear or normalize NET data."""
    violations = wire_net_display_violations(source)
    if violations:
        evidence = ', '.join(f"{item['attribute_id']} (WIRE {item['wire_id']})" for item in violations)
        raise ValueError(f'Ports-only source contains visible wire NET attributes: {evidence}')

"""Recover explicit electrical facts while retaining their source and conflicts."""
import re

from .selection_models import canonical_field, quantity


def extra_sources(item):
    description = str(item.get('description') or '')[:8192]
    result = []
    for entry in re.split('[;；\n]', description)[:40]:
        match = re.fullmatch(r'\s*([^:：]{1,60})[:：]\s*(.{1,240}?)\s*', entry)
        if not match:
            continue
        key, value = match.groups()
        field = canonical_field(key)
        # Library identity and a merchant's package class are different facts.
        if field in {'footprintName', 'manufacturer', 'manufacturerId', 'supplierId'}:
            continue
        result.append({'field': field, 'key': 'Description:' + key,
                       'value': value, 'source': 'eda_description'})
    value = item.get('value')
    scalar = quantity(value)
    context = (description + ' ' + str(item.get('parameters', {}).get('Type') or '')).casefold()
    kinds = {'resistance': ('电阻', 'resistor'), 'capacitance': ('电容', 'capacitor'),
             'inductance': ('电感', 'inductor')}
    if scalar and scalar[1] in kinds and any(word in context for word in kinds[scalar[1]]):
        result.append({'field': scalar[1], 'key': 'Value:' + scalar[1], 'value': value, 'source': 'eda_value'})
    return result

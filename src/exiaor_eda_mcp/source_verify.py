"""Recognize only proven inherited-value materialization by official V3 APIs."""


def effective_component_values(component):
    values = dict(component.get('OtherProperty') or {})
    for key, field in {'Name':'Name', 'Designator':'Designator', 'Unique ID':'UniqueId',
                       'Manufacturer':'Manufacturer', 'Manufacturer Part':'ManufacturerId',
                       'Supplier':'Supplier', 'Supplier Part':'SupplierId'}.items():
        values[key] = component.get(field)
    values['Add into BOM'] = 'yes' if component.get('AddIntoBom') else 'no'
    values['Convert to PCB'] = 'yes' if component.get('AddIntoPcb') else 'no'
    return values


def materialization_overrides(expected, observed, component_values, attribute_values):
    """Return narrowly verified defaults; any unrelated diff is an error."""
    overrides = {}
    for key in expected.keys() | observed.keys():
        before, after = expected.get(key), observed.get(key)
        if before == after:
            continue
        if key[0] != 'ATTR' or not isinstance(after, dict):
            raise ValueError(f'Unexpected geometry/object change: {key}')
        parent = after.get('parentId')
        inherited = component_values.get(parent, {})
        if before is None:
            attribute_key = after.get('key')
            if attribute_key not in inherited or after.get('value') != inherited[attribute_key]:
                raise ValueError(f'Unexpected added attribute value: {key}')
            if any(value not in (None, False) for field, value in after.items()
                   if field not in ('parentId', 'key', 'value', 'zIndex')):
                raise ValueError(f'Added attribute is not hidden metadata: {key}')
        else:
            if key[1] not in attribute_values:
                raise ValueError(f'Attribute was not part of the requested edit: {key}')
            runtime = attribute_values[key[1]]
            fields = {f for f in before.keys() | after.keys() if before.get(f) != after.get(f)}
            for field in fields:
                if field not in ('value', 'rotation') or before.get(field) is not None:
                    raise ValueError(f'Unexpected attribute change: {key}, {field}')
                effective = runtime.get('Value' if field == 'value' else 'Rotation')
                if field == 'value' and effective is None:
                    effective = inherited.get(before.get('key'))
                if after.get(field) != effective:
                    raise ValueError(f'Inherited attribute value changed: {key}, {field}')
        overrides[key] = after
    return overrides

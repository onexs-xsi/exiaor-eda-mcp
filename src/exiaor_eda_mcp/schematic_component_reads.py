"""Bound current-page native reads without accepting partial component coverage."""


def _identities(value):
    if (not isinstance(value, list)
            or any(not isinstance(item, str) or not item or len(item) > 128 for item in value)
            or len(set(value)) != len(value)):
        raise RuntimeError('Native component enumeration has invalid or duplicate identities')
    return value


async def current_page_components(invoke, component_type=None, *, chunk_size=20):
    """Read native objects in bounded calls; no failed call is retried.

    This is enumeration consistency, not an atomic property snapshot. Workflows
    still compare their complete document source before/after an operation.
    """
    ids = _identities(await invoke('sch_PrimitiveComponent.getAllPrimitiveId', [component_type, False]))
    objects = []
    for offset in range(0, len(ids), chunk_size):
        requested = ids[offset:offset + chunk_size]
        result = await invoke('sch_PrimitiveComponent.get', [requested])
        if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
            raise RuntimeError('Native component batch is not a complete object array')
        actual = _identities([row.get('PrimitiveId') for row in result])
        if set(actual) != set(requested):
            raise RuntimeError('Native component batch coverage differs from requested identities')
        if any(not isinstance(row.get('ComponentType'), str) or not row['ComponentType'] for row in result):
            raise RuntimeError('Native component batch is missing actual component types')
        if component_type is not None and not isinstance(component_type, dict):
            if any(row['ComponentType'] != component_type for row in result):
                raise RuntimeError('Native component batch differs from requested component type')
        by_id = {row['PrimitiveId']: row for row in result}
        objects.extend(by_id[item] for item in requested)
    after = _identities(await invoke('sch_PrimitiveComponent.getAllPrimitiveId', [component_type, False]))
    if set(after) != set(ids):
        raise RuntimeError('Native component enumeration changed during bounded read')
    return objects

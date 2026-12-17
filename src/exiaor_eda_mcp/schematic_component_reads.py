"""Bound current-page native reads without accepting partial component coverage."""


def _identities(value):
    if (not isinstance(value, list)
            or any(not isinstance(item, str) or not item or len(item) > 128 for item in value)
            or len(set(value)) != len(value)):
        raise RuntimeError('Native component enumeration has invalid or duplicate identities')
    return value


def _ordered(requested, result, component_type):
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
    return [by_id[item] for item in requested]


async def current_page_components(invoke, component_type=None, *, chunk_size=20, batch=None):
    """Check both enumerations and every object. Never replay a failed read."""
    if batch is not None:
        if component_type is not None or chunk_size != 20:
            raise ValueError('The private page batch requires an unfiltered page and standard chunks')
        reply = await batch()
        if not isinstance(reply, dict):
            raise RuntimeError('Missing native component page')
        ids = _identities(reply.get('ids'))
        if len(ids) <= chunk_size:
            if set(reply) != {'ids', 'objects', 'after'} or set(_identities(reply['after'])) != set(ids):
                raise RuntimeError('Native component enumeration changed during bounded read')
            return _ordered(ids, reply['objects'], component_type)
        # Large pages return the first enumeration only. Keep the usual
        # chunk boundaries and job checkpoints, then enumerate again at the end.
        if set(reply) != {'ids'}:
            raise RuntimeError('Unexpected objects from an oversized native component page')
    else:
        ids = _identities(await invoke('sch_PrimitiveComponent.getAllPrimitiveId', [component_type, False]))
    objects = []
    for offset in range(0, len(ids), chunk_size):
        requested = ids[offset:offset + chunk_size]
        result = await invoke('sch_PrimitiveComponent.get', [requested])
        objects.extend(_ordered(requested, result, component_type))
    after = _identities(await invoke('sch_PrimitiveComponent.getAllPrimitiveId', [component_type, False]))
    if set(after) != set(ids):
        raise RuntimeError('Native component enumeration changed during bounded read')
    return objects



async def read_page(workflow, target, kind):
    """Group reads only in the editor service bound to this private window."""
    from .jlc_hidden import PrivateWindow

    async def invoke(method, parameters):
        return await workflow.api(target, method, parameters)

    async def batch():
        return await workflow.service.call(target['session'], 'api.read_batch', {
            'mode': 'schematic.components', 'project_id': target['project_id'], 'document_id': target['document_id'],
        })

    window = getattr(getattr(workflow.service, 'cli_host', None), '_private_window', None)
    if (kind is None and isinstance(window, PrivateWindow) and window.session_id == target.get('session')
            and target.get('project_id') and target.get('document_id')):
        return await current_page_components(invoke, batch=batch)
    return await current_page_components(invoke, kind)

"""Use the explicit, net-preserving marker adapter, never the part-only patch."""
from .engineering_values import close_angle, close_coordinate


async def set_created_marker_rotation(workflows, target, component, rotation):
    wanted = float(rotation) % 360
    kind = component.get('ComponentType')
    if kind not in ('netport', 'netflag'):
        raise ValueError('Only an independently identified network marker can be rotated')
    if not close_angle(component.get('Rotation'), wanted):
        await workflows.service.call(target['session'], 'network_marker.rotation', {
            'document_id': target['document_id'], 'project_id': target['project_id'],
            'primitive_id': component['PrimitiveId'], 'component_type': kind, 'rotation': wanted})
    current = await workflows.api(target, 'sch_PrimitiveComponent.get', [component['PrimitiveId']])
    identity = ('PrimitiveId', 'ComponentType', 'Net', 'Name', 'Component', 'Symbol', 'Footprint',
                'AddIntoBom', 'AddIntoPcb')
    if (not current or not close_angle(current.get('Rotation'), wanted)
            or any(current.get(key) != component.get(key) for key in identity)
            or any(not close_coordinate(current.get(key), component.get(key)) for key in ('X', 'Y'))):
        raise ValueError('Created marker rotation or native identity did not verify; no write retry')
    return current

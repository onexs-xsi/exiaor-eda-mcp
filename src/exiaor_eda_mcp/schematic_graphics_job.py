"""Preview independent drawings and verify native geometry across a saved page reopen."""
import asyncio

from . import embedded_devices, schematic_graphics as graphics, schematic_source_job as common
from .source_handoff import _replace, _text
from .store import fingerprint
from .text_patch import source_records

WORKFLOW = 'schematic-graphics'


def prepare(service, p):
    return common.prepare(service, p, WORKFLOW)


def _expected(kind, props):
    if kind == 'text':
        result = dict(X=props['x'], Y=-props['y'], Content=props['value'], Rotation=props.get('rotation', 0),
                      TextColor=props.get('color'), FontSize=props.get('fontSize'), Bold=props.get('fontWeight'),
                      Italic=props.get('italic'), UnderLine=props.get('underline'))
    else:
        result = dict(Color=props.get('strokeColor'), FillColor=props.get('fillColor'), LineWidth=props.get('strokeWidth'))
    if kind == 'circle':
        result.update(CenterX=props['centerX'], CenterY=-props['centerY'], Radius=props['radius'])
    if kind == 'rectangle':
        result.update(TopLeftX=props['dotX1'], TopLeftY=-props['dotY1'], Width=props['dotX2'] - props['dotX1'],
                      Height=props['dotY2'] - props['dotY1'], CornerRadius=props.get('radiusX'), Rotation=props.get('rotation'))
    if kind == 'arc':
        result.update(StartX=props['startX'], StartY=-props['startY'], ReferenceX=props['referX'],
                      ReferenceY=-props['referY'], EndX=props['endX'], EndY=-props['endY'])
    if kind == 'polyline':
        result['Line'] = [v for pt in props['points'] for v in (pt['x'], -pt['y'])]
    return {k: v for k, v in result.items() if v is not None}


def _normalize(source, actual):
    # The host supplies an integer coordinate cache on newly submitted POLY points.
    rows = source_records(source)
    observed = {row['key']: row for row in source_records(actual)}
    for row in rows:
        if row['key'][0] != 'POLY':
            continue
        current = observed.get(row['key'], {}).get('properties', {}).get('points', [])
        for expected, point in zip(row['properties']['points'], current, strict=True):
            if ('hashed' not in expected and type(point.get('hashed')) is int
                    and {k: v for k, v in point.items() if k != 'hashed'} == expected):
                expected['hashed'] = point['hashed']
        _replace(row)
    return _text(rows)


async def readback(w, p, operations, side='after'):
    for kind in sorted({entry['kind'] for entry in operations}):
        objects = await w.api(p, 'sch_Primitive' + graphics.TYPES[kind][1] + '.getAll')
        by_id = {row['PrimitiveId']: row for row in objects}
        if len(by_id) != len(objects):
            raise ValueError('Duplicate native graphic IDs')
        for entry in operations:
            if entry['kind'] != kind:
                continue
            key, desired = entry['primitive_id'], entry[side]
            observed = by_id.get(key)
            if desired is None:
                if observed is not None:
                    raise ValueError('Unexpected graphic on page')
                continue
            if not observed:
                raise ValueError('Native graphic not found')
            for field, value in _expected(kind, desired).items():
                if observed.get(field) != value:
                    raise ValueError(f'Native {kind} {field} does not match reviewed geometry')


async def preview(service, p):
    w = service.workflows
    p, identity, group, opened, before, components, proof, _, _ = await common.inspect(w, p)
    _, operations, target = await asyncio.to_thread(graphics.build, before, components, proof, p.get('changes'))
    await readback(w, p, operations, 'before')
    await common.check_preview(w, p, identity, group, opened, before)
    sibling_ids = [doc for doc, _ in opened if doc != p['document_id']]
    plan = dict(verification=p['verification'], sibling_ids=sibling_ids, workflow=WORKFLOW, identity=identity, fingerprint=before['fingerprint'], proof=proof,
                changes=p['changes'], target_fingerprint=target, operations=operations)
    key = w.store.save(WORKFLOW, plan)
    return dict(state='planned', verification=p['verification'], sibling_ids=sibling_ids, plan_id=key, fingerprint=plan['fingerprint'], schematic_id=group,
                component_count=len(components), pin_count=proof['pin_count'], wire_count=proof['wire_count'],
                changes=[dict(primitive_id=row['primitive_id'], action=row['action'], kind=row['kind'],
                              before=_expected(row['kind'], row['before']) if row['before'] else None,
                              after=_expected(row['kind'], row['after']) if row['after'] else None)
                         for row in operations])


async def apply(w, p, before, components, group, checkpoint, exact_scope, progress):
    plan = common.load(w.service, p, WORKFLOW)
    await embedded_devices.recheck(w, p, before['source'], plan['proof'], components)
    source, operations, target = await asyncio.to_thread(graphics.build, before, components, plan['proof'], plan['changes'])
    if plan['target_fingerprint'] != target or fingerprint(plan['operations']) != fingerprint(operations):
        raise ValueError('Graphic preview no longer matches the active page')
    await readback(w, p, operations, 'before')
    after, defaults, receipt = await common.write(w, p, before, group, checkpoint, exact_scope, progress,
                                                  source, WORKFLOW, 'graphics', components=components, normalize=_normalize)
    await embedded_devices.recheck(w, p, after['source'], plan['proof'])
    await readback(w, p, operations)
    details = dict(plan_id=p['plan_id'], original_fingerprint=plan['fingerprint'], edit_backup_id=progress['edit_backup_id'],
                   empty_wire_attributes=defaults, pins_and_wires_unchanged=True,
                   graphics=[{k: op[k] for k in ('action', 'kind', 'primitive_id')} for op in operations])
    w.store.operation_receipt(receipt, dict(job_id=p['_job_id'], state='read_back', **details))
    return after, plan['proof'], details, operations

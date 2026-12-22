"""Scoped wire inventory, intent preview, exact write and post-edit electrical evidence."""
import asyncio

from . import embedded_devices, schematic_live_inventory, schematic_source_job as common, schematic_wires as wires
from .schematic_pose import _wire_model
from .store import fingerprint
from .text_patch import source_records

WORKFLOW = 'schematic-wires'


async def inventory(service, p):
    w = service.workflows
    p = {**p, 'kind': 'sch'}
    identity = common._identity(service, p)
    if (await w.check_target(p)).get('documentType') != 1:
        raise ValueError('Select the active schematic first')
    page = await w.capture(p)
    components = await w.api(p, 'sch_PrimitiveComponent.getAll')
    proof, pins, native = await schematic_live_inventory.measure(w, p, page['source'], components)
    terms = wires.terminals(components, pins)
    # A standalone zero-length wire is still an electrical point. Only the
    # read-only inventory can measure it, after independent native readback.
    geometry = await asyncio.to_thread(wires.contacts, page, terms, allow_points=True)
    _wire_model(page, native, allow_points=True)
    if identity != common._identity(service, p) or (await w.capture(p))['fingerprint'] != page['fingerprint']:
        raise ValueError('The window or source changed during inventory')
    nets = {row['PrimitiveId']: row['Net'] for row in native}
    resolved = proof.get('resolved_wire_names', {})
    return dict(fingerprint=page['fingerprint'], wire_count=proof['wire_count'], pin_count=proof['pin_count'],
                units='10mil', terminals=terms, crossings=geometry['crossings'],
                point_wire_ids=sorted(k for k, lines in geometry['lines'].items()
                                      if len(lines) == 1 and lines[0][:2] == lines[0][2:]),
                disk_identity_verified=proof['disk_identity_verified'], frame_ids=proof.get('frame_ids', []),
                empty_secondary_labels=proof.get('empty_secondary_labels', 0),
                scope='Active editor and project file' if proof['disk_identity_verified'] else
                      'Live page and native pins only. This project is not a local folder. No disk or save proof.',
                wires=[dict(primitive_id=key, net=resolved.get(key, nets[key]), lines=geometry['lines'][key], terminal_ids=ids,
                            **({'native_net': nets[key], 'name_evidence': 'hidden_net_and_marker'} if key in resolved else {}))
                       for key, ids in sorted(geometry['pins'].items())])


async def preview(service, p):
    w = service.workflows
    p, identity, group, opened, before, components, proof, pins, native = await common.inspect(w, p)
    _, ops, wanted, target = await asyncio.to_thread(
        wires.build, before, components, pins, native, proof, p.get('changes'))
    await common.check_preview(w, p, identity, group, opened, before)
    scope = common.preview_scope(p, opened, proof)
    plan = dict(**scope, workflow=WORKFLOW, identity=identity, fingerprint=before['fingerprint'], proof=proof,
                changes=p['changes'], target_fingerprint=target, operations=ops, wanted=wanted)
    key = w.store.save(WORKFLOW, plan)
    terms = wires.terminals(components, pins)
    affected = {k for op in ops for k in op['terminal_ids']}
    return dict(state='planned', **scope, plan_id=key, fingerprint=plan['fingerprint'], schematic_id=group,
                component_count=len(components), pin_count=proof['pin_count'], wire_count=proof['wire_count'],
                changes=ops, terminals={key: terms[key] for key in sorted(affected)}, units='10mil',
                connectivity_change=wanted['connectivity_changed'],
                scope='Active page contacts. Named nets can join other sheets. Review the project netlist separately.')


def prepare(service, p):
    plan = common.load(service, p, WORKFLOW)
    if plan['wanted']['connectivity_changed'] and p.get('allow_connectivity_change') is not True:
        raise ValueError('Connection changes require explicit allow_connectivity_change=true after reviewing terminals')
    return common.prepare(service, p, WORKFLOW)


def _retained(proof, source, operations, wanted):
    retained = {**proof, 'component_digest': wanted.get('component_digest', proof['component_digest'])}
    deleted = {op['primitive_id'] for op in operations if op['action'] == 'delete' and op['net']}
    if deleted:
        hidden = set(proof.get('anchored_hidden_net_ids', []))
        empty = proof.get('empty_secondary_labels', 0)
        for row in source_records(source):
            props = row['properties']
            if (row['key'][0] == 'ATTR' and props.get('key') == 'NET' and props.get('parentId') in deleted):
                hidden.discard(row['key'][1])
                if props.get('value') == '':
                    empty -= 1
        for key, value in [('anchored_hidden_net_ids', sorted(hidden)), ('empty_secondary_labels', empty)]:
            if value:
                retained[key] = value
            else:
                retained.pop(key, None)
    return retained


async def apply(w, p, before, components, group, checkpoint, exact_scope, progress):
    plan = common.load(w.service, p, WORKFLOW)
    proof, pins, native = await embedded_devices.measure(w, p, before['source'], components)
    if proof != plan['proof']:
        raise ValueError('Native electrical model changed since wire review')
    source, ops, wanted, target = await asyncio.to_thread(
        wires.build, before, components, pins, native, proof, plan['changes'])
    if plan['target_fingerprint'] != target or fingerprint(plan['operations']) != fingerprint(ops) or wanted != plan['wanted']:
        raise ValueError('Wire preview no longer matches the active page')
    retained = _retained(proof, before['source'], ops, wanted)
    after, defaults, receipt = await common.write(w, p, before, group, checkpoint, exact_scope, progress,
                                                  source, WORKFLOW, 'wires', components=components)
    current = await w.api(p, 'sch_PrimitiveComponent.getAll')
    result, pins, native = await embedded_devices.measure(w, p, after['source'], current)
    if result != {**retained, 'wire_digest': result['wire_digest'], 'wire_count': result['wire_count']}:
        raise ValueError('Wire edit changed a component, pin or project outside the reviewed network')
    geometry = wires.contacts(after, wires.terminals(current, pins))
    if (_wire_model(after, native) != wanted['wire_properties']
            or fingerprint(geometry['pins']) != wanted['contacts']):
        raise ValueError('Native wire readback differs from the reviewed net, style or contacts')
    details = dict(plan_id=p['plan_id'], original_fingerprint=plan['fingerprint'], edit_backup_id=progress['edit_backup_id'],
                   empty_wire_attributes=defaults, components_and_pins_unchanged=not wanted.get('marker_ids'),
                   wire_edits=ops, renamed_marker_ids=wanted.get('marker_ids', []), parts_and_pins_unchanged=True,
                   connectivity_changed=wanted['connectivity_changed'], terminal_contacts_verified=True)
    w.store.operation_receipt(receipt, dict(job_id=p['_job_id'], state='read_back', **details))
    return after, current, result, details


async def check_disk(w, p, group, parts, details):
    if not details['wire_edits'] or details['wire_edits'][0]['action'] != 'rename':
        return
    from . import schematic_project_evidence as evidence
    page = await evidence.page(w, p, group)
    location = 'in project export' if evidence.from_export(p) else 'on disk'
    fields = {(op['primitive_id'], 'NET'): op['new_net'] for op in details['wire_edits']}
    for part in parts:
        key = part['PrimitiveId']
        if key in details['renamed_marker_ids']:
            fields[key, 'Name'] = part['Net']
            if part['ComponentType'] == 'netflag':
                fields[key, 'Global Net Name'] = part['Net']
    seen = set()
    for attr in page.get('ATTR', {}).values():
        field = (attr.get('parentId'), attr.get('key'))
        if field in fields:
            if field[1] == 'NET' and attr.get('value') == '':
                continue
            if field in seen or attr.get('value') != fields[field]:
                raise ValueError(f'Conflicting network names {location}')
            seen.add(field)
    if (seen != fields.keys()
            or any(op['primitive_id'] not in page['WIRE'] for op in details['wire_edits'])
            or not set(details['renamed_marker_ids']) <= page['COMPONENT'].keys()):
        raise ValueError(f'Missing renamed wire, marker or network attribute {location}')
    details['network_names_in_export_verified' if evidence.from_export(p) else 'network_names_on_disk_verified'] = True

"""Guarded schematic component placement workflow mixin."""
from __future__ import annotations

import re
from uuid import uuid4

from .workflow_helpers import finite, plain


async def _designators(workflow, target):
    from .jlc_hidden import PrivateWindow
    host = getattr(getattr(workflow, 'service', None), 'cli_host', None)
    window = getattr(host, '_private_window', None)
    if isinstance(window, PrivateWindow):
        # Full manufacturing preflight has already run in ModuleEditor.nets.
        # Re-exporting here would open siblings in the editor and expand Save All.
        from .project_edit import _inspect
        pages = _inspect(window.index)['pages']
        if (window.session_id != target['session']
                or target['document_id'] not in {page['id'] for page in pages}):
            raise ValueError('Private placement does not match the target project')
        refs = [c['ref'] for page in pages for c in page['components']]
        if (any(not ref or '?' in ref or '？' in ref for ref in refs)
                or len({ref.casefold() for ref in refs}) != len(refs)):
            raise ValueError('Missing or shared designators in the private project')
        reserved = {ref.casefold() for ref in refs}
        for item in target['components']:
            ref = item.get('designator')
            if not isinstance(ref, str) or not ref or ref.casefold() in reserved:
                raise ValueError('Private placement requires distinct explicit designators')
            reserved.add(ref.casefold())
        # Private copies may have unsaved changes beyond the disk index.
        existing = await workflow.api(target, 'sch_PrimitiveComponent.getAll', [{'$undefined': True}, True])
        return set(refs) | {c['Designator'] for c in existing or [] if c.get('Designator')}, None
    return await workflow.placement_inventory(target)


class PlacementWorkflows:
    async def placement_inventory(self, p):
        """Reserve all schematic parts, including those omitted from manufacturing."""
        from .schematic_documents import _metadata, _netlist_components, _sources

        await self.check_target(p)
        current = await self.api(p, 'dmt_Schematic.getCurrentSchematicInfo')
        if (not isinstance(current, dict) or not isinstance(current.get('uuid'), str) or not current['uuid']
                or current.get('parentProjectUuid') != p['project_id']
                or p.get('schematic_id') not in (None, current['uuid'])):
            raise ValueError('Placement schematic identity is inconsistent')
        target = {**p, 'schematic_id': current['uuid'], 'kind': 'sch'}
        scope = await _metadata(self, target)
        ids = [page['uuid'] for page in scope['detail']['page']]
        if (not isinstance(current.get('page'), list)
                or [page.get('uuid') for page in current['page']] != ids):
            raise ValueError('Placement schematic page scope is inconsistent')
        # The manufacturing getter can annotate and Save All. Only use the
        # bounded source/API identity proof, never the generated file, here.
        proof = await _netlist_components(self, target, ids, allow_activation=len(ids) > 1)
        if len(ids) > 1 and (await _sources(self, target, ids))['pages'] != proof['sources']:
            raise ValueError('Schematic source changed during placement preflight')
        await self.check_target(target)
        if await _metadata(self, target) != scope:
            raise ValueError('Schematic scope changed during placement preflight')
        refs = {part['designator'] for part in proof['components'].values()}
        return refs, proof['sources'][p['document_id']]

    async def component_place(self, p):
        components = p.get('components', [])
        if not isinstance(components, list) or not components or len(components) > 100:
            raise ValueError('Provide 1–100 component descriptors')
        flag_fields = {'addIntoBom': 'AddIntoBom', 'addIntoPcb': 'AddIntoPcb'}

        def verify_flags(component, expected):
            if any(component.get(flag_fields[key]) is not value for key, value in expected.items()):
                raise RuntimeError('Placed component BOM/PCB flags differ from the preflight defaults or explicit overrides')

        prepared = []
        strategy = p.get('strategy', 'fixed')
        if strategy not in ['fixed', 'grid', 'linear']:
            raise ValueError('strategy must be fixed, grid or linear')
        columns = max(1, int(p.get('columns', 5)))
        origin_x, origin_y = finite(p.get('origin_x', 100), 'origin_x'), finite(p.get('origin_y', 100), 'origin_y')
        spacing = finite(p.get('spacing', 100), 'spacing')
        if spacing <= 0:
            raise ValueError('spacing must be positive')
        for index, item in enumerate(components):
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k] for k in ['uuid', 'libraryUuid']):
                raise ValueError('Every component needs uuid and libraryUuid from official search results')
            if any(key in item and type(item[key]) is not bool for key in flag_fields):
                raise ValueError('Explicit addIntoBom/addIntoPcb overrides must be boolean')
            x = item.get('x', origin_x + (index % columns if strategy == 'grid' else index) * spacing)
            y = item.get('y', origin_y + (index // columns if strategy == 'grid' else 0) * spacing)
            if strategy == 'fixed' and ('x' not in item or 'y' not in item):
                raise ValueError('Fixed placement requires x and y for every component')
            prepared.append((item, finite(x, 'x'), finite(y, 'y'), finite(item.get('rotation', 0), 'rotation')))
        if len({(x, y) for _, x, y, _ in prepared}) != len(prepared):
            raise ValueError('Multiple devices share the same placement anchor; provide distinct positions or use grid placement')
        # Placed primitives can expose project-local IDs paired with the original
        # public library UUID. V3 create() may never settle for that invalid pair.
        checked = set()
        library_flags = {}
        for item, _, _, _ in prepared:
            self.placement_progress(p, stage='preflight', completed_components=0, total_components=len(prepared), checked_identities=len(checked))
            identity = (item['uuid'], item['libraryUuid'])
            if identity in checked:
                continue
            device = await self.api(p, 'lib_Device.get', list(identity))
            if not isinstance(device, dict) or device.get('uuid') != item['uuid']:
                raise ValueError(f'Device does not resolve in the requested library: {identity}. '
                                 'Search the supplier part again; do not reuse a placed Component identity.')
            inspected = await self.inspect_device(p, item)
            properties = inspected.get('property') or {}
            if not isinstance(properties, dict):
                raise ValueError('Device library properties are not inspectable')
            defaults = {}
            for key in flag_fields:
                value = properties.get(key)
                if type(value) is bool:
                    defaults[key] = value
                elif value in ('yes', 'no'):
                    defaults[key] = value == 'yes'
                elif value not in (None, ''):
                    raise ValueError(f'Library {key} must be boolean, yes/no, or absent')
            library_flags[identity] = defaults
            checked.add(identity)
        refs, source_fingerprint = await _designators(self, p)
        designators = {ref.casefold() for ref in refs}
        if len(designators) != len(refs):
            raise ValueError('Existing designators differ only by case')
        for item, *_ in prepared:
            name = item.get('designator')
            if name is not None:
                if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', name)
                        or name.casefold() in designators):
                    raise ValueError('Requested designator is invalid, duplicated or already used in the project')
                designators.add(name.casefold())
        backup = await self.backup(p)
        if source_fingerprint is not None and backup.get('fingerprint') != source_fingerprint:
            raise ValueError('Target page changed between placement preflight and backup')
        if p.get('_job_id'):
            from .schematic_persistence_review import window_key
            self.service.jobs.update(p['_job_id'], backup=backup,
                                     placement_window_digest=window_key(self.service, p))
        created = []
        try:
            for item, x, y, rotation in prepared:
                self.placement_progress(p, stage='place', completed_components=len(created), total_components=len(prepared))
                await self.check_target(p)
                args = [{'uuid': item['uuid'], 'libraryUuid': item['libraryUuid']}, x, y]
                if item.get('sub_part'):
                    args.append(item['sub_part'])
                obj = await self.api(p, 'sch_PrimitiveComponent.create', args)
                if not isinstance(obj, dict) or not obj.get('PrimitiveId'):
                    raise RuntimeError('Component creation returned no usable primitive ID')
                created.append(plain(obj))
                if p.get('_job_id'):
                    self.service.jobs.update(p['_job_id'], backup=backup,
                                             created_ids=[value['PrimitiveId'] for value in created])
                expected_flags = {**library_flags[(item['uuid'], item['libraryUuid'])],
                                  **{key: item[key] for key in flag_fields if key in item}}
                flag_changes = {key: value for key, value in expected_flags.items() if obj.get(flag_fields[key]) is not value}
                if flag_changes:
                    await self.api(p, 'sch_PrimitiveComponent.modify', [obj['PrimitiveId'], flag_changes])
                    updated = plain(await self.api(p, 'sch_PrimitiveComponent.get', [obj['PrimitiveId']]))
                    if not updated or updated.get('PrimitiveId') != obj['PrimitiveId']:
                        raise RuntimeError('Component flag update returned no matching primitive ID')
                    created[-1] = updated
                    verify_flags(updated, expected_flags)
                    obj = updated
                designator = item.get('designator')
                if not designator:
                    match = re.match(r'[A-Za-z]+', obj.get('Designator') or 'U')
                    prefix = match[0] if match else 'U'
                    number = 1
                    while f'{prefix}{number}'.casefold() in designators:
                        number += 1
                    designator = f'{prefix}{number}'
                    designators.add(designator.casefold())
                unique_id = 'exiaor_eda_mcp_' + uuid4().hex
                attributes = await self.api(p, 'sch_PrimitiveAttribute.getAll', [obj['PrimitiveId']])
                by_key = {a.get('Key'): a for a in attributes if a.get('PrimitiveId')}
                if not rotation and all(key in by_key for key in ['Designator', 'Unique ID']):
                    for key, value in [('Designator', designator), ('Unique ID', unique_id)]:
                        await self.api(p, 'sch_PrimitiveAttribute.modify', [by_key[key]['PrimitiveId'], {'value': value}])
                    updated = plain(await self.api(p, 'sch_PrimitiveComponent.get', [obj['PrimitiveId']]))
                    if not updated or updated.get('Designator') != designator or updated.get('UniqueId') != unique_id:
                        raise RuntimeError('Component annotation did not verify')
                    created[-1] = updated
                    verify_flags(updated, expected_flags)
                    await self.schematic_component_fonts(p, obj['PrimitiveId'])
                    continue
                custom = dict(obj.get('OtherProperty') or {})
                if any(not value and not isinstance(value, str) for value in custom.values()):
                    raise ValueError('This device has falsy non-string custom metadata; safe V3 modification is not yet supported')
                changes = {
                    'designator': designator, 'uniqueId': unique_id,
                    'name': obj.get('Name'), 'supplier': obj.get('Supplier'), 'supplierId': obj.get('SupplierId'),
                    'manufacturer': obj.get('Manufacturer'), 'manufacturerId': obj.get('ManufacturerId'),
                    'otherProperty': custom,
                }
                if rotation:
                    changes['rotation'] = rotation
                if changes:
                    updated = plain(await self.api(p, 'sch_PrimitiveComponent.modify', [obj['PrimitiveId'], changes]))
                    if not updated or updated.get('PrimitiveId') != obj['PrimitiveId'] or updated.get('Designator') != designator or not updated.get('UniqueId'):
                        raise RuntimeError('Component update returned no matching primitive ID')
                    created[-1] = updated
                    verify_flags(updated, expected_flags)
                await self.schematic_component_fonts(p, obj['PrimitiveId'])
            self.placement_progress(p, stage='verify', completed_components=len(created), total_components=len(prepared))
            with self.measured('verify', 'component.place'):
                layout = await self.finish_visual_write(p, [obj['PrimitiveId'] for obj in created])
                repaired = False
                for index, (item, _, _, _) in enumerate(prepared):
                    current = plain(await self.api(p, 'sch_PrimitiveComponent.get', [created[index]['PrimitiveId']]))
                    if current.get('Designator') != created[index]['Designator']:
                        attrs = await self.api(p, 'sch_PrimitiveAttribute.getAll', [current['PrimitiveId']])
                        designator_attr = next(a for a in attrs if a.get('Key') == 'Designator')
                        await self.api(p, 'sch_PrimitiveAttribute.modify',
                                       [designator_attr['PrimitiveId'], {'value': created[index]['Designator']}])
                        repaired = True
                    current = plain(await self.api(p, 'sch_PrimitiveComponent.get', [created[index]['PrimitiveId']]))
                    if (current.get('Designator') != created[index]['Designator']
                            or current.get('SupplierId') != created[index]['SupplierId']
                            or current.get('UniqueId') != created[index]['UniqueId']):
                        raise RuntimeError('Placed component identity changed during visual layout')
                    created[index] = current
                if repaired:
                    layout = await self.finish_visual_write(p, [obj['PrimitiveId'] for obj in created])
                    for obj in created:
                        current = plain(await self.api(p, 'sch_PrimitiveComponent.get', [obj['PrimitiveId']]))
                        if current.get('Designator') != obj['Designator']:
                            raise RuntimeError('EDA renumbered a component again after layout repair')
                after = await self.capture(p)
            return {
                'state': 'completed' if layout['state'] == 'clear' else 'needs_layout', **backup,
                'created': created, 'after_fingerprint': after['fingerprint'], 'visual_review': layout,
            }
        except Exception as error:
            if type(error).__name__ == 'JobCancelled':
                raise
            from .native_effect import parse_native_effect
            effect = parse_native_effect(error, p.get('document_id'), 'sch_PrimitiveComponent.create')
            result = {
                'state': 'partial' if created or effect else 'failed', **backup, 'created': created, 'error': str(error),
                'recovery': 'Inspect current state; document_restore requires its current fingerprint. No automatic replay.',
            }
            if effect:
                result['unconfirmed_native_effect'] = effect
                result['native_effect_note'] = 'The native create returned an ID before its document check failed. Observed focus does not establish the actual creation page. Fresh reads are required before cleanup; no delete or replay was performed.'
                result['audit_artifact_id'] = self.store.save('unconfirmed-native-create', {
                    'effect': effect, 'project_id': p.get('project_id'), 'document_id': p.get('document_id'),
                    'confirmed_created_ids': [item['PrimitiveId'] for item in created],
                    'error': str(error)[:4096], 'scope': result['native_effect_note'],
                })
            return result

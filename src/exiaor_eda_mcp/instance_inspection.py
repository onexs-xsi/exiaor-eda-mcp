"""Read an existing instance using project-local identities and saved exports.

V3 getters combine project-local asset UUIDs with their original library UUIDs.
This module never treats that mixed pair as a usable library reference, and
never creates, saves, activates, or changes a native document.
"""
import math
import json

from .document_source import parse_source, content_fingerprint, component_content
from .library_export import _identity, inspect_library_export, UnsupportedLibraryExport
from .library_project_cleanup import project_manifest, _meta
from .store import fingerprint


def _plain(value):
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items() if k != '$handle'}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _component_record(block, primitive):
    component = block['rows'].get(('COMPONENT', primitive))
    if not isinstance(component, dict) or not isinstance(component.get('properties'), dict):
        raise ValueError('The instance is absent from the exported target page')
    attributes = {}
    for row in block['rows'].values():
        props = row['properties']
        if row['type'] == 'ATTR' and props.get('parentId') == primitive:
            key = props.get('key')
            if not isinstance(key, str) or not key or key in attributes:
                raise ValueError('Instance attributes have ambiguous duplicate or invalid keys')
            attributes[key] = props.get('value')
    return {'component': component['properties'], 'attributes': attributes}


def _current_record(source, primitive):
    parsed = parse_source(source, {}, 'sch')
    rows = {}
    for row in parsed['records']:
        if not isinstance(row.get('properties'), dict):
            raise ValueError('Current page contains unsupported native records')
        key = (row['type'], row['id'])
        if key in rows:
            raise ValueError('Current page repeats a native record identity')
        rows[key] = row
    return _component_record({'rows': rows}, primitive), parsed


def _origin(meta):
    source = meta.get('source')
    if source in (None, ''):
        return {'status': 'local_only', 'reference': None, 'raw': source}
    if not isinstance(source, str) or len(source) > 257 or source.count('|') != 1:
        raise ValueError('Project library source has an unsupported identity format')
    uuid, library = source.split('|')
    return {'status': 'recorded', 'reference': {
        'uuid': _identity(uuid, 'original asset UUID'),
        'libraryUuid': _identity(library, 'original library UUID'),
    }, 'raw': source}


def _cached_device(component):
    """Read only the independently exported, project-local V4 device cache.

    The current host may serialize a redundant Device ATTR as null after a
    source handoff. The project export retains DeviceName, whose UUID must
    still resolve to a DEVICE block and agree with the separate native getter.
    Never infer an identity from a display name or the mixed library getter.
    """
    attrs = component.get('attrs') or {}
    raw = attrs.get('DeviceName') if isinstance(attrs, dict) else None
    if raw in (None, ''):
        return None
    if not isinstance(raw, str) or len(raw) > 2000:
        raise ValueError('Project device cache has an unsupported format')
    try:
        value = json.loads(raw)
    except ValueError as error:
        raise ValueError('Project device cache is not valid JSON') from error
    if (not isinstance(value, dict) or not {'name', 'uuid'} <= set(value) <= {'name', 'uuid', 'source'}
            or not isinstance(value['name'], str) or value.get('source', '') != ''):
        raise ValueError('Project device cache is not an unambiguous local association')
    return _identity(value.get('uuid'), 'cached project device UUID')


def resolve_instance(manifest, document_id, primitive_id, runtime, current_source):
    """Bind live instance attributes, project copies, and original source pairs."""
    project = manifest['project_id']
    if runtime.get('ComponentType') != 'part' or runtime.get('PrimitiveId') != primitive_id:
        raise ValueError('Inspection requires the exact existing ordinary component')
    block = manifest['blocks'].get(('SCH_PAGE', document_id))
    if block is None:
        raise ValueError('The requested schematic page is absent from the project export')
    saved = _component_record(block, primitive_id)
    current, parsed = _current_record(current_source, primitive_id)
    heads = parsed.get('dochead', [])
    if len(heads) != 1 or heads[0]['properties'].get('uuid') != document_id or heads[0]['properties'].get('docType') != 'SCH_PAGE':
        raise ValueError('Current source does not belong to the exact requested schematic page')
    saved_component, current_component = component_content(saved['component'],saved['attributes']), component_content(current['component'],current['attributes'])
    # V3 can serialize the same anchor as -330 and -329.9999999999999.
    # Only finite X/Y coordinates receive this tolerance; metadata and every
    # other component property retain exact comparisons.
    coordinates_match = all(
        isinstance(saved_component.get(key), (int, float)) and not isinstance(saved_component[key], bool)
        and isinstance(current_component.get(key), (int, float)) and not isinstance(current_component[key], bool)
        and math.isfinite(saved_component[key]) and math.isfinite(current_component[key])
        and abs(saved_component[key]-current_component[key]) <= 1e-6
        for key in ('x', 'y'))
    if (not coordinates_match or fingerprint(saved['attributes']) != fingerprint(current['attributes'])
            or fingerprint({key: value for key, value in saved_component.items() if key not in ('x', 'y')})
            != fingerprint({key: value for key, value in current_component.items() if key not in ('x', 'y')})):
        raise ValueError('The current instance differs from the exported project; save or inspect the unsaved changes first')
    attributes = saved['attributes']
    if runtime.get('Designator') != attributes.get('Designator') or runtime.get('UniqueId') != attributes.get('Unique ID'):
        raise ValueError('Runtime designator/Unique ID differs from the exported instance')
    device_uuid = attributes.get('Device')
    device_encoding = 'attribute'
    if device_uuid in (None, ''):
        device_uuid = _cached_device(saved['component'])
        if device_uuid is not None:
            device_encoding = 'exported_component_cache'
    device_meta = {}
    if device_uuid not in (None, ''):
        device_uuid = _identity(device_uuid, 'project device UUID')
        device_block = manifest['blocks'].get(('DEVICE', device_uuid))
        if device_block is None:
            raise ValueError('The instance device is absent from the project library manifest')
        device_meta = _meta(device_block)
    defaults = device_meta.get('attributes') or {}
    if not isinstance(defaults, dict):
        raise ValueError('Project device association metadata is invalid')
    result = {}
    for kind, field in [('device', 'Device'), ('symbol', 'Symbol'), ('footprint', 'Footprint')]:
        # Null instance ATTR values may inherit a device default in V3. The
        # public effective getter is checked against that independently read default.
        uuid = device_uuid if kind == 'device' else attributes.get(field) or defaults.get(field)
        reported = runtime.get('Component' if kind == 'device' else field)
        reported_uuid = reported.get('uuid') if isinstance(reported, dict) else None
        if uuid in (None, ''):
            if reported_uuid not in (None, ''):
                raise ValueError(f'Runtime {kind} has no matching exported association')
            result[kind] = {'status': 'missing', 'project_reference': None, 'source_reference': None}
            continue
        uuid = _identity(uuid, f'project {kind} UUID')
        if reported_uuid != uuid:
            raise ValueError(f'Runtime {kind} UUID differs from the exported association')
        asset_block = manifest['blocks'].get((kind.upper(), uuid))
        if asset_block is None:
            raise ValueError(f'Associated {kind} has no project-library DOCHEAD')
        meta = _meta(asset_block)
        origin = _origin(meta)
        result[kind] = {
            'status': 'resolved', 'project_reference': {'uuid': uuid, 'libraryUuid': project},
            'source_reference': origin['reference'], 'source_status': origin['status'],
            'source_record': origin['raw'], 'runtime_reported_reference': _plain(reported),
            'name': meta.get('display_title', meta.get('title', '')),
        }
        if kind == 'device':
            result[kind]['association_encoding'] = device_encoding
        if kind != 'device':
            result[kind]['device_default_uuid'] = defaults.get(field)
            result[kind]['instance_override'] = bool(attributes.get(field) and defaults.get(field) != attributes[field])
    if result['symbol']['status'] != 'resolved':
        raise ValueError('The instance has no inspectable project symbol')
    return result, content_fingerprint(parsed)


def inspect_mapping(runtime, pins, symbol, footprint):
    if not isinstance(pins, list) or len(pins) > 2000:
        raise ValueError('Native instance pins are missing or exceed the bounded limit')
    if not pins:
        return {'status': 'unsupported', 'reason': 'Zero-pin mechanical instances are not supported by this inspector'}
    numbers = []
    for pin in pins:
        if not isinstance(pin, dict) or not isinstance(pin.get('PinNumber'), str) or not pin['PinNumber'].strip():
            raise ValueError('Native instance pin numbering is invalid')
        if any(isinstance(pin.get(k), bool) or not isinstance(pin.get(k), (int, float)) or not math.isfinite(pin[k]) for k in ('X', 'Y')):
            raise ValueError('Native instance pin coordinates are invalid')
        numbers.append(pin['PinNumber'])
    if len(set(numbers)) != len(numbers):
        raise ValueError('Native instance pin numbers are ambiguous')
    parts = symbol['parts']
    selected = parts if len(parts) == 1 else [part for part in parts if part['name'] == runtime.get('SubPartName')]
    if len(selected) != 1:
        raise ValueError('The instance subpart cannot be selected unambiguously from the saved symbol')
    actual, expected = set(numbers), set(selected[0]['pin_numbers'])
    all_symbol = set(symbol['pin_numbers'])
    result = {
        'status': 'pass', 'subpart': selected[0]['name'], 'instance_pin_numbers': sorted(actual),
        'symbol_pin_numbers': sorted(all_symbol), 'instance_missing_pins': sorted(expected-actual),
        'instance_extra_pins': sorted(actual-expected),
        'scope': 'Exact pin/pad numbers; no inferred aliases or remapping; net correctness is separate',
    }
    if actual != expected:
        result['status'] = 'mismatch'
    if footprint is None:
        result.update(footprint_status='missing', pad_mapping_status='missing', pad_numbers=[],
                      note='No footprint is associated; PCB pad mapping is unavailable, not verified')
    elif footprint.get('status') == 'unsupported':
        result.update(footprint_status='unsupported', pad_mapping_status='unsupported',
                      reason=footprint['reason'])
    else:
        pads = set(footprint['pad_numbers'])
        result.update(footprint_status='verified', pad_numbers=sorted(pads),
                      pad_mapping_status='pass' if pads == all_symbol else 'mismatch',
                      missing_pads=sorted(all_symbol-pads), extra_pads=sorted(pads-all_symbol))
        if pads != all_symbol:
            result['status'] = 'mismatch'
    return result


class InstanceInspection:
    async def component_inspect_instance(self, p):
        for field in ('project_id', 'document_id', 'primitive_id'):
            _identity(p.get(field), field)

        async def scope():
            current = await self.api(p, 'dmt_SelectControl.getCurrentDocumentInfo')
            project = await self.api(p, 'dmt_Project.getCurrentProjectInfo')
            if (not isinstance(current, dict) or current.get('uuid') != p['document_id']
                    or current.get('parentProjectUuid') != p['project_id'] or current.get('documentType') != 1
                    or not isinstance(project, dict) or project.get('uuid') != p['project_id']):
                raise ValueError('Activate the exact requested schematic page before this read-only inspection')
            title = project.get('friendlyName')
            if not isinstance(title, str) or not title:
                raise ValueError('The current project has no verifiable export title')
            return title

        title = await scope()
        runtime = _plain(await self.api(p, 'sch_PrimitiveComponent.get', [p['primitive_id']]))
        if not isinstance(runtime, dict) or runtime.get('ComponentType') != 'part':
            raise ValueError('Only an existing ordinary component can be inspected')
        pins = _plain(await self.api(p, 'sch_PrimitiveComponent.getAllPinsByPrimitiveId', [p['primitive_id']]))
        source = await self.api(p, 'sys_FileManager.getDocumentSource')
        if not isinstance(source, str) or not source:
            raise ValueError('The current schematic source is unavailable')
        exported_project = await self.api(p, 'sys_FileManager.getProjectFileByProjectUuid',
            [p['project_id'], 'exiaor_eda_mcp_instance_inspection', {'$undefined': True}, 'epro2'])
        project_artifact = self.store.save('instance-project-export', exported_project)
        manifest = project_manifest(exported_project, p['project_id'], title)
        assets, before_fingerprint = resolve_instance(manifest, p['document_id'], p['primitive_id'], runtime, source)
        artifacts = {'project_export': project_artifact}
        if not pins:
            result = {'state': 'unsupported', 'reason': 'Zero-pin mechanical instances are not supported by this inspector',
                      'assets': assets, 'instance': runtime, 'artifacts': artifacts}
        else:
            verified = {}
            for kind in ('symbol', 'footprint'):
                if assets[kind]['status'] == 'missing':
                    verified[kind] = None
                    continue
                identity = assets[kind]['project_reference']
                part_title = kind[0].upper()+kind[1:]
                exported = await self.api(p, f'sys_FileManager.get{part_title}FileBy{part_title}Uuid',
                                          [identity['uuid'], identity['libraryUuid'], 'elibz'])
                artifacts[kind+'_export'] = self.store.save('instance-library-export', {'identity': identity, 'file': exported})
                try:
                    verified[kind] = inspect_library_export(exported, kind, identity['uuid'], identity['libraryUuid'])
                except UnsupportedLibraryExport as error:
                    if kind == 'symbol':
                        raise
                    verified[kind] = {'status': 'unsupported', 'reason': str(error)}
                assets[kind]['export_status'] = 'unsupported' if verified[kind].get('status') == 'unsupported' else 'verified'
            mapping = inspect_mapping(runtime, pins, verified['symbol'], verified['footprint'])
            result = {'state': 'inspected', 'instance': runtime, 'pins': pins, 'assets': assets,
                      'mapping': mapping, 'exports': verified, 'artifacts': artifacts,
                      'complete_mapping_verified': mapping['status'] == 'pass' and mapping.get('pad_mapping_status') == 'pass',
                      'identity_warning': 'Runtime getters may combine a project UUID with the original library UUID. Use project_reference or source_reference as complete pairs.'}
        if await scope() != title:
            raise ValueError('The project identity changed during inspection')
        after_source = await self.api(p, 'sys_FileManager.getDocumentSource')
        if content_fingerprint(parse_source(after_source, {}, 'sch')) != before_fingerprint:
            raise ValueError('The schematic changed during read-only instance inspection')
        after = _plain(await self.api(p, 'sch_PrimitiveComponent.get', [p['primitive_id']]))
        after_pins = _plain(await self.api(p, 'sch_PrimitiveComponent.getAllPinsByPrimitiveId', [p['primitive_id']]))
        if fingerprint(after) != fingerprint(runtime) or fingerprint(after_pins) != fingerprint(pins):
            raise ValueError('The native instance or its pins changed during inspection')
        result.update(project_id=p['project_id'], document_id=p['document_id'], primitive_id=p['primitive_id'],
                      fingerprint=before_fingerprint, read_only=True,
                      scope='Current instance and independently exported project/library identities and numbering; no writes or netlist acceptance')
        result['artifact_id'] = self.store.save('component-instance-inspection', result)
        return result

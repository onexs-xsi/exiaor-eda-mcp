import base64
from copy import deepcopy
import io
import json
import zipfile

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


PROJECT, PAGE, PRIMITIVE = 'project-id', 'page-id', 'placed-id'
DEVICE, SYMBOL, FOOTPRINT = 'project-device', 'project-symbol', 'project-footprint'
ORIGIN = 'original-library'


def archive(members):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as file:
        for name, value in members.items():
            file.writestr(name, value)
    return {'kind': 'file', 'base64': base64.b64encode(stream.getvalue()).decode()}


def row(kind, identity, properties):
    return json.dumps({'type': kind, 'id': identity, 'ticket': 1})+'||'+json.dumps(properties)+'|'


class NativeReads:
    def __init__(self, with_footprint=True):
        self.with_footprint = with_footprint
        self.calls = []
        self.current_document = PAGE
        self.change_after_export = False
        self.attributes = {'Device': DEVICE, 'Symbol': SYMBOL, 'Footprint': None,
                           'Designator': 'J1', 'Unique ID': 'unique-placed'}
        self.runtime = {'ComponentType': 'part', 'PrimitiveId': PRIMITIVE, 'Designator': 'J1',
                        'UniqueId': 'unique-placed', 'X': 100, 'Y': 200, 'SubPartName': 'Fixture.1',
                        'Component': {'uuid': DEVICE, 'libraryUuid': ORIGIN},
                        'Symbol': {'uuid': SYMBOL, 'libraryUuid': ORIGIN},
                        'Footprint': {'uuid': FOOTPRINT, 'libraryUuid': ORIGIN} if with_footprint else None}
        self.pins = [{'PinNumber': '1', 'X': 90, 'Y': 200}, {'PinNumber': '2', 'X': 110, 'Y': 200}]
        self.symbol_numbers = ['1', '2']
        self.pad_numbers = ['1', '2']
        self.override_origin = None
        self.current_differs = False
        self.source_uuid = PAGE
        self.component_cache = None
        self.current_component_cache = None

    def page_source(self, current=False):
        attrs = deepcopy(self.attributes)
        if current and self.current_differs:
            attrs['Designator'] = 'J_CHANGED'
        component = {'x': 100, 'y': -200, 'partId': 'Fixture.1'}
        cache = self.current_component_cache if current and self.current_component_cache is not None else self.component_cache
        if cache is not None:
            component['attrs'] = {'DeviceName': cache}
        return '\n'.join([
            row('DOCHEAD', 'page-head', {'uuid': self.source_uuid if current else PAGE, 'docType': 'SCH_PAGE'}),
            row('COMPONENT', PRIMITIVE, component),
            *[row('ATTR', f'attr-{i}', {'parentId': PRIMITIVE, 'key': key, 'value': value})
              for i, (key, value) in enumerate(attrs.items())],
        ])

    def project_file(self):
        lines = [self.page_source()]
        for kind, identity in [('DEVICE', DEVICE), ('SYMBOL', SYMBOL), ('FOOTPRINT', FOOTPRINT)]:
            if kind == 'FOOTPRINT' and not self.with_footprint:
                continue
            props = {'title': 'Fixture', 'source': f'original-{kind.lower()}|{ORIGIN}'}
            if kind == 'DEVICE':
                props['attributes'] = {'Symbol': SYMBOL, 'Footprint': FOOTPRINT if self.with_footprint else None}
            if self.override_origin is not None and kind == 'SYMBOL':
                props['source'] = self.override_origin
            lines.extend([row('DOCHEAD', f'head-{identity}', {'uuid': identity, 'docType': kind}),
                          row('META', f'meta-{identity}', props)])
        return archive({'project.epru': '\n'.join(lines), 'project2.json': json.dumps({'title': 'Fixture project'})})

    def library_file(self, kind):
        identity = SYMBOL if kind == 'symbol' else FOOTPRINT
        if kind == 'symbol':
            rows = [['DOCTYPE', 'SYMBOL', '1.1'], ['PART', 'Fixture.1', {}]]
            for i, number in enumerate(self.symbol_numbers):
                rows.extend([['PIN', f'pin-{i}', 0, None, 10*i, 0, 20, 0],
                             ['ATTR', f'number-{i}', f'pin-{i}', 'NUMBER', number]])
        else:
            rows = [['DOCTYPE', 'FOOTPRINT', '1.8']]
            for i, number in enumerate(self.pad_numbers):
                rows.append(['PAD', f'pad-{i}', 0, '', 12, number, 100*i, 0, 0,
                             ['ROUND', 35, 35], ['ELLIPSE', 60, 60], [], 0, 0, 0, 1, 0,
                             None, None, None, None, 0])
        extension = 'esym' if kind == 'symbol' else 'efoo'
        return archive({f'{kind}.json': json.dumps({kind+'s': {identity: {'uuid': identity, 'path': PROJECT}}}),
                        f'{kind.upper()}/{identity}.{extension}': '\n'.join(json.dumps(v) for v in rows)})

    async def __call__(self, p, path, args=None):
        args = args or []
        self.calls.append((path, deepcopy(args)))
        assert path.split('.')[1].startswith('get'), f'Inspection made a write: {path}'
        if path == 'dmt_SelectControl.getCurrentDocumentInfo':
            return {'uuid': self.current_document, 'parentProjectUuid': PROJECT, 'documentType': 1}
        if path == 'dmt_Project.getCurrentProjectInfo':
            return {'uuid': PROJECT, 'friendlyName': 'Fixture project'}
        if path == 'sch_PrimitiveComponent.get':
            assert args == [PRIMITIVE]
            return deepcopy(self.runtime)
        if path == 'sch_PrimitiveComponent.getAllPinsByPrimitiveId':
            return deepcopy(self.pins)
        if path == 'sys_FileManager.getDocumentSource':
            return self.page_source(current=True)
        if path == 'sys_FileManager.getProjectFileByProjectUuid':
            assert args[0] == PROJECT and args[-1] == 'epro2'
            if self.change_after_export:
                self.current_document = 'changed-page'
            return self.project_file()
        if path == 'sys_FileManager.getSymbolFileBySymbolUuid':
            assert args == [SYMBOL, PROJECT, 'elibz'], 'Do not use the mixed native getter reference'
            return self.library_file('symbol')
        if path == 'sys_FileManager.getFootprintFileByFootprintUuid':
            assert args == [FOOTPRINT, PROJECT, 'elibz']
            return self.library_file('footprint')
        raise AssertionError(path)


@pytest.fixture
def workflow(tmp_path):
    service = Service(Settings(tmp_path, 18799, 'fixture-only'))
    yield service.workflows
    service.store.db.close()


async def inspect(workflow, native):
    workflow.api = native
    return await workflow.dispatch('component.inspect_instance', {
        'session': 'fixture', 'project_id': PROJECT, 'document_id': PAGE, 'primitive_id': PRIMITIVE,
    })


@pytest.mark.asyncio
async def test_instance_inspection_resolves_mixed_getters_and_inherited_footprint(workflow):
    native = NativeReads()
    result = await inspect(workflow, native)
    assert result['state'] == 'inspected' and result['read_only'] is True
    assert result['mapping']['status'] == 'pass' and result['complete_mapping_verified'] is True
    for kind, identity in [('device', DEVICE), ('symbol', SYMBOL), ('footprint', FOOTPRINT)]:
        asset = result['assets'][kind]
        assert asset['project_reference'] == {'uuid': identity, 'libraryUuid': PROJECT}
        assert asset['source_reference'] == {'uuid': 'original-'+kind, 'libraryUuid': ORIGIN}
        assert asset['runtime_reported_reference'] == {'uuid': identity, 'libraryUuid': ORIGIN}
    assert result['assets']['footprint']['instance_override'] is False
    assert result['artifacts']['project_export'] and result['artifacts']['symbol_export'] and result['artifacts']['footprint_export']
    assert all(path.split('.')[1].startswith('get') for path, _ in native.calls)


@pytest.mark.asyncio
async def test_missing_footprint_is_explicit_and_not_a_verified_mapping(workflow):
    native = NativeReads(False)
    result = await inspect(workflow, native)
    assert result['state'] == 'inspected'
    assert result['assets']['footprint']['status'] == 'missing'
    assert result['mapping']['pad_mapping_status'] == 'missing'
    assert result['complete_mapping_verified'] is False
    assert not any('getFootprintFile' in path for path, _ in native.calls)


@pytest.mark.asyncio
async def test_null_device_attribute_resolves_only_verified_exported_project_cache(workflow):
    native = NativeReads()
    native.attributes['Device'] = None
    native.component_cache = json.dumps({'uuid': DEVICE, 'name': 'Fixture', 'source': ''})
    result = await inspect(workflow, native)
    assert result['complete_mapping_verified'] is True
    assert result['assets']['device']['project_reference'] == {'uuid': DEVICE, 'libraryUuid': PROJECT}
    assert result['assets']['device']['association_encoding'] == 'exported_component_cache'
    assert all(path.split('.')[1].startswith('get') for path, _ in native.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('cache,message', [
    ('not-json', 'cache is not valid JSON'),
    ({'uuid': DEVICE, 'name': 'Fixture'}, 'cache has an unsupported format'),
    (json.dumps({'uuid': DEVICE, 'name': 'Fixture', 'source': 'foreign|library'}), 'unambiguous local association'),
    (json.dumps({'uuid': DEVICE, 'name': 'Fixture', 'extra': 1}), 'unambiguous local association'),
    (json.dumps({'uuid': 'missing-device', 'name': 'Fixture', 'source': ''}), 'absent from the project library'),
])
async def test_device_cache_never_bypasses_exported_identity_guards(workflow, cache, message):
    native = NativeReads()
    native.attributes['Device'] = None
    native.component_cache = cache
    with pytest.raises(ValueError, match=message):
        await inspect(workflow, native)
    assert all(path.split('.')[1].startswith('get') for path, _ in native.calls)


@pytest.mark.asyncio
async def test_device_cache_must_match_runtime_and_current_page(workflow):
    native = NativeReads()
    native.attributes['Device'] = None
    native.component_cache = json.dumps({'uuid': DEVICE, 'name': 'Fixture', 'source': ''})
    native.runtime['Component']['uuid'] = 'different-device'
    with pytest.raises(ValueError, match='Runtime device UUID'):
        await inspect(workflow, native)
    native.runtime['Component']['uuid'] = DEVICE
    native.current_component_cache = json.dumps({'uuid': DEVICE, 'name': 'Changed', 'source': ''})
    with pytest.raises(ValueError, match='differs from the exported project'):
        await inspect(workflow, native)


@pytest.mark.asyncio
async def test_symbol_only_instance_without_device_is_inspectable(workflow):
    native = NativeReads(False)
    native.attributes['Device'] = None
    native.runtime['Component'] = None
    result = await inspect(workflow, native)
    assert result['state'] == 'inspected'
    assert result['assets']['device']['status'] == 'missing'
    assert result['assets']['symbol']['export_status'] == 'verified'
    assert result['mapping']['pad_mapping_status'] == 'missing'
    assert result['complete_mapping_verified'] is False


@pytest.mark.asyncio
async def test_pin_pad_mismatch_is_reported_without_inventing_mapping(workflow):
    native = NativeReads()
    native.pad_numbers = ['1', '3']
    result = await inspect(workflow, native)
    assert result['mapping']['status'] == 'mismatch'
    assert result['mapping']['missing_pads'] == ['2'] and result['mapping']['extra_pads'] == ['3']
    assert result['complete_mapping_verified'] is False


@pytest.mark.asyncio
async def test_zero_pin_mechanical_objects_are_explicitly_unsupported(workflow):
    native = NativeReads(False)
    native.pins = []
    result = await inspect(workflow, native)
    assert result['state'] == 'unsupported' and 'Zero-pin mechanical' in result['reason']
    assert not any('getSymbolFile' in path for path, _ in native.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('setup, message', [
    (lambda n: setattr(n, 'current_document', 'wrong-page'), 'Activate the exact'),
    (lambda n: setattr(n, 'change_after_export', True), 'Activate the exact'),
    (lambda n: setattr(n, 'current_differs', True), 'differs from the exported project'),
    (lambda n: setattr(n, 'source_uuid', 'wrong-source-page'), 'exact requested schematic page'),
    (lambda n: n.runtime['Symbol'].update(uuid='wrong-symbol'), 'Runtime symbol UUID'),
    (lambda n: n.runtime.update(UniqueId='changed'), 'designator/Unique ID'),
    (lambda n: n.runtime.update(ComponentType='netport'), 'ordinary component'),
    (lambda n: setattr(n, 'override_origin', 'ambiguous|source|pair'), 'unsupported identity format'),
    (lambda n: n.pins[1].update(PinNumber='1'), 'ambiguous'),
])
async def test_inspection_rejects_scope_identity_and_ambiguous_data(workflow, setup, message):
    native = NativeReads()
    setup(native)
    with pytest.raises(ValueError, match=message):
        await inspect(workflow, native)
    assert all(path.split('.')[1].startswith('get') for path, _ in native.calls)


@pytest.mark.asyncio
async def test_service_does_not_activate_a_different_page_for_instance_inspection(workflow):
    service = workflow.service
    service.extensions['fixture'] = {'version': '0.1.29', 'document': {'id': 'other', 'project_id': PROJECT, 'type': 1}}
    native = NativeReads()
    native.current_document = 'other'
    workflow.api = native

    async def forbidden_activation(*args, **kwargs):
        raise AssertionError('Read-only instance inspection tried to activate a document')

    service.activate_target = forbidden_activation
    with pytest.raises(ValueError, match='Activate the exact'):
        await service.dispatch('component.inspect_instance', {
            'session': 'fixture', 'project_id': PROJECT, 'document_id': PAGE, 'primitive_id': PRIMITIVE,
        })


@pytest.mark.asyncio
async def test_instance_tool_is_registered_as_read_only_with_explicit_target(monkeypatch, tmp_path):
    from exiaor_eda_mcp import mcp_server
    monkeypatch.setattr(mcp_server, 'settings', lambda: Settings(tmp_path, 18799, 'fixture-only'))
    server = mcp_server.create_server()
    tool = next(v for v in await server.list_tools() if v.name == 'component_inspect_instance')
    assert tool.annotations.read_only_hint is True and tool.annotations.destructive_hint is False
    assert set(tool.input_schema['required']) == {'session', 'project_id', 'document_id', 'primitive_id'}


def resolve_changed_snapshot(saved_changes=None, current_changes=None, attribute_values=None):
    from exiaor_eda_mcp.document_source import parse_source
    from exiaor_eda_mcp.instance_inspection import resolve_instance
    from exiaor_eda_mcp.library_project_cleanup import project_manifest
    native = NativeReads()
    if attribute_values:
        native.attributes['Custom Numeric'] = attribute_values[0]
    manifest = project_manifest(native.project_file(), PROJECT, 'Fixture project')
    component = manifest['blocks'][('SCH_PAGE', PAGE)]['rows'][('COMPONENT', PRIMITIVE)]['properties']
    component.update(saved_changes or {})
    records = parse_source(native.page_source(), {}, 'sch')['records']
    for record in records:
        if record['type'] == 'COMPONENT' and record['id'] == PRIMITIVE:
            record['properties'] = {**component, **(current_changes or {})}
        if attribute_values and record['type'] == 'ATTR' and record['properties'].get('key') == 'Custom Numeric':
            record['properties']['value'] = attribute_values[1]
    current = '\n'.join(row(record['type'], record['id'], record['properties']) for record in records)
    return resolve_instance(manifest, PAGE, PRIMITIVE, native.runtime, current)


@pytest.mark.parametrize('saved, current', [
    ({'y': -330}, {'y': -329.9999999999999}),
    ({'x': 1340}, {'x': 1339.9999999999998}),
    ({'x': 0, 'y': 0}, {'x': 0.000001, 'y': -0.000001}),
])
def test_only_anchor_coordinates_allow_bounded_serialization_error(saved, current):
    assets, _ = resolve_changed_snapshot(saved, current)
    assert assets['device']['project_reference']['uuid'] == DEVICE


@pytest.mark.parametrize('saved, current', [
    ({'x': 0}, {'x': 0.00000101}),
    ({'y': -330}, {'y': -330.000002}),
    ({'x': True}, {'x': True}),
    ({'y': False}, {'y': 0}),
    ({'x': 0}, {'x': None}),
    ({'x': 0}, {'x': float('nan')}),
    ({'x': float('inf')}, {'x': float('inf')}),
    ({'rotation': 0}, {'rotation': 0.000000001}),
    ({'zIndex': 1}, {'zIndex': 1.000000001}),
    ({'isMirror': False}, {'isMirror': 0}),
])
def test_out_of_tolerance_nonfinite_boolean_and_noncoordinate_changes_are_rejected(saved, current):
    with pytest.raises(ValueError, match='differs from the exported project'):
        resolve_changed_snapshot(saved, current)


@pytest.mark.parametrize('values', [(1, 1.000000001), (False, 0), (None, '')])
def test_metadata_never_inherits_coordinate_tolerance_or_empty_normalization(values):
    with pytest.raises(ValueError, match='differs from the exported project'):
        resolve_changed_snapshot(attribute_values=values)

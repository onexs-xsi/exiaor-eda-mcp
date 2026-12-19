from copy import deepcopy
import hashlib

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.library_workflows import bounded_native_text, native_library_metadata, utf16_length
from exiaor_eda_mcp.service import Service


PLAN = 'a' * 32


def test_short_native_metadata_preserves_original_text_and_complete_marker():
    spec = {'source': 'Renesas p18 crystal socket', 'description': 'Crystal socket'}
    value = native_library_metadata(PLAN, spec)
    assert value['description'] == spec['description'] + f'\nexiaor-eda-mcp plan {PLAN}; source: ' + spec['source']
    assert value['description_compacted'] is False
    assert value['other_property']['exiaor-eda-mcp Source'] == spec['source']
    assert value['other_property']['exiaor-eda-mcp Source SHA256'] == hashlib.sha256(spec['source'].encode()).hexdigest()


@pytest.mark.parametrize('source,description', [
    ('Manufacturer dimensions ' * 80, 'Connector description ' * 70),
    ('原厂尺寸依据😀' * 200, '新建连接器🔌' * 200),
    ('Short source', 'Very long description ' * 80),
])
def test_long_fields_keep_source_hash_and_plan_without_mutating_full_spec(source, description):
    spec = {'source': source, 'description': description}
    before = deepcopy(spec)
    value = native_library_metadata(PLAN, spec)
    assert spec == before
    assert value['description_compacted'] is True
    assert f'exiaor-eda-mcp plan {PLAN}; source: ' in value['description']
    digest = hashlib.sha256(source.encode()).hexdigest()
    assert digest in value['description']
    assert 'full text in plan' in value['description']
    assert value['source_text_sha256'] == digest
    assert utf16_length(value['description']) <= 255
    assert all(utf16_length(v) <= 255 for v in value['other_property'].values())
    assert value['full_text_plan_id'] == PLAN
    assert value['other_property']['exiaor-eda-mcp Source SHA256'] == digest
    if utf16_length(source) > 255:
        assert value['source_property_compacted'] is True
        assert f'full source in plan {PLAN}' in value['other_property']['exiaor-eda-mcp Source']
    else:
        assert value['other_property']['exiaor-eda-mcp Source'] == source


def test_native_boundary_counts_utf16_units_not_python_codepoints():
    assert len('😀') == 1 and utf16_length('😀') == 2
    assert bounded_native_text('a' * 255) == 'a' * 255
    assert bounded_native_text('a' * 256) == 'a' * 252 + '...'
    assert bounded_native_text('😀' * 128) == '😀' * 126 + '...'
    assert utf16_length(bounded_native_text('😀' * 128)) == 255
    marker = f'\nexiaor-eda-mcp plan {PLAN}; source: '
    source = 's' * (255 - utf16_length(marker) - 1)
    assert native_library_metadata(PLAN, {'description': 'D', 'source': source})['description_compacted'] is False
    assert native_library_metadata(PLAN, {'description': '😀', 'source': source})['description_compacted'] is True


@pytest.mark.parametrize('field', ['source', 'description'])
def test_native_metadata_rejects_unpaired_unicode_surrogates(field):
    value = {'source': 'Source', 'description': 'Description'}
    value[field] = 'bad\ud800text'
    with pytest.raises(ValueError, match='surrogate'):
        native_library_metadata(PLAN, value)


@pytest.mark.asyncio
async def test_apply_sends_bounded_metadata_but_preserves_local_provenance_and_unknown_create_guard(tmp_path):
    service = Service(Settings(tmp_path, 18799, 'isolated-native-metadata'))
    try:
        workflow = service.workflows
        raw = {'kind': 'device', 'name': 'exiaor-eda-mcp_Test_long_metadata', 'description': '说明😀' * 300,
               'source': '原厂规格书证据🔌' * 200, 'symbol_ref': {'uuid': 'existing-symbol', 'libraryUuid': 'personal'}}
        planned = workflow.library_plan({'library_uuid': 'personal', 'spec': raw})
        key = planned['plan_id']
        # The reference preflight uses a real native-format in-memory archive.
        from test_library_scope import symbol_export
        calls = []
        async def api(p, mode, **args):
            calls.append((mode, deepcopy(args)))
            if mode == 'current':return {}
            if mode == 'libraries':return {'personal_library': 'personal', 'libraries': []}
            if mode == 'search':return []
            if mode == 'get':return {'uuid': 'existing-symbol', 'libraryUuid': 'personal'}
            if mode == 'export':return symbol_export(['1', '2'])
            if mode == 'classification':return []
            if mode == 'create':
                assert args['kind'] == 'device'
                assert utf16_length(args['description']) <= 255
                assert f'exiaor-eda-mcp plan {key}; source: ' in args['description']
                assert all(utf16_length(v) <= 255 for v in args['property']['otherProperty'].values())
                receipt = service.store.library_run(key)
                assert receipt['native_metadata']['description'] == args['description']
                assert receipt['native_metadata']['other_property'] == args['property']['otherProperty']
                raise TimeoutError('Unknown native creation result')
            raise AssertionError(mode)
        workflow.library_api = api
        result = await workflow.library_apply({'session': 's', 'plan_id': key})
        assert result['state'] == 'partial'
        saved = service.store.get(key)
        assert saved['spec']['description'] == raw['description']
        assert saved['spec']['source'] == raw['source']
        assert saved['input_spec'] == raw
        assert sum(mode == 'create' for mode, _ in calls) == 1
        resumed = await workflow.library_apply({'session': 's', 'plan_id': key, 'resume': True})
        assert resumed['state'] == 'partial'
        assert 'Previous create outcome is unknown' in resumed['error']
        assert sum(mode == 'create' for mode, _ in calls) == 1
        assert not any(mode == 'adopt' for mode, _ in calls)
    finally:
        service.store.db.close()


def test_previous_plan_retains_exact_metadata_without_changing_new_ownership():
    from exiaor_eda_mcp.library_identity import has_marker, matches_schema, PLAN_SCHEMA
    from exiaor_eda_mcp.library_workflows import native_library_metadata
    old = {'schema': 'otool-library-v1'}
    new = {'schema': PLAN_SCHEMA}
    spec = {'description': 'fixture', 'source': 'local'}
    previous = native_library_metadata(PLAN, spec, old)
    current = native_library_metadata(PLAN, spec, new)
    assert matches_schema(old['schema'], PLAN_SCHEMA)
    assert not matches_schema('otool-library-v2', PLAN_SCHEMA)
    assert previous['other_property']['OTool Plan'] == current['other_property']['exiaor-eda-mcp Plan'] == PLAN
    assert has_marker(previous['description'], PLAN, old)
    assert not has_marker(previous['description'], PLAN, new)
    assert not has_marker(current['description'], PLAN, old)

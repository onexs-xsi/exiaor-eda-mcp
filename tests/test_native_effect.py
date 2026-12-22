import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.native_effect import MARKER, parse_native_effect
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.workflows import Workflows


def effect(**changes):
    return {'primitive_id': 'native-created-id', 'api_path': 'sch_PrimitiveComponent.create',
            'expected_document_id': 'expected-page', 'observed_document_id': 'observed-page', **changes}


def error(value):
    return RuntimeError('Error: Target document is no longer active\n'+MARKER+json.dumps(value))


def parse(value):
    return parse_native_effect(value, 'expected-page', 'sch_PrimitiveComponent.create')


@pytest.mark.parametrize('observed', [None, 'observed-page', 'expected-page'])
def test_bounded_effect_remains_audit_data_with_unknown_actual_creation_page(observed):
    value = effect(observed_document_id=observed)
    assert parse(error(value)) == value
    assert set(value) == {'primitive_id', 'api_path', 'expected_document_id', 'observed_document_id'}


@pytest.mark.parametrize('value', [
    {}, [], None, effect(extra='not allowed'), effect(primitive_id=''),
    effect(primitive_id='x'*129), effect(primitive_id=False), effect(primitive_id='bad\nid'),
    effect(observed_document_id=[]), effect(observed_document_id=False), effect(observed_document_id='x'*129),
    effect(expected_document_id='wrong-page'), effect(api_path='sch_PrimitiveComponent.get'),
    effect(api_path='pcb_PrimitiveComponent.create'), effect(api_path='sch_PrimitiveComponent.createNetPort'),
])
def test_invalid_or_mismatched_native_effects_are_not_parsed(value):
    assert parse(error(value)) is None


@pytest.mark.parametrize('text', [
    'Plain failure', MARKER+'{invalid}', MARKER+json.dumps(effect())+' trailing',
    MARKER+json.dumps(effect())+'\n'+MARKER+json.dumps(effect()),
    MARKER+json.dumps(effect())+'\nnot a terminal audit marker',
    'x'*8193+'\n'+MARKER+json.dumps(effect()),
    MARKER+json.dumps(effect()).replace('"primitive_id":', '"primitive_id":"duplicate","primitive_id":', 1),
])
def test_ambiguous_oversized_and_nonterminal_markers_are_rejected(text):
    assert parse(RuntimeError(text)) is None


@pytest.mark.asyncio
async def test_component_place_preserves_uncertain_create_id_and_persistent_audit_without_replay(tmp_path):
    store = Store(tmp_path)
    workflow = Workflows(SimpleNamespace(store=store))
    workflow.inspect_device = AsyncMock(return_value={'property': {}})
    workflow.placement_inventory = AsyncMock(return_value=(set(), 'before'))
    workflow.backup = AsyncMock(return_value={'backup_id': 'backup', 'fingerprint': 'before'})
    workflow.check_target = AsyncMock()
    workflow.finish_visual_write = AsyncMock()
    calls = []

    async def api(p, path, args=None):
        calls.append((path, args))
        if path == 'lib_Device.get':
            return {'uuid': 'device', 'libraryUuid': 'library'}
        if path == 'sch_PrimitiveComponent.getAll':
            return []
        if path == 'sch_PrimitiveComponent.create':
            raise error(effect())
        raise AssertionError(f'No delete, replay, annotation, or follow-up mutation is permitted: {path}')

    workflow.api = api
    try:
        result = await workflow.component_place({'project_id': 'project', 'document_id': 'expected-page',
            'components': [{'uuid': 'device', 'libraryUuid': 'library', 'x': 1, 'y': 2},
                           {'uuid': 'device', 'libraryUuid': 'library', 'x': 3, 'y': 4}]})
        assert result['state'] == 'partial' and result['created'] == []
        assert result['unconfirmed_native_effect'] == effect()
        audit = store.get(result['audit_artifact_id'])
        assert audit['effect']['primitive_id'] == 'native-created-id'
        assert audit['confirmed_created_ids'] == []
        assert 'does not establish the actual creation page' in result['native_effect_note']
        assert sum(path.endswith('.create') for path, _ in calls) == 1
        workflow.finish_visual_write.assert_not_awaited()
    finally:
        store.db.close()

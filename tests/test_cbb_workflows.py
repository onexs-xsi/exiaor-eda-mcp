from types import SimpleNamespace
from copy import deepcopy
from unittest.mock import AsyncMock
import pytest
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.cbb_workflows import cbb_search, cbb_inspect, cbb_plan, cbb_apply


def module():
    return {'uuid': 'cbb', 'libraryUuid': 'lib', 'name': 'Power', 'boards': [
        {'schematic': {'uuid': 's', 'cbbSymbol': {'uuid': 'symbol'}, 'page': [{'uuid': 'page', 'name': 'Power'}]}}]}


@pytest.mark.asyncio
async def test_search_bound_and_inspect_has_explicit_asset_choices(tmp_path):
    w = SimpleNamespace(store=Store(tmp_path), api=AsyncMock(return_value=[module()] * 12))
    result = await cbb_search(w, {'keyword': 'Power'})
    assert len(result['items']) == 10
    with pytest.raises(ValueError, match='reason'):
        await cbb_search(w, {'keyword': 'Power', 'page': 2})
    w.api.return_value = module()
    details = await cbb_inspect(w, {'cbb_uuid': 'cbb', 'library_uuid': 'lib'})
    assert details['pages'][0]['uuid'] == 'page'
    assert details['symbols'][0]['uuid'] == 'symbol'
    w.store.db.close()


@pytest.mark.asyncio
async def test_plan_rejects_asset_outside_cbb_and_apply_stale_before_write(tmp_path, monkeypatch):
    from exiaor_eda_mcp.store import fingerprint
    monkeypatch.setattr('exiaor_eda_mcp.cbb_workflows.capture_cbb', AsyncMock(return_value={
        'content_fingerprint': 'content1', 'metadata_fingerprint': fingerprint(module())}))
    w = SimpleNamespace(store=Store(tmp_path), api=AsyncMock(return_value=module()), check_target=AsyncMock(),
                        capture=AsyncMock(return_value={'fingerprint': 'f', 'document': {'id': 'd', 'project_id': 'p'}}),
                        backup=AsyncMock(return_value={'backup_id': 'backup'}))
    p = {'session': 'session', 'project_id': 'p', 'document_id': 'd', 'library_uuid': 'lib',
         'cbb_uuid': 'cbb', 'asset_uuid': 'bad', 'mode': 'symbol', 'x': 100, 'y': 100}
    with pytest.raises(ValueError, match='CBB'):
        await cbb_plan(w, p)
    result = await cbb_plan(w, {**p, 'asset_uuid': 'symbol'})
    w.capture.return_value = {'fingerprint': 'changed'}
    with pytest.raises(ValueError, match='changed'):
        await cbb_apply(w, {**p, 'plan_id': result['plan_id']})
    w.backup.assert_not_awaited()
    w.store.db.close()


@pytest.mark.asyncio
async def test_cbb_geometry_change_with_identical_metadata_refuses_before_backup(tmp_path, monkeypatch):
    from exiaor_eda_mcp.store import fingerprint
    content = AsyncMock(side_effect=[{'content_fingerprint': 'v1', 'metadata_fingerprint': fingerprint(module())},
                                    {'content_fingerprint': 'v2', 'metadata_fingerprint': fingerprint(module())}])
    monkeypatch.setattr('exiaor_eda_mcp.cbb_workflows.capture_cbb', content)
    w = SimpleNamespace(store=Store(tmp_path), api=AsyncMock(return_value=module()), check_target=AsyncMock(),
                        capture=AsyncMock(return_value={'fingerprint': 'f', 'document': {'id': 'd', 'project_id': 'p'}}),
                        backup=AsyncMock())
    p = {'session': 'session', 'project_id': 'p', 'document_id': 'd', 'library_uuid': 'lib',
         'cbb_uuid': 'cbb', 'asset_uuid': 'symbol', 'mode': 'symbol', 'x': 100, 'y': 100}
    planned = await cbb_plan(w, p)
    with pytest.raises(ValueError, match='content changed'):
        await cbb_apply(w, {**p, 'plan_id': planned['plan_id']})
    w.backup.assert_not_awaited()
    w.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('uncertain', [False, True])
async def test_cbb_apply_verifies_symbol_and_never_replays_a_write(tmp_path, monkeypatch, uncertain):
    from exiaor_eda_mcp.store import fingerprint
    monkeypatch.setattr('exiaor_eda_mcp.cbb_workflows.capture_cbb', AsyncMock(return_value={
        'content_fingerprint': 'source', 'metadata_fingerprint': fingerprint(module())}))
    created = False; writes = []
    reference = {'libraryUuid': 'lib', 'cbbUuid': 'cbb', 'uuid': 'symbol'}
    async def api(p, path, args=None):
        nonlocal created
        if path == 'lib_Cbb.get': return module()
        if path == 'sch_PrimitiveComponent.createCbbSymbol':
            writes.append(path)
            if uncertain: raise TimeoutError('native result unknown')
            created = True; return {'PrimitiveId': 'new'}
        if path == 'sch_PrimitiveComponent.get': return {'PrimitiveId': 'new', 'CbbSymbol': reference}
        raise AssertionError(path)
    async def capture(p):
        return {'document': {'id': 'd', 'project_id': 'p'}, 'fingerprint': 'after' if created else 'f',
                'records': [{'type': 'CANVAS', 'properties': {'originX': 0}}] +
                           ([{'type': 'COMPONENT', 'id': 'new', 'properties': {'x': 100}}] if created else [])}
    w = SimpleNamespace(store=Store(tmp_path), api=api, capture=capture, check_target=AsyncMock(),
                        backup=AsyncMock(return_value={'backup_id': 'backup', 'fingerprint': 'f'}))
    p = {'session': 'session', 'project_id': 'p', 'document_id': 'd', 'library_uuid': 'lib',
         'cbb_uuid': 'cbb', 'asset_uuid': 'symbol', 'mode': 'symbol', 'x': 100, 'y': 100}
    planned = await cbb_plan(w, p)
    first = await cbb_apply(w, {**p, 'plan_id': planned['plan_id']})
    assert first['state'] == ('partial' if uncertain else 'needs_review')
    if not uncertain: assert first['existing_records_preserved'] and first['added_primitive_ids'] == ['new']
    second = await cbb_apply(w, {**p, 'plan_id': planned['plan_id']})
    assert len(writes) == 1 and second['replayed'] is False and second['current_state_verified'] is False
    w.store.db.close()

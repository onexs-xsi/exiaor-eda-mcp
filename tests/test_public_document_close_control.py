"""Public close requires caller confirmation; internal schematic workflow stays separate."""
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service

OWNER = {'id': 'owner', 'name': 'Owner'}
P = {'session': 'host', 'project_id': 'project', 'document_id': 'sheet',
     'exclusive_editor_control': True, '_client': OWNER}


@pytest.fixture
def service(tmp_path):
    instance = Service(Settings(tmp_path, 0, 'test'))
    instance.extensions['host'] = {'version': '0.1.127', 'document': {
        'id': 'sheet', 'project_id': 'project', 'tab_id': 'sheet@project', 'type': 1}}
    yield instance
    instance.store.db.close()


def native_inventory():
    return {'tabs': [{'tab_id': 'sheet@project', 'document_id': 'sheet', 'project_id': 'project',
                     'type': 1, 'split_screen_id': 'main', 'unsaved': None}],
            'warnings': [], 'current': {'id': 'sheet', 'project_id': 'project',
                                       'tab_id': 'sheet@project', 'type': 1}}


async def route(service, monkeypatch):
    from exiaor_eda_mcp import document_persistence
    backend = AsyncMock(return_value={'saved': True, 'closed': True})
    monkeypatch.setattr(document_persistence, 'close_schematic', backend)
    async def native(session, action, parameters):
        if action == 'documents.list': return native_inventory()
        assert action == 'api.call' and parameters['path'] == 'dmt_SelectControl.getCurrentDocumentInfo'
        return {'uuid': 'sheet', 'parentProjectUuid': 'project', 'documentType': 1, 'tabId': 'sheet@project'}
    service.call = AsyncMock(side_effect=native)
    return backend


@pytest.mark.parametrize('value', ['missing', False, None, 1, 'true'])
async def test_public_schematic_close_requires_literal_confirmation_before_native_or_backend(service, monkeypatch, value):
    backend = await route(service, monkeypatch)
    await service.coordinator.claim('host', 'project', 'sheet', OWNER)
    parameters = dict(P)
    if value == 'missing': parameters.pop('exclusive_editor_control')
    else: parameters['exclusive_editor_control'] = value
    with pytest.raises(ValueError, match='exclusive_editor_control'):
        await service.dispatch('documents.close', parameters)
    service.call.assert_not_awaited(); backend.assert_not_awaited()


@pytest.mark.parametrize('failure', ['missing', 'owner', 'project', 'document', 'session', 'expired'])
async def test_public_schematic_close_requires_exact_current_callers_live_lease(service, monkeypatch, failure):
    backend = await route(service, monkeypatch)
    if failure != 'missing':
        args = ['host', 'project', 'sheet', OWNER]
        if failure == 'owner': args[3] = {'id': 'other'}
        if failure == 'project': args[1] = 'other'
        if failure == 'document': args[2] = 'other'
        if failure == 'session': args[0] = 'other'
        await service.coordinator.claim(*args)
        if failure == 'expired': service.coordinator._clock = lambda: 10**15
        if failure == 'owner':
            # Enter the public implementation after coordination, which already
            # refuses a foreign lease. Never wait for its unrelated TTL here.
            with pytest.raises(ValueError, match='lease'):
                await service._dispatch('documents.close', P)
            service.call.assert_not_awaited(); backend.assert_not_awaited(); return
    with pytest.raises(ValueError, match='lease'):
        await service.dispatch('documents.close', P)
    service.call.assert_not_awaited(); backend.assert_not_awaited()


async def test_confirmed_public_close_routes_exact_schematic_after_fresh_identity_check(service, monkeypatch):
    backend = await route(service, monkeypatch)
    lease = await service.coordinator.claim('host', 'project', 'sheet', OWNER)
    result = await service.dispatch('documents.close', P)
    backend.assert_awaited_once_with(service, P)
    assert result['closed'] and result['saved']
    assert result['exclusive_editor_control'] is True and result['lease_id'] == lease['lease_id']
    assert 'no atomic UI lock' in result['editor_control_assumption']
    assert [call.args[1] for call in service.call.await_args_list] == ['documents.list', 'api.call']

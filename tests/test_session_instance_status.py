"""Read-only status exposes the host identity needed to audit reconnects."""
import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.mark.asyncio
async def test_status_retains_host_instance_across_new_sessions(tmp_path):
    service = Service(Settings(tmp_path, 0, 'isolated-test'))
    document = {'id': 'page', 'project_id': 'project'}
    try:
        service.extensions['old-session'] = {'document': document, 'version': '0.1.127',
            'instance_id': 'actual-native-window', 'last_seen': 1}
        before = await service.dispatch('status', {})
        del service.extensions['old-session']
        service.extensions['new-session'] = {'document': document, 'version': '0.1.127',
            'instance_id': 'actual-native-window', 'last_seen': 2}
        after = await service.dispatch('status', {})
        assert before['sessions'][0]['id'] != after['sessions'][0]['id']
        assert before['sessions'][0]['instance_id'] == after['sessions'][0]['instance_id'] == 'actual-native-window'
        assert before['sessions'][0]['document'] == after['sessions'][0]['document'] == document
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_status_does_not_invent_missing_host_identity(tmp_path):
    service = Service(Settings(tmp_path, 0, 'isolated-test'))
    try:
        service.extensions['session'] = {'version': '0.1.127', 'last_seen': 1}
        result = await service.dispatch('status', {})
        assert result['sessions'][0]['instance_id'] is None
    finally:
        service.store.db.close()

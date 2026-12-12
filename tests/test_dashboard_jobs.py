"""Historical job results must not take the desktop status channel offline."""
import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.dashboard import state
from exiaor_eda_mcp.service import Service


@pytest.mark.parametrize(('warnings', 'summary'), [
    (31, '已完成，31 条提示'),
    (0, '检查结果已保存'),
    ([], '检查结果已保存'),
    (['Warning A', 'Warning B'], '已完成，2 条提示'),
    (None, '检查结果已保存'),
    ('unexpected', '提示数据格式待核对'),
    (True, '提示数据格式待核对'),
    (-1, '提示数据格式待核对'),
])
def test_dashboard_accepts_drc_counts_and_legacy_warning_lists(tmp_path, warnings, summary):
    service = Service(Settings(tmp_path, 18767, 'test-only'))
    job = {'id': 'drc', 'state': 'finished', 'operation': 'schematic.drc',
           'document_id': 'sheet', 'progress': {'stage': 'DRC'},
           'client': {'id': 'test', 'name': 'Test'},
           'result': {'state': 'violations_found', 'warnings': warnings}}
    try:
        service.store.job('drc', job)
        before = service.store.db.execute('SELECT value FROM jobs WHERE id=?', ('drc',)).fetchone()[0]
        snapshot = state(service)
        assert snapshot['jobs'][0]['summary'] == summary
        assert snapshot['jobs'][0]['result_state'] == 'violations_found'
        assert snapshot['jobs'][0]['progress'] == {'stage': 'DRC'}
        assert snapshot['jobs'][0]['client_id'] == 'test'
        assert service.store.db.execute('SELECT value FROM jobs WHERE id=?', ('drc',)).fetchone()[0] == before
    finally:
        service.store.db.close()


@pytest.mark.parametrize('result_state', ['partial', 'needs_review', 'incomplete', 'verification_failed'])
def test_finished_execution_does_not_present_partial_business_as_completed(tmp_path, result_state):
    service = Service(Settings(tmp_path, 18767, 'test-only'))
    try:
        service.store.job('partial', {'id': 'partial', 'state': 'finished', 'operation': 'library.apply',
            'result': {'state': result_state, 'stage': 'saving_footprint', 'warnings': ['pending verification']}})
        row = state(service)['jobs'][0]
        assert row['execution_state'] == 'finished'
        assert row['business_state'] == result_state
        assert row['requires_attention'] is True
        assert '待' in row['summary']
        assert '已完成' not in row['summary'] and '检查结果已保存' not in row['summary']
    finally:
        service.store.db.close()

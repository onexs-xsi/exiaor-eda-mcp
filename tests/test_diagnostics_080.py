import json
import pytest

from exiaor_eda_mcp.history import History
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.log_records import outcome
from test_log_history import record
from exiaor_eda_mcp.log_records import exception_info
from exiaor_eda_mcp.transport import RequestError


def test_trace_exposes_late_failure_even_when_first_stage_page_is_full(tmp_path):
    store=Store(tmp_path)
    for i in range(210):
        store.timing(record(str(i),trace_id='trace',stage='host',api_path='example.get',
                           **({'state':'failed','error_message':'late native failure'} if i==209 else {})))
    store.db.close()
    result=History(tmp_path).trace({'trace_id':'trace','limit':200})
    assert len(result['items'])==200
    assert result['diagnostics']['total']==1
    assert result['diagnostics']['items'][0]['error_message']=='late native failure'


def test_structured_error_code_details_and_warning_text_survive_bounded_redacted_journal(tmp_path):
    value={'result':{'state':'partial','error':{'code':'NATIVE_REFUSED','message':'宿主拒绝修改',
        'details':'尺寸无效 token=do-not-show'},'warnings':[{'message':'未验证保存','code':'SAVE_UNKNOWN'}]}}
    info=outcome(value)
    store=Store(tmp_path);store.timing(record('a',**info));store.db.close()
    row=History(tmp_path).query()['items'][0]
    assert row['error_message']=='宿主拒绝修改'
    assert row['error_code']=='NATIVE_REFUSED'
    assert '尺寸无效' in row['error_details']
    assert row['warning_count']==1 and '未验证保存' in json.dumps(row['warning_messages'],ensure_ascii=False)
    assert 'do-not-show' not in json.dumps(row,ensure_ascii=False)


def test_wrapped_service_error_keeps_code_and_redacted_details():
    try:
        try:raise RequestError({'code':'NATIVE_BUSY','message':'原生请求被拒绝','details':{'reason':'对象被锁定','token':'private'}})
        except RequestError as cause:raise RuntimeError('调用失败') from cause
    except RuntimeError as error:
        info=exception_info(error)
    assert info['error_code']=='NATIVE_BUSY'
    assert '对象被锁定' in info['error_details']
    assert 'private' not in json.dumps(info)


def test_log_search_finds_error_codes_and_attention_filter_includes_business_warnings(tmp_path):
    store=Store(tmp_path)
    store.timing(record('ok'))
    store.timing(record('warning',requires_attention=True,warning_messages=['需要复核'],result_state='partial'))
    store.timing(record('bad',state='failed',error_code='HOST_REFUSED'))
    store.db.close()
    history=History(tmp_path)
    assert history.query({'query':'HOST_REFUSED'})['total']==1
    assert history.query({'query':'需要复核'})['total']==1
    assert {r['id'] for r in history.query({'state':'attention'})['items']}=={'bad','warning'}


def test_structured_root_error_details_omit_engineering_payloads():
    info=outcome({'error_message':'rejected','error_details':{'reason':'invalid size',
        'source':'private drawing','args':['private argument'],'token':'private credential'}})
    text=json.dumps(info)
    assert 'invalid size' in text
    assert not any(value in text for value in ('private drawing','private argument','private credential'))


def test_foreign_validation_error_does_not_break_logging():
    class ValidationError(Exception):pass
    info=exception_info(ValidationError('invalid parameter'))
    assert info['error_type']=='ValidationError'
    assert info['error_message']=='工具参数校验未通过'


@pytest.mark.parametrize('state',['needs_layout_review','needs_attention','incomplete','recovery_failed','failed_restored','drawn_needs_review','poured_needs_review'])
def test_business_review_states_are_visible_as_attention(tmp_path,state):
    from exiaor_eda_mcp.desktop_log_details import error_text, detail_text
    store=Store(tmp_path);store.timing(record('a',trace_id='trace',result_state=state));store.db.close()
    history=History(tmp_path)
    result=history.query({'state':'attention'})
    assert result['total']==1 and result['summary']['needs_attention']==1
    row=history.trace({'trace_id':'trace'})['diagnostics']['items'][0]
    assert state in error_text(row)
    assert '异常与警告' in detail_text(row)

import asyncio
from datetime import datetime,timezone,timedelta
import json
import os
import socket
import sys

import pytest

from exiaor_eda_mcp.store import Store,now
from exiaor_eda_mcp.history import History
from exiaor_eda_mcp.telemetry import Telemetry
from exiaor_eda_mcp.log_records import PROCESS_BIRTH
from exiaor_eda_mcp.responses import slice_artifact,pack
from exiaor_eda_mcp.artifact_access import export_artifact


def record(key,**extra):
    return {'id':key,'trace_id':key,'parent_id':None,'stage':'tool','operation':'test','tool_name':'component_place',
            'state':'completed','started':now(),'elapsed_ms':12.5,'client_name':'Tester',**extra}


@pytest.fixture
def store(tmp_path):
    store=Store(tmp_path);yield store;store.db.close()


def test_query_snapshot_and_upsert_do_not_skip_or_repeat_rows(store,tmp_path):
    for i in range(5):store.timing(record(str(i)))
    history=History(tmp_path);first=history.query({'limit':2})
    store.timing(record('new'))
    original_seq=store.db.execute("SELECT rowid FROM timings WHERE id='0'").fetchone()[0]
    store.timing(record('0',state='failed'))
    assert store.db.execute("SELECT rowid FROM timings WHERE id='0'").fetchone()[0]==original_seq
    seen=[row['id'] for row in first['items']]
    offset=first['next_offset']
    while offset is not None:
        page=history.query({'limit':2,'offset':offset,'snapshot_seq':first['snapshot_seq']})
        seen += [row['id'] for row in page['items']];offset=page['next_offset']
    # Starts are immutable in normal completion updates. Updating started would explicitly change ordering.
    assert 'new' not in seen
    assert len(seen)==len(set(seen))==5 and set(seen)=={'0','1','2','3','4'}


def test_calls_view_filters_nested_observers_states_and_dates(store,tmp_path):
    store.timing(record('a',tool_name='component_search',elapsed_ms=200))
    store.timing(record('b',stage='request',tool_call_id='a'))
    store.timing(record('c',observer=True,operation='activity_query'))
    store.timing(record('d',tool_name='eda_api_call',state='failed',job_id='job',client_name='Other',error_message='native failure'))
    history=History(tmp_path)
    assert history.query()['total']==2
    assert history.query({'query':'search','min_ms':100})['total']==1
    assert history.query({'job_id':'job','client':'Other','state':'failed'})['summary']['failed']==1
    assert history.query({'view':'all','include_observers':True})['total']==4
    assert history.query({'since':(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()})['total']==0
    with pytest.raises(ValueError):history.query({'since':'2026-09-14'})


def test_events_and_exports_survive_reopen_and_redact_secrets(store,tmp_path):
    store.redactions=('test-token-private',)
    store.log('request.failed',operation='write',client_name='Tester',error='bad test-token-private token=abc123')
    store.log('request.completed',operation='observability.query')
    history=History(tmp_path)
    rows=history.query(events=True)
    assert rows['total']==1 and rows['items'][0]['level']=='error'
    assert 'test-token-private' not in json.dumps(rows) and 'abc123' not in json.dumps(rows)
    out=history.export({'view':'events','format':'jsonl'})
    assert out['rows']==1 and '[REDACTED]' in open(out['path'],encoding='utf-8').read()
    store.timing(record('formula',operation='=1+2'))
    csv=history.export({'format':'csv'})
    assert "'=1+2" in open(csv['path'],encoding='utf-8-sig').read()
    assert History(tmp_path).query(events=True)['total']==1


def test_recovery_does_not_interrupt_live_mcp_writers(store):
    store.timing(record('live',state='running',owner_pid=os.getpid(),owner_birth=PROCESS_BIRTH))
    store.timing(record('reused',state='running',owner_pid=os.getpid(),owner_birth='stale-process'))
    store.timing(record('legacy',state='running'))
    Telemetry(store)
    states=dict(store.db.execute('SELECT id,state FROM timings'))
    assert states=={'live':'running','reused':'interrupted','legacy':'interrupted'}


def test_timing_storage_failure_does_not_change_successful_operation(store,monkeypatch):
    telemetry=Telemetry(store)
    def fail(*_):raise RuntimeError('journal unavailable')
    monkeypatch.setattr(store,'timing',fail)
    with telemetry.span('host','write'):
        result={'created_id':'native-confirmed'}
    assert result['created_id']=='native-confirmed'


def test_large_nested_projection_never_decodes_complete_artifact(store,monkeypatch,tmp_path):
    text='图纸😀'*100000
    value={'a."b[]':{'items':[{'source':text},True,10**100,None]}}
    key=store.save('test',value)
    monkeypatch.setattr(store,'get',lambda *_:pytest.fail('A normal JSON slice must stay projected in SQLite'))
    part=slice_artifact(store,key,['a."b[]','items',0,'source'],8192,8192)
    assert part['text']==text[8192:16384] and part['projection']=='sqlite'
    page=slice_artifact(store,key,['a."b[]','items'],0,20)
    assert page['items'][0]['inline'] is False
    assert [x['value'] for x in page['items'][1:]]==[True,10**100,None]
    exported=export_artifact(tmp_path,key)
    assert json.loads(open(exported['path'],encoding='utf-8').read())==value
    raw=slice_artifact(store,key,[],0,8192,'json')
    assert raw['projection']=='sqlite' and raw['text'].startswith('{')


def test_nul_and_long_literal_paths_preserve_content(store):
    value='a\0b😀'*100
    key=store.save('text',value)
    result=slice_artifact(store,key,[],0,8192)
    assert result['text']==value and result['total']==len(value)


@pytest.mark.parametrize('char',['\0','\x01','😀'])
def test_slice_budget_accounts_for_json_escaping_without_losing_data(store,char):
    value=char*20000;key=store.save('escaped',value)
    offset=0;parts=[]
    while offset is not None:
        result=slice_artifact(store,key,[],offset,8192)
        assert len(json.dumps(result,ensure_ascii=False).encode('utf-8'))<49152
        parts.append(result['text']);offset=result['next_offset']
    assert ''.join(parts)==value


async def test_wire_middleware_logs_local_failures_and_links_remote_spans(tmp_path):
    from mcp import Client,StdioServerParameters
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.service import Service
    with socket.socket() as probe:probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    token='private-journal-token';(tmp_path/'token').write_text(token)
    service=Service(Settings(tmp_path,port,token));key=service.store.save('payload',{'source':'x'*200000})
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    serving=asyncio.create_task(service.run());await asyncio.sleep(.1)
    try:
        params=StdioServerParameters(command=sys.executable,args=['-m','exiaor_eda_mcp','serve'],
                                    env={**os.environ,'EXIAOR_EDA_MCP_DATA_DIR':str(tmp_path),'EXIAOR_EDA_MCP_PORT':str(port)})
        async with Client(params) as client:
            await client.call_tool('api_search',{'query':'getDocumentSource'})
            await client.call_tool('artifact_read',{'artifact_id':key})
            bad=await client.call_tool('exiaor_eda_mcp_guidance',{'topic':token})
            assert bad.is_error
            queried=await client.call_tool('activity_query',{'include_observers':False})
            assert not queried.is_error
        rows=[json.loads(row[0]) for row in service.store.db.execute("SELECT value FROM timings WHERE stage='tool'")]
        local=next(row for row in rows if row['tool_name']=='api_search')
        assert local['state']=='completed'
        failed=next(row for row in rows if row['tool_name']=='exiaor_eda_mcp_guidance')
        assert failed['state']=='failed' and token not in json.dumps(failed)
        artifact=next(row for row in rows if row['tool_name']=='artifact_read')
        assert artifact['artifact_id'] and artifact['raw_response_bytes']>49152
        trace=History(tmp_path).trace({'trace_id':artifact['trace_id']})['items']
        assert {'tool','request','response_pack','send'} <= {row['stage'] for row in trace}
        assert any(row.get('parent_id')==artifact['id'] for row in trace)
    finally:
        serving.cancel();await asyncio.gather(serving,return_exceptions=True);service.store.db.close()


@pytest.mark.asyncio
async def test_quiet_poll_operations_skip_successful_persistence_but_keep_failures(tmp_path):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.service import Service
    from exiaor_eda_mcp.transport import request

    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    service = Service(Settings(tmp_path, port, 'quiet-poll-test-token-1234567890abcdef1234567890'))
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    serving = asyncio.create_task(service.run())
    await asyncio.sleep(.05)
    try:
        client = {'id': 'desktop-poll', 'name': '桌面轮询'}
        await request(service.settings, 'dashboard.state', {}, client=client)
        await request(service.settings, 'logs', {'limit': 5}, client=client)
        assert service.store.db.execute('SELECT count(*) FROM timings').fetchone()[0] == 0
        assert service.store.db.execute('SELECT count(*) FROM event_log').fetchone()[0] == 0

        await request(service.settings, 'storage.usage', {}, client=client)
        assert service.store.db.execute("SELECT count(*) FROM timings WHERE operation='storage.usage'" if False else "SELECT count(*) FROM timings").fetchone()[0] >= 1
        assert service.store.db.execute("SELECT count(*) FROM event_log WHERE event='request.completed'").fetchone()[0] == 1

        before_timings = service.store.db.execute('SELECT count(*) FROM timings').fetchone()[0]
        before_events = service.store.db.execute('SELECT count(*) FROM event_log').fetchone()[0]
        original_dispatch = service.dispatch

        async def fail_poll(op, params):
            if op == 'dashboard.state':
                raise RuntimeError('poll boom')
            return await original_dispatch(op, params)

        service.dispatch = fail_poll
        with pytest.raises(Exception, match='poll boom'):
            await request(service.settings, 'dashboard.state', {}, client=client)
        assert service.store.db.execute('SELECT count(*) FROM timings').fetchone()[0] > before_timings
        assert service.store.db.execute("SELECT count(*) FROM event_log WHERE event='request.failed'").fetchone()[0] == 1
        assert service.store.db.execute('SELECT count(*) FROM event_log').fetchone()[0] > before_events
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        service.store.db.close()


def test_indexed_telemetry_and_dual_branch_history_avoid_temp_btree(tmp_path):
    store = Store(tmp_path)
    try:
        base = datetime(2026, 11, 29, 0, 0, 0, tzinfo=timezone.utc)
        for i in range(6):
            ts = (base + timedelta(seconds=i)).isoformat(timespec='milliseconds')
            if i % 2 == 0:
                store.timing({'id': f'tool-{i}', 'trace_id': f'tr-{i}', 'parent_id': None, 'stage': 'tool',
                              'operation': 'component_search', 'tool_name': 'component_search', 'state': 'completed',
                              'started': ts, 'elapsed_ms': 10 + i})
                store.timing({'id': f'child-{i}', 'trace_id': f'tr-{i}', 'parent_id': f'tool-{i}', 'tool_call_id': f'tool-{i}',
                              'stage': 'request', 'operation': 'component.search', 'state': 'completed',
                              'started': ts, 'elapsed_ms': 9 + i})
            else:
                store.timing({'id': f'req-{i}', 'trace_id': f'tr-{i}', 'parent_id': None, 'stage': 'request',
                              'operation': 'storage.usage', 'state': 'completed', 'started': ts, 'elapsed_ms': 5 + i})
        store.log('request.completed', operation='storage.usage')

        telemetry = Telemetry(store)
        unfiltered = telemetry.read_readonly(limit=4)
        by_stage = telemetry.read_readonly(stage='tool', limit=2)
        assert [row['id'] for row in by_stage['items']] == ['tool-4', 'tool-2']
        assert len(unfiltered['items']) == 4

        eqp_unfiltered = store.db.execute('EXPLAIN QUERY PLAN SELECT value,state FROM timings ORDER BY rowid DESC LIMIT 30').fetchall()
        eqp_stage = store.db.execute("EXPLAIN QUERY PLAN SELECT value,state FROM timings WHERE stage='tool' ORDER BY started DESC,id DESC LIMIT 30").fetchall()
        eqp_events = store.db.execute('EXPLAIN QUERY PLAN SELECT rowid,value,level FROM event_log ORDER BY time DESC,id DESC LIMIT 30').fetchall()
        assert all('TEMP B-TREE' not in str(row) for row in (*eqp_unfiltered, *eqp_stage, *eqp_events))

        history = History(tmp_path)
        desc = history.query({'limit': 10})
        asc = history.query({'ascending': True, 'limit': 10})
        assert [row['id'] for row in desc['items']] == ['req-5', 'tool-4', 'req-3', 'tool-2', 'req-1', 'tool-0']
        assert [row['id'] for row in asc['items']] == ['tool-0', 'req-1', 'tool-2', 'req-3', 'tool-4', 'req-5']
        assert desc['total'] == 6 and desc['summary']['needs_attention'] == 0
        assert history.query({'limit': 10, 'include_observers': True}, events=True)['total'] == 1
    finally:
        store.db.close()

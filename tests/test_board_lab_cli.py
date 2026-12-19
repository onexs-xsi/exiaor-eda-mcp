"""Board Lab contracts on fake windows, with real dispatch and storage."""
import asyncio
import json
import io
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import mcp_server, tool_stream
from exiaor_eda_mcp.board_lab.mirror import _measure
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service
from test_board_lab_service import Host, API, export, file_value

TARGET = dict(session='session', project_id='project', document_id='board')
GROUPS = 'pcb_Drc.getAllEqualLengthNetGroups'
NETLIST = 'pcb_ManufactureData.getNetlistFile'


@pytest.fixture
def lab(tmp_path):
    save_flags(tmp_path, {'board_lab': True})
    service = Service(Settings(tmp_path, 18767, 'offline'))
    host = Host(service)
    host.service.extensions['session']['transport'] = 'official-cli'
    yield service, host
    service.store.db.close()


async def capture(s):
    submitted = await s.dispatch('board_lab.submit', dict(TARGET))
    await asyncio.wait_for(s.jobs.tasks[submitted['job_id']], 5)
    return s.jobs.status(submitted['job_id'])


@pytest.mark.parametrize('path,section', [(GROUPS, 'groups'), (NETLIST, 'netlist'),
                                          ('api.read_batch', 'geometry')])
async def test_incomplete_capture_is_browsable_but_visible(lab, path, section):
    s, host = lab

    async def missing(sid, action, p, **kwargs):
        if p.get('path', action) == path:
            raise TimeoutError()
        return await host.call(sid, action, p, **kwargs)

    s.call = missing
    job = await capture(s)
    assert job['execution_state'] == 'finished'
    assert job['result_state'] == 'needs_review' and job['requires_attention']
    result = job['result']
    header = s.board_lab.header(result['mirror_id'])
    assert header['feature_count'] and path in header['unavailable_reads']
    health = header['capture_health']
    assert health['sections'][section]['state'] == 'missing'
    assert bool(health['write_blockers']) == (section == 'geometry')
    assert result['can_continue'] is False
    if section == 'groups':
        with pytest.raises(ValueError, match='等长组'):
            await s.board_lab.edit('route', dict(mirror_id=result['mirror_id'], action='match_length', group='DDR'))


async def test_empty_and_verified_alternates(lab):
    s, host = lab

    async def fallback(sid, action, p, **kwargs):
        path = p.get('path')
        if path in (GROUPS, API):
            return None
        if path == NETLIST:
            return file_value(dict(projectId='project', equalLengthNetGroup={}))
        if path and path.endswith('ForJRouter'):
            return file_value(export())
        return await host.call(sid, action, p, **kwargs)

    s.call = fallback
    job = await capture(s)
    assert job['result_state'] == 'completed'
    health = job['result']['capture_health']
    assert all(health['sections'][key]['state'] == 'alternate' for key in ('groups','rules'))
    assert not health['write_blockers']


async def test_partial_geometry_counts_and_scope():
    batches, issues, audit = [], [], {}

    async def call(sid, action, p):
        batches.append(len(p['calls']))
        if len(batches) == 2:
            raise TimeoutError()
        return {'results': [dict(ok=True, result=dict(minX=0, minY=0, maxX=1, maxY=1)) for _ in p['calls']]}

    s = SimpleNamespace(call=call, jobs=SimpleNamespace(checkpoint=lambda *_: None))
    records = [dict(id='v'+str(i), type='VIA') for i in range(130)]
    await _measure(s, TARGET, None, records, issues, audit)
    assert batches == [64,64] and audit['confirmed'] == 64
    assert len(audit['missing']) == 64 and audit['missing'][0]['id'] == 'v64'
    assert [r['id'] for r in audit['not_attempted']] == ['v128', 'v129']


@pytest.mark.parametrize('state,expected', [('manual_lock',1), ('rejected',1), ('failed',1),
    ('written_needs_review',3), ('needs_review',3), ('awaiting_approval',3), ('verified',0)])
async def test_strict_pipe_never_advances_on_nonacceptance(lab,tmp_path,monkeypatch,state,expected):
    s, host = lab
    s.workbench_registry.workbenches['wb'] = dict(pid=-1, collab_mode='manual_lock',revision=1)

    async def request(settings,op,data=None,**kw):
        return await s.dispatch(op,data or {})

    server = mcp_server.create_server(s.settings, request_handler=request)
    monkeypatch.setattr(tool_stream,'registry',lambda *_:server)
    if state == 'manual_lock':
        first = dict(tool='board_lab_mirror', arguments=dict(**TARGET,workbench_id='wb'))
    else:
        s.board_lab.writeback.save('test', dict(plan_id='test',state=state))
        first = dict(tool='board_lab_writeback',arguments=dict(action='status',plan_id='test'))
    path = tmp_path / 'input.jsonl'
    path.write_text(json.dumps(dict(id='one', **first))+'\n'+json.dumps(dict(id='two', tool='board_lab_library')))
    out = io.StringIO()
    args = SimpleNamespace(input=str(path), wait=0, progress=False, strict=True)
    code = await tool_stream.stream(s.settings, {}, args, out, {})
    rows = [json.loads(row) for row in out.getvalue().splitlines()]
    assert code == expected and len(rows) == (1 if expected else 2)
    assert rows[0]['result']['can_continue'] is (not expected)
    assert not host.reads


class SyntheticEditor:
    """Only the final CLI invocation is replaced, so all guards and journals run."""
    def __init__(self, s, host):
        self.s = s
        self.host = host
        self.steps = []
        self.fail_on = None
        self.delay = None
        self.stale_tab = False
        self.request = None
        self.source = host.capture['source']
        del s.call
        s.cli_host.call = self.call
        s.workbench_registry.workbenches['wb'] = dict(workbench_id='wb',pid=0,collab_mode='free',revision=1)
        s.workbench_registry._schedule_broadcast = lambda *a, **kw: None

    async def call(self, sid, peer, request, timeout, project):
        action = request['action']
        p = request['parameters']
        key = request['id']
        path = p.get('path', action)
        assert 'activate' not in path and 'openDocument' not in path
        self.steps.append(path)
        if path == 'pcb_Document.getRatlines' and 'cursor' not in p['args'][0]:
            self.host.reads[path] = 0
        if path == 'sys_Environment.getEditorCurrentVersion':
            value = '4.1.128'
        elif path == 'pcb_Drc.check':
            value = [dict(name='Clearance',count=0,list=[])]
        elif path == 'pcb_PrimitiveLine.create':
            net,layer,x,y,ex,ey,w = p['args']
            uid = 'new' + str(self.steps.count(path))
            header = dict(type='LINE', id=uid, ticket=len(self.host.capture['source'].splitlines()))
            row = dict(netName=net,layerId=layer,startX=x,startY=y,endX=ex,endY=ey,width=w)
            self.host.capture['source'] += '\n'+json.dumps(header)+'||'+json.dumps(row)+'|'
            value = {'PrimitiveId':uid}
        elif path == 'pcb_Document.save':
            value = True
        elif path == 'sys_FileManager.setDocumentSource':
            self.host.capture['source'] = p['args'][0]
            value = True
        else:
            value = await self.host.call(sid, action, p)
            if path == 'documents.list' and self.stale_tab:
                value['tabs'][0]['tab_id'] = 'closed'
        response = dict(id=key, receipt_id='reply-'+key, instance_id=peer['instance_id'],ok=True,result=value)
        if path in ('pcb_Drc.check','pcb_PrimitiveLine.create','pcb_Document.save','sys_FileManager.setDocumentSource'):
            assert p['expected_tab_id'] == 'tab' and p['expected_document_type'] == 3
            assert self.s.host_receipts.get(key)['native_phase']
        if self.fail_on == (path, self.steps.count(path)):
            self.request = response
            raise TimeoutError('simulated late response')
        assert self.s.host_receipts.accept(sid, peer, response)
        return value

    async def prepare(self, *, expect_blocked=False):
        from dataclasses import replace
        from test_board_lab_m3 import line
        from exiaor_eda_mcp.board_lab.mirror import read_mirror
        from exiaor_eda_mcp.board_lab.history import CANDIDATE_KIND
        s = self.s
        job = await capture(s)
        assert job['result_state'] == ('needs_review' if expect_blocked else 'completed'), job.get('error') or job['result']
        mid = job['result']['mirror_id']
        raw = s.store.get(mid)
        base = read_mirror(raw)
        traces = tuple(line(f'test{i}', 'SIGNAL', (-1,y),(1,y),width=.16) for i,y in enumerate((-.45,.45)))
        candidate = replace(base,features=(*base.features,*traces))
        data = s.board_lab._candidate_payload(candidate, raw, mid, mid, 'route', {}, {})
        bid = s.store.save_serialized(CANDIDATE_KIND,data)
        plan = await s.dispatch('board_lab.writeback.plan',dict(mirror_id=mid,branch_id=bid))
        if expect_blocked:
            assert not plan['ready'] and not plan['can_continue']
            return plan
        assert plan['ready'], plan['blockers']
        self.args = dict(**TARGET,mirror_id=mid,branch_id=bid,workbench_id='wb',plan_id=plan['plan_id'])
        return await s.dispatch('board_lab.writeback.submit',self.args)

    async def approve(self, proposal):
        wid = 'wb'
        await self.s.workbench_registry.decide_proposal(proposal['proposal_id'],'approved',source_window=wid)
        result = self.s.board_lab.writeback.status(proposal)
        if result.get('job_id'):
            await asyncio.wait_for(self.s.jobs.tasks[result['job_id']], 8)
        return self.s.board_lab.writeback.status(proposal)


@pytest.mark.parametrize('change', ['instance', 'read_only', 'tab', 'closed', 'source'])
async def test_approved_changes_never_open_or_write_another_target(lab,change):
    editor = SyntheticEditor(*lab)
    record = await editor.prepare()
    peer = editor.s.extensions['session']
    if change == 'instance':
        peer['instance_id'] = 'replaced'
    if change == 'read_only':
        peer['document_read_only'] = True
    if change == 'tab':
        peer['document']['tab_id'] = 'other'
    if change == 'closed':
        editor.stale_tab = True
    if change == 'source':
        editor.host.capture['source'] = editor.source.replace('SIGNAL','OTHER')
    r = await editor.approve(record)
    assert r['state'] == 'invalidated', r.get('error')
    assert editor.s.store.workbench_proposal(record['proposal_id'])['state'] == 'invalidated'
    assert 'job_id' not in r
    assert 'pcb_Drc.check' not in editor.steps and 'pcb_PrimitiveLine.create' not in editor.steps


async def test_receipt_ids_and_separately_reviewed_restore(lab):
    editor = SyntheticEditor(*lab)
    s = editor.s
    proposal = await editor.prepare()
    with pytest.raises(ValueError, match='工作台'):
        await s.workbench_registry.decide_proposal(proposal['proposal_id'],'approved',source_window='other')
    r = await editor.approve(proposal)
    assert r['state'] == 'verified', r.get('error')
    assert r['can_continue'] and r['editor_readback_verified'] and not r['persistence_verified']
    assert set(r['requests']) == {'save','drc_before','drc_after'}
    assert r['save_confirmed'] and r['operation_counts']['confirmed'] == 2
    proof = s.store.get(r['artifact_id'])
    for i, entry in enumerate(proof['applied']):
        request = s.host_receipts.get(entry['request_id'])
        assert request['plan_id'] == r['plan_id'] and request['operation_index'] == i
    recovery = await s.dispatch('board_lab.writeback.recovery', editor.args)
    assert recovery['restore_delta']['removed_or_modified'] == 2
    assert 'sys_FileManager.setDocumentSource' not in editor.steps
    result = await editor.approve(recovery)
    assert result['state'] == 'restored',result.get('error')
    assert result['before_restore_backup'] and result['after_fingerprint'] == r['source_fingerprint']
    assert result['editor_readback_verified'] and not result['persistence_verified']
    assert editor.host.capture['source'] == s.store.get(r['backup_id'])['source']


@pytest.mark.parametrize('path,n,confirmed', [('pcb_PrimitiveLine.create',2,1), ('pcb_Document.save',1,2),
                                              ('pcb_Drc.check',1,0),('pcb_Drc.check',2,2)])
async def test_timeout_stops_and_late_response_never_replays(lab,path,n,confirmed):
    editor = SyntheticEditor(*lab)
    s = editor.s
    proposal = await editor.prepare()
    editor.fail_on = (path,n)
    r = await editor.approve(proposal)
    assert r['state'] == 'needs_review', r.get('error')
    assert r['operation_counts']['confirmed'] == confirmed
    assert r['operation_counts']['unconfirmed'] == int(path.endswith('.create'))
    assert r['pending']['request_id'] == editor.request['id']
    assert s.host_receipts.accept('session',s.extensions['session'],editor.request)
    after = await s.dispatch('board_lab.writeback.status',editor.args)
    if path == 'pcb_Drc.check':
        field = 'native_before' if n == 1 else 'native_drc'
        assert after[field]['late_receipt']['state'] == 'recovered', after
        assert after['state'] == ('verified' if n == 2 else 'failed')
        assert not s.store.host_blocks()
    else:
        assert after['state'] == 'needs_review' and s.store.host_blocks()
        assert after['operation_counts']['receipt_state'] == 'returned'
    assert editor.steps.count(path) == n
    assert editor.steps.count('pcb_PrimitiveLine.create') == (0 if path == 'pcb_Drc.check' and n == 1 else 2)


async def test_invalid_native_bounds_are_not_confirmed(lab):
    s, host = lab

    async def empty(sid, action, p, **kw):
        if action == 'api.read_batch':
            return dict(results=[dict(ok=True, result=None) for _ in p['calls']])
        return await host.call(sid,action,p,**kw)

    s.call = empty
    job = await capture(s)
    mid = job['result']['mirror_id']
    scope = s.board_lab.header(mid)['measurement_scope']
    assert scope['confirmed'] == 0 and scope['missing'] == [dict(id='outline', field='bounds')]
    assert job['result']['capture_health']['write_blockers']
    assert not (await s.dispatch('board_lab.score', dict(mirror_id=mid)))['can_continue']
    assert not (await s.dispatch('board_lab.experiment.view', dict(mirror_id=mid)))['can_continue']


@pytest.mark.parametrize('result,code', [(dict(ready=False),3), (dict(state='paused'),3),
    (dict(result={'state':'failed'}),1), (dict(state='queued'),3), (dict(observation='timeout'),4)])
def test_strict_distinguishes_incomplete_or_failed_results(result,code):
    from exiaor_eda_mcp.tool_invocation import exit_code
    assert exit_code(result, strict=True) == code


async def test_departure_and_return_invalidates_approval(lab):
    from exiaor_eda_mcp.cli_host import _observe_focus
    editor = SyntheticEditor(*lab)
    peer = editor.s.extensions['session']
    original = peer['document']
    _observe_focus(peer, original)
    record = await editor.prepare()
    other = dict(original, tab_id='another')
    _observe_focus(peer, other)
    peer['document'] = other
    _observe_focus(peer, original)
    peer['document'] = original
    r = await editor.approve(record)
    assert r['state'] == 'invalidated' and 'pcb_Drc.check' not in editor.steps


async def test_focus_loss_after_first_change_does_not_dispatch_second(lab):
    editor = SyntheticEditor(*lab)
    record = await editor.prepare()

    async def change_focus(sid,peer,request,timeout,project):
        reply = await editor.call(sid,peer,request,timeout,project)
        if request['parameters'].get('path') == 'pcb_PrimitiveLine.create':
            peer['document']['tab_id'] = 'new'
        return reply

    editor.s.cli_host.call = change_focus
    r = await editor.approve(record)
    assert r['state'] == 'needs_review' and r['operation_counts'] == dict(confirmed=1, unconfirmed=0, not_dispatched=1)
    assert editor.steps.count('pcb_PrimitiveLine.create') == 1 and 'pcb_Document.save' not in editor.steps


async def test_interrupted_journal_never_resubmits(lab):
    editor = SyntheticEditor(*lab)
    s = editor.s
    record = await editor.prepare()
    editor.fail_on = ('pcb_PrimitiveLine.create', 2)
    r = await editor.approve(record)
    lab = s.board_lab.writeback
    key = r['plan_id']
    saved = lab.record(key)
    saved['state'] = 'writing'
    lab.save(key,saved)
    s.store.job(r['job_id'], dict(s.store.job(r['job_id']),state='interrupted'))
    for op in ('status', 'submit'):
        current = await s.dispatch('board_lab.writeback.'+op,editor.args)
        assert current['state'] == 'needs_review'
        assert current['operation_counts']['unconfirmed'] == 1 and not current['can_continue']
    assert lab.record(key)['state'] == 'needs_review'
    assert editor.steps.count('pcb_PrimitiveLine.create') == 2
    assert 'pcb_Document.save' not in editor.steps


@pytest.mark.parametrize('mismatch', ['source', 'request'])
async def test_late_check_of_different_snapshot_cannot_pass(lab,mismatch):
    editor = SyntheticEditor(*lab)
    s = editor.s
    proposal = await editor.prepare()
    editor.fail_on = ('pcb_Drc.check',2)
    r = await editor.approve(proposal)
    assert s.host_receipts.accept('session',s.extensions['session'],editor.request)
    if mismatch == 'source':
        editor.host.capture['source'] = editor.source
    else:
        w = s.board_lab.writeback
        entry = w.record(r['plan_id'])
        entry['pending']['request_id'] = entry['requests']['drc_before']
        w.save(r['plan_id'],entry)
    after = await s.dispatch('board_lab.writeback.status', editor.args)
    assert not after['can_continue'] and editor.steps.count('pcb_Drc.check') == 2
    if mismatch == 'source':
        assert after['native_drc']['late_receipt']['state'] == 'source_changed'
    else:
        assert s.store.host_blocks() and after['state'] == 'needs_review'


async def test_reject_during_approval_preflight_cannot_restart_the_job(lab):
    editor = SyntheticEditor(*lab)
    proposal = await editor.prepare()
    registry = editor.s.workbench_registry
    decide = registry.decide_proposal
    pid = proposal['proposal_id']
    async def reject(sid,peer,request,timeout,project):
        if request['action'] == 'documents.list':
            await decide(pid, 'rejected',source_window='wb')
        return await editor.call(sid,peer,request,timeout,project)
    editor.s.cli_host.call = reject
    r = await decide(pid,'approved',source_window='wb')
    assert r['state'] == 'rejected'
    assert editor.s.board_lab.writeback.status(proposal)['state'] == 'rejected'
    assert 'pcb_Drc.check' not in editor.steps


@pytest.mark.parametrize('state', ['failed','rejected','awaiting_approval','needs_review'])
def test_non_strict_query_reports_success_and_preserves_result(state):
    from exiaor_eda_mcp.tool_invocation import exit_code
    row = dict(state=state,can_continue=False,requires_attention=True)
    assert exit_code(row,tool='board_lab_writeback',arguments=dict(action='status')) == 0
    assert exit_code(row,tool='board_lab_writeback',arguments=dict(action='status'),strict=True) != 0
    assert row['state'] == state


@pytest.mark.parametrize('path', ['pcb_Drc.getCurrentRuleConfiguration','api.read_batch'])
async def test_missing_rules_and_geometry_block_real_candidate_plan(lab,path):
    editor = SyntheticEditor(*lab)
    async def invalid(sid,peer,request,timeout,project):
        if request['parameters'].get('path',request['action']) == path:
            return {}
        return await editor.call(sid,peer,request,timeout,project)
    editor.s.cli_host.call = invalid
    plan = await editor.prepare(expect_blocked=True)
    assert plan['blockers'] and plan['state'] == 'blocked'
    assert 'pcb_Drc.check' not in editor.steps and 'pcb_PrimitiveLine.create' not in editor.steps

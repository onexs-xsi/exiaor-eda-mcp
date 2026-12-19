"""Offline reproducibility, paging and privacy checks on synthetic boards."""
import asyncio
from dataclasses import replace
import json
from zipfile import ZipFile

import pytest

from exiaor_eda_mcp.board_lab.assessment import LABELS as SECTIONS
from exiaor_eda_mcp.board_lab.history import CANDIDATE_KIND
from exiaor_eda_mcp.board_lab.review import compare_runs
from exiaor_eda_mcp.board_lab.review_export import ReviewPages, package, redacted, write_archive
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_board_export import Preview, snapshot
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service
from test_board_lab_m3 import board, line
from test_board_lab_iterations import two_pads, _finish
from test_board_lab_cli import lab, capture
from test_board_workspace import page


@pytest.fixture
def svc(tmp_path):
    save_flags(tmp_path,{'board_lab':True})
    client=Service(Settings(tmp_path,18767,'fixture'))
    yield client
    client.store.db.close()


def mirror(svc,board):
    evidence=dict(capture_health=dict(sections={k:dict(state='verified',label=v,detail='测试') for k,v in SECTIONS.items()},
                       warnings=[],requires_attention=False,write_blockers=[]),
                  capture_adapter_sha256='1'*64,
                  measurement_scope=dict(total=2,confirmed=2,missing=[],not_attempted=[]))
    return svc.store.save_serialized('board-lab-mirror',BoardLabService.serialize(board,evidence=evidence))


async def test_capture_records_actual_adapter(lab):
    svc,_=lab
    svc.cli_host.adapter_sha256='a'*64
    result=(await capture(svc))['result']
    h=svc.board_lab.header(result['mirror_id'])
    assert h['capture_adapter_sha256']=='a'*64


async def test_repeated_input_failure_location_and_zero_writes(svc,two_pads):
    mid=mirror(svc,two_pads)
    config=dict(roles={'copper:0':'signal','copper:1':'reserved'},iterations=2,seconds=2,allow_vias=False)
    left=await _finish(svc,mid,config)
    right=await _finish(svc,mid,config)
    compare=await svc.dispatch('board_lab.experiment.compare',dict(mirror_id=mid,base_run_id=left['id'],run_id=right['id']))
    assert compare['comparable'] and not compare['differences']
    failure=compare['current']['network_failures'][0]
    assert failure['net']=='SIGNAL' and failure['reason']=='pad_layer_disabled'
    assert failure['pad_ids']==['a','b'] and failure['at_mm']==[-1,0] and failure['end_mm']==[1,0]
    assert failure['parameter']=='roles' and failure['layers']==['copper:1']
    assert left['parameters']['evidence']['randomness']==dict(used=False,parameters={})
    assert left['result']['eda_writes']==right['result']['eda_writes']==0
    assert not svc.extensions and not svc.active_operations


@pytest.mark.parametrize('field,label',[('rule_source','规则来源'),('rule_digest','规则摘要'),
    ('coverage','采集覆盖'),('adapter_sha256','适配器摘要'),('randomness','随机参数'),
    ('legacy','历史运行'),('missing','证据不全'),('paused','完整结束'),('profile','布线参数')])
async def test_incomparable_has_no_speed(svc,two_pads,field,label,monkeypatch):
    mid=mirror(svc,two_pads)
    a=await _finish(svc,mid,dict(iterations=1))
    b=await _finish(svc,mid,dict(iterations=1))
    experiments=svc.module_state['routing_experiments']
    record=svc.store.job(b['id'])
    get=svc.store.get
    def read(key,*args,**kw):
        data=get(key,*args,**kw)
        if key!=record['input_artifact_id']:return data
        p=data['parameters']
        if field=='legacy':p.pop('evidence')
        elif field=='profile':p['profile']['seconds']+=1
        elif field=='missing':p['evidence']['missing']=['证据不全']
        elif field!='paused':p['evidence'][field]='changed'
        return data
    monkeypatch.setattr(svc.store,'get',read)
    if field=='paused':
        record['result']['state']='paused'
        known=experiments._run_record
        monkeypatch.setattr(experiments,'_run_record',lambda m,k:record if k==b['id'] else known(m,k))
    result=compare_runs(experiments,dict(mirror_id=mid,base_run_id=a['id'],run_id=b['id']))
    assert not result['comparable'] and result['speed_ratio'] is None
    assert label in ' '.join(result['differences'])


async def test_resume_keeps_original_proof_and_metrics(svc,two_pads):
    mid=mirror(svc,two_pads)
    first=await svc.dispatch('board_lab.experiment.start',dict(mirror_id=mid,profile=dict(iterations=3),_client=dict(id='owner',name='test')))
    scope=dict(mirror_id=mid,run_id=first['job_id'],_client=dict(id='owner',name='test'))
    await svc.dispatch('board_lab.experiment.pause',scope)
    await asyncio.wait_for(svc.jobs.tasks[scope['run_id']],15)
    paused=(await svc.dispatch('board_lab.experiment.view',scope))['run']
    assert paused['result']['state']=='paused'
    await svc.dispatch('board_lab.experiment.configure',dict(mirror_id=mid,profile=dict(iterations=5)))
    second=await svc.dispatch('board_lab.experiment.resume',scope)
    await asyncio.wait_for(svc.jobs.tasks[second['job_id']],15)
    resumed=(await svc.dispatch('board_lab.experiment.view',dict(mirror_id=mid,run_id=second['job_id'])))['run']
    assert resumed['result']['state']=='completed',resumed
    assert resumed['parameters']['evidence']==paused['parameters']['evidence']
    assert resumed['parameters']['profile']==paused['parameters']['profile']
    assert resumed['result']['baseline']==paused['result']['baseline']
    assert [r['round'] for r in resumed['rounds']]==[2,3]
    assert paused['result']['eda_writes']==resumed['result']['eda_writes']==0


def version(svc,board,count=163):
    mid=mirror(svc,board)
    additions=tuple(line(f'sensitive-{i}','SIGNAL',(-.9,-.4+i*.004),(.9,-.4+i*.004),width=.001) for i in range(count))
    newer=replace(board,features=(*board.features,*additions))
    raw=svc.store.get(mid)
    bid=svc.store.save_serialized(CANDIDATE_KIND,
        svc.board_lab._candidate_payload(newer,raw,mid,mid,'route',{},{}))
    return dict(mirror_id=mid,branch_id=bid,base_mirror_id=mid,base_branch_id=None)


async def collect(svc,scope):
    pages=ReviewPages(scope,svc.board_lab.header(scope['mirror_id'])['source_fingerprint'])
    sent=[]
    while req:=pages.request():
        sent.append((req['section'],req['offset']))
        pages.accept(await svc.dispatch('board_lab.review_page',req))
    return pages,sent


def load_view(page,svc,scope,qapp):
    page.update_context(True,[])
    h=svc.board_lab.header(scope['mirror_id'],scope['branch_id'])
    page.set_snapshot(h,svc.store.get(scope['branch_id'])['features'])
    for _ in range(15):qapp.processEvents()
    assert page.canvas.loaded
    assert snapshot(page.studio)['scope']==scope
    return page.studio


async def test_real_multipage_snapshot_and_complete_export(page,svc,board,qapp,tmp_path):
    scope=version(svc,board)
    s=load_view(page,svc,scope,qapp)
    s.issues('drc')
    first=await svc.dispatch('board_lab.drc',dict(scope,limit=150))
    s.present_issues(first,dict(generation=s.issue_generation,issue_mode='drc'))
    assert len(s.issue_rows)==150 and s.issue_total>150
    notes=await svc.dispatch('board_lab.map_notes',dict(scope,action='add',layer='copper:0',at_mm=[0,0],text='private-comment'))
    s.ext.present_notes(notes,dict(generation=s.ext.note_generation))
    view=snapshot(s)
    snap=package(view)
    pages,requests=await collect(svc,scope)
    full=package(view,pages)
    assert ('drc',100) in requests and ('diff',100) in requests and ('drc_changes',100) in requests
    assert snap['counts']['drc']==dict(loaded=150,total=first['total'],exported=150)
    assert not snap['complete'] and snap['counts']['diff']['total'] is None
    assert full['complete'] and full['counts']['diff']['exported']==163
    assert full['counts']['drc']['exported']==first['total']
    assert all(k['total']==k['exported'] for k in full['counts'].values())
    assert full['rule_summary']['digest'] and full['items']['notes'][0]['text']=='private-comment'
    assert len(s.issue_rows)==150
    for name,data in [('snapshot',snap),('full',full),('shared',redacted(full))]:
        path=tmp_path/(name+'.zip')
        write_archive(path,data,b'private-image',lambda:True)
        with ZipFile(path) as z:
            payload=z.read('review.json').decode()
            assert json.loads(payload)['mode']==data['mode']
            if name=='shared':
                assert z.namelist()==['review.json']
                assert all(secret not in payload for secret in ['private-comment','sensitive-',scope['mirror_id'],
                        scope['branch_id'],'SIGNAL','project_id','document_id','source_fingerprint'])
            else:
                assert z.read('viewport.png')==b'private-image'
                assert 'private-comment' in payload and data['board']['project_id'] in payload


@pytest.mark.parametrize('failure',['gap','bad_total','missing_offset','duplicate','next','wrong_branch','source',
                                    'wrong_kind','empty','cancelled','premature','missing_next','non_row'])
def test_partial_or_mismatched_pages_never_finalize(failure):
    scope=dict(mirror_id='m',branch_id='b',base_mirror_id='m',base_branch_id=None)
    pages=ReviewPages(scope,'fingerprint')
    data=dict(section='drc',scope=scope,source='fingerprint',total=110,offset=0,items=[dict(i=i) for i in range(100)],
              next_offset=100)
    pages.accept(data)
    last=dict(data,items=[dict(i=i) for i in range(100,110)],offset=100,next_offset=None)
    if failure=='gap':last['offset']=101
    if failure=='bad_total':last['total']=109
    if failure=='missing_offset':last.pop('offset')
    if failure=='duplicate':last=data
    if failure=='next':last['next_offset']=110
    if failure=='wrong_branch':last['scope']=dict(scope,branch_id='other')
    if failure=='source':last['source']='other'
    if failure=='wrong_kind':last['section']='fab'
    if failure=='empty':last['items']=[]
    if failure=='cancelled':pages.cancelled=True
    if failure=='premature':last['items'].pop()
    if failure=='missing_next':last.pop('next_offset')
    if failure=='non_row':last['items'][1]=None
    with pytest.raises(ValueError):pages.accept(last)
    with pytest.raises(ValueError):pages.finish()


async def test_note_changes_during_paging_block_completion(svc,board):
    scope=version(svc,board,1)
    for i in range(103):
        await svc.dispatch('board_lab.map_notes',dict(scope,action='add',layer='copper:0',at_mm=[0,0],text=str(i)))
    pages=ReviewPages(scope,svc.board_lab.header(scope['mirror_id'])['source_fingerprint'])
    while pages.section!='notes':
        pages.accept(await svc.dispatch('board_lab.review_page',pages.request()))
    first=await svc.dispatch('board_lab.review_page',pages.request())
    pages.accept(first)
    await svc.dispatch('board_lab.map_notes',dict(scope,action='remove',note_id=first['items'][0]['id']))
    await svc.dispatch('board_lab.map_notes',dict(scope,action='add',layer='copper:0',at_mm=[0,0],text='changed'))
    with pytest.raises(ValueError,match='发生变化'):
        pages.accept(await svc.dispatch('board_lab.review_page',pages.request()))
    with pytest.raises(ValueError):pages.finish()


@pytest.mark.parametrize('action',['cancel','switch','offline','error','new_export','base'])
def test_dialog_cancellation_and_late_page(page,svc,board,qapp,action,monkeypatch):
    scope=version(svc,board,1)
    s=load_view(page,svc,scope,qapp)
    calls=[]
    page.request.connect(lambda op,p:calls.append((op,page.tag_request(op,p))))
    saved=[]
    monkeypatch.setattr(s.exporter,'save',saved.append)
    s.exporter.start(True)
    op,args=calls[-1]
    token=s.exporter.token
    assert op=='board_lab.review_page' and args['offset']==0
    if action=='cancel':s.exporter.progress.canceled.emit()
    if action=='switch':page._open('changed')
    if action=='offline':page.update_context(False,[])
    if action=='error':page.fail('未能读取',op,args)
    if action=='new_export':s.exporter.start(True)
    if action=='base':
        monkeypatch.setattr(s,'comparison_scope',lambda:('different',None))
    page.accept(op,dict(section='drc',scope=scope,source=page._header['source_fingerprint'],
                        total=0,offset=0,items=[],next_offset=None),args)
    qapp.processEvents()
    assert not saved and token!=s.exporter.token
    if action=='new_export':assert s.exporter.pages.section=='drc'
    else:assert s.exporter.token is None
    s.exporter.cancel()


@pytest.mark.parametrize('sharing',[False,True])
async def test_preview_and_save_actual_desktop_package(page,svc,board,qapp,monkeypatch,tmp_path,sharing):
    from exiaor_eda_mcp import desktop_board_export as export
    scope=version(svc,board,107)
    s=load_view(page,svc,scope,qapp)
    out=tmp_path/'review.zip'
    monkeypatch.setattr(export.QFileDialog,'getSaveFileName',lambda *_:(str(out),''))
    def approve(dialog):
        dialog.show()
        assert not dialog.picture.isHidden() and 'project' in dialog.summary.text()
        dialog.share.setChecked(sharing)
        if sharing:
            assert dialog.picture.isHidden() and 'project' not in dialog.summary.text()
            assert 'version-1' in dialog.summary.text()
        dialog.hide()
        return True
    monkeypatch.setattr(Preview,'exec',approve)
    queue=[]
    page.request.connect(lambda op,p:queue.append((op,page.tag_request(op,p))) if op=='board_lab.review_page' else None)
    s.exporter.start(True)
    for _ in range(40):
        qapp.processEvents()
        if not queue:break
        op,p=queue.pop()
        page.accept(op,await svc.dispatch(op,p),p)
    assert not s.exporter.token and out.is_file(),page.feedback.text()
    with ZipFile(out) as archive:
        report=json.loads(archive.read('review.json'))
        assert report['complete'] and report['counts']['diff']['exported']==107
        assert report['privacy']['redacted']==sharing
        if sharing:assert archive.namelist()==['review.json']
        else:assert archive.read('viewport.png').startswith(b'\x89PNG')
    page.update_context(False,[])
    s.exporter.start(True)
    assert '本地后台' in page.feedback.text() and not s.exporter.token
    s.exporter.start(False)
    with ZipFile(out) as archive:
        report=json.loads(archive.read('review.json'))
        assert not report['complete'] and report['mode']=='snapshot'


def test_atomic_export_preserves_existing_file_when_invalidated(tmp_path,page,svc,board,qapp):
    scope=version(svc,board,1)
    s=load_view(page,svc,scope,qapp)
    data=package(snapshot(s))
    out=tmp_path/'safe.zip'
    out.write_bytes(b'previous')
    checks=iter([True,False])
    with pytest.raises(ValueError,match='取消'):
        write_archive(out,data,b'png',lambda:next(checks))
    assert out.read_bytes()==b'previous' and not list(tmp_path.glob('*.tmp'))
    data['complete']=True
    with pytest.raises(ValueError):write_archive(out,data,b'png',lambda:True)


async def test_duplicate_identity_disguised_as_next_page(svc,board):
    scope=version(svc,board,103)
    pages=ReviewPages(scope,svc.board_lab.header(scope['mirror_id'])['source_fingerprint'])
    while pages.section!='diff':
        pages.accept(await svc.dispatch('board_lab.review_page',pages.request()))
    pages.accept(await svc.dispatch('board_lab.review_page',pages.request()))
    tail=await svc.dispatch('board_lab.review_page',pages.request())
    tail['items'][0]=pages.rows['diff'][1]
    with pytest.raises(ValueError,match='重复'):
        pages.accept(tail)
    with pytest.raises(ValueError):
        pages.finish()


async def test_historical_mirrors_do_not_inherit_current_adapter(svc,two_pads):
    mid=svc.store.save_serialized('board-lab-mirror',BoardLabService.serialize(two_pads))
    svc.cli_host.adapter_sha256='2'*64
    first=await _finish(svc,mid,dict(iterations=1))
    second=await _finish(svc,mid,dict(iterations=1))
    d=await svc.dispatch('board_lab.experiment.compare',dict(mirror_id=mid,base_run_id=first['id'],run_id=second['id']))
    assert d['baseline']['evidence']['adapter_sha256'] is None
    assert d['speed_ratio'] is None and '缺少采集适配器摘要' in d['differences']

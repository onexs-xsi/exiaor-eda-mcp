"""Synthetic offline boards exercise the page, worker, status and write review together."""
from dataclasses import asdict,replace
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from exiaor_eda_mcp.board_lab.desktop_load import open_snapshot
from exiaor_eda_mcp.board_lab.ir import Contour,Geometry
from exiaor_eda_mcp.board_lab.review import review_findings
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.board_lab.writeback import prepare
from exiaor_eda_mcp.desktop_board_canvas import BoardCanvas
from test_board_lab_m3 import board,line,pad
from test_board_lab_through_repour import crossing
from test_board_workspace import page
from test_board_lab_cli import lab,capture,SyntheticEditor

BOUND = dict(session='win',instance_id='instance',project_id='project',document_id='board',tab_id='tab',document_type=3)
DOC = dict(session='win',project_id='project',id='board',tab_id='tab',type=3,active=True)


def tracks(n):
    return [asdict(line('w'+str(i), 'NET'+str(i%5),(0,i),(2,i))) for i in range(n)]


def snapshot(board):
    raw = json.loads(BoardLabService.serialize(board))
    header = dict(raw['header'], mirror_id='mirror', capture_target=BOUND, branch_id='branch')
    return header, raw['features']


def load(qapp,page,board):
    header,features = snapshot(board)
    page.set_snapshot(header,features)
    for _ in range(5):
        qapp.processEvents()
    assert page.canvas.loaded
    return header,features


@pytest.fixture
def source():
    rows = tracks(251)
    header = dict(mirror_id='id', source_fingerprint='abc',document_id='d',project_id='p',schema_version=1,
                  captured_at='now',rule_digest='rules',feature_count=len(rows),outline_bounds_mm=[0,0,5,300],
                  capture_health=dict(requires_attention=False,sections=dict(source=dict(state='verified'))))
    offsets, previews = [], []
    async def local(op,params):
        if op.endswith('header'):
            return dict(header)
        i = params['offset']
        offsets.append(i)
        return dict(total=len(rows),items=rows[i:i+100])
    return rows,header,local,offsets,previews


@pytest.mark.parametrize('field',['document_id','source_fingerprint','schema_version','rule_digest','project_id','captured_at'])
async def test_stable_cache_invalidates_by_scope(tmp_path,source,field):
    rows,h,local,offsets,previews = source
    args = dict(mirror_id='id',preview_net='NET3')
    r = await open_snapshot(local,args,tmp_path,previews.append)
    assert offsets == [0,100,200] and r['load_timing']['pages']==3
    assert previews[0]['read']==0 and previews[1]['tracks']
    assert all(f['net']=='NET3' for f in previews[1]['tracks'])
    r['features'][0]['net']='changed'
    hit = await open_snapshot(local,args,tmp_path)
    assert hit['load_timing']['cache_hit'] and hit['features'][0]['net']=='NET0'
    h[field]='different'
    assert not (await open_snapshot(local,args,tmp_path))['load_timing']['cache_hit']
    assert offsets==[0,100,200]*2


@pytest.mark.parametrize('mode',['branch','missing','old'])
async def test_no_cache_for_candidates_or_uncertain_sources(source,tmp_path,mode):
    rows,h,local,offsets,previews = source
    args=dict(mirror_id='id')
    if mode=='branch':
        args['branch_id']=h['branch_id']='other'
    elif mode=='old':
        h.pop('rule_digest')
    else:
        h['capture_health']['requires_attention']=True
    for _ in range(2):
        assert not (await open_snapshot(local,args,tmp_path))['load_timing']['cache_hit']
    assert len(offsets)==6


@pytest.mark.parametrize('error',['duplicate','empty','total','identity'])
async def test_partial_pages_never_become_snapshot_or_cache(source,tmp_path,error):
    rows,h,local,offsets,previews=source
    async def corrupt(op,p):
        page = await local(op,p)
        if error=='identity' and 'mirror_id' in page:page['mirror_id']='other'
        if p.get('offset')==100:
            if error=='duplicate':page['items'][0]=rows[0]
            if error=='empty':page['items']=[]
            if error=='total':page['total']-=1
        return page
    with pytest.raises(RuntimeError):
        await open_snapshot(corrupt,dict(mirror_id='id'),tmp_path,previews.append)
    result=await open_snapshot(local,dict(mirror_id='id'),tmp_path)
    assert result['features']==rows and result['load_timing']['pages']==3


def test_partial_preview_has_no_editable_objects_and_switch_cancels_drawing(qapp,page,board):
    page.update_context(True,[])
    page._open('mirror')
    params=page.tag_request('board_lab.open',{'mirror_id':'mirror'})
    page.accept('board_lab.open',dict(preview=True,read=100,total=250,bounds=[0,0,2,3],tracks=tracks(2)),params)
    qapp.processEvents()
    assert not page.canvas.isEnabled() and not page.canvas.loaded and not page.canvas.raw
    page.fail('分页中断','board_lab.open',params)
    assert page.canvas.isEnabled() and page.canvas._preview is None
    h,f=snapshot(board)
    page.canvas.set_mirror(dict(h,preview_net='NET4'),tracks(500),['copper:0'])
    assert page.canvas._data[0]['net']=='NET4'
    assert page.canvas._preview['tracks']
    page.canvas.set_mirror(h,f,['outline'])
    qapp.processEvents()
    assert page.canvas.loaded and set(page.canvas.raw)=={row['id'] for row in f}
    assert page.canvas.viewportUpdateMode()==BoardCanvas.ViewportUpdateMode.MinimalViewportUpdate


async def test_capture_instrumentation_survives_real_mirror_header(lab):
    svc,host=lab
    result=(await capture(svc))['result']
    header=svc.board_lab.header(result['mirror_id'])
    assert header['rule_digest'] and result['timing']==header['timing']
    assert result['timing']['capture_ms'] >= result['timing']['geometry_ms'] >= 0
    assert header['timing']['geometry_bytes']>0 and result['timing']['geometry_batches']==1


def complex_revision(base):
    old=line('removed','SIGNAL',(-1,-.5),(1,-.5),width=.16)
    base=replace(base,features=(*base.features,old),source=replace(base.source,
                 object_ids={**base.source.object_ids,'removed':'original'}))
    added=replace(line('multi','SIGNAL',(-1,0),(1,0)),geometry=(
        Geometry((Contour((-1,0),((0,0),(1,0))),),width_mm=.16),))
    return base,replace(base,features=(*base.features[:-1],added))


def test_split_counts_non_convertible_and_removed_features(board):
    base,candidate=complex_revision(board)
    unsupported=pad('bad',(0,.8),'copper:0')
    locked=line('locked','SIGNAL',(-1,1),(1,1),locked=True)
    p=prepare(base,replace(candidate,features=(*candidate.features,unsupported,locked)),None)
    assert p['change_count']==4 and p['edit_count']==3 and not p['ready']
    assert p['network_changes']==[dict(net='SIGNAL',objects=4,operations=3,added=3,removed=1,modified=0,blocked=2,rebuild=0)]
    changes={r['id']:r for r in p['changes']}
    assert changes['multi']['operations']==2 and changes['removed']['bounds_mm']
    assert changes['bad']['reason'] and changes['locked']['reason']


def test_repour_boundary_is_not_counted_as_an_extra_copper_operation(crossing):
    from exiaor_eda_mcp.board_lab.routing import route
    crossing=replace(crossing,source=replace(crossing.source,
        object_ids={**crossing.source.object_ids,'plane':'native-plane'}))
    rebuilt,_=route(crossing,['SIGNAL'],allow_vias=True,rebuild_pours=True,timeout_s=4)
    p=prepare(crossing,rebuilt,None)
    group=next(g for g in p['network_changes'] if g['net']=='GND')
    assert group['rebuild']==1 and group['operations']==0 and group['blocked']==0
    assert p['rebuilds'][0]['id']=='plane' and p['native_pours']==['native-plane']
    assert any(r.get('via_rebuild')=='plane' for r in p['changes'])


def test_review_distinguishes_new_worse_and_existing_issues():
    old=dict(layer='copper:0',nets=['N'],severity='warning',code='gap',required=.2,measured=.15)
    other=dict(old,code='width')
    results=review_findings([old,other],[other,dict(old,measured=.1),dict(old,code='new')])
    assert [r['change'] for r in results]==['worsened','new','existing']
    contact=dict(code='pad_contact',track_id='track',pad_id='pad',center_distance_mm=.1)
    assert review_findings([contact],[dict(contact,center_distance_mm=.3)])[0]['change']=='worsened'


def test_review_navigates_to_net_layer_and_original_deleted_geometry(page,board,qapp):
    base,candidate=complex_revision(board)
    page.update_context(True,[])
    h,features=load(qapp,page,candidate)
    p=dict(prepare(base,candidate,None),mirror_id='mirror',branch_id='branch',plan_id='p',capture_target=BOUND)
    s=page.studio
    s.show(s.review_tab)
    s.response('board_lab.writeback.plan',p,dict(s.scope(),studio_action='write_plan'))
    view=s.write_view
    assert view.tree.topLevelItemCount()==1
    root=view.tree.topLevelItem(0)
    assert root.text(2)=='2' and root.text(3)=='3'
    nodes={root.child(i).data(0,Qt.ItemDataRole.UserRole)['id']:root.child(i) for i in range(root.childCount())}
    calls=[]
    page.request.connect(lambda op,args:calls.append((op,args)))
    view.jump(nodes['multi'])
    assert page.network_combo.currentData()=='SIGNAL' and s.layer.currentData()=='copper:0'
    assert page.canvas.selected_ids=={'multi'}
    view.jump(nodes['removed'])
    op,args=calls[-1]
    assert op=='board_lab.diff' and args['feature_id']=='removed' and not page.canvas.selected_ids
    row=dict(id='removed',before=asdict(base.features[-1]),after=None)
    s.response(op,dict(items=[row]),args)
    assert page.canvas.diff_paths[0][0]=='removed'
    view.jump(nodes['multi'])
    s.response(op,dict(items=[row]),args)
    assert not page.canvas.diff_paths
    view.show_native(dict(native_before=dict(complete=True,errors=0,warnings=0),
                          native_drc=dict(complete=True,errors=1,warnings=2),native_delta=dict(errors=1,warnings=2)))
    assert view.native.item(2).font().bold()
    view.show_native({})
    assert '未知' in view.native.item(0).text()


def connect(page, board, qapp):
    doc = dict(DOC)
    peer = dict(id='win',instance_id='instance',document=doc)
    state = dict(sessions=[peer])
    page.session_state=lambda:state
    page.update_context(True,[doc])
    header,features=load(qapp,page,board)
    studio=page.studio
    studio.review=dict(mirror_id='mirror',branch_id='branch',ready=True,plan_id='plan',
                       source_fingerprint=header['source_fingerprint'],capture_target=BOUND)
    page.sync_availability()
    assert page.availability['can_submit'] and studio.commit_write.isEnabled()
    return peer,header,features


@pytest.mark.parametrize('mode',['offline','disconnect','read_only','different_tab','new_instance',
                                 'blocked','approval','unconfirmed','no_plan','wrong_branch'])
def test_independent_availability_and_click_guard(page,qapp,board,mode):
    peer,h,features=connect(page,board,qapp)
    studio=page.studio
    calls=[]
    page.request.connect(lambda op,args:calls.append((op,args)))
    if mode=='offline':
        page.session_state=dict
        page.update_context(True,[])
        assert page.availability['backend'] and not page.availability['window_visible']
        assert page._local('score',{}) and calls[-1][0]=='board_lab.score'
    elif mode=='disconnect':
        page.update_context(False,[])
        assert not page._local('score',{})
        assert not page.availability['backend'] and page.canvas.loaded
    elif mode=='approval':
        studio.response('board_lab.writeback.submit',dict(state='awaiting_approval',plan_id='plan'),
                        dict(studio.scope(),studio_action='write_submit'))
        assert page.availability['target_available'] and page.availability['reason']=='待审批'
    elif mode=='unconfirmed':
        page.session_state=lambda:dict(editor=dict(unconfirmed_windows=1),sessions=[])
        page.update_context(True,[])
        assert page.availability['window_visible'] and not page.availability['target_available']
    else:
        if mode=='read_only':peer['document_read_only']=True
        if mode=='different_tab':peer['document']=dict(DOC,tab_id='other')
        if mode=='new_instance':peer['instance_id']='replaced'
        if mode=='blocked':peer['unsettled_write']={'request_id':'other'}
        if mode=='no_plan':studio.review=None
        if mode=='wrong_branch':studio.review['branch_id']='another'
        page.update_context(True,[DOC])
    assert not page.availability['can_submit'] and not studio.commit_write.isEnabled()
    studio.confirm_write()
    assert all(op!='board_lab.writeback.submit' for op,_ in calls)
    page.workspace.status_details()
    assert len(page.workspace.status.menu().actions())>=4


def test_old_success_and_error_never_apply_after_switch_back(page,qapp,board):
    peer,h,features=connect(page,board,qapp)
    s=page.studio
    old=page.tag_request('board_lab.writeback.status',dict(s.scope(),studio_action='write_status',plan_id='old'))
    old_local=page.tag_request('board_lab.metrics',dict(s.scope(),studio_action='metrics'))
    for branch in ('another','branch'):
        page.set_snapshot(dict(h,branch_id=branch),features)
        for _ in range(4):qapp.processEvents()
    s.watched_plan='old'
    prior=page.feedback.text()
    page.accept('board_lab.writeback.status',{'state':'verified','plan_id':'old'},old)
    page.fail('旧错误','board_lab.writeback.status',old)
    page.accept('board_lab.metrics',dict(metrics={'connected_nets':77}),old_local)
    assert len(page.task_history)==3
    assert page.feedback.text()==prior and s.write_status=={} and not s.metrics
    assert page.task_history[0]['branch_id']=='branch' and page.task_history[0]['id']=='old'
    current=page.tag_request('board_lab.writeback.status',dict(s.scope(),studio_action='write_status',plan_id='new'))
    page.accept('board_lab.writeback.status',{'state':'verified','plan_id':'new'},current)
    assert not s.write_status and len(page.task_history)==4


def test_old_open_preview_and_failure_do_not_replace_new_work(page,qapp,board):
    page.update_context(True,[])
    page._open('mirror')
    first=page.tag_request('board_lab.open',dict(mirror_id='mirror'))
    page.update_context(False,[])
    page.update_context(True,[])
    page._open('mirror')
    second=page.tag_request('board_lab.open',dict(mirror_id='mirror'))
    page.accept('board_lab.open',dict(preview=True,read=1,total=2),first)
    page.fail('stale','board_lab.open',first)
    assert page._pending and page.canvas._preview is None
    header,features=snapshot(board)
    header.pop('branch_id')
    page.accept('board_lab.open',dict(header=header,features=features),second)
    for _ in range(6):qapp.processEvents()
    assert page.canvas.loaded and page._pending is None
    assert page.ui_state()['load_timing']['total_ms']>0


def test_compact_review_focus_roundtrip_keeps_manual_view_and_selection(page,qapp,board):
    base,candidate=complex_revision(board)
    peer,h,features=connect(page,candidate,qapp)
    s=page.studio
    page.resize(800,600)
    s.show(s.review_tab)
    qapp.processEvents()
    assert page.width()==800 and s.write_view.isVisible() and page.canvas.height()>=235
    page.canvas.select_feature('multi',focus=True)
    page.canvas.zoom_step(1.6)
    page.canvas.centerOn(.15,0)
    before=page.canvas._position()
    center=page.canvas.mapToScene(page.canvas.viewport().rect().center())
    for _ in range(2):
        QTest.keyClick(page.canvas,Qt.Key.Key_F11)
        qapp.processEvents()
    assert not s.focused and s.panel.isVisible()
    assert page.canvas.selected_ids=={'multi'} and abs(page.canvas._position()[0]-before[0])<.0001
    now=page.canvas.mapToScene(page.canvas.viewport().rect().center())
    assert (now-center).manhattanLength() < 4/before[0]


def test_reading_an_old_receipt_cannot_replace_active_approval(page,board,qapp):
    connect(page,board,qapp)
    studio=page.studio
    studio.response('board_lab.writeback.submit',dict(state='awaiting_approval',plan_id='plan'),
                    dict(studio.scope(),studio_action='write_submit'))
    studio.present_receipt(dict(state='verified',plan_id='old',backup_id='past',target=BOUND),history=True)
    studio.select_receipt(studio.review_list.item(studio.review_list.count()-1))
    assert studio.write_status['plan_id']=='plan' and page.availability['reason']=='待审批'
    assert not studio.restore_button.isEnabled() and not studio.commit_write.isEnabled()


def test_desktop_worker_emits_partial_then_final_with_original_scope(source,tmp_path,monkeypatch,qapp):
    from exiaor_eda_mcp import desktop_connection
    from exiaor_eda_mcp.desktop_widgets import ServiceRequest
    from exiaor_eda_mcp.config import Settings
    rows,h,local,offsets,_ = source
    issued=[]
    async def backend(settings,name,params,**kwargs):
        assert '_view_epoch' not in params and 'preview_net' not in params
        issued.append(name)
        return await local(name,params)
    monkeypatch.setattr(desktop_connection,'connected_request',backend)
    params=dict(mirror_id='id',preview_net='NET3',_view_epoch='guard')
    job=ServiceRequest(Settings(tmp_path,18767,'offline'),'board_lab.open',params,
                       desktop_connection.desktop_request,dict(id='desktop',name='desktop'))
    results=[]
    job.signals.result.connect(lambda op,data,scope:results.append((data,scope)))
    job.run()
    assert all(scope==params for data,scope in results)
    assert results[0][0]['preview'] and results[1][0]['tracks'] and results[-1][0]['features']==rows
    assert issued==['board_lab.header']+['board_lab.features']*3
    results.clear()
    job.run()
    assert len(results)==1 and results[0][0]['load_timing']['cache_hit'] and issued[-1]=='board_lab.header'
    assert offsets==[0,100,200]

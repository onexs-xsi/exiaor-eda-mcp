"""Local routing jobs, layer roles, clearance previews and Qt history."""
import asyncio
from dataclasses import asdict, replace
import json

import numpy as np
import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialogButtonBox, QLineEdit, QMessageBox
from shapely.geometry import box

from exiaor_eda_mcp.board_lab.ir import Network
from exiaor_eda_mcp.board_lab.route_experiment import parse_profile
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.pcb_router import Router
from exiaor_eda_mcp.service import Service
from test_board_lab_m3 import board, pad


@pytest.fixture(autouse=True)
def _enable_board_lab(tmp_path):
    save_flags(tmp_path, {'board_lab': True})


@pytest.fixture
def two_pads(board):
    bottom = 'copper:1'
    pads = (pad('a',(-1.,0.),bottom),pad('b',(1.,0.),bottom))
    return replace(board,features=(*board.features,*pads),nets=(Network('SIGNAL',('a','b')),))


def test_pad_escape_checks_geometry_with_a_blocked_nearest_cell():
    router = Router([],[],{'x_mm':0.,'y_mm':0.,'width_mm':2.,'height_mm':2.},(1,),.1,
                    outline=box(0.,0.,2.,2.),edge_clearance=.1,escape_cells=2)
    mask = np.zeros((1,router.ny,router.nx),dtype=bool)
    mask[0,7,7] = True
    routes = router._pad_escapes({'x':.72,'y':.73},[0],mask,'SIGNAL',.15)
    assert len(routes)==3 and (0,7,7) not in routes
    assert all(paths[0][1:]==(.72,.73) and cost>0 for paths,cost in routes.values())
    router.paint(mask[0],box(0.,0.,1.,1.).difference(box(-1.,-1.,2.,2.)))


async def _finish(service,mirror,profile=None):
    args = {'mirror_id':mirror,'profile':profile}
    job = await service.dispatch('board_lab.experiment.start',args)
    key = job['job_id']
    await asyncio.wait_for(asyncio.shield(service.jobs.tasks[key]),15)
    result = await service.dispatch('board_lab.experiment.view',{'mirror_id':mirror,'run_id':key})
    assert result['run']['state']=='finished',result['run']
    return result['run']


async def test_routing_layer_roles_change_actual_paths_and_keep_history(tmp_path,two_pads):
    service = Service(Settings(tmp_path,18767,'fixture'))
    mirror = service.store.save_serialized('board-lab-mirror',BoardLabService.serialize(two_pads))
    try:
        rules = {'roles':{'copper:0':'signal','copper:1':'reserved'},'iterations':2,'seconds':2,
                 'allow_vias':False}
        blocked = await _finish(service,mirror,rules)
        assert blocked['result']['best']['connected_nets']==0
        assert [row['state'] for row in blocked['rounds']]==['unchanged','unchanged']
        profile = {**rules,'roles':{'copper:0':'reserved','copper:1':'power'},'power_nets':['SIGNAL']}
        await service.dispatch('board_lab.experiment.configure',{'mirror_id':mirror,'profile':profile})
        routed = await _finish(service,mirror)
        assert routed['result']['best']['connected_nets']==1
        candidate = service.store.get(routed['result']['best_branch_id'])
        assert all(row['layers']==['copper:1'] for row in candidate['features'] if row['kind']=='track')
        assert routed['result']['best']['via_count']==0
        assert not service.extensions and not service.active_operations
        assert service.store.get(mirror)['features'][-1]['id']=='b'
    finally:
        service.store.db.close()
    restored = Service(Settings(tmp_path,18767,'fixture'))
    try:
        view = await restored.dispatch('board_lab.experiment.view',{'mirror_id':mirror,'run_id':blocked['id']})
        assert len(view['runs'])==2 and view['active_run_id'] is None
        assert view['run']['parameters']['profile']['roles']['copper:1']=='reserved'
        assert view['profile']['roles']['copper:1']=='power'
    finally:
        restored.store.db.close()


async def test_offline_routing_can_stop_at_a_round_boundary(tmp_path,two_pads):
    service = Service(Settings(tmp_path,18767,'fixture'))
    try:
        mirror = service.store.save_serialized('board-lab-mirror',BoardLabService.serialize(two_pads))
        first = await service.dispatch('board_lab.experiment.start',{'mirror_id':mirror})
        key=first['job_id']
        with pytest.raises(ValueError,match='正在运行'):
            await service.dispatch('board_lab.experiment.start',{'mirror_id':mirror})
        response = await service.dispatch('board_lab.experiment.cancel',{'mirror_id':mirror,'run_id':key})
        assert response['state']=='cancelling'
        await asyncio.wait_for(asyncio.shield(service.jobs.tasks[key]),15)
        state = await service.dispatch('board_lab.experiment.view',{'mirror_id':mirror})
        assert state['run']['state']=='cancelled' and state['active_run_id'] is None
    finally:
        service.store.db.close()


async def test_keep_candidate_across_archive_restart_and_new_routing(tmp_path, two_pads):
    config = Settings(tmp_path,18767,'fixture')
    service = Service(config)
    raw = BoardLabService.serialize(two_pads)
    mirror = service.store.save_serialized('board-lab-mirror',raw)
    other_mirror = service.store.save_serialized('board-lab-mirror',raw)

    async def history(action, **parameters):
        return await service.dispatch('board_lab.candidate_history',
                                      {'mirror_id':mirror,'action':action,**parameters})

    def options(uid):
        return {'mirror_id':uid,'limit':1}

    try:
        profile = {'iterations':1,'seconds':2,'allow_vias':False}
        saved = await service.dispatch('board_lab.experiment.configure',{'mirror_id':mirror,'profile':profile})
        run = await _finish(service,mirror)
        retained = run['result']['best_branch_id']
        old = service.store.get(retained)
        old_bytes = service.store.db.execute('SELECT value FROM artifacts WHERE id=?',(retained,)).fetchone()[0]
        with pytest.raises(ValueError,match='其他镜像'):
            await history('retain',mirror_id=other_mirror,target_branch_id=retained,name='另一块板')
        await history('retain',target_branch_id=retained,name='已验收候选')
        first = await history('preview')
        ordinary = service.store.save('board-lab-candidate',
                                      {**old,'candidate':{**old['candidate'],'parent_id':retained}})
        scope = {'mirror_id':other_mirror}
        unrelated = service.store.save('board-lab-candidate',
                                       {**old,'candidate':{**old['candidate'],**scope,'parent_id':None}})
        with pytest.raises(ValueError,match='历史列表已变化'):
            await history('archive',preview_token=first['preview_token'])

        preview = await history('preview')
        assert preview['candidate_count']==preview['run_count']==preview['retained_count']==1
        assert (await service.dispatch('board_lab.branches',options(mirror)))['items'][0]['branch_id']==retained
        archived = await history('archive',preview_token=preview['preview_token'])
        assert archived['state']=='archived' and archived['retained_count']==1
        listed = await service.dispatch('board_lab.branches',{**options(mirror),'branch_id':ordinary})
        assert listed['items'][0]['retained_name']=='已验收候选' and listed['next_offset'] is None
        assert listed['current']['branch_id']==ordinary and listed['current']['archived']
        assert (await service.dispatch('board_lab.branches',options(other_mirror)))['items'][0]['branch_id']==unrelated
        assert service.store.get(mirror)['features']==json.loads(raw)['features']
    finally:
        service.store.db.close()

    service = Service(config)
    try:
        hidden = await service.dispatch('board_lab.experiment.view',{'mirror_id':mirror})
        assert hidden['runs']==[] and 'run' not in hidden and hidden['profile']==saved['profile']
        reread = await service.dispatch('board_lab.header',{'mirror_id':mirror,'branch_id':retained})
        assert reread['source_fingerprint']==old['header']['source_fingerprint']
        assert service.store.db.execute('SELECT value FROM artifacts WHERE id=?',(retained,)).fetchone()[0]==old_bytes
        explicit = await service.dispatch('board_lab.experiment.view',{'mirror_id':mirror,'run_id':run['id']})
        assert explicit['run']['rounds']==run['rounds']

        next_run = await _finish(service,mirror)
        assert next_run['parameters']['branch_id'] is None
        assert next_run['result']['best_branch_id']!=retained
        assert next_run['result']['best']['connected_nets']==1 and next_run['result']['eda_writes']==0
        listed = await service.dispatch('board_lab.branches',{'mirror_id':mirror})
        assert [item['branch_id'] for item in listed['items']]==[retained,next_run['result']['best_branch_id']]
        assert (await history('restore'))['restored_count']==2
        listed = await service.dispatch('board_lab.branches',{'mirror_id':mirror})
        assert {item['branch_id'] for item in listed['items']}=={retained,ordinary,next_run['result']['best_branch_id']}
        restored = await service.dispatch('board_lab.experiment.view',{'mirror_id':mirror})
        assert {item['id'] for item in restored['runs']}=={run['id'],next_run['id']}
        assert not service.extensions and not service.active_operations
    finally:
        service.store.db.close()


async def test_archive_rejects_active_iteration(tmp_path, two_pads):
    service = Service(Settings(tmp_path,18767,'fixture'))
    try:
        mirror = service.store.save_serialized('board-lab-mirror',BoardLabService.serialize(two_pads))
        job = await service.dispatch('board_lab.experiment.start',{'mirror_id':mirror})
        scope = {'mirror_id':mirror}
        preview = await service.dispatch('board_lab.candidate_history',{**scope,'action':'preview'})
        assert preview['active_run']
        with pytest.raises(ValueError,match='迭代结束'):
            await service.dispatch('board_lab.candidate_history',
                                   {**scope,'action':'archive','preview_token':preview['preview_token']})
        await service.dispatch('board_lab.experiment.cancel',{**scope,'run_id':job['job_id']})
        await asyncio.wait_for(asyncio.shield(service.jobs.tasks[job['job_id']]),15)
    finally:
        service.store.db.close()


@pytest.mark.parametrize(
    ('metric_version', 'completion_label'),
    [({}, '历史电气连通'), ({'electrically_connected_nets': 1}, '规范布通')],
)
def test_iteration_ui_keeps_live_metrics_and_replays_a_selected_round(qapp, two_pads, metric_version, completion_label):
    page = BoardLabPage(lambda:None,lambda:None,dict)
    page.resize(822,660)
    page.show()
    requests = []
    page.request.connect(lambda op,data:requests.append((op,data)))
    page.update_context(True,[])
    raw = json.loads(BoardLabService.serialize(two_pads))
    page.set_snapshot({'mirror_id':'fixture',**raw['header']},raw['features'])
    for _ in range(30):
        if page.canvas.loaded:
            break
        QTest.qWait(10)
    profile = asdict(parse_profile(two_pads))
    panel = page.routing
    panel.parentWidget().parentWidget().setCurrentWidget(panel)
    live = {'mirror_id':'fixture','active_run_id':'run','profile':profile,
            'runs':[{'id':'run','state':'running','submitted_at':0}],
            'run':{'id':'run','state':'running','error':None,'parameters':{'profile':profile},'progress':{
                'round':2,'finished_rounds':1,'total':10,'phase':'route','network':'SIGNAL',
                'best_branch_id':'candidate','best':{**metric_version,'connected_nets':1,'target_nets':1,'net_percent':100.,
                 'open_connections':0,'track_length_mm':2.,'via_count':0,'drc':{'fatal':0,'error':0}}},
                'rounds':[{'round':1,'state':'accepted','strategy':{'mode':'short_simple'},'best_branch_id':'candidate',
                           'best':{'connected_nets':1,'open_connections':0},'findings':{},'problem_nets':[]}]}}
    opts={'mirror_id':'fixture','run_id':None}
    page.accept('board_lab.experiment.view',live,opts)
    assert panel.progress.value()==1 and 'SIGNAL' in panel.status.text() and panel.stop.isEnabled()
    assert f'{completion_label} 1/1' in panel.metrics.text()
    row=panel.history.item(0)
    panel.history.setCurrentItem(row)
    page.accept('board_lab.experiment.view',live,opts)
    assert panel.history.currentItem() is row
    panel.open_round.click()
    assert requests[-1]==('board_lab.open',{'mirror_id':'fixture','branch_id':'candidate'})
    page.close()


def test_candidate_controls_keep_draft_and_return_to_source(qapp, two_pads):
    page = BoardLabPage(lambda:None,lambda:None,dict)
    page.resize(1040,720)
    page.show()
    requests = []
    page.request.connect(lambda op,data:requests.append((op,data)))
    page.update_context(True,[])
    raw = json.loads(BoardLabService.serialize(two_pads))
    scope = {'mirror_id':'fixture','branch_id':'candidate'}
    metadata = {'operation':'route','parent_id':None}
    page.set_snapshot({**raw['header'],**scope,'candidate':metadata},raw['features'])
    for _ in range(30):
        if page.canvas.loaded:
            break
        QTest.qWait(10)
    entry = {**metadata,'branch_id':'candidate','retained_name':None}
    page.accept('board_lab.branches',{'mirror_id':'fixture','items':[entry]},scope)
    sandbox = page.sandbox
    sandbox.retention.click()
    dialog = sandbox.retention_dialog
    field = dialog.findChild(QLineEdit)
    field.setText('统一过孔')
    save = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
    save.click()
    op, parameters = requests[-1]
    assert parameters['action']=='retain' and parameters['target_branch_id']=='candidate' and parameters['name']=='统一过孔'
    page.fail('保存失败，可以重试。',op)
    assert field.text()=='统一过孔' and save.isEnabled()
    save.click()
    page.accept(op,{'state':'retained','retained_name':'统一过孔'},requests[-1][1])
    assert sandbox.retention_dialog is None
    kept = {**entry,'retained_name':'统一过孔'}
    page.accept('board_lab.branches',{'mirror_id':'fixture','items':[kept]},scope)
    assert sandbox.branch_list.currentText()=='已保留 · 统一过孔'

    panel = page.routing
    panel.manage_history.click()
    op, parameters = requests[-1]
    info = {'retained_count':1,'candidate_count':2,'run_count':1,'archived_candidate_count':0,
            'archived_run_count':0,'active_run':False,'preview_token':'preview'}
    page.accept(op,info,parameters)
    box = page.findChild(QMessageBox)
    assert box.defaultButton().text()=='取消'
    next(btn for btn in box.buttons() if btn.text()=='清理并回到原板基准').click()
    op, parameters = requests[-1]
    assert parameters['preview_token']=='preview' and parameters['action']=='archive'
    page.accept(op,{**info,'state':'archived'},parameters)
    assert requests[-1]==('board_lab.open',{'mirror_id':'fixture'})
    page.accept('board_lab.open',{'header':{'mirror_id':'fixture',**raw['header']},'features':raw['features']},requests[-1][1])
    for _ in range(30):
        if page.canvas.loaded:
            break
        QTest.qWait(10)
    assert '已回到原板基准' in page.feedback.text()
    assert page._snapshot_key()==('fixture',None)
    page.accept('board_lab.branches',{'mirror_id':'fixture','items':[kept]},{'mirror_id':'fixture'})
    assert sandbox.branch_list.count()==2 and sandbox.branch_list.currentText()=='原板基准'
    page.close()

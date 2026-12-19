"""Design entry, source identity, versions and isolated local starts."""
import asyncio
from dataclasses import replace

import pytest

from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service
from test_board_lab_m3 import board, Feature, Geometry, Oval
from test_board_lab_service import Host


@pytest.fixture
def svc(tmp_path):
    save_flags(tmp_path, {'board_lab':True})
    service=Service(Settings(tmp_path,18767,'test'))
    try:
        yield service
    finally:
        service.store.db.close()


@pytest.fixture
def saved(svc,board):
    part=Feature('switch','component',('copper:0',),(Geometry(oval=Oval((0,0),.2,.2)),),
                 anchor_mm=(0,0),ref='SW1')
    b=replace(board,features=(*board.features,part))
    return svc.store.save_serialized('board-lab-mirror',BoardLabService.serialize(b))


@pytest.fixture
def page(qapp):
    w=BoardLabPage(lambda:None,lambda:None,dict)
    w.resize(880,600)
    w.show()
    w.update_context(True,[])
    qapp.processEvents()
    yield w
    w.close()


async def test_design_created_from_eda_uses_alias_without_changing_source(svc):
    Host(svc)
    job=await svc.dispatch('board_lab.submit',dict(session='session',project_id='project',document_id='board',
                                                    design_name='  控制板  '))
    await asyncio.wait_for(svc.jobs.tasks[job['job_id']],5)
    mid=svc.jobs.status(job['job_id'])['result']['mirror_id']
    header=svc.board_lab.header(mid)
    assert header['design_name']=='控制板' and header['board_name']=='副板'
    assert svc.board_lab.summaries({'query':'控制板'})['items'][0]['mirror_id']==mid


@pytest.mark.parametrize('value',[None,1,'a\nb','a'*101])
async def test_bad_design_names_block_capture(svc,value):
    with pytest.raises(ValueError,match='设计名称'):
        await svc.dispatch('board_lab.submit',dict(session='s',project_id='p',document_id='d',design_name=value))


async def test_new_design_uses_clean_original_with_no_eda_or_inherited_history(svc,saved):
    before=svc.store.get(saved)
    await svc.dispatch('board_lab.place',dict(mirror_id=saved,component_ids=['switch'],dx_mm=.2))
    args=dict(mirror_id=saved,action='new_design',design_name='方案二')
    result=await svc.dispatch('board_lab.mirror_lifecycle',args)
    other=result['mirror_id']
    assert other!=saved and result['source_id']==saved
    assert svc.store.get(other)==before==svc.store.get(saved)
    assert svc.board_lab.header(other)['design_name']=='方案二'
    assert not svc.board_lab.branches(other)['items']
    assert len(svc.board_lab.branches(saved)['items'])==1
    with pytest.raises(ValueError):
        await svc.dispatch('board_lab.mirror_lifecycle',dict(args,design_name=' '))
    with pytest.raises(ValueError):
        await svc.dispatch('board_lab.mirror_lifecycle',dict(args,branch_id='branch'))
    await svc.dispatch('board_lab.mirror_lifecycle',dict(mirror_id=saved,action='trash'))
    with pytest.raises(ValueError):
        await svc.dispatch('board_lab.mirror_lifecycle',args)
    assert svc.board_lab.summaries()['total']==1


async def test_design_copy_respects_human_lock(svc,saved):
    svc.workbench_registry.workbenches['wb']=dict(revision=12,collab_mode='manual_lock',pid=29897)
    result=await svc.dispatch('board_lab.mirror_lifecycle',
                              dict(mirror_id=saved,action='new_design',design_name='copy',workbench_id='wb'))
    assert result['accepted'] is False and svc.board_lab.summaries()['total']==1


async def test_design_recency_precedes_pagination_and_excludes_other_designs(svc,saved):
    other=svc.store.save('board-lab-mirror',svc.store.get(saved))
    r=await svc.dispatch('board_lab.place',dict(mirror_id=saved,component_ids=['switch'],dx_mm=.2))
    def page(offset):
        return svc.board_lab.summaries(dict(limit=1,offset=offset,design_home=True))['items'][0]
    assert page(0)['mirror_id']==saved and page(0)['latest_candidate']['branch_id']==r['branch_id']
    assert page(1)['mirror_id']==other and 'latest_candidate' not in page(1)
    assert svc.board_lab.summaries()['items'][0]['mirror_id']==other


async def test_continue_only_uses_a_visible_version_of_this_design(svc,saved,page):
    ids=[]
    for dx in (.2,.4):
        r=await svc.dispatch('board_lab.place',dict(mirror_id=saved,component_ids=['switch'],dx_mm=dx))
        ids.append(r['branch_id'])
    summary=svc.board_lab.summaries()
    assert summary['items'][0]['latest_candidate']['branch_id']==ids[1]
    assert summary['items'][0]['candidate_count']==2
    page.accept('board_lab.summaries',summary,{})
    ws=page.workspace
    assert '继续设计' in ws.recent.text() and '移动' in ws.recent.text()
    out=[]
    page.request.connect(lambda op,p:out.append((op,p)))
    ws.recent.click()
    assert out.pop()==('board_lab.open',dict(mirror_id=saved,branch_id=ids[1]))
    page.fail('cancelled')
    ws.saved.click()
    assert page.base_button.isVisible()
    page.base_button.click()
    assert out.pop()==('board_lab.open',dict(mirror_id=saved))
    page.fail('cancelled')
    with svc.store.db as db:
        db.execute('INSERT INTO board_lab_archived_history VALUES (?,?,?)',(ids[1],saved,'candidate'))
    page.accept('board_lab.summaries',svc.board_lab.summaries(),{})
    page.open_button.click()
    assert out.pop()==('board_lab.open',dict(mirror_id=saved,branch_id=ids[0]))


async def test_design_home_and_offline_creation(svc,saved,page):
    ws=page.workspace
    page.accept('board_lab.summaries',svc.board_lab.summaries(),{})
    assert ws.buttons['mirrors'].text()=='设计' and ws.capture.text()=='新建设计'
    assert ws.title.text()=='开始 PCB 设计' and ws.saved.text()=='打开设计'
    assert '镜像' not in ws.hint.text()+ws.recent.text()
    requests=[]
    page.request.connect(lambda op,p:requests.append((op,p)))
    ws.capture.click()
    assert not page.capture_button.isEnabled()
    page.source_kind.setCurrentIndex(1)
    assert not page.capture_button.isEnabled()
    page.design_name.setText('十二键')
    page.capture_button.click()
    op,p=requests.pop()
    assert p==dict(mirror_id=saved,design_name='十二键',action='new_design')
    result=await svc.dispatch(op,p)
    page.accept(op,result,p)
    assert requests[-1]==('board_lab.open',dict(mirror_id=result['mirror_id']))
    assert page.design_name.text()==''
    assert not any(k=='board_lab.submit' for k,_ in requests)


def test_eda_design_name_and_failure_recovery(page):
    page.update_context(True,[dict(session='s',project_id='p',document_id='d',name='PCB16',type=3,active=True)])
    out=[]
    page.request.connect(lambda op,p:out.append((op,p)))
    page.workspace.capture.click()
    page.design_name.setText('  十二键  ')
    page.capture_button.click()
    assert out==[('board_lab.submit',dict(session='s',project_id='p',document_id='d',design_name='十二键'))]
    page.fail('target changed')
    assert page.design_name.text().strip()=='十二键' and page.capture_button.isEnabled()

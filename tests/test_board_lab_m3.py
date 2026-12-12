"""Regressions for topology, candidate isolation and local DRC scoring."""
from dataclasses import replace

import pytest

from exiaor_eda_mcp.board_lab.calibration import compare_native
from exiaor_eda_mcp.board_lab.drc import check_board
from exiaor_eda_mcp.board_lab.ir import Contour, Feature, Geometry, Network, Oval
from exiaor_eda_mcp.board_lab.mirror import decode_mirror
from exiaor_eda_mcp.board_lab.routing import ripup, route
from exiaor_eda_mcp.board_lab.scoring import score_board
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.board_lab.spatial import BoardGeometry, connectivity
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service
from test_board_lab_ir import captured
from test_pcb_rules import API, export


@pytest.fixture(autouse=True)
def _enable_board_lab(tmp_path):
    save_flags(tmp_path, {'board_lab': True})


def line(uid, net, start, end, width=.2, layer='copper:0', locked=False):
    return Feature(uid,'track',(layer,),(Geometry((Contour(start,(end,)),),width_mm=width),),
                   net=net,locked=locked)


def pad(uid, loc, layer, net='SIGNAL', **kwargs):
    geometry=Geometry(oval=Oval(loc,.4,.4),filled=True)
    return Feature(uid,'pad',(layer,),(geometry,),net=net,anchor_mm=loc,**kwargs)


@pytest.fixture
def board():
    capture=captured([('NET','["NET","SIGNAL"]',{})],rules={'data':export(),'api':API})
    return decode_mirror(capture)


def test_through_via_connects_layers_and_drill_cells_do_not_bridge(board):
    first=pad('first',(-1,0),'copper:0')
    second=pad('last',(1,0),'copper:1')
    upper=line('upper','SIGNAL',(-1,0),(0,0))
    lower=line('lower','SIGNAL',(0,0),(1,0),layer='copper:1')
    b=replace(board,features=(*board.features,first,second,upper,lower),
              nets=(Network('SIGNAL',('first','last')),))
    assert len(connectivity(BoardGeometry(b))['SIGNAL'])==2
    shapes=(Geometry(oval=Oval((0,0),.5,.5),filled=True),)
    drill=Geometry(oval=Oval((0,0),.25,.25),filled=True)
    via=Feature('via','via',('copper:0','copper:1'),shapes,net='SIGNAL',
                hole=drill,plated=True,anchor_mm=(0,0))
    assert len(connectivity(BoardGeometry(replace(b,features=(*b.features,via))))['SIGNAL'])==1


def test_disconnected_same_pour_islands_and_board_cutout(board):
    paths=(Contour((-2.4,-1.1),((-1.5,-1.1),(-1.5,1.1),(-2.4,1.1)),True),
           Contour((1.5,-1.1),((2.4,-1.1),(2.4,1.1),(1.5,1.1)),True))
    fill=Feature('fill','poured',('copper:0',),(Geometry(paths,filled=True),),net='SIGNAL')
    hole=Contour((-.35,-.35),((.35,-.35),(.35,.35),(-.35,.35)),True)
    outline=board.features[0]
    outline=replace(outline,geometry=(replace(outline.geometry[0],contours=(*outline.geometry[0].contours,hole)),))
    b=replace(board,features=(outline,fill,pad('p1',(-2,0),'copper:0'),pad('p2',(2,0),'copper:0')),
              nets=(Network('SIGNAL',('p1','p2')),))
    sp=BoardGeometry(b)
    assert len(connectivity(sp)['SIGNAL'])==2
    edited,result=route(b,['SIGNAL'],corners=90,allow_vias=False,width_mm=.2)
    assert result['nets'][0]['remaining_islands']==1
    rebuilt=BoardGeometry(edited)
    assert all(rebuilt.outline.covers(rebuilt.regions[i]) for i in result['added_ids'])


def test_incremental_check_replaces_stale_findings_and_vetoes_short(board):
    a=line('a','SIGNAL',(-1,0),(1,0))
    b=line('b','OTHER',(0,-1),(0,1),locked=True)
    changed=replace(board,features=(*board.features,a,b),
                    source=replace(board.source,object_ids={'a':'native-a','b':'native-b'}))
    old=BoardGeometry(board)
    prior=check_board(old)
    spatial=BoardGeometry(changed)
    fresh=check_board(spatial)
    incremental=check_board(spatial,previous=(old,prior))
    assert incremental.findings==fresh.findings
    result=score_board(spatial,fresh)
    assert result['gates']['short']==1 and result['score']<=59
    assert sum(len(d['metrics']) for d in result['dimensions'])==22
    assert any(m['score'] is None for d in result['dimensions'] for m in d['metrics'])
    reverted,removed=ripup(changed,ids=['a','b'])
    assert removed=={'removed_ids':['a'],'retained_locked_ids':['b']}
    assert all(f.code!='short' for f in check_board(BoardGeometry(reverted),previous=(spatial,fresh)).findings)
    fp=board.source.source_fingerprint
    native={'source_before':fp,'source_after':fp,
            'raw':[{'type':'fatal','errorType':'short-fixture','explanation':'fixture',
                    'objs':[{'primitiveId':'native-a'},'native-b']} ]}
    assert compare_native(changed,fresh,native,{'short-fixture':'short'})['matched'][0]['count']==1
    with pytest.raises(ValueError,match='指纹'):
        compare_native(changed,fresh,{**native,'source_after':'different'},{})


async def test_immutable_candidate_normal_service_entry_without_eda(tmp_path, board):
    service=Service(Settings(tmp_path,18767,'fixture'))
    loc=(-1.3,.4)
    geom=Geometry(oval=Oval(loc,.4,.25),filled=True)
    part=Feature('part','component',('copper:0',),(geom,),ref='U1',anchor_mm=loc)
    fixture=replace(board,features=(*board.features,part,pad('child',loc,'copper:0',owner_id=part.id)))
    try:
        mid=service.store.save_serialized('board-lab-mirror',BoardLabService.serialize(fixture))
        other=service.store.save_serialized('board-lab-mirror',BoardLabService.serialize(fixture))
        request={'mirror_id':mid,'component_ids':[part.id],'dx_mm':.1}
        a=await service.dispatch('board_lab.place',request)
        b=await service.dispatch('board_lab.place',{**request,'dy_mm':.25})
        assert a['state']==b['state']=='completed' and a['branch_id']!=b['branch_id']
        branch=a['branch_id']
        assert service.store.get(mid)['features'][-2]['anchor_mm']==list(loc)
        assert service.store.get(branch)['features'][-2]['anchor_mm'][0]==pytest.approx(-1.2)
        assert {r['branch_id'] for r in (await service.dispatch('board_lab.branches',{'mirror_id':mid}))['items']}=={a['branch_id'],b['branch_id']}
        with pytest.raises(ValueError,match='其他镜像'):
            await service.dispatch('board_lab.header',{'mirror_id':other,'branch_id':branch})
        compared=await service.dispatch('board_lab.compare',{'mirror_id':mid,'branch_id':branch})
        assert compared['branch_id']==branch and compared['delta']['via_delta']==0
        assert not service.extensions and not service.active_operations
    finally:
        service.store.db.close()

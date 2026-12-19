"""CPU rule-guided design. No EDA session or user project is needed."""
from dataclasses import replace

import pytest

from exiaor_eda_mcp.board_lab.mirror import read_mirror
from exiaor_eda_mcp.board_lab.rule_design import propose
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.board_lab.spatial import BoardGeometry, connectivity
from test_board_design import page, svc
from test_board_lab_m3 import Feature, Geometry, Network, Oval, board, line, pad
from test_board_lab_iterations import two_pads

TOP = 'copper:0'


def parts(board):
    features = list(board.features)
    for ref,x in (('R10',1),('R2',-1)):
        shape = Geometry(oval=Oval((x,0),.6,.6),filled=True)
        features.append(Feature(ref, 'component', (TOP,), (shape,), ref=ref, anchor_mm=(x,0),
                                footprint_ref='0603'))
        features.append(pad(ref+'.1', (x,0), TOP, owner_id=ref))
    return replace(board,features=tuple(features),nets=(Network('SIGNAL',('R2.1','R10.1')),))


def placement(**options):
    rules = dict(columns=2, gap_mm=.2, edge_mm=.2, pitch_x_mm=1.5)
    return dict(action='rule_place',component_ids=['R2','R10'],placement_rules={**rules, **options})


def routing(**options):
    return dict(action='rule_route',nets=['SIGNAL'],**options)


def save(svc, board):
    return svc.store.save_serialized('board-lab-mirror',BoardLabService.serialize(board))


def test_placement_uses_real_shapes_order_origin_and_child_transforms(board):
    source = parts(board)
    b, report, overlay = propose(source, placement())
    assert report['ready'] and report['eda_writes'] == 0
    assert {r['id'] for r in overlay} == {'R10','R10.1'}
    assert {f.anchor_mm for f in b.features if f.id.startswith('R10')} == {(.5,0)}
    assert source.features[-3].anchor_mm == (1,0)
    b, report, _ = propose(source,placement(origin_mm=[0,.5],pitch_x_mm=0,columns=1))
    assert report['ready'] and .8 <= report['placement_rules']['pitch_y_mm'] <= .802
    assert b.features[-1].anchor_mm == (0,.5)
    assert propose(source,placement(pitch_x_mm=2.000001))[0]=='no_change'


@pytest.mark.parametrize('options,reason',[
    (dict(pitch_x_mm=.5),'R2'),(dict(edge_mm=1.5),'板边'),
    (dict(origin_mm=(2.,0.)),'板边')])
def test_blocked_geometric_conflict(board,options,reason):
    status, report, overlay = propose(parts(board),placement(**options))
    assert status=='blocked' and not report['ready'] and reason in str(report['messages'])
    assert overlay


def test_placement_obstacles_locks_and_contacts(board):
    source = parts(board)
    hole = Feature('hole','npth',(TOP,),(Geometry(oval=Oval((.5,0),.4,.4),filled=True),))
    with_hole = replace(source,features=(*source.features,hole))
    assert '安装孔' in str(propose(with_hole,placement())[1]['messages'])
    fixed = {**placement(origin_mm=(1,0)), 'component_ids':['R2']}
    assert 'R10' in str(propose(source,fixed)[1]['messages'])
    locked = replace(source,features=(*source.features[:-1],replace(source.features[-1],locked=True)))
    with pytest.raises(ValueError,match='锁定'):
        propose(locked,placement())
    wired = replace(source,features=(*source.features,line('trace','SIGNAL',(1,0),(1.8,0))))
    assert '脱离' in str(propose(wired,placement())[1]['messages'])


@pytest.mark.parametrize('options',[dict(columns=0),dict(pitch_y_mm=-1),dict(edge_mm=float('nan')),
                                     dict(gap_mm=True),dict(bad_field=3)])
def test_placement_rejects_invalid_rules(board, options):
    with pytest.raises(ValueError):
        propose(parts(board),placement(**options))


def test_cpu_route_rules_and_already_connected(two_pads):
    candidate, info, geometry = propose(two_pads,routing(layers=['copper:1']))
    assert info['ready'] and info['new_tracks']==1 and info['new_vias']==0
    assert info['rule_evidence'][0]['preferred_mm']==.254
    assert info['rule_evidence'][0]['track_mm']==.152 and info['rule_evidence'][0]['edge_mm']==.3
    assert geometry[0]['before'] is None and geometry[0]['after']['kind']=='track'
    assert len(connectivity(BoardGeometry(candidate))['SIGNAL'])==1
    assert propose(candidate,routing())[0]=='no_change'
    status, blocked, _ = propose(two_pads,routing(layers=[TOP]))
    assert status=='blocked' and not blocked['ready'] and blocked['messages']


def test_missing_rules_and_pair_safety(two_pads,board):
    with pytest.raises(ValueError,match='分配网络'):
        propose(board,routing())
    with pytest.raises(ValueError,match='规则'):
        propose(replace(two_pads,rules={}),routing())
    with pytest.raises(ValueError,match='差分'):
        propose(replace(two_pads,nets=(replace(two_pads.nets[0],differential_pair='D'),)),routing())
    with pytest.raises(ValueError,match='首选'):
        propose(two_pads,routing(width_mm=.05))
    two_pads.rules['net_rules']['SIGNAL']['layers'][TOP]['clearances_mm'].pop('trackToPad')
    with pytest.raises(ValueError,match='净空'):
        propose(two_pads,routing())


async def test_preview_is_non_persistent_and_exactly_once(svc,two_pads,monkeypatch):
    mid = save(svc,two_pads)
    opts = dict(mirror_id=mid,**routing())
    op = 'board_lab.route'
    count = lambda: svc.store.db.execute('SELECT count(*) FROM artifacts').fetchone()[0]
    previous = count()
    preview = await svc.dispatch(op,opts)
    assert preview['state']=='preview' and count()==previous
    submit = dict(opts,plan_token=preview['plan_token'])
    for changed in [dict(layers=[TOP]),dict(mirror_id=save(svc,two_pads))]:
        with pytest.raises(ValueError,match='失效'):
            await svc.dispatch(op,{**submit,**changed})
    def no_recalculation(*args):
        pytest.fail('must save the exact reviewed geometry')
    monkeypatch.setattr('exiaor_eda_mcp.board_lab.rule_design.route',no_recalculation)
    final = await svc.dispatch(op,submit)
    assert final['state']=='completed' and final['result']['eda_writes']==0
    stored = svc.store.get(final['branch_id'])
    assert 'geometry' not in stored['candidate']['result']
    assert stored['candidate']['operation']=='rule_route'
    assert len(connectivity(BoardGeometry(read_mirror(stored)))['SIGNAL'])==1
    assert len(connectivity(BoardGeometry(read_mirror(svc.store.get(mid))))['SIGNAL'])==2
    with pytest.raises(ValueError,match='失效'):
        await svc.dispatch(op,submit)


async def test_preview_expiry_and_blocked_save(svc,board,monkeypatch):
    mid = save(svc,parts(board))
    op = 'board_lab.place'
    denied = await svc.dispatch(op,dict(mirror_id=mid,**placement(pitch_x_mm=.4)))
    assert denied['state']=='blocked' and 'plan_token' not in denied
    params = dict(mirror_id=mid,**placement())
    preview = await svc.dispatch(op,params)
    monkeypatch.setattr('exiaor_eda_mcp.board_lab.service.perf_counter',lambda:float('inf'))
    with pytest.raises(ValueError,match='失效'):
        await svc.dispatch(op,dict(params,plan_token=preview['plan_token']))


async def test_ui_select_preview_invalidate_and_save(qapp,page,svc,board):
    mid = save(svc,parts(board))
    data = svc.store.get(mid)
    page.set_snapshot(dict(data['header'],mirror_id=mid),data['features'])
    for _ in range(12):
        qapp.processEvents()
    requests = []
    page.request.connect(lambda op,args:requests.append((op,args)))
    w = page.workspace
    d = page.rule_panel
    w.buttons['place'].click()
    page.canvas.selected_ids={'R10.1'}
    d.from_canvas()
    assert d.selected()==['R10']
    d.similar.click()
    assert d.selected()==['R2','R10']
    d.px.setValue(1.5)
    d.preview.click()
    op,params = requests[-1]
    page.accept(op,await svc.dispatch(op,params),params)
    assert d.save.isEnabled() and page.canvas.diff_paths
    d.edge.setValue(.3)
    assert not d.save.isEnabled() and not page.canvas.diff_paths
    w.buttons['route'].click()
    d.items.item(0).setSelected(True)
    d.vias.setChecked(True)
    d.preview.click()
    op,params = requests[-1]
    assert params['allow_vias']
    page.accept(op,await svc.dispatch(op,params),params)
    assert d.save.isEnabled() and '实际线宽 0.254' in d.summary.text()
    assert page.canvas.diff_paths[0][3] == .254
    d.save.click()
    op,params = requests[-1]
    response = await svc.dispatch(op,params)
    page.accept(op,response,params)
    assert response['state']=='completed' and page._auto_check

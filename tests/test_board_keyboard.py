"""Keyboard collaboration never creates or mutates a native document."""
from dataclasses import replace
import json
import struct

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from exiaor_eda_mcp.board_lab.ir import Feature, Geometry, Oval, _feature
from exiaor_eda_mcp.board_lab.keyboard import KeyBoard, validate_placement
from exiaor_eda_mcp.board_lab.service import BoardLabService
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_board_lab import BoardLabPage
from exiaor_eda_mcp.desktop_key_fixture import build_fixture, read_fixture, match_sample
from exiaor_eda_mcp.desktop_key_mapping import SwitchMesh
from exiaor_eda_mcp.desktop_key_plan import KeyPlan
from exiaor_eda_mcp.desktop_keyboard import KeyboardDialog
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.service import Service
from test_board_lab_m3 import board


@pytest.fixture
def doc():
    obj = 'v -2 -1 0\nv 2 -1 0\nv 2 1 0\nv -2 1 0\nv 0 0 2\nf 1 2 3 4\nf -1 -2 -3'
    return dict(schema='keypcb/1', units='mm', outline=[[0,0],[32,0],[32,8],[28,8],[28,16],[0,16]],
                holes=[[4,4,2]], models={'T':dict(name='sample', obj=obj, footprint='T',
                    pads=[['1',-2,0,1,1,'RECT'], ['2',2,0,1,1,'ELLIPSE']])},
                parts=[dict(ref=uid, at=[x,10], model='T', fixed=uid=='U1')
                       for uid,x in [('S1',5),('S2',13),('U1',22)]])


@pytest.fixture
def setup(doc):
    return build_fixture(doc)


@pytest.fixture
def mirror(board, setup):
    b, meshes, selection, source = setup
    from exiaor_eda_mcp.board_lab.ir import Contour
    edge = Contour((0,0),((32,0),(32,16),(0,16)),True)
    rows = [Feature('edge','outline',('outline',),(Geometry((edge,)),))]
    for uid, f in b.parts.items():
        rows.append(f)
        for i, dx in enumerate([-2,2]):
            at = f.anchor_mm[0]+dx, f.anchor_mm[1]
            rows.append(Feature(f'{uid}:{i}', 'pad', f.layers, (Geometry(oval=Oval(at,1,1)),),
                                ref=f.ref, owner_id=uid, number=str(i), anchor_mm=at))
    rows.append(Feature('restricted','keepout',('copper:0',),(Geometry(oval=Oval((10,4),2,2)),),
                        native_keepout_rules=('component',)))
    return replace(board, features=tuple(rows), outline_bounds_mm=(0,0,32,16))


def test_mesh_sample_and_projection(setup):
    b,m,keys,_ = setup
    assert m['S1'].z == (0,2) and len(m['S1'].triangles) == 3
    assert b.envelopes['S1'].bounds == (2.5,9,7.5,11)
    assert keys == ['S1','S2']
    assert not b.check(dict(S1=[5,10],S2=[13,10]),.5)
    assert '安装孔' in b.check(dict(S1=[4,4]),.5)['S1']
    assert '板边' in str(b.check(dict(S1=[26,10]),0))
    assert '板边' in str(b.check(dict(S1=[2.8,10]),.5))
    assert b.check(dict(S1=[22,10]),.5)['S1']==['U1']
    assert b.check(dict(S1=[11,10],S2=[13,10]),.5)=={'S1':['S2'],'S2':['S1']}
    assert '锁定' in str(b.check(dict(U1=[22,6]),.5))


@pytest.mark.parametrize('bad', [b'v nan 1 3\nf 1 1 1',b'v 0 1 2\nf 1 2 3',b'f 0 0 0',b'mtllib foo.mtl'])
def test_mesh_requires_real_geometry(bad):
    with pytest.raises(ValueError):
        SwitchMesh.parse('a.obj',bad)


def test_stl_and_bounds(tmp_path):
    verts=[(0,0,0),(0,1,0),(1,0,0),(1,0,0),(0,1,0),(1,1,1)]
    binary = bytes(80)+struct.pack('<I',2)
    for i in (0,3):
        binary+=bytes(12)+b''.join(struct.pack('<fff',*v) for v in verts[i:i+3])+bytes(2)
    path=tmp_path/'a.stl'
    path.write_bytes(binary)
    assert SwitchMesh.load(path).z==(0,1)
    path.write_text(''.join('vertex %d %d %d\n'%v for v in verts))
    assert SwitchMesh.load(path).z==(0,1)
    with pytest.raises(ValueError):
        SwitchMesh.parse('a.stl',b'vertex 0 0 0')


@pytest.mark.parametrize('bad', [None,{},[1],[1,False],[2,float('nan')],['1',1],[1,1e10]])
def test_invalid_proposals_are_atomic(setup,bad):
    b,_,keys,src=setup
    plan=KeyPlan(b,keys,src)
    with pytest.raises(ValueError):
        plan.accept(json.dumps(dict(base=plan.base(),targets_mm={'S2':[13,9],'S1':bad})))
    assert not plan.changed()


def test_exchange_rejects_stale_locked_and_unknown(setup):
    b,_,keys,src=setup
    plan=KeyPlan(b,keys,src)
    note=json.loads(plan.exchange())
    assert note['fixed'] and note['keys']['S1']['model']['digest'] and note['outline']
    edit = note['proposal']
    edit['targets_mm']['S2']=[14,10]
    plan.accept(json.dumps(edit))
    assert plan.changed()=={'S2':(14,10)}
    with pytest.raises(ValueError,match='变化'):
        plan.accept(json.dumps(note))
    plan.pin('S2')
    for uid in ('S2','U1','other'):
        with pytest.raises(ValueError):
            plan.accept(json.dumps(dict(base=plan.base(),targets_mm={uid:[6,6]})))
    with pytest.raises(ValueError,match='重复'):
        plan.accept('{"base":"x","base":"y"}')
    plan.align(2,7,7)
    assert plan.targets['S2']==(14,10)
    assert plan.payload()['component_ids']==['S2']


def test_reregister_and_nearest(setup):
    b,_,keys,src=setup
    plan=KeyPlan(b,keys,src)
    plan.change({'S2':(22,10)})
    pos=b.nearby('S2',plan.targets,.5,.25)
    assert pos in ((22,7.5),(22,12.5))
    plan.change({'S2':pos})
    assert not b.check(plan.targets,.5)
    plan.history()
    assert b.check(plan.targets,.5)
    plan.history(True)
    assert plan.targets['S2']==pos
    with pytest.raises(ValueError):
        b.nearby('U1',plan.targets,.5,.25)


async def test_candidate_service_checks_models_and_moves_only_children(tmp_path,mirror,setup):
    save_flags(tmp_path,{'board_lab':True})
    service=Service(Settings(tmp_path,18767,'fixture'))
    try:
        mid=service.store.save_serialized('board-lab-mirror',BoardLabService.serialize(mirror))
        b,meshes,ids,src=setup
        plan=KeyPlan(b,ids,src)
        plan.change({'S1':(6,10)})
        p=dict(mirror_id=mid, **plan.payload())
        for bad in (dict(mechanical=None), dict(key_positions_mm={'S1':[22,10]}),
                    dict(key_positions_mm={'S1':[10,4]}),dict(component_ids=['S2']),dict(dx_mm=2)):
            with pytest.raises(ValueError):
                await service.dispatch('board_lab.place',{**p,**bad})
        result=await service.dispatch('board_lab.place',p)
        assert result['state']=='completed'
        assert result['result']['mechanical']['models']['S1']==meshes['S1'].digest
        def at(key):
            return {r['id']:r['anchor_mm'] for r in service.store.get(key)['features']}
        a,c=at(mid),at(result['branch_id'])
        assert a['S1']==[5,10] and a['S1:0']==[3,10]
        assert c['S1']==[6,10] and c['S1:0']==[4,10]
        assert a['S2']==c['S2'] and a['U1']==c['U1']
    finally:
        service.store.db.close()


def test_backend_preserves_angle_and_locks(mirror,setup):
    _,meshes,_,_=setup
    rows=tuple(replace(f,locked=True) if f.id=='S1:0' else replace(f,rotation_deg=90) if f.id=='S1' else f
               for f in mirror.features)
    b=KeyBoard(rows,mirror.layers)
    assert '未核对' in str(b.check({'S1':[5,10]},.5))
    models={'S1':meshes['S1'].evidence()}
    b.attach(models)
    assert b.bodies['S1'].bounds==(4,8,6,12)
    with pytest.raises(ValueError,match='锁定'):
        validate_placement(replace(mirror,features=rows),{'S1':[7,10]},dict(gap_mm=.5,models=models))
    with pytest.raises(ValueError,match='板框'):
        KeyBoard(rows[1:],mirror.layers)
    with pytest.raises(ValueError):
        b.attach({'S1':dict(models['S1'],z=[0,0])})


def test_dialog_drag_conflict_pin_and_save(qapp,tmp_path,doc):
    page=BoardLabPage(lambda:None,lambda:None,dict)
    source=tmp_path/'sample.keypcb.json'
    source.write_text(json.dumps(doc))
    d=KeyboardDialog(page,*read_fixture(source),fixture=str(source))
    d.show()
    qapp.processEvents()
    canvas=d.canvas
    def drag(start,end):
        point=lambda at: canvas.transform.map(QPointF(*at)).toPoint()
        QTest.mousePress(canvas,Qt.MouseButton.LeftButton,pos=point(start))
        QTest.mouseMove(canvas,point(end))
        QTest.mouseRelease(canvas,Qt.MouseButton.LeftButton,pos=point(end))
        qapp.processEvents()
    drag((5,10),(22,10))
    assert 'U1' in d.status.text() and not d.submit.isEnabled()
    d.resolve.click()
    assert d.submit.isEnabled()
    d.undo.click()
    assert not d.submit.isEnabled()
    d.redo.click()
    fixed=d.plan.targets['S1']
    d.pin.click()
    drag(fixed,(5,10))
    assert d.plan.targets['S1']==fixed
    with pytest.raises(ValueError):
        d.save_sample(str(source))
    dest=tmp_path/'edited.keypcb.json'
    d.gap.setValue(.25)
    d.save_sample(str(dest))
    saved,_,keys,src=read_fixture(dest)
    assert saved.parts['S1'].anchor_mm==fixed
    reopened=KeyPlan(saved,keys,src)
    assert reopened.pinned=={'S1'} and reopened.gap==.25
    d.close()
    page.close()


def test_match_holes_use_drill_and_land_registration(doc,setup):
    b,_,keys,_=setup
    doc['parts'][1]['at'][0]+=1
    sample,meshes,_,_=build_fixture(doc)
    mapped,moved=match_sample(b,keys,sample,meshes,keys)
    assert len(mapped)==3 and moved=={'S2':(14,10)}
    doc['models']['T']['pads'][0][1]+=.06
    with pytest.raises(ValueError,match='焊盘'):
        match_sample(b,keys,build_fixture(doc)[0],meshes,keys)
    doc['holes'][0][2]+=.4
    with pytest.raises(ValueError,match='安装孔'):
        match_sample(b,keys,build_fixture(doc)[0],meshes,keys)


def test_npth_uses_actual_drill_even_with_thin_copper(mirror):
    hole=Feature('hole','pad',('copper:0','copper:1'),(Geometry(oval=Oval((20,4),.06,2.4)),),
                 hole=Geometry(oval=Oval((20,4),2.4,2.4)),plated=False)
    b=KeyBoard((*mirror.features,hole),mirror.layers)
    label,shape=b.obstacles['hole']
    assert label=='安装孔' and shape.bounds==pytest.approx((18.8,2.8,21.2,5.2))
    assert '安装孔' in b.check({'S2':[16.8,4]},.1)['S2']


def test_mirror_dialog_guard_and_dispatch(qapp,mirror,setup):
    raw=json.loads(BoardLabService.serialize(mirror))
    page=BoardLabPage(lambda:None,lambda:None,dict)
    page.set_snapshot(dict(raw['header'],mirror_id='test'),raw['features'])
    for _ in range(8):
        qapp.processEvents()
    page._connected=True
    sent=[]
    page.request.connect(lambda kind,values:sent.append((kind,values)))
    b=KeyBoard(tuple(map(_feature,page.studio.raw)),mirror.layers)
    _,meshes,ids,source=setup
    b.attach({k:m.evidence() for k,m in meshes.items()})
    d=KeyboardDialog(page,b,meshes,ids,source)
    d.change({'S1':(6,10)})
    original=page.epoch
    page.epoch='different'
    d.apply()
    assert '已变化' in d.status.text() and not sent
    page.epoch=original
    d.apply()
    assert all(k in ('board_lab.experiment.view','board_lab.place') for k,_ in sent)
    sent = [(k,p) for k,p in sent if k=='board_lab.place']
    assert len(sent)==1
    assert sent[0][1]['action']=='key_layout' and sent[0][1]['mirror_id']=='test'
    page.close()

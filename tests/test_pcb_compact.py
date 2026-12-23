"""Two distinct receipts, checked target order, and no writes in planning."""
from copy import deepcopy
from math import sqrt

import pytest

from exiaor_eda_mcp.pcb_compact_proof import check_pad
from exiaor_eda_mcp.pcb_partial_geometry import MM, devices, inventory
from test_pcb_partial import Host, file_report, part, row


class CompactHost(Host):
    def __init__(self):
        super().__init__(1000)
        parts = [part('A',800,310), part('B',15,300), part('C',400,300), part('D',600,300)]
        self.scene['devices'] = parts
        self.boxes = {}
        poly = self.scene['records'][0]
        poly['properties']['polyType'] = 'NORMAL'
        self.scene['records'] = [poly, row('LAYER','l',layerId=11,layerType='OUTLINE',use=True,locked=False),
                                 row('PAD_NET','n',padNet='N'),
                                 row('FILL','f',layerId=12,path=[['R',780,510,45,200,0,0]],width=1,fillStyle='SOLID')]
        for c in parts:
            ref,x,y = c['Designator'],c['X'],c['Y']
            c['Pads'][0]['padNumber'] = '1'
            pad = c['pad_geometry'][0]
            pad.update(PadNumber='1',Pad=['RECT',10.,10.,0],Layer=1,PrimitiveType='ComponentPad',PrimitiveLock=False,
                       ParentComponentPrimitiveId=ref,Hole=None,Rotation=0,X=x+1)
            self.boxes[ref+'p'] = dict(minX=x-4,maxX=x+6,minY=y-5,maxY=y+5)
            self.scene['records'].append(row('COMPONENT',ref,x=x,y=y,layerId=1,locked=False,angle=0,groupId=0))
            self.scene['records'].append(row('ATTR',ref+'a',key='Designator',angle=0,x=x+5,y=y-30,
                keyVisible=False,valueVisible=False,layerId=3,parentId=ref))
        self.data['snap'] = deepcopy(self.scene)
        h = 900*MM/(1+sqrt(2))
        self.p.update(mode='compact_board',board=dict(x_mm=50*MM,y_mm=500*MM-h,width_mm=900*MM,height_mm=h),
                      placements=[dict(ref='B',x_mm=65*MM,y_mm=300*MM),
                                  dict(ref='C',x_mm=600*MM,y_mm=300*MM,rotation=180),
                                  dict(ref='D',x_mm=400*MM,y_mm=300*MM)],
                      edge_refs=['B'],left_edge_refs=['B'],on_board_refs=['B','C','D'],
                      half_turn_refs=['C'],allow_staging=True)
        self.target = {k:self.p[k] for k in ('session','project_id','document_id','mode')}

    async def api_reads(self,p,calls):
        return [deepcopy(self.boxes[a[0][0]]) for path,a in calls if path=='pcb_Primitive.getPrimitivesBBox']

    async def api(self,p,path,args=None):
        rows = inventory(self.scene)
        poly = rows['POLY','outline']
        _,x,y,w,h,_,_ = poly['path']
        if path=='pcb_PrimitivePolyline.getAll':
            return [dict(PrimitiveId='outline',PrimitiveType='Polyline',Layer=11,LineWidth=10,
                         PrimitiveLock=False,Polygon=dict(source=poly['path']))]
        if path=='pcb_Primitive.getPrimitivesBBox':
            return dict(minX=x-5,minY=y-h-5,maxX=x+w+5,maxY=y+5)
        if path=='pcb_ManufactureData.getPcbInfoFile':
            return file_report(f'板子尺寸: {w*MM:.3f}mm x {h*MM:.3f}mm')
        if path=='pcb_PrimitiveComponent.get':
            return deepcopy(devices(self.scene)[args[0]])
        if path=='pcb_MathPolygon.createPolygon':
            self.polygon = args[0]
            return {'$handle':'shape','source':self.polygon}
        self.writes.append(path)
        self.scene['fingerprint'] = str(len(self.writes))
        if path=='pcb_PrimitivePolyline.modify':
            assert args==['outline',{'polygon':{'$handle':'shape'}}]
            poly['path']=self.polygon
            if self.fault=='size':
                poly['path']=list(self.polygon)
                poly['path'][3]+=2
            if self.fault=='fill':
                rows['FILL','f']['width']+=1
            return True
        if path=='pcb_Document.save':
            return True
        assert path=='pcb_PrimitiveComponent.modify'
        ref,pos=args
        c=devices(self.scene)[ref]
        flip='rotation' in pos
        angle=pos.get('rotation',c['Rotation'])
        for box in [c['bbox'],self.boxes[ref+'p']]:
            old=box.copy()
            for k in 'XY':
                for side,other in [('min','max'),('max','min')]:
                    offset=old[(other if flip else side)+k]-c[k]
                    box[side+k]=pos[k.lower()]+(-offset if flip else offset)
        pad=c['pad_geometry'][0]
        attr=rows['ATTR',ref+'a']
        for k in 'XY':
            delta=pos[k.lower()]-c[k]
            attr[k.lower()]=pos[k.lower()]+(attr[k.lower()]-c[k])*(-1 if flip else 1)
            pad[k]=pos[k.lower()]+(pad[k]-c[k])*(-1 if flip else 1)
            c[k]+=delta
        pad['Rotation']=c['Rotation']=attr['angle']=angle
        rows['COMPONENT',ref].update(x=c['X'],y=c['Y'],angle=angle)
        if self.fault=='changed_pad':
            pad['Net']='other'
        if self.fault=='moved_fixed':
            devices(self.scene)['A']['X']+=1
        if self.fault=='timeout':
            raise TimeoutError('unknown')
        return True

    async def execute(self,plan,**extra):
        fields=dict(self.target,plan_id=plan['plan_id'],stage=plan['stage'])
        if plan['stage']=='placement':
            fields.update(on_board_refs=plan['on_board_refs'],half_turn_refs=plan['half_turn_refs'],allow_staging=True)
        else:
            fields.update(placement_plan_id=plan['placement_plan_id'],confirm_outline=plan['after'])
        fields.update(extra)
        return await self.pcb_placement_apply(dict(fields,exclusive_editor_control=True))

    async def placed(self):
        plan=await self.pcb_placement_optimize(self.p)
        assert plan['state']=='ready' and len(plan['temporary_steps'])==1 and not self.writes
        r=await self.execute(plan)
        assert r['state']=='completed' and r['outline_unchanged'] and r['verified'] and not r['save_attempted']
        assert self.writes==['pcb_PrimitiveComponent.modify']*4
        return dict(self.target,placement_plan_id=plan['plan_id'],snapshot_id=r['snapshot_id'])


@pytest.mark.asyncio
@pytest.mark.parametrize('save',[True,False])
async def test_separate_shrink_receipt(save):
    h=CompactHost()
    p=await h.placed()
    plan=await h.pcb_placement_optimize(p)
    assert plan['stage']=='shrink' and plan['changes']==1 and not plan['targets']
    with pytest.raises(ValueError):
        await h.execute(plan,confirm_outline=plan['before'])
    result=await h.execute(plan,save=save)
    assert result['verified'] and result['outline_verified'] and result['saved'] is save
    assert h.writes[4:]==['pcb_PrimitivePolyline.modify']+['pcb_Document.save']*save
    with pytest.raises(ValueError):
        await h.execute(plan)


@pytest.mark.asyncio
async def test_cycle_requires_permission():
    h=CompactHost()
    h.p['allow_staging']=False
    plan=await h.pcb_placement_optimize(h.p)
    assert not h.writes and plan['issues'][0]['rule']=='occupied_translation_cycle' and 'plan_id' not in plan


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['top','aspect','offset','overhang','angle','fixed','routed','lock','group'])
async def test_scope(change):
    h=CompactHost()
    p=h.p
    if change=='top':
        p['board']['y_mm']+=.1
    if change=='aspect':
        p['board']['width_mm']-=.5
    if change=='offset':
        p['placements'][0]['x_mm']+=.1
    if change=='overhang':
        p['edge_refs']=[]
    if change=='angle':
        p['placements'][1]['rotation']=90
    if change=='fixed':
        p['on_board_refs'].append('A')
    if change=='routed':
        h.scene['records'].append(row('LINE','l'))
    if change=='lock':
        devices(h.scene)['B']['PrimitiveLock']=True
    if change=='group':
        inventory(h.scene)['COMPONENT','C']['groupId']=1
    h.data['snap']=deepcopy(h.scene)
    with pytest.raises(ValueError):
        await h.pcb_placement_optimize(p)
    assert not h.writes


@pytest.mark.asyncio
@pytest.mark.parametrize('fault',['timeout','moved_fixed','changed_pad'])
async def test_no_shrink_or_replay_after_failure(fault):
    h=CompactHost()
    plan=await h.pcb_placement_optimize(h.p)
    h.fault=fault
    result=await h.execute(plan)
    assert result['state']=='needs_review' and not result['save_attempted']
    with pytest.raises(ValueError):
        await h.pcb_placement_optimize(dict(h.target,snapshot_id='snap',placement_plan_id=plan['plan_id']))
    with pytest.raises(ValueError):
        await h.execute(plan)
    assert set(h.writes)=={'pcb_PrimitiveComponent.modify'}


@pytest.mark.asyncio
@pytest.mark.parametrize('extra',[dict(save=True),dict(half_turn_refs=[]),dict(on_board_refs=['C']),
                                  dict(allow_staging=False),dict(stage='shrink')])
async def test_apply_checks_scope_again(extra):
    h=CompactHost()
    plan=await h.pcb_placement_optimize(h.p)
    with pytest.raises(ValueError):
        await h.execute(plan,**extra)
    assert not h.writes


@pytest.mark.asyncio
@pytest.mark.parametrize('fault',['size','fill'])
async def test_unexpected_cut_blocks_save(fault):
    h=CompactHost()
    plan=await h.pcb_placement_optimize(await h.placed())
    h.fault=fault
    result=await h.execute(plan,save=True)
    assert result['state']=='needs_review' and not result['save_attempted']


@pytest.mark.asyncio
async def test_second_shrink_plan_cannot_retry_the_first_receipt():
    h=CompactHost()
    p=await h.placed()
    first=await h.pcb_placement_optimize(p)
    other=await h.pcb_placement_optimize(p)
    h.boxes['Bp']['minX']+=1
    failed=await h.execute(first)
    assert failed['state']=='failed'
    h.boxes['Bp']['minX']-=1
    with pytest.raises(ValueError, match='already attempted'):
        await h.execute(other)
    assert set(h.writes)=={'pcb_PrimitiveComponent.modify'}


@pytest.mark.asyncio
async def test_stale_fingerprint_blocks_second_stage():
    h=CompactHost()
    p=await h.placed()
    h.scene['fingerprint']='external'
    with pytest.raises(ValueError):
        await h.pcb_placement_optimize(p)
    assert set(h.writes)=={'pcb_PrimitiveComponent.modify'}


def test_slot_must_fit_both_axes():
    host=CompactHost()
    c=devices(host.scene)['B']
    pad=dict(c['pad_geometry'][0],Hole=['SLOT',5,17],Pad=['OVAL',10,20],HoleRotation=90,
             Metallization=True,Layer=12,HoleOffsetX=0,HoleOffsetY=0)
    box=dict(minX=11,maxX=21,minY=290,maxY=310)
    check_pad(pad,c,box)
    for wrong in [dict(Hole=['SLOT',5,21]),dict(HoleOffsetX=3),dict(HoleRotation=0),dict(Metallization=False)]:
        with pytest.raises(ValueError):
            check_pad(dict(pad,**wrong),c,box)

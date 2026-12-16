"""Scoped cleanup cannot silently expand targets, shrink fonts or move anchors."""
from copy import deepcopy
import importlib

import pytest

from exiaor_eda_mcp import visual
from test_connected_workflows import Host,ARGS,record


def module():
    return importlib.import_module('exiaor_eda_mcp.local_cleanup_workflows')


class CleanupHost(Host):
    def __init__(self,tmp_path):
        super().__init__(tmp_path)
        self.rows += [record('ATTR','label',parentId='a',key='Name',value='R',valueVisible=True,keyVisible=False,x=0,y=-2,fontSize=5,rotation=0),
                      record('ATTR','outside',parentId='b',key='Name',value='B',valueVisible=True,keyVisible=False,x=80,y=-20,fontSize=5,rotation=0)]
        self.ignore_font=False;self.fail_attr=False;self.drift_anchor=False
        self.w.visual_scene=self.scene
        self.w.visual_image=self.image

    async def scene(self,p):
        snapshot=await self.w.capture(p)
        objects=[{'id':'a','kind':'body','bbox':{'minX':-5,'maxX':15,'minY':-5,'maxY':7}},
                 {'id':'b','kind':'body','bbox':{'minX':35,'maxX':45,'minY':35,'maxY':45}}]
        for row in self.rows:
            if row['type'] not in ('ATTR','TEXT'):continue
            props=row['properties'];x,y=props['x'],-props['y'];size=props['fontSize']
            objects.append({'id':row['id'],'kind':'text','parent_id':props.get('parentId'),'x':x,'y':y,'text':props['value'],'movable':row['type']=='ATTR',
                            'bbox':{'minX':x,'maxX':x+size*2,'minY':y,'maxY':y+size}})
        return {'document':snapshot['document'],'fingerprint':snapshot['fingerprint'],'objects':objects,'warnings':[], 'conflicts':visual.conflicts(objects)}

    async def image(self,p):
        return {'path':'native.png','fingerprint':(await self.w.capture(p))['fingerprint'],'scope':'current viewport','base64':'image payload'}

    async def call(self,session,method,payload):
        if method=='schematic.native':
            assert payload=={'project_id':'project','document_id':'doc','mode':'review'}
            return {'document':{'id':'doc','project_id':'project','type':1},'canvas':{'state':'ready'},
                    'persistence':{'state':'non_folder'},'overlaps':{'state':'clear','checked':len(self.parts),'count':0,'unchecked':0}}
        if method=='documents.list':return await super().call(session,method,payload)
        if method=='api.read_batch':
            return await super().call(session,method,payload)
        path,args=payload['path'],payload['args']
        if path=='sys_FileManager.setDocumentSource':
            from exiaor_eda_mcp.document_source import parse_source
            self.writes.append((path,args));self.rows=parse_source(args[0],{},'sch')['records'];return True
        if path=='sch_PrimitiveAttribute.get':
            row=next(r for r in self.rows if r['id']==args[0]);props=row['properties']
            return {'PrimitiveId':row['id'],'Key':props['key'],'Value':props['value'],'FontSize':props['fontSize'],'X':props['x'],'Y':-props['y'],'Rotation':0,'ValueVisible':True,'KeyVisible':False}
        if path=='sch_PrimitiveAttribute.modify':
            self.writes.append((path,deepcopy(args)))
            if self.fail_attr:raise TimeoutError('uncertain attribute')
            row=next(r for r in self.rows if r['id']==args[0]);props=row['properties']
            for field,value in args[1].items():
                if field=='fontSize':
                    if not self.ignore_font:props[field]=value
                else:props[field]=-value if field=='y' else value
            if self.drift_anchor:self.pins['b'][0]['X']+=5
            return await self.call(session,method,{**payload,'path':'sch_PrimitiveAttribute.get','args':[args[0]]})
        return await super().call(session,method,payload)


@pytest.mark.asyncio
async def test_scoped_cleanup_moves_only_selected_label_enforces_font_and_returns_native_image(tmp_path):
    host=CleanupHost(tmp_path)
    try:
        original=deepcopy(next(r for r in host.rows if r['id']=='outside'))
        plan=await module().local_cleanup_plan(host.w,{**ARGS,'primitive_ids':['label']})
        assert not host.writes and plan['state']=='planned'
        assert plan['changes'][0]['after']['fontSize']==10
        result=await module().local_cleanup_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        assert result['state'] in ('completed','needs_review'),result
        label=next(r for r in host.rows if r['id']=='label')['properties']
        assert label['fontSize']==10 and label['value']=='R' and (label['x'],label['y'])!=(0,-2)
        assert next(r for r in host.rows if r['id']=='outside')==original
        assert result['verification']['electrical_anchors_preserved']
        assert result['native_image']['path']=='native.png'
        assert 'base64' not in result['native_image'] and result['current_state_verified'] is True
    finally:host.close()


@pytest.mark.asyncio
async def test_free_text_uses_bounded_patch_and_preserves_content_and_other_primitives(tmp_path):
    host=CleanupHost(tmp_path)
    try:
        host.rows.append(record('TEXT','note',x=0,y=0,fontSize=5,value='Keep exact content',rotation=0))
        outside=deepcopy([r for r in host.rows if r['id']!='note'])
        plan=await module().local_cleanup_plan(host.w,{**ARGS,'primitive_ids':['note']})
        result=await module().local_cleanup_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        assert result['state'] in ('completed','needs_review'),result
        current=next(r for r in host.rows if r['id']=='note')['properties']
        assert current['value']=='Keep exact content' and current['fontSize']==10
        assert [(r['type'],r['id'],r['properties']) for r in host.rows if r['id']!='note']==[(r['type'],r['id'],r['properties']) for r in outside]
        assert sum(path=='sys_FileManager.setDocumentSource' for path,args in host.writes)==1
    finally:host.close()


class PortHost(CleanupHost):
    def __init__(self,tmp_path):
        super().__init__(tmp_path)
        self.parts={'p':{'PrimitiveId':'p','ComponentType':'netport','X':0,'Y':0,'Rotation':0,'Net':'SIGNAL','UniqueId':'uidp','Designator':'P1'}}
        self.pins={'p':[{'X':0,'Y':0,'Rotation':0,'PinNumber':'1','PinName':'SIGNAL','NoConnected':False,'PinShape':'line','PinLength':10,'pinType':'passive'}]}
        self.rows=[record('DOCHEAD','head',uuid='doc',docType='SCH_PAGE'),record('COMPONENT','p',x=0,y=0,rotation=0),
                   record('ATTR','name',parentId='p',key='Name',value='SIGNAL',valueVisible=True,keyVisible=False,x=45,y=-2,rotation=0,fontSize=5,align='LEFT_BOTTOM'),
                   record('WIRE','w',net='SIGNAL'),record('LINE','line',lineGroup='w',startX=-40,startY=0,endX=0,endY=0)]
        self.drift_body_after_font=False

    async def scene(self,p):
        from test_port_layout import fixture
        scene,_=fixture();objects=scene['objects'];part=self.parts['p']
        if part['Rotation']==180:
            objects[0]['bbox']={'minX':9.5,'maxX':40.5,'minY':-5.5,'maxY':5.5};objects[1]['points']=[[0,0],[10,0]]
        props=next(r for r in self.rows if r['id']=='name')['properties'];x,y=props['x'],-props['y'];scale=props['fontSize']/5
        objects[2].update(x=x,y=y,text='SIGNAL',bbox={'minX':x,'maxX':x+35*scale,'minY':y,'maxY':y+6*scale})
        snap=await self.w.capture(p)
        return {**scene,'document':snap['document'],'fingerprint':snap['fingerprint'],'warnings':[],'conflicts':visual.conflicts(objects)}

    async def call(self,session,method,payload):
        if method=='netport.geometry':
            self.writes.append((method,deepcopy(payload)));pose=payload['pose'];self.parts['p'].update(X=pose['x'],Y=pose['y'],Rotation=pose['rotation'])
            self.pins['p'][0]['Rotation']=pose['rotation']
            next(r for r in self.rows if r['id']=='p')['properties'].update(x=pose['x'],y=-pose['y'],rotation=pose['rotation']);return True
        if method in ('documents.list','schematic.native'):return await super().call(session,method,payload)
        if method=='api.read_batch':return await super().call(session,method,payload)
        path,args=payload['path'],payload['args']
        if path=='sch_PrimitiveAttribute.getAll':return [await self.call(session,method,{**payload,'path':'sch_PrimitiveAttribute.get','args':['name']})]
        if path=='sch_PrimitiveAttribute.get':
            result=await super().call(session,method,payload);return {**result,'AlignMode':6}
        if path=='sch_PrimitiveAttribute.modify':
            payload=deepcopy(payload);payload['args'][1].pop('alignMode',None)
            result=await super().call(session,method,payload)
            if 'fontSize' in args[1] and self.drift_body_after_font:next(r for r in self.rows if r['id']=='p')['properties']['rotation']=90
            return result
        return await super().call(session,method,payload)


@pytest.mark.asyncio
@pytest.mark.parametrize('drift',[False,True])
async def test_port_cleanup_reuses_anchor_preserving_layout_and_checks_later_font_side_effects(tmp_path,drift):
    host=PortHost(tmp_path)
    try:
        host.drift_body_after_font=drift
        plan=await module().local_cleanup_plan(host.w,{**ARGS,'primitive_ids':['p'],'mode':'ports'})
        assert plan['state']=='planned',plan
        result=await module().local_cleanup_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        if drift:assert result['state']=='partial',result
        else:
            assert result['state']=='completed',result
            assert host.parts['p']['Rotation']==180 and host.pins['p'][0]['X']==host.pins['p'][0]['Y']==0
            assert next(r for r in host.rows if r['id']=='name')['properties']['fontSize']==10
    finally:host.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('ids',[[],['missing'],['label','label'],['w']])
async def test_cleanup_never_defaults_invalid_scope_to_entire_page(tmp_path,ids):
    host=CleanupHost(tmp_path)
    try:
        with pytest.raises(ValueError):await module().local_cleanup_plan(host.w,{**ARGS,'primitive_ids':ids})
        assert not host.writes
    finally:host.close()


@pytest.mark.asyncio
async def test_cleanup_keeps_larger_fonts_and_expands_only_explicit_parent(tmp_path):
    host=CleanupHost(tmp_path)
    try:
        next(r for r in host.rows if r['id']=='label')['properties']['fontSize']=20
        result=await module().local_cleanup_plan(host.w,{**ARGS,'primitive_ids':['a'],'font_size':12})
        assert result['target_ids']==['label']
        assert all(change['primitive_id']=='label' and change['after'].get('fontSize',20)>=20 for change in result['changes'])
    finally:host.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['stale','ignored_font','uncertain','anchor'])
async def test_cleanup_detects_bad_readbacks_and_never_replays_attempt(tmp_path,failure):
    host=CleanupHost(tmp_path)
    try:
        plan=await module().local_cleanup_plan(host.w,{**ARGS,'primitive_ids':['label']})
        args={**ARGS,'plan_id':plan['plan_id']}
        if failure=='stale':
            host.rows[1]['properties']['x']=1
            with pytest.raises(ValueError,match='stale'):await module().local_cleanup_apply(host.w,args)
            assert not host.writes
            return
        host.ignore_font=failure=='ignored_font';host.fail_attr=failure=='uncertain';host.drift_anchor=failure=='anchor'
        result=await module().local_cleanup_apply(host.w,args)
        assert result['state']=='partial' and result['backup_id'],result
        count=len(host.writes)
        repeated=await module().local_cleanup_apply(host.w,args)
        assert repeated['state']=='partial' and len(host.writes)==count
    finally:host.close()

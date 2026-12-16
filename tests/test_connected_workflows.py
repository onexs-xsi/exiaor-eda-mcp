"""Local wiring edits preserve hand-checked branch topology and native identity."""
from copy import deepcopy
import importlib
import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.workflows import Workflows


def module():
    return importlib.import_module('exiaor_eda_mcp.connected_workflows')


def record(kind, primitive_id, **props):
    return {'type': kind, 'id': primitive_id, 'properties': props}


def geometry(segments=None):
    segments = segments or [('l1', (0, 0), (40, 0)), ('l2', (40, 0), (40, 40))]
    rows = [record('WIRE', 'w', net='SIGNAL')]
    rows.extend(record('LINE', key, lineGroup='w', startX=a[0], startY=-a[1], endX=b[0], endY=-b[1], strokeWidth=1) for key,a,b in segments)
    components = {'a': {'PrimitiveId':'a','ComponentType':'part','X':0,'Y':0},
                  'b': {'PrimitiveId':'b','ComponentType':'part','X':40,'Y':40}}
    pins = {'a':[{'PinNumber':'1','X':0,'Y':0}], 'b':[{'PinNumber':'1','X':40,'Y':40}]}
    return {'kind':'sch','records':rows,'warnings':[]}, components, pins


def test_leaf_translation_keeps_bend_and_fixed_endpoint():
    source,parts,pins=geometry()
    result=module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':10}])
    assert result['wires'][0]['line']==[[0,10,20,10],[20,10,20,0],[20,0,40,0],[40,0,40,40]]
    assert result['pin_moves']==[{'primitive_id':'a','pin_number':'1','before':[0,0],'after':[0,10]}]
    assert source['records'][1]['properties']['startY']==0


def test_branch_is_split_at_interior_junction_and_retained():
    source,parts,pins=geometry([('main',(0,0),(80,0)),('branch',(40,0),(40,40))])
    result=module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':10}])
    line=result['wires'][0]['line']
    assert [40,0,80,0] in line and [40,0,40,40] in line
    assert [0,10,20,10] in line and [20,0,40,0] in line


def test_pin_at_shared_junction_adds_local_tail_without_moving_junction():
    source,parts,pins=geometry([('main',(-40,0),(40,0)),('branch',(0,0),(0,-40))])
    pins['b']=[{'PinNumber':'1','X':40,'Y':0}]
    result=module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':20}])
    line=result['wires'][0]['line']
    assert [-40,0,0,0] in line and [0,0,40,0] in line and [0,0,0,-40] in line
    assert [0,20,0,0] in line


@pytest.mark.parametrize('mutate,reason',[
    (lambda s,p,i: s['records'][1]['properties'].update(endY=-5), 'orthogonal'),
    (lambda s,p,i: s['records'].append(record('BUS','bus')), 'bus'),
    (lambda s,p,i: p['a'].update(ComponentType='netport'), 'ordinary'),
    (lambda s,p,i: s['records'][0]['properties'].update(locked=True), 'locked'),
])
def test_unsupported_topology_rejected_before_plan(mutate,reason):
    source,parts,pins=geometry();mutate(source,parts,pins)
    with pytest.raises(ValueError,match=reason):
        module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':10}])


def test_new_wire_contact_with_other_net_is_rejected():
    source,parts,pins=geometry()
    source['records'] += [record('WIRE','other',net='OTHER'), record('LINE','obstacle',lineGroup='other',startX=-10,startY=-5,endX=50,endY=-5,strokeWidth=1)]
    with pytest.raises(ValueError,match='contact|cross|route'):
        module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':10}])


def test_existing_cross_group_crossing_is_not_rewritten_as_a_junction():
    source,parts,pins=geometry([('main',(0,0),(80,0))])
    source['records'] += [record('WIRE','other',net='OTHER'),record('LINE','cross',lineGroup='other',startX=40,startY=20,endX=40,endY=-20)]
    with pytest.raises(ValueError,match='cross-group'):
        module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':10}])


def test_disconnected_wire_island_is_rejected_before_component_movement():
    source,parts,pins=geometry([('first',(0,0),(40,0)),('island',(100,0),(140,0))])
    with pytest.raises(ValueError,match='disconnected'):
        module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':10}])


def test_pin_geometry_must_not_silently_follow_unrelated_source_parent_prefix():
    source,parts,pins=geometry()
    source['records'].append(record('ATTR','other',parentId='a2',x=10,y=0,value='unrelated'))
    with pytest.raises(ValueError,match='prefix'):
        module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':10}])


def test_multiple_selected_leaf_pins_translate_both_ends_without_a_new_bend():
    source,parts,pins=geometry([('only',(0,0),(40,0))])
    parts['b']['Y']=0;pins['b'][0]['Y']=0
    result=module().build_connected_geometry(source,parts,pins,[{'primitive_id':'a','x':0,'y':10},{'primitive_id':'b','x':40,'y':10}])
    assert result['wires'][0]['line']==[[0,10,40,10]]


def test_pin_readback_accepts_host_integer_float_serialization_but_not_changed_geometry():
    pin={'PinNumber':'1','X':10,'Y':5,'PinLength':10,'Rotation':0}
    same={**pin,'X':10.0,'Y':5.0,'PinLength':10.0,'Rotation':360.0}
    assert module()._pin_signature([pin])==module()._pin_signature([same])
    assert module()._pin_signature([pin])!=module()._pin_signature([{**same,'X':11}])


class Host:
    """External EDA API boundary; native source and readbacks share actual state."""
    def __init__(self,tmp_path):
        source,parts,pins=geometry()
        self.rows=[record('DOCHEAD','head',uuid='doc',docType='SCH_PAGE'),record('COMPONENT','a',x=0,y=0),record('COMPONENT','b',x=40,y=-40),*source['records']]
        self.parts=parts;self.pins=pins;self.writes=[];self.fail_wire=False;self.corrupt_net=False;self.unrelated=False;self.other_dirty=False
        for key,part in parts.items():
            part.update(UniqueId='uid'+key,Designator='R'+key,Rotation=0,Mirror=False,OtherProperty={},AddIntoBom=True,AddIntoPcb=True)
            pins[key][0].update(PinName='1',PinLength=10,PinShape='line',NoConnected=False,Rotation=0,pinType='passive')
        self.store=Store(tmp_path)
        self.service=SimpleNamespace(store=self.store,settings=SimpleNamespace(directory=tmp_path),extensions={'s':{'version':'0.1.125','document':{'id':'doc','project_id':'project','tab_id':'doc@project'}}},call=self.call,activate_target=self.activate)
        self.w=Workflows(self.service)

    async def activate(self,session,project,document):
        assert (session,project,document)==('s','project','doc')

    def native_tabs(self):
        tabs=[{'tabId':'doc@project','data':{'doctype':1,'pid':'project',
               'data-schematic-uuid':'sch','data-model-sheet-uuid':'doc'}}]
        if self.other_dirty:tabs.append({'tabId':'other','isUnSaved':True,'data':{'doctype':1,
            'pid':'project','data-schematic-uuid':'other-sch','data-model-sheet-uuid':'other'}})
        return tabs

    async def call(self,session,method,payload):
        if method=='api.read_batch':
            return {'results':[{'ok':True,'result':await self.call(session,'api.call',{'document_id':payload['document_id'],**item})} for item in payload['calls']]}
        if method=='documents.list':
            return {'tabs':[{'tab_id':t['tabId'],'split_screen_id':'split','type':1,
                'project_id':'project','document_id':t['data']['data-model-sheet-uuid'],
                'unsaved':t.get('isUnSaved')} for t in self.native_tabs()],
                'warnings':[],'current':{'tab_id':'doc@project','type':1,'id':'doc','project_id':'project'}}
        assert method=='api.call'
        path,args=payload['path'],payload['args']
        if path=='dmt_SelectControl.getCurrentDocumentInfo':return {'uuid':'doc','parentProjectUuid':'project','documentType':1}
        schematic={'uuid':'sch','parentProjectUuid':'project','page':[{'uuid':'doc','parentSchematicUuid':'sch'}]}
        if path in ('dmt_Schematic.getCurrentSchematicInfo','dmt_Schematic.getSchematicInfo'):return deepcopy(schematic)
        if path=='dmt_Schematic.getAllSchematicsInfo':return [deepcopy(schematic)]
        if path=='dmt_Board.getAllBoardsInfo':return [{'schematic':deepcopy(schematic)}]
        if path=='dmt_EditorControl.getTabsBySplitScreenId':
            assert payload['result_projection']=='editor-tab-identity-v1'
            return {'projection':'editor-tab-identity-v1','tabs':self.native_tabs()}
        if path=='dmt_EditorControl.getSplitScreenTree':return {'tabs':[{'tabId':'tab','isUnSaved':True},{'tabId':'other','isUnSaved':self.other_dirty}]}
        if path=='dmt_EditorControl.getCurrentRenderedAreaImage':return {'kind':'file','mime':'image/png','base64':'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aF2sAAAAASUVORK5CYII='}
        if path=='sys_FileManager.getDocumentSource':return '|\n'.join(json.dumps({'type':r['type'],'id':r['id']})+'||'+json.dumps(r['properties']) for r in self.rows)
        if path=='sch_PrimitiveComponent.getAll':return deepcopy(list(self.parts.values()))
        if path=='sch_PrimitiveComponent.getAllPrimitiveId':return list(self.parts)
        if path=='sch_PrimitiveComponent.get':
            return deepcopy([self.parts[key] for key in args[0] if key in self.parts]) if isinstance(args[0],list) else deepcopy(self.parts.get(args[0]))
        if path=='sch_PrimitiveComponent.getAllPinsByPrimitiveId':return deepcopy(self.pins[args[0]])
        if path=='sch_PrimitiveAttribute.getAll':return []
        if path=='sch_PrimitiveWire.get':return {'PrimitiveId':args[0],'Color':None,'LineWidth':1,'LineType':None}
        if path=='sch_ManufactureData.getNetlistFile':
            import base64
            net={'version':'2.0.0','projectId':'project','components':{p['UniqueId']:{
                'props':{'Designator':p['Designator'],'Unique ID':p['UniqueId']},'pinInfoMap':{'1':{
                'number':'1','net':'BROKEN' if self.corrupt_net and self.writes and k=='a' else 'SIGNAL',
                'name':'1','pinClass':'','pinDifferentialPairClass':'','props':{}}}} for k,p in self.parts.items() if p['ComponentType']=='part'}}
            raw=json.dumps(net).encode()
            return {'kind':'file','name':'netlist.enet','size':len(raw),'base64':base64.b64encode(raw).decode()}
        if path=='sch_PrimitiveComponent.modify':
            self.writes.append((path,deepcopy(args)));key,props=args;part=self.parts[key];dx=props['x']-part['X'];dy=props['y']-part['Y']
            part.update(X=props['x'],Y=props['y'])
            for pin in self.pins[key]:pin['X']+=dx;pin['Y']+=dy
            next(r for r in self.rows if r['type']=='COMPONENT' and r['id']==key)['properties'].update(x=part['X'],y=-part['Y'])
            return deepcopy(part)
        if path=='sch_PrimitiveWire.modify':
            self.writes.append((path,deepcopy(args)))
            if self.fail_wire:raise TimeoutError('wire state uncertain')
            key,props=args
            self.rows=[r for r in self.rows if not(r['type']=='LINE' and r['properties']['lineGroup']==key)]
            for i,line in enumerate(props['line']):self.rows.append(record('LINE',f'new{i}',lineGroup=key,startX=line[0],startY=-line[1],endX=line[2],endY=-line[3],strokeWidth=1))
            if self.unrelated:next(r for r in self.rows if r['id']=='b')['properties']['x']=99
            return {'PrimitiveId':key,'Color':None,'LineWidth':1,'LineType':None}
        if path=='sch_Document.save':self.writes.append((path,args));return True
        raise AssertionError(path)

    def close(self):self.store.db.close()


ARGS={'session':'s','project_id':'project','document_id':'doc'}


class NamedWireHost(Host):
    """Current host defaults missing net to empty and fills empty siblings."""
    def __init__(self,tmp_path):
        super().__init__(tmp_path);self.net='SIGNAL'
        self.rows += [record('ATTR','net',parentId='w',key='NET',value='SIGNAL',zIndex=2),
                      record('ATTR','duplicate',parentId='w',key='NET',value='',zIndex=3)]

    async def call(self,session,method,payload):
        if method=='documents.list':return await super().call(session,method,payload)
        path,args=payload['path'],payload['args']
        if path=='sch_PrimitiveWire.get':return {**await super().call(session,method,payload),'Net':self.net}
        if path=='sch_PrimitiveWire.modify':
            result=await super().call(session,method,payload);self.net=args[1].get('net','')
            for r in self.rows:
                if r['type']=='ATTR' and r['properties'].get('parentId')=='w':r['properties']['value']=self.net
            return {**result,'Net':self.net}
        if path=='sch_PrimitiveAttribute.modify':
            self.writes.append((path,deepcopy(args)))
            next(r for r in self.rows if r['id']==args[0])['properties'].update(args[1])
            return {'PrimitiveId':args[0]}
        return await super().call(session,method,payload)


@pytest.mark.asyncio
async def test_named_wire_translation_preserves_net_and_empty_duplicate(tmp_path):
    host=NamedWireHost(tmp_path)
    try:
        plan=await module().connected_plan(host.w,{**ARGS,'changes':[{'primitive_id':'a','x':0,'y':10}]})
        result=await module().connected_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        assert result['state']=='applied',result
        assert host.net=='SIGNAL'
        assert next(r for r in host.rows if r['id']=='duplicate')['properties']['value']==''
        assert next(args for path,args in host.writes if path=='sch_PrimitiveWire.modify')[1]['net']=='SIGNAL'
        assert sum(path=='sch_PrimitiveWire.modify' for path,args in host.writes)==1
    finally:host.close()


@pytest.mark.asyncio
async def test_plan_apply_real_workflow_verifies_source_and_connectivity(tmp_path):
    host=Host(tmp_path)
    try:
        plan=await module().connected_plan(host.w,{**ARGS,'changes':[{'primitive_id':'a','x':0,'y':10}]})
        assert not host.writes
        result=await module().connected_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        assert result['state']=='applied',result
        assert result['verification']['project_connectivity_preserved'] is True
        assert 'base64' not in result['native_image'] and result['current_state_verified'] is True
        assert host.parts['b']['X']==40 and host.pins['b'][0]['Y']==40
        count=len(host.writes)
        repeated=await module().connected_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        assert repeated['state']=='applied' and len(host.writes)==count
        assert repeated['current_state_verified'] is False and repeated['replayed'] is False
    finally:host.close()


@pytest.mark.asyncio
async def test_save_all_scope_does_not_write_when_another_editor_is_dirty(tmp_path):
    host=Host(tmp_path)
    try:
        plan=await module().connected_plan(host.w,{**ARGS,'changes':[{'primitive_id':'a','x':0,'y':10}]})
        host.other_dirty=True
        with pytest.raises(ValueError,match='unsaved'):await module().connected_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        assert not host.writes
    finally:host.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['stale','uncertain','netlist','unrelated'])
async def test_preflight_and_partial_failures_never_replay(tmp_path,failure):
    host=Host(tmp_path)
    try:
        plan=await module().connected_plan(host.w,{**ARGS,'changes':[{'primitive_id':'a','x':0,'y':10}]})
        if failure=='stale':
            host.rows[1]['properties']['x']=50
            with pytest.raises(ValueError,match='stale'):await module().connected_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
            assert not host.writes
            return
        host.fail_wire=failure=='uncertain';host.corrupt_net=failure=='netlist';host.unrelated=failure=='unrelated'
        result=await module().connected_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        assert result['state']=='partial' and result['backup_id'] and result['error'],result
        count=len(host.writes)
        again=await module().connected_apply(host.w,{**ARGS,'plan_id':plan['plan_id']})
        assert again['state']=='partial' and len(host.writes)==count
    finally:host.close()

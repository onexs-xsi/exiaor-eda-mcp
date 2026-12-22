"""Schematic fonts share a physical minimum without mixing native units."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.circuit_workflows import CircuitWorkflows
from exiaor_eda_mcp.schematic_fonts import font_units
from exiaor_eda_mcp.text_patch import prepare_text_patch
from exiaor_eda_mcp.document_source import parse_source


@pytest.mark.parametrize('value,expected', [(None,10),(5.5,10),(0.1,10),(10,10),(16,16)])
def test_font_default_minimum_and_larger_values(value, expected):
    assert font_units(value) == expected


@pytest.mark.parametrize('value', [True,False,'10',float('nan'),float('inf'),-1,0])
def test_font_rejects_non_positive_or_non_numeric_values(value):
    with pytest.raises(ValueError, match='fontSize'):
        font_units(value)


@pytest.mark.asyncio
async def test_explicit_attribute_style_uses_native_units_without_mutating_input():
    workflow = CircuitWorkflows()
    workflow.api = AsyncMock(return_value={'PrimitiveId':'a','FontSize':10,'X':15})
    style = {'fontSize':6, 'x':15}
    await workflow.circuit_attribute_style({}, 'a', style)
    assert style == {'fontSize':6, 'x':15}
    assert workflow.api.call_args_list[0].args == ({}, 'sch_PrimitiveAttribute.modify', ['a', {'fontSize':10, 'x':15}])


@pytest.mark.asyncio
async def test_attribute_style_detects_ignored_write_by_independent_readback():
    workflow=CircuitWorkflows()
    workflow.api=AsyncMock(return_value={'PrimitiveId':'a','FontSize':0.06})
    with pytest.raises(RuntimeError,match='font'):
        await workflow.circuit_attribute_style({}, 'a', {'fontSize':6})


@pytest.mark.asyncio
async def test_position_only_style_keeps_existing_font():
    workflow = CircuitWorkflows()
    workflow.api = AsyncMock(return_value={'PrimitiveId':'a','X':15,'Y':20,'FontSize':18})
    await workflow.circuit_attribute_style({}, 'a', {'x':15, 'y':20})
    assert workflow.api.call_args_list[0].args[-1] == ['a', {'x':15, 'y':20}]


def font_host(ignore=False):
    attrs = [
        {'PrimitiveId':'name','Key':'Name','FontSize':5.5,'ValueVisible':True,'Value':'${Value}'},
        {'PrimitiveId':'ref','Key':'Designator','FontSize':None,'Value':'R1'},
        {'PrimitiveId':'custom','Key':'Tolerance','FontSize':8,'KeyVisible':True},
        {'PrimitiveId':'large','Key':'Note','FontSize':20,'ValueVisible':True},
        {'PrimitiveId':'hidden','Key':'Unique ID','FontSize':None,'Value':'identity'},
    ]
    writes = []
    async def api(p,path,args):
        if path == 'sch_PrimitiveAttribute.getAll':
            return deepcopy(attrs)
        assert path == 'sch_PrimitiveAttribute.modify'
        writes.append(deepcopy(args))
        assert set(args[1]) == {'fontSize'}
        if not ignore:
            next(a for a in attrs if a['PrimitiveId']==args[0])['FontSize']=args[1]['fontSize']
        return {'PrimitiveId':args[0]}
    workflow=CircuitWorkflows();workflow.api=api
    return workflow,attrs,writes


@pytest.mark.asyncio
async def test_component_fonts_read_back_native_drawing_units_and_preserve_metadata():
    workflow,attrs,writes=font_host()
    await workflow.schematic_component_fonts({}, 'c')
    assert writes == [['name',{'fontSize':10}],['ref',{'fontSize':10}],['custom',{'fontSize':10}]]
    assert attrs[0]['Value']=='${Value}' and attrs[3]['FontSize']==20
    assert attrs[4]['FontSize'] is None


@pytest.mark.asyncio
async def test_ignored_font_write_is_reported_without_replay():
    workflow,attrs,writes=font_host(ignore=True)
    with pytest.raises(RuntimeError,match='font'):
        await workflow.schematic_component_fonts({}, 'c')
    assert len({w[0] for w in writes}) == len(writes)


@pytest.mark.parametrize('requested,expected', [(6,10),(None,10),(15,15)])
def test_existing_text_accepts_explicit_font_size_in_source_units(requested,expected):
    from test_text_patch import sample
    patched,details=prepare_text_patch(sample(), 'page', [{'primitive_id':'first','fontSize':requested}], [])
    record=next(r for r in parse_source(patched,{},'sch')['records'] if r['id']=='first')
    assert record['properties']['fontSize']==expected
    assert record['properties']['value']=='Old text'


@pytest.mark.asyncio
@pytest.mark.parametrize('ignore', [False, True])
async def test_component_placement_normalizes_font_and_keeps_created_id_on_failure(ignore):
    from test_component_placement_flags import setup, descriptor
    workflow,native=setup({})
    native.ignore_fonts=ignore
    result=await workflow.component_place({'components':[descriptor()]})
    assert result['state']==('partial' if ignore else 'completed')
    assert result['created'][0]['PrimitiveId']=='created-1'
    if not ignore:assert native.font_sizes['created-1:Designator']==10
    else:assert 'font' in result['error']


class MemoryStore:
    def __init__(self, assembly):
        self.assembly=assembly
        self.saved={}
    def get(self,key):return deepcopy(self.assembly)
    def save(self,kind,value):
        self.saved[kind]=deepcopy(value)
        return kind


def write_attribute_style(records, identity, style):
    """Model current native attribute writes in their independent source state."""
    props=next(r['properties'] for r in records if r['type']=='ATTR' and r['id']==identity)
    fields={'x':'x','y':'y','rotation':'rotation','fontSize':'fontSize','alignMode':'align',
            'bold':'fontWeight','keyVisible':'keyVisible','valueVisible':'valueVisible','value':'value'}
    for field,value in style.items():
        if field=='y':value=-value
        props[fields[field]]=value
    return props


def read_attribute_style(records, identity):
    props=next(r['properties'] for r in records if r['type']=='ATTR' and r['id']==identity)
    return {'PrimitiveId':identity,'FontSize':props.get('fontSize'),'Rotation':props.get('rotation',0),
            'AlignMode':props.get('align'),'KeyVisible':props.get('keyVisible',False),
            'ValueVisible':props.get('valueVisible',True),'X':props.get('x'),
            'Y':-props['y'] if isinstance(props.get('y'),(int,float)) else None,'Bold':props.get('fontWeight',False)}


def wiring_host():
    workflow=CircuitWorkflows()
    workflow.store=MemoryStore({'document':{'id':'test','project_id':'project'},'fingerprint':'before','parts':{},'spec':{}})
    workflow.check_target=AsyncMock()
    workflow.capture=AsyncMock(return_value={'document':{'id':'test','project_id':'project'},'fingerprint':'before','records':[]})
    def capture_snapshot(p):
        snapshot=deepcopy(workflow.capture.return_value)
        snapshot['source']='{"type":"DOCHEAD"}||{"uuid":"test","docType":"SCH_PAGE"}|\n' + '|\n'.join(
            json.dumps({'type':row['type'],'id':row.get('id')})+'||'+json.dumps(row['properties'])
            for row in snapshot['records'])+('|\n' if snapshot['records'] else '')
        return snapshot
    workflow.capture.side_effect=capture_snapshot
    workflow.backup=AsyncMock(return_value={'backup_id':'backup'})
    workflow.service=SimpleNamespace(jobs=SimpleNamespace(checkpoint=lambda *a,**k:None))
    workflow.schematic_component_fonts=AsyncMock()
    workflow.api_reads=AsyncMock(return_value=[])
    native_components={}
    async def api(p,path,args=None):
        if path=='sch_PrimitiveComponent.getAll':return deepcopy(list(native_components.values()))
        if path=='sch_PrimitiveWire.create':
            points=args[0]
            workflow.capture.return_value['records'].extend([
                {'type':'WIRE','id':'wire','properties':{}},
                {'type':'LINE','id':'line','properties':{'lineGroup':'wire','startX':points[0],
                    'startY':-points[1],'endX':points[-2],'endY':-points[-1]}},
                {'type':'ATTR','id':'wire-name','properties':{'parentId':'wire','key':'NET','value':'CLK',
                    'keyVisible':False,'valueVisible':True,'fontSize':10}},
            ])
            return {'PrimitiveId':'wire','Net':'CLK'}
        if path=='sch_PrimitiveAttribute.getAll':return [{'PrimitiveId':'wire-name','Key':'Name','Value':'CLK'}]
        if path=='sch_PrimitiveAttribute.modify':
            write_attribute_style(workflow.capture.return_value['records'],args[0],args[1])
            return {'PrimitiveId':args[0]}
        if path=='sch_PrimitiveAttribute.get':
            return read_attribute_style(workflow.capture.return_value['records'],args[0])
        if path in ('sch_PrimitiveComponent.createNetFlag','sch_PrimitiveComponent.createNetPort'):
            result={'PrimitiveId':'flag','Net':args[1],
                    'ComponentType':'netport' if path.endswith('createNetPort') else 'netflag'}
            native_components['flag']=deepcopy(result)
            workflow.capture.return_value['records'].append({'type':'COMPONENT','id':'flag',
                                                            'properties':{'x':args[2],'y':-args[3]}})
            return result
        if path=='sch_PrimitiveText.create':
            workflow.capture.return_value['records'].append({'type':'TEXT','id':'text','properties':{'fontSize':args[6]}})
            return {'PrimitiveId':'text'}
        raise AssertionError(path)
    workflow.api=AsyncMock(side_effect=api)
    return workflow


@pytest.mark.asyncio
@pytest.mark.parametrize('requested,expected', [(None,10),(6,10),(17,17)])
async def test_wiring_uses_attribute_and_text_drawing_units(requested,expected):
    workflow=wiring_host()
    workflow.store.assembly['spec']['network_expression']='explicit_labels'
    label={'x':0,'y':5};text={'x':0,'y':30,'text':'Block'}
    if requested is not None:label['fontSize']=text['fontSize']=requested
    result=await workflow.circuit_wiring({'assembly_id':'assembly','wires':[{
        'net':'CLK','points':[[0,0],[30,0]],'label':label}], 'texts':[text],
        'flags':[{'net':'GND','x':50,'y':50,'style':'flag'}]})
    assert result['state']=='wired_needs_verification', result
    calls={c.args[1]:c.args[2] for c in workflow.api.call_args_list if len(c.args)>2}
    assert calls['sch_PrimitiveAttribute.modify'][1]['fontSize']==expected
    assert calls['sch_PrimitiveText.create'][6]==expected
    native_source=next(r['properties'] for r in workflow.capture.return_value['records']
                       if r['type']=='ATTR' and r['id']=='wire-name')
    assert native_source['fontSize']==expected
    assert native_source['keyVisible'] is False and native_source['valueVisible'] is True
    assert native_source['value']=='CLK'
    workflow.schematic_component_fonts.assert_awaited_once()
    assert workflow.schematic_component_fonts.call_args.args[-1]=='flag'


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [False,float('nan'),-1])
async def test_bad_annotation_font_is_rejected_before_wires_or_backup(bad):
    workflow=wiring_host()
    with pytest.raises(ValueError,match='fontSize'):
        await workflow.circuit_wiring({'assembly_id':'assembly','wires':[],
            'texts':[{'x':0,'y':0,'text':'valid'},{'x':0,'y':10,'text':'invalid','fontSize':bad}]})
    workflow.api.assert_not_awaited()
    workflow.backup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('old_size,requested,expected', [(6,None,10),(18,12,18),(10,20,20)])
async def test_finalize_preserves_larger_wire_labels(old_size,requested,expected):
    workflow=wiring_host()
    label={'x':0,'y':5}
    if requested is not None:label['fontSize']=requested
    workflow.store.assembly.update(routes=[{'net':'CLK','points':[[0,0],[30,0]],'label':label}],spec={'parts':[],'network_expression':'explicit_labels'})
    records=[{'type':'WIRE','id':'wire','properties':{}},
             {'type':'LINE','id':'line','properties':{'lineGroup':'wire','startX':0,'startY':0,'endX':30,'endY':0}},
             {'type':'ATTR','id':'name','properties':{'parentId':'wire','key':'NET','value':'CLK','valueVisible':True,'fontSize':old_size}}]
    workflow.capture.return_value.update(records=records)
    async def api(p,path,args=None):
        if path=='sch_PrimitiveComponent.getAll':return []
        if path=='sch_PrimitiveWire.getAll':return [{'PrimitiveId':'wire','Net':'CLK'}]
        if path=='sch_PrimitiveAttribute.modify':
            write_attribute_style(workflow.capture.return_value['records'],args[0],args[1])
            return {'PrimitiveId':args[0]}
        if path=='sch_PrimitiveAttribute.get':
            return read_attribute_style(workflow.capture.return_value['records'],args[0])
        raise AssertionError(path)
    workflow.api=AsyncMock(side_effect=api)
    result=await workflow.circuit_finalize({'assembly_id':'assembly'})
    assert result['state']=='finalized_needs_verification',result
    modify=next(c for c in workflow.api.call_args_list if c.args[1]=='sch_PrimitiveAttribute.modify')
    assert modify.args[2][1]['fontSize']==expected
    assert records[-1]['properties']['fontSize']==expected
    assert records[-1]['properties']['keyVisible'] is False
    assert records[-1]['properties']['valueVisible'] is True
    assert records[-1]['properties']['value']=='CLK'


@pytest.mark.asyncio
async def test_text_creation_ignored_font_keeps_partial_object_and_reports_failure():
    workflow=wiring_host()
    actual_api=workflow.api
    async def api(p,path,args=None):
        result=await actual_api(p,path,args)
        if path=='sch_PrimitiveText.create':
            workflow.capture.return_value['records'][-1]['properties']['fontSize']=6
        return result
    workflow.api=api
    result=await workflow.circuit_wiring({'assembly_id':'a',
        'wires':[{'net':'CLK','points':[[0,0],[30,0]]}],
        'texts':[{'x':0,'y':20,'text':'Block'}]})
    assert result['state']=='partial' and 'font' in result['error'],result
    assert workflow.store.saved['circuit-partial']['texts']==['text']


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['signal','power','ground'])
async def test_network_markers_apply_instance_font_policy(kind):
    from exiaor_eda_mcp.workflows import Workflows
    workflow=Workflows(SimpleNamespace(store=None))
    workflow.backup=AsyncMock(return_value={'backup_id':'b'})
    workflow.check_target=AsyncMock()
    marker={'PrimitiveId':'marker','Net':'VCC','ComponentType':'netport'}
    async def native_api(p,path,args=None):
        if path=='sch_PrimitiveComponent.createNetPort':return deepcopy(marker)
        if path=='sch_PrimitiveComponent.getAll':return [deepcopy(marker)]
        raise AssertionError(path)
    workflow.api=AsyncMock(side_effect=native_api)
    workflow.schematic_component_fonts=AsyncMock()
    workflow.finish_network_write=AsyncMock(return_value={'state':'clear'})
    raw='{"type":"DOCHEAD"}||{"uuid":"doc","docType":"SCH_PAGE"}|\n' + '{"type":"COMPONENT","id":"marker"}||{"x":0,"y":0}|\n'
    before=dict(fingerprint='before', source=raw.splitlines(keepends=True)[0])
    workflow.store=SimpleNamespace(get=lambda key:before)
    workflow.backup.return_value['fingerprint']='before'
    after=dict(fingerprint='after',source=raw)
    workflow.capture=AsyncMock(side_effect=[before,after,after])
    workflow.api_reads=AsyncMock(return_value=[[dict(PrimitiveId='marker-1',PinNumber='1',NoConnected=False,X=0,Y=0)]])
    result=await workflow.netlabel_place({'document_id':'doc','placements':[{'net':'VCC','x':0,'y':0,'kind':kind,'scope':'boundary' if kind=='signal' else 'local'}]})
    assert result['state']=='completed'
    assert workflow.schematic_component_fonts.call_args.args[-1]=='marker'
    workflow.finish_network_write.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('existing,fail_font', [(False,False),(True,False),(False,True)])
async def test_circuit_parts_normalize_only_new_instances_and_retain_partial_ids(existing,fail_font):
    workflow=wiring_host()
    part={'ref':'R1','uuid':'dev','libraryUuid':'lib','supplierId':'C1','x':0,'y':0,'pins':{}}
    if existing:part['existing_id']='c'
    workflow.store.assembly.update(spec={'parts':[part]})
    workflow.preflight_spec=AsyncMock(return_value={})
    workflow.schematic_component_fonts=AsyncMock(side_effect=RuntimeError('font readback failed') if fail_font else None)
    async def api(p,path,args=None):
        if path in ('sch_PrimitiveComponent.create','sch_PrimitiveComponent.get'):
            return {'PrimitiveId':'c','SupplierId':'C1','Designator':'R1','X':0,'Y':0,'Rotation':0,'UniqueId':'uid'}
        if path=='sch_PrimitiveAttribute.getAll':return [{'PrimitiveId':'d','Key':'Designator'},{'PrimitiveId':'u','Key':'Unique ID'}]
        if path=='sch_PrimitiveAttribute.modify':return {'PrimitiveId':args[0]}
        if path=='sch_PrimitiveComponent.getAllPinsByPrimitiveId':return []
        if path=='sch_Primitive.getPrimitivesBBox':return {'minX':0,'maxX':10,'minY':0,'maxY':10}
        raise AssertionError(path)
    workflow.api=AsyncMock(side_effect=api)
    result=await workflow.circuit_apply({'plan_id':'plan'})
    assert result['state']==('partial' if fail_font else 'parts_ready'),result
    if existing:
        workflow.schematic_component_fonts.assert_not_awaited()
        assert all('.get' in call.args[1] for call in workflow.api.await_args_list)
    else:workflow.schematic_component_fonts.assert_awaited_once()
    stored=workflow.store.saved['circuit-partial' if fail_font else 'circuit-assembly']
    assert stored['parts']['R1']['id']=='c'

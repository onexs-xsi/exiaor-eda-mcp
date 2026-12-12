import asyncio
import pytest

from exiaor_eda_mcp.circuit_workflows import (validate_spec, resolve_wires,
    validate_local_wiring, local_layout_hints, wire_layout_hints, wire_name_visible, CircuitWorkflows)
from exiaor_eda_mcp.jobs import Jobs, JobCancelled
from exiaor_eda_mcp.store import Store


def test_wire_names_follow_merged_owner_and_reject_competing_net():
    from exiaor_eda_mcp.circuit_workflows import wire_name_groups
    records=[{'type':'WIRE','id':'merged','properties':{}},
             {'type':'LINE','id':'line','properties':{'lineGroup':'merged','startX':0,'startY':0,'endX':20,'endY':0}}]
    for key in ['original-a','original-b','original-c']:
        records.append({'type':'ATTR','id':key,'properties':{'parentId':'merged','key':'NET','value':'3V3'}})
    routes=[{'net':'3V3','points':[[0,0],[10,0]]},{'net':'3V3','points':[[10,0],[20,0]]}]
    group=wire_name_groups(records,routes)['merged']
    assert len(group['attributes'])==3
    records[-1]['properties']['value']='GND'
    with pytest.raises(ValueError,match='competing'):
        wire_name_groups(records,routes)


def test_wire_name_text_requires_an_explicit_label():
    assert not wire_name_visible({'net':'AUDIO_MIC1_P'}, False)
    assert wire_name_visible({'net':'AUDIO_MIC1_P','label':{'x':1,'y':2}}, False)
    assert not wire_name_visible({'label':{'x':1,'y':2}}, True)


@pytest.mark.parametrize('effective',[None,{'w':'WRONG'},{'w':'SD_VPU'}])
def test_current_host_omitted_net_attribute_requires_exact_effective_native_wire_net(effective):
    from exiaor_eda_mcp.circuit_workflows import wire_name_groups
    records=[{'type':'WIRE','id':'w','properties':{}},
             {'type':'LINE','id':'l','properties':{'lineGroup':'w','startX':0,'startY':0,'endX':20,'endY':0}}]
    routes=[{'net':'SD_VPU','points':[[0,0],[20,0]]}]
    if effective=={'w':'SD_VPU'}:
        assert wire_name_groups(records,routes,effective_nets=effective)['w']['inherited_name']
    else:
        with pytest.raises(ValueError):wire_name_groups(records,routes,effective_nets=effective)


@pytest.mark.parametrize('markers,expected',[([{'net':'N','anchor':[10,0]}],{'w':'N'}),
    ([{'net':'N','anchor':[10,10]}],{}),
    ([{'net':'N','anchor':[10,0]},{'net':'OTHER','anchor':[20,0]}],{})])
def test_effective_wire_inheritance_needs_exact_native_pin_on_segment_and_unique_name(markers,expected):
    from exiaor_eda_mcp.circuit_workflows import resolve_wire_effective_nets
    snapshot={'records':[{'type':'LINE','properties':{'lineGroup':'w','startX':0,'startY':0,'endX':20,'endY':0}}]}
    assert resolve_wire_effective_nets(snapshot,[{'PrimitiveId':'w','Net':''}],markers)==expected


@pytest.mark.parametrize('conflict',[None,'attribute','getter','marker'])
def test_merged_wire_empty_first_name_retains_native_net_without_masking_conflicts(conflict):
    from exiaor_eda_mcp.circuit_workflows import resolve_wire_effective_nets, wire_name_groups
    records=[{'type':'WIRE','id':'w','properties':{}},
             {'type':'LINE','properties':{'lineGroup':'w','startX':0,'startY':0,'endX':20,'endY':0}}]
    for index,value in enumerate(['','','RX_GND_GATE']):
        records.append({'type':'ATTR','id':str(index),'properties':{'parentId':'w','key':'NET','value':value}})
    wires=[{'PrimitiveId':'w','Net':'OTHER' if conflict=='getter' else ''}]
    markers=[{'net':'OTHER','anchor':[10,0]}] if conflict=='marker' else []
    if conflict=='attribute':records[-2]['properties']['value']='OTHER'
    effective=resolve_wire_effective_nets({'records':records},wires,markers)
    assert effective==({} if conflict else {'w':'RX_GND_GATE'})
    routes=[{'net':'RX_GND_GATE','points':[[0,0],[20,0]]}]
    if conflict:
        with pytest.raises(ValueError):wire_name_groups(records,routes,effective_nets=effective)
    else:
        assert wire_name_groups(records,routes,effective_nets=effective)['w']['net']=='RX_GND_GATE'


@pytest.mark.parametrize('change',[None,'pin','identity','owner'])
def test_geometry_rebase_uses_current_wire_owners_and_refuses_changed_electrical_intent(change):
    from exiaor_eda_mcp.circuit_workflows import rebase_assembly_geometry
    part={'PrimitiveId':'r','ComponentType':'part','UniqueId':'uid','Designator':'R1','X':10,'Y':10}
    assembly={'fingerprint':'old','parts':{'R1':{'id':'r','runtime':part,'intent':{'1':'N','2':None}}},
              'wires':['w'],'routes':[{'net':'N','points':[[0,0],[10,0]]}]}
    snapshot={'fingerprint':'fresh','records':[{'type':'WIRE','id':'w','properties':{}},
      {'type':'LINE','id':'l','properties':{'lineGroup':'w','startX':100,'startY':-200,'endX':120,'endY':-200}},
      {'type':'ATTR','id':'a','properties':{'key':'NET','parentId':'w','value':'N'}}]}
    netlist={'components':{'uid':{'props':{'Designator':'R1'},'pinInfoMap':{'1':{'net':'N'},'2':{'net':''}}}}}
    current={**part,'X':100,'Y':200}
    if change=='pin':netlist['components']['uid']['pinInfoMap']['1']['net']='SHORT'
    if change=='identity':current['UniqueId']='changed'
    if change=='owner':snapshot['records'][0]['id']='another'
    if change:
        with pytest.raises(ValueError):rebase_assembly_geometry(assembly,snapshot,[current],netlist)
    else:
        result=rebase_assembly_geometry(assembly,snapshot,[current],netlist)
        assert result['routes'][0]['points']==[[100,200],[120,200]]
        assert result['fingerprint']=='fresh' and result['scoped_wire_ids']==['w']
        assert assembly['fingerprint']=='old'


@pytest.mark.parametrize('matching_fingerprint',[True,False])
def test_geometry_rebase_resolves_transient_create_owner_only_from_exact_original_snapshot(matching_fingerprint):
    from copy import deepcopy
    from exiaor_eda_mcp.circuit_workflows import rebase_assembly_geometry
    part={'PrimitiveId':'r','ComponentType':'part','UniqueId':'uid','Designator':'R1'}
    assembly={'document':{'id':'sheet'},'fingerprint':'old','parts':{'R1':{'id':'r','runtime':part,'intent':{'1':'N'}}},
              'wires':['transient'],'routes':[{'net':'N','points':[[0,0],[20,0]]}]}
    original={'document':{'id':'sheet'},'fingerprint':'old' if matching_fingerprint else 'wrong','records':[
      {'type':'WIRE','id':'stable','properties':{}},
      {'type':'LINE','id':'line','properties':{'lineGroup':'stable','startX':0,'startY':0,'endX':20,'endY':0}},
      {'type':'ATTR','id':'name','properties':{'key':'NET','parentId':'stable','value':'N'}}]}
    snapshot=deepcopy(original);snapshot['fingerprint']='new'
    snapshot['records'][1]['properties'].update(startX=100,endX=120)
    netlist={'components':{'uid':{'props':{'Designator':'R1'},'pinInfoMap':{'1':{'net':'N'}}}}}
    if matching_fingerprint:
        result=rebase_assembly_geometry(assembly,snapshot,[part],netlist,original)
        assert result['scoped_wire_ids']==['stable']
    else:
        with pytest.raises(ValueError,match='exact saved assembly'):rebase_assembly_geometry(assembly,snapshot,[part],netlist,original)


def test_incremental_finalization_leaves_unrelated_native_wire_untouched():
    from exiaor_eda_mcp.circuit_workflows import wire_name_groups
    records=[]
    for key,y,net in [('old',50,'LEGACY'),('new',0,'3V3')]:
        records.extend([
            {'type':'WIRE','id':key,'properties':{}},
            {'type':'LINE','id':key+'-line','properties':{'lineGroup':key,'startX':0,'startY':-y,'endX':20,'endY':-y}},
            {'type':'ATTR','id':key+'-name','properties':{'parentId':key,'key':'NET','value':net}}])
    groups=wire_name_groups(records,[{'net':'3V3','points':[[0,0],[20,0]]}])
    assert set(groups)=={'new'}
    assert records[2]['properties']['value']=='LEGACY'
    with pytest.raises(ValueError,match='No native wire'):
        wire_name_groups(records,[{'net':'3V3','points':[[0,100],[20,100]]}])


def test_finalization_tolerates_native_float_serialization_but_not_shifted_wires():
    from exiaor_eda_mcp.circuit_workflows import wire_name_groups
    records=[{'type':'WIRE','id':'w','properties':{}},
        {'type':'LINE','properties':{'lineGroup':'w','startX':1690,'startY':-889.9999999999998,'endX':1820,'endY':-889.9999999999998}},
        {'type':'ATTR','id':'name','properties':{'parentId':'w','key':'NET','value':'FIBER_5V'}}]
    assert wire_name_groups(records,[{'net':'FIBER_5V','points':[[1690,890],[1820,890]]}])['w']['net']=='FIBER_5V'
    with pytest.raises(ValueError,match='No native wire'):
        wire_name_groups(records,[{'net':'FIBER_5V','points':[[1690,890.01],[1820,890.01]]}])


def test_wire_intent_and_geometric_short_preflight():
    def component(x,net):
        return {'bbox':{'minX':x+10,'maxX':x+30,'minY':-5,'maxY':5},
                'pins':[{'PinNumber':'1','X':x,'Y':0}], 'intent':{'1':net}}
    parts={'A':component(0,'A'),'B':component(100,'B')}
    assert resolve_wires([{'net':'A','points':['A.1',[-20,0]]}],parts)
    with pytest.raises(ValueError,match='violates intended'):
        resolve_wires([{'net':'B','points':['A.1',[-20,0]]}],parts)
    with pytest.raises(ValueError,match='crosses body'):
        resolve_wires([{'net':'A','points':['A.1',[40,0]]}],parts)
    with pytest.raises(ValueError,match='Different nets intersect'):
        resolve_wires([{'net':'A','points':[[-20,-10],[-20,10]]},
                       {'net':'B','points':[[-30,0],[-10,0]]}],parts)


def test_references_and_pin_intent_required():
    part={'ref':'U1','existing_id':'u1','x':0,'y':0,'pins':{'1':'VDD'}}
    assert validate_spec({'parts':[part]})
    with pytest.raises(ValueError,match='unique'):
        validate_spec({'parts':[part,part]})
    with pytest.raises(ValueError,match='pin/net'):
        validate_spec({'parts':[{**part,'pins':{'1':''}}]})


def test_readable_local_policy_requires_physical_wires_inside_declared_block():
    parts = {
        'U1': {'intent': {'1': 'VDD'}, 'pins': [{'PinNumber': '1', 'X': 0, 'Y': 0}]},
        'C1': {'intent': {'1': 'VDD'}, 'pins': [{'PinNumber': '1', 'X': 100, 'Y': 0}]},
    }
    policy = {'mode': 'local_first', 'blocks': [{'id': 'u1-power', 'anchor': 'U1', 'members': ['C1']}]}
    with pytest.raises(ValueError, match='requires physical wiring'):
        validate_local_wiring([], parts, policy)
    report = validate_local_wiring(
        [{'net': 'VDD', 'points': ['U1.1', 'C1.1']}], parts, policy)
    assert report['local_routes'] == 1
    assert report['blocks'][0]['local_nets'][0]['net'] == 'VDD'


def test_readable_local_policy_allows_explicit_boundary_net():
    parts = {
        'U1': {'intent': {'1': 'SDA'}, 'pins': [{'PinNumber': '1', 'X': 0, 'Y': 0}]},
        'R1': {'intent': {'1': 'SDA'}, 'pins': [{'PinNumber': '1', 'X': 100, 'Y': 0}]},
    }
    policy = {'blocks': [{'id': 'u1-io', 'anchor': 'U1', 'members': ['R1']}], 'boundary_nets': ['sda']}
    report = validate_local_wiring([], parts, policy)
    assert report['blocks'][0]['local_nets'] == []
    assert report['boundary_routes'] == 0


def test_u57_peripherals_are_flagged_before_dogleg_wiring():
    def pin(number, x, y):
        return {'PinNumber': number, 'X': x, 'Y': y}
    parts = {
        'U57': {'bbox': {'minX': 400, 'maxX': 600, 'minY': 1195, 'maxY': 1355},
                'pins': [pin('1', 380, 1335), pin('9', 620, 1335), pin('10', 620, 1235)],
                'intent': {'1': 'USB_CHG_VBUS', '9': 'CH224_CFG1', '10': 'USB_PD_PG_N'}},
        'C101': {'pins': [pin('1', 280, 1435), pin('2', 280, 1395)],
                 'intent': {'1': 'USB_CHG_VBUS', '2': 'GND'}},
        'R101': {'pins': [pin('1', 730, 1335), pin('2', 770, 1335)],
                 'intent': {'1': 'CH224_CFG1', '2': 'GND'}},
        'R102': {'pins': [pin('1', 780, 1210), pin('2', 780, 1170)],
                 'intent': {'1': '3V3', '2': 'USB_PD_PG_N'}},
    }
    policy = {'mode': 'local_first', 'blocks': [
        {'id': 'ch224', 'anchor': 'U57', 'members': ['C101', 'R101', 'R102']}]}
    hints = local_layout_hints(parts, policy)
    assert {(h['code'], h['member']) for h in hints} == {
        ('peripheral_pin_misaligned', 'C101.1'),
        ('peripheral_pin_misaligned', 'R102.2'),
        ('resistor_axis_mismatch', 'R102')}
    parts['C101']['pins'] = [pin('1', 280, 1335), pin('2', 280, 1375)]
    parts['R102']['pins'] = [pin('1', 770, 1235), pin('2', 730, 1235)]
    assert local_layout_hints(parts, policy) == []


def test_wiring_quality_flags_backtracking_but_not_short_manhattan_paths():
    routes = [{'net': 'PG', 'points': [[0, 0], [100, 0], [100, 50], [20, 50]]},
              {'net': 'CFG', 'points': [[0, 0], [20, 0], [20, 30]]}]
    hints = wire_layout_hints(routes)
    assert len(hints) == 1
    assert hints[0]['code'] == 'route_detour'
    assert hints[0]['route_index'] == 0


@pytest.mark.asyncio
async def test_local_layout_guard_returns_before_backup_or_wire_write():
    class Workflow(CircuitWorkflows):
        async def check_target(self, p):
            return None

        async def capture(self, p):
            return {'document': {'id': 'd'}, 'fingerprint': 'same'}

        async def backup(self, p):
            pytest.fail('The layout guard must run before the first write')

    workflow = Workflow()
    workflow.store = type('Store', (), {'get': lambda self, key: {
        'document': {'id': 'd'}, 'fingerprint': 'same',
        'spec': {'wiring_policy': {'blocks': [{'id': 'block', 'anchor': 'U1', 'members': ['R1']}]}},
        'parts': {
            'U1': {'bbox': {'minX': -30, 'maxX': -10, 'minY': -10, 'maxY': 10},
                   'pins': [{'PinNumber': '1', 'X': 0, 'Y': 0}], 'intent': {'1': 'PG'}},
            'R1': {'bbox': {'minX': 110, 'maxX': 130, 'minY': -40, 'maxY': 20},
                   'pins': [{'PinNumber': '1', 'X': 100, 'Y': 10},
                            {'PinNumber': '2', 'X': 100, 'Y': -30}],
                   'intent': {'1': 'PG', '2': '3V3'}},
        }}})()
    result = await workflow.circuit_wiring({'assembly_id': 'assembly', 'wires': [
        {'net': 'PG', 'points': ['U1.1', [50, 0], [50, 10], 'R1.1']}],
        'session': 's', 'document_id': 'd'})
    assert result['state'] == 'needs_layout_review'
    assert {hint['code'] for hint in result['layout_hints']} == {
        'peripheral_pin_misaligned', 'resistor_axis_mismatch'}


@pytest.mark.asyncio
async def test_cancel_keeps_update_barrier_until_boundary(tmp_path):
    class Service:
        def __init__(self):
            self.store=Store(tmp_path);self.extensions={'s':{}};self.active_operations={}
            self.started=asyncio.Event();self.finish=asyncio.Event()
        async def dispatch(self,operation,p):
            jobs.update(p['_job_id'], state='running')
            self.started.set();await self.finish.wait()
            jobs.checkpoint(p['_job_id'])
    service=Service(); service.extensions['s']={'version':'fixture'};jobs=Jobs(service)
    result=jobs.submit('circuit.apply',{'session':'s','document_id':'doc'})
    key=result['job_id'];await asyncio.wait_for(service.started.wait(), 1)
    assert service.active_operations['s']==1
    jobs.cancel(key)
    assert service.store.job(key)['state']=='cancelling'
    assert service.active_operations['s']==1
    service.finish.set();await jobs.tasks[key]
    assert service.store.job(key)['state']=='cancelled'
    assert not service.active_operations
    service.store.db.close()

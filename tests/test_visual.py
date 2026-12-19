from exiaor_eda_mcp.visual import conflicts, text_plan, svg_preview
from exiaor_eda_mcp.visual_workflows import VisualWorkflows
from types import SimpleNamespace
import pytest


def test_plain_rectangle_outline_does_not_block_its_empty_interior():
    from exiaor_eda_mcp.visual import rectangle_graphic
    p={'dotX1':0,'dotX2':100,'dotY1':0,'dotY2':-100,'radiusX':0,'radiusY':0,'rotation':0,'fillColor':None,'strokeWidth':1}
    b={'minX':0,'minY':0,'maxX':100,'maxY':100}
    rect={'id':'frame','kind':'graphic',**rectangle_graphic(p,b)}
    text={'id':'inside','kind':'text','bbox':{'minX':20,'minY':20,'maxX':60,'maxY':40}}
    assert not conflicts([rect,text])
    text['bbox']={'minX':90,'minY':20,'maxX':110,'maxY':40}
    assert conflicts([rect,text])
    assert rectangle_graphic({**p,'radiusX':5},b) is None
    filled={'id':'frame','kind':'graphic',**rectangle_graphic({**p,'fillColor':'#ffffff'},b)}
    text['bbox']={'minX':20,'minY':20,'maxX':60,'maxY':40}
    assert conflicts([filled,text])


def fixture():
    return [
        {'id': 'name', 'kind': 'text', 'parent_id': 'port', 'x': 310, 'y': 300,
         'bbox': {'minX': 310, 'maxX': 380, 'minY': 295, 'maxY': 305},
         'text': 'EXIAOR_EDA_MCP_TEST_B', 'movable': True},
        {'id': 'ground-pin', 'kind': 'pin', 'points': [[335, 300], [335, 290]]},
        {'id': 'wire', 'kind': 'wire', 'points': [[315, 300], [335, 300]]},
    ]


def test_long_net_name_clears_wire_and_pin_without_moving_electrical_geometry():
    objects = fixture()
    assert len(conflicts(objects)) == 2
    result = text_plan({'objects': objects})
    assert len(result['changes']) == 1
    assert not result['remaining_conflicts']
    assert result['objects'][1:] == objects[1:]
    assert result['objects'][0]['text'] == objects[0]['text']
    assert objects[0]['y'] == 300


def test_locked_text_and_crowded_regions_do_not_produce_false_success():
    objects = fixture()
    objects[0]['locked'] = True
    result = text_plan({'objects': objects})
    assert not result['changes'] and result['remaining_conflicts']
    objects[0]['locked'] = False
    objects.append({'id': 'obstacle', 'kind': 'body',
                    'bbox': {'minX': 0, 'minY': 0, 'maxX': 1000, 'maxY': 1000}})
    result = text_plan({'objects': objects}, max_shift=10)
    assert result['unresolved'] == ['name']
    assert result['remaining_conflicts']


def test_native_render_labels_are_escaped_in_geometry_preview():
    objects = fixture()
    objects[0]['text'] = '<script>bad & data</script>'
    svg = svg_preview({'objects': objects, 'conflicts': conflicts(objects)})
    assert '<script>' not in svg and '&lt;script&gt;' in svg


def test_short_wire_overrun_into_port_pin_is_reported_without_flagging_a_real_branch():
    port = {'id': 'port', 'kind': 'body', 'component_type': 'netport',
            'bbox': {'minX': -40.5, 'maxX': -9.5, 'minY': -5.5, 'maxY': 5.5}}
    pin = {'id': 'pin', 'kind': 'pin', 'parent_id': 'port', 'points': [[0, 0], [-10, 0]]}
    wire = {'id': 'wire', 'kind': 'wire', 'points': [[-2, 0], [10, 0]]}
    assert [c['overrun'] for c in conflicts([port, pin, wire])
            if c['type'] == 'wire_overruns_port_pin'] == [2]
    wire['points'] = [[0, 0], [-2, 0]]
    assert [c['overrun'] for c in conflicts([port, pin, wire])
            if c['type'] == 'wire_overruns_port_pin'] == [2]
    wire['points'] = [[0, 0], [10, 0]]
    assert not any(c['type'] == 'wire_overruns_port_pin'
                   for c in conflicts([port, pin, wire]))
    wire['points'] = [[0, -10], [0, 10]]
    assert not any(c['type'] == 'wire_overruns_port_pin'
                   for c in conflicts([port, pin, wire]))


def test_adjacent_ground_symbols_and_foreign_capacitor_pin_are_named_defects():
    left = {'id': 'ground-a', 'kind': 'body', 'component_type': 'netflag',
            'bbox': {'minX': 1879.5, 'maxX': 1900.5, 'minY': 850.5, 'maxY': 860.5}}
    right = {'id': 'ground-b', 'kind': 'body', 'component_type': 'netflag',
             'bbox': {'minX': 1899.5, 'maxX': 1920.5, 'minY': 850.5, 'maxY': 860.5}}
    next_cap_pin = {'id': 'cap-pin', 'kind': 'pin', 'parent_id': 'cap',
                    'points': [[1890, 850], [1890, 840]]}
    own_pin = {'id': 'flag-pin', 'kind': 'pin', 'parent_id': 'ground-a',
               'points': [[1890, 870], [1890, 860]]}
    found = conflicts([left, right, next_cap_pin, own_pin])
    assert any(c['type'] == 'marker_overlap' and {c['a'], c['b']} == {'ground-a', 'ground-b'}
               for c in found)
    assert any(c['type'] == 'marker_near_foreign_pin' and c['a'] == 'ground-a'
               and c['b'] == 'cap-pin' and c['distance'] == .5 for c in found)
    assert not any(c['type'] == 'marker_near_foreign_pin' and c['b'] == 'flag-pin'
                   for c in found)
    next_cap_pin['points'] = [[1890, 770], [1890, 760]]
    assert not any(c['type'] == 'marker_near_foreign_pin'
                   for c in conflicts([left, next_cap_pin, own_pin]))


@pytest.mark.asyncio
async def test_stale_visual_plan_is_rejected_before_backup_or_write():
    class Workflow(VisualWorkflows):
        async def check_target(self, p):
            return None

        async def capture(self, p):
            return {'fingerprint': 'modified-after-planning'}

        async def backup(self, p):
            pytest.fail('Stale plans must not reach writes or backup')

    workflow = Workflow()
    workflow.store = SimpleNamespace(get=lambda _: {'document': {'id': 'd', 'project_id': 'p'}, 'fingerprint': 'original'})
    with pytest.raises(ValueError, match='changed since'):
        await workflow.visual_apply({'document_id': 'd', 'project_id': 'p', 'plan_id': 'plan'})
def test_embedded_pin_text_and_net_label_attachment():
    from exiaor_eda_mcp.visual import conflicts,text_plan
    body={'id':'u','kind':'body','bbox':{'minX':10,'maxX':30,'minY':0,'maxY':20}}
    pintext={'id':'pn','kind':'text','embedded_in':'u','movable':False,'bbox':{'minX':12,'maxX':18,'minY':5,'maxY':11}}
    assert not conflicts([body,pintext])
    text={'id':'net','kind':'text','movable':True,'net_label':True,'attachment_axis':'x','x':5,'y':3,
          'bbox':{'minX':0,'maxX':5,'minY':3,'maxY':9}}
    wires=[{'id':'w1','kind':'wire','points':[[-30,0],[30,0]]},
           {'id':'w2','kind':'wire','points':[[-30,10],[30,10]]}]
    assert not conflicts([text,*wires])
    obstacle={'id':'other','kind':'text','bbox':{'minX':3,'maxX':8,'minY':3,'maxY':9}}
    plan=text_plan({'objects':[text,*wires,obstacle]})
    assert plan['changes'] and plan['changes'][0]['before']['y']==plan['changes'][0]['after']['y']


@pytest.mark.asyncio
async def test_visual_review_default_budget_is_400_and_summary_preserves_budget(tmp_path):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.mcp_server import create_server
    from exiaor_eda_mcp.visual import summary

    server = create_server(Settings(tmp_path, 0, 'isolated-test'))
    tool = next(t for t in await server.list_tools() if t.name == 'schematic_visual_review')
    assert tool.input_schema['properties']['max_objects']['default'] == 400

    class SceneWorkflow(VisualWorkflows):
        async def capture(self, p):
            records = [{'id': f'c{i}', 'type': 'COMPONENT', 'properties': {}} for i in range(250)]
            return {'document': {'id': 'd', 'project_id': 'p'}, 'fingerprint': 'fp1', 'records': records, 'warnings': []}

        async def api(self, p, path, args=None):
            if path == 'sch_PrimitiveComponent.getAll':
                return []
            return []

        async def api_reads(self, p, calls):
            return [{'minX': 0, 'minY': 0, 'maxX': 10, 'maxY': 10} for _ in calls]

    wf = SceneWorkflow()
    scene = await wf.visual_scene({'document_id': 'd'})
    assert scene['budget'] == {'limit': 400, 'total_candidates': 250, 'measured_candidates': 250, 'truncated': False}
    assert summary(scene)['budget'] == scene['budget']

    limited = await wf.visual_scene({'document_id': 'd', 'max_objects': 100})
    assert limited['budget'] == {'limit': 100, 'total_candidates': 250, 'measured_candidates': 100, 'truncated': True}
    assert any('Object budget exceeded: measuring 100/250' in w for w in limited['warnings'])


@pytest.mark.parametrize('vertical', [False, True])
def test_net_name_tangent_to_its_own_wire_is_not_moved(vertical):
    from exiaor_eda_mcp.visual import conflicts, text_plan
    name = dict(id='name', kind='text', attribute_key='NET', net_label=True, parent_id='wire',
                movable=True, x=5, y=5, attachment_axis='y' if vertical else 'x',
                bbox=dict(minX=5, maxX=25, minY=5, maxY=15))
    points = [[5,0], [5,30]] if vertical else [[0,5], [30,5]]
    wire = dict(id='wire:seg', kind='wire', width=1, points=points)
    for objects in ([name,wire], [wire,name]):
        assert not conflicts(objects)
        plan = text_plan(dict(objects=objects))
        assert not plan['changes'] and not plan['remaining_conflicts']
    assert conflicts([name, dict(wire, id='foreign:seg')])
    assert conflicts([name, dict(wire, width=3)])
    assert conflicts([dict(name, x=4, y=4), wire])
    assert conflicts([dict(name, attribute_key='Designator'), wire])
    assert conflicts([dict(name, bbox=dict(minX=1, maxX=25, minY=1, maxY=15)), wire])
    assert conflicts([dict(name, parent_id='wire2'), wire])
    assert conflicts([name, dict(wire, points=[[5, 6], [5, 30]] if vertical else [[6,5], [30,5]])])

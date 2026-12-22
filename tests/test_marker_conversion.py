"""Active-page marker conversion, tested without an editor or native Save All."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import marker_conversion as conv, marker_conversion_job as job
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.schematic_replacement import _source_guard
from exiaor_eda_mcp.store import Store


DOC = dict(project_id='p', id='d', tab_id='d@p', type=1)
SCOPE = dict(session='s', project_id='p', document_id='d', _client={'id': 'owner'})


def bounds(a, b, c, d):
    return dict(minX=a, minY=b, maxX=c, maxY=d)


def fixture(*, locked=False, wrong_net=False):
    rows, parts, pins, boxes, wires = [], [], {}, {}, []

    def add(kind, identity, **props):
        head = dict(type=kind, ticket=len(rows), id=identity) if identity else dict(type=kind)
        rows.append(json.dumps(head)+'||'+json.dumps(props))

    def wire(key, y, net, points=None):
        add('WIRE', key, zIndex=1)
        x1, x2 = points or (0, 100)
        add('LINE', key+'-line', lineGroup=key, startX=x1, endX=x2, startY=-y, endY=-y)
        if net:
            add('ATTR', key+'-net', key='NET', value=net, parentId=key, valueVisible=True, locked=locked)
        wires.append(dict(PrimitiveId=key, Line=[x1, y, x2, y], Net=net))

    def component(key, x, y, kind, net=''):
        flag = kind == 'netflag'
        label = 'Ground-GND' if flag else 'Netport-IN'
        device = dict(uuid='a'*16, libraryUuid='lib', name=label)
        symbol = dict(uuid='b'*16, libraryUuid='lib', name=label)
        add('COMPONENT', key, x=x, y=-y, partId='a', rotation=0, isMirror=False, zIndex=2)
        c = dict(PrimitiveId=key, ComponentType=kind, Component=device, Symbol=symbol,
                 X=x, Y=y, Net=net, Name=net, Rotation=0, Mirror=False, SubPartName='a')
        attrs = {'Device':device['uuid'], 'Symbol':symbol['uuid']}
        if kind == 'part':
            attrs.update({'Designator':key, 'Unique ID':key})
            c.update(Designator=key, UniqueId=key, AddIntoPcb=True)
            boxes[key] = bounds(x-5, y+10, x+5, y+30)
        else:
            attrs['Name'] = net
            if flag:
                attrs['Global Net Name'] = net
                boxes[key] = bounds(x-10.5, y-19.5, x+10.5, y-9.5)
            else:
                boxes[key] = bounds(x-40.5, y-5.5, x-9.5, y+5.5)
                boxes[key+'Name'] = bounds(x-70, y-5, x-45, y+5)
        for attr, value in attrs.items():
            add('ATTR', key+attr, parentId=key, key=attr, value=value, keyVisible=False,
                valueVisible=attr == 'Name' and not flag)
        parts.append(c)
        pins[key] = [dict(PrimitiveId=key+'-pin', X=x, Y=y, PinNumber='1',
                          PinName='IN', pinType='IN', PinLength=10, Rotation=90, NoConnected=False)]

    add('DOCHEAD', None, uuid='d', docType='SCH_PAGE', version='1')
    component('ground', 0, 0, 'netflag', 'GND')
    wire('dot', 0, '', (0, 0))
    component('port', 0, 200, 'netport', 'CLK')
    wire('a', 200, 'other' if wrong_net else 'CLK')
    component('wrong', 0, 400, 'netport', 'GND')
    wire('b', 400, '')
    component('R1', 0, 600, 'part')
    component('R2', 100, 600, 'part')
    wire('c', 600, 'DATA')
    wire('d', 800, 'GND')
    page = parse_source('|\n'.join(rows), DOC, 'sch')
    page['fingerprint'] = content_fingerprint(page)
    return page, parts, pins, wires, boxes


def converted(measured, result):
    page, parts, pins, wires, boxes = measured
    parsed = parse_source(result['source'], DOC, 'sch')
    parsed['fingerprint'] = content_fingerprint(parsed)
    after = conv.project(conv.model(page, parts, pins, wires), result['tasks'], parsed, wires)
    native = list(after['native'].values())
    target = [dict(w, Net='', Line=sum(after['geometry']['lines'][w['PrimitiveId']], [])) for w in wires]
    updated = {k:boxes[k] for k in conv.layout.measure_ids(parsed, native) if k in boxes}
    for task in result['tasks']:
        updated[task['marker_id']] = bounds(*task['envelope'])
        if task['kind'] == 'netport':
            updated[task['name_id']] = bounds(*task['envelope'])
    return parsed, native, after['pins'], target, updated


def test_conversion_preserves_existing_markers_point_and_occupied_ends():
    initial = fixture()
    plan = conv.build(*initial)
    assert set(plan['retained']) == {'port','ground'}
    assert plan['summary']['line_splits'] == 1
    assert plan['summary']['markers_replaced'] == 1
    assert plan['summary']['labels_removed'] == 3
    assert plan['summary']['markers_added'] == 2
    assert next(t for t in plan['tasks'] if t['net'] == 'DATA')['anchor'] == [50, 600]
    final = converted(initial, plan)
    assert conv.build(*final)['state'] == 'already_converted'
    assert not conv.wire_net_display_violations(final[0]['source'])
    assert conv.model(*initial[:4])['contacts'] == conv.model(*final[:4])['contacts']


@pytest.mark.parametrize('fault', ['locked', 'wrong_net', 'nc', 'bounds', 'template', 'overlap'])
def test_unsafe_input_is_not_writable(fault):
    m = fixture(locked=fault == 'locked', wrong_net=fault == 'wrong_net')
    if fault == 'nc':
        m[2]['R1'][0]['NoConnected'] = True
    if fault == 'bounds':
        m[4].pop('R1')
    if fault == 'template':
        m[4]['port'] = bounds(-90, 0, 0, 30)
    if fault == 'overlap':
        m[4]['R1'] = bounds(-100, 480, 200, 700)
        assert conv.build(*m)['state'] == 'blocked'
        return
    with pytest.raises(ValueError):
        conv.build(*m)


def test_manufacturing_snapshot_is_independent_and_requires_complete_pins():
    m = fixture()
    data = conv.model(*m[:4])
    shot = dict(m[0], project_netlist=dict(projectId='p', components={
        k:dict(props={'Designator':k}, pinInfoMap={'1':dict(net='DATA')}) for k in ('R1', 'R2')}))
    assert job._netlist(shot, m[0], data)['pin_count'] == 2
    for net in ['wrong', '', None]:
        shot['project_netlist']['components']['R1']['pinInfoMap']['1']['net'] = net
        with pytest.raises(ValueError):
            job._netlist(shot, m[0], data)


class Workflow:
    def __init__(self, tmp_path, measured):
        self.measured = measured
        self.store = Store(tmp_path)
        self.calls = []
        self.lease = dict(lease_id='one', owner=SCOPE['_client'], expires_in_seconds=5,
                          session='s', project_id='p', document_id='d')
        self.service = SimpleNamespace(extensions={'s':dict(instance_id='i', document=DOC, transport='official-cli')},
            coordinator=SimpleNamespace(current=lambda:None, snapshot=lambda:{'leases':[self.lease]}),
            jobs=SimpleNamespace(update=lambda *a, **k:None, checkpoint=lambda *a, **k:None), call=self.call)
        self.fail = False

    async def api(self, p, name):
        return {'sch_PrimitiveComponent.getAll':self.measured[1], 'sch_PrimitiveWire.getAll':self.measured[3]}[name]

    async def api_reads(self, p, calls):
        return [self.measured[2][args[0]] if name.startswith('sch_PrimitiveComponent.')
                else self.measured[4][args[0][0]] for name, args in calls]

    async def capture(self, p):
        return self.measured[0]

    async def check_target(self, p):
        assert p['document_id'] == 'd'

    async def backup(self, p):
        page = self.measured[0]
        return dict(backup_id=self.store.save('document-backup', page), fingerprint=page['fingerprint'])

    async def call(self, session, action, params):
        assert action == 'api.call' and params['path'] == 'sys_FileManager.setDocumentSource'
        assert params['marker_conversion'] and params['source_body_sha256'] == _source_guard(self.measured[0]['source'])['source_body_sha256']
        self.calls.append(params['path'])
        plan = conv.build(*self.measured)
        assert params['args'] == [plan['source']]
        if self.fail:
            raise ConnectionError('lost acknowledgement')
        self.measured = converted(self.measured, plan)
        return True


@pytest.mark.parametrize('fault', ['none','lease','stale','caller','focus','bounds','response'])
async def test_job_is_bound_backed_up_and_single_dispatch(tmp_path, fault):
    w = Workflow(tmp_path, fixture())
    try:
        fp = w.measured[0]['fingerprint']
        spec = dict(mode=conv.MODE, project_id='p', expected_fingerprint=fp)
        plan = await job.preview(w, dict(SCOPE, spec=spec))
        assert not w.calls
        p = dict(SCOPE, phase=conv.MODE, _job_id='job', expected_fingerprint=fp,
                 plan_id=plan['plan_id'], exclusive_editor_control=True)
        if fault == 'lease':
            w.lease['expires_in_seconds'] = 0
        if fault == 'stale':
            p['expected_fingerprint'] = 'changed'
        if fault == 'caller':
            p['_client'] = w.lease['owner'] = {'id':'different'}
        if fault == 'focus':
            w.service.extensions['s']['document'] = dict(DOC,id='other')
        if fault == 'bounds':
            w.measured[4]['R1']['maxX'] += 1
        if fault not in ('none','response'):
            with pytest.raises(ValueError):
                await job.apply(w, p)
            assert not w.calls
            return
        w.fail = fault == 'response'
        result = await job.apply(w, p)
        assert w.store.get(result['backup_id'])['fingerprint'] == fp
        assert result['state'] == ('needs_review' if w.fail else 'converted'), result
        with pytest.raises(ValueError, match='already attempted'):
            await job.apply(w, p)
        if not w.fail:
            check = dict(mode='verify_named_wires', project_id='p', plan_id=p['plan_id'])
            assert (await job.preview(w, dict(SCOPE, spec=check)))['state'] == 'verified'
            changed = deepcopy(w.measured)
            changed[2]['R1'][0]['PinName'] = 'changed'
            w.measured = changed
            assert (await job.preview(w, dict(SCOPE, spec=check)))['state'] == 'needs_review'
        assert len(w.calls) == 1
    finally:
        w.store.db.close()

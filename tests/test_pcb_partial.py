from copy import deepcopy
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.pcb_optimize import optimize
from exiaor_eda_mcp.pcb_partial_geometry import evaluate
from exiaor_eda_mcp.pcb_workflows import PCBWorkflows


def part(ref, x, y):
    return dict(Designator=ref, PrimitiveId=ref, X=x, Y=y, Layer=1, Rotation=0, PrimitiveLock=False,
                bbox=dict(minX=x-20, maxX=x+20, minY=y-20, maxY=y+20),
                Pads=[dict(primitiveId='p', net='N')], internal_vias=[],
                pad_geometry=[dict(PrimitiveId=ref+'p', X=x, Y=y, Pad=['ELLIPSE', 12, 12], Net='N')])


def row(kind, uid, **props):
    return dict(type=kind, id=uid, properties=props)


def fixture(height=500):
    parts = [part('A', 100, 200), part('B', 800, -600)]
    records = [row('POLY', 'outline', layerId=11, path=['R', 0, 500, 1000, height, 0, 0],
                   groupId=0, width=10, polyType='BOARD_OUTLINE', locked=False),
               row('FILL', 'fill', layerId=12, path=[['R', 300, 500, 200, 200, 0, 0]],
                   width=1, fillStyle='SOLID'),
               row('ATTR', 'attr', parentId='B', x=810, y=-630, key='Designator', value='B'),
               row('PAD_NET', 'net', padNet='N')]
    for c in parts:
        records.append(row('COMPONENT', c['PrimitiveId'], x=c['X'], y=c['Y'],
                           angle=0, layerId=1, groupId=0, locked=False))
    scene = dict(kind='pcb', devices=parts, document=dict(id='d', project_id='p'),
                 fingerprint='first', records=records)
    params = dict(mode='preserve_fixed', session='s', project_id='p', document_id='d',
                  outline_id='outline', snapshot_id='snap', fixed_refs=['A'], edge_refs=[],
                  board=dict(x_mm=0, y_mm=-12.7, width_mm=25.4, height_mm=25.4),
                  placements=[dict(ref='B', x_mm=12.7, y_mm=-5.08)])
    return scene, params


@pytest.mark.parametrize('locked', [False, True])
def test_fixed_seed_cannot_override_real_pose(locked):
    c = part('A', 100, 200)
    c['PrimitiveLock'] = locked
    for override in (dict(rotation=90), dict(x_mm=1), dict(y_mm=6)):
        with pytest.raises(ValueError, match='Fixed'):
            optimize([c], [{**dict(ref='A', x_mm=2.54, y_mm=5.08), **override}], {}, [], [] if locked else ['A'])


@pytest.mark.parametrize('fault', ['locked', 'in_board', 'rotate', 'grouped', 'fixed', 'missing',
                                   'routed', 'unknown_fill', 'second_outline', 'edge', 'top', 'shrink'])
def test_strict_scope(fault):
    scene, p = fixture()
    c, src = scene['devices'][1], scene['records'][-1]['properties']
    if fault == 'locked':
        src['locked'] = c['PrimitiveLock'] = True
    if fault == 'in_board':
        src['y'] = c['Y'] = 100
    if fault == 'rotate':
        p['placements'][0]['rotation'] = 90
    if fault == 'grouped':
        src['groupId'] = 1
    if fault == 'fixed':
        p['fixed_refs'].append('B')
    if fault == 'missing':
        p['fixed_refs'] = []
    if fault == 'routed':
        scene['records'].append(row('VIA', 'via'))
    if fault == 'unknown_fill':
        scene['records'][1]['properties']['netName'] = 'N'
    if fault == 'second_outline':
        scene['records'].append(dict(scene['records'][0], id='other'))
    if fault == 'edge':
        p['edge_refs'].append('B')
    if fault == 'top':
        p['board']['y_mm'] = 0
    if fault == 'shrink':
        p['board'].update(height_mm=10, y_mm=2.7)
    with pytest.raises(ValueError):
        evaluate(scene, p)


def test_body_overhang_is_not_a_pad_or_drill_exemption():
    scene, p = fixture()
    c = scene['devices'][0]
    c['bbox']['minX'] = -40
    assert evaluate(scene, p)['issues'][0]['rule'] == 'board_envelope'
    p['edge_refs'] = ['A']
    assert evaluate(scene, p)['overhang_mm'] == {'A': 1.016}
    c['pad_geometry'][0].update(Hole=['ROUND', 100], HoleOffsetX=-60, HoleOffsetY=0)
    with pytest.raises(ValueError, match='drill'):
        evaluate(scene, p)


class Host(PCBWorkflows):
    def __init__(self, height=500):
        self.scene, self.p = fixture(height)
        self.data = {'snap': deepcopy(self.scene)}
        self.store = self
        self.writes = []
        self.fault = None
        self.lease = 'held'
        self.service = SimpleNamespace(coordinator=self)

    def current(self):
        return dict(client=dict(id='owner'))

    def snapshot(self):
        return dict(leases=[dict(session='s', document_id='d', project_id='p', owner=dict(id='owner'),
                                 lease_id=self.lease, expires_in_seconds=10)] if self.lease else [])

    def save(self, kind, value):
        key = kind+str(len(self.data))
        self.data[key] = deepcopy(value)
        return key

    def get(self, key):
        return deepcopy(self.data[key])

    def operation_receipt(self, key, value=None):
        if value is not None:
            self.data[key] = deepcopy(value)
        return self.data.get(key)

    async def check_target(self, p):
        assert p['session'] == 's'

    async def pcb_capture(self, p):
        return deepcopy(self.scene)

    async def pcb_scene(self, p):
        assert p['include_pads'] is True
        return dict(snapshot_id=self.save('snap', self.scene))

    async def backup(self, p):
        return dict(backup_id='backup', fingerprint=self.scene['fingerprint'])

    async def api(self, p, path, args=None):
        poly = self.scene['records'][0]['properties']
        if path == 'pcb_PrimitivePolyline.get':
            return dict(PrimitiveId='outline', Layer=11, LineWidth=10, PrimitiveLock=False,
                        Polygon=dict(source=poly['path']))
        if path == 'pcb_MathPolygon.createPolygon':
            self.polygon = args[0]
            return {'$handle': 'shape', 'source': self.polygon}
        if path == 'pcb_PrimitiveComponent.get':
            assert args == ['B']
            if self.fault == 'lost_lease':
                self.lease = None
            return self.scene['devices'][1]
        self.writes.append(path)
        if path == 'pcb_PrimitivePolyline.modify':
            assert args == ['outline', {'polygon': {'$handle': 'shape'}}]
            poly['path'] = self.polygon
            self.scene['fingerprint'] = 'second'
        elif path == 'pcb_PrimitiveComponent.modify':
            assert args == ['B', {'x': 500, 'y': -200}]
            self.scene['devices'][1] = part('B', 500, -200)
            self.scene['records'][-1]['properties'].update(args[1])
            self.scene['records'][2]['properties'].update(x=510, y=-230)
            self.scene['fingerprint'] = 'last'
            if self.fault == 'net':
                self.scene['records'][3]['properties']['padNet'] = 'wrong'
            if self.fault == 'silk':
                self.scene['records'][2]['properties']['x'] += 1
            if self.fault == 'pad':
                self.scene['devices'][0]['pad_geometry'][0]['X'] += 1
            if self.fault == 'fixed':
                self.scene['devices'][0]['X'] += 1
            if self.fault == 'timeout':
                raise TimeoutError('unconfirmed')
        elif path == 'pcb_Document.save':
            return True
        else:
            raise AssertionError(path)

    async def submit(self, plan, **kwargs):
        return await self.pcb_placement_apply({**self.p, 'plan_id': plan['plan_id'], 'stage': plan['stage'],
                                              'exclusive_editor_control': True, **kwargs})


@pytest.mark.asyncio
async def test_two_independent_stages_require_refresh_and_confirmed_lease():
    host = Host()
    result = await host.pcb_placement_optimize(host.p)
    assert result['stage'] == 'outline' and not host.writes
    for override in [dict(stage='placement'), dict(exclusive_editor_control=False), dict(save=True)]:
        with pytest.raises(ValueError):
            await host.submit(result, **override)
    assert (await host.submit(result))['verified']
    assert host.writes == ['pcb_PrimitivePolyline.modify']
    with pytest.raises(ValueError):
        await host.pcb_placement_optimize(host.p)
    host.p['snapshot_id'] = host.save('snap', host.scene)
    result = await host.pcb_placement_optimize(host.p)
    assert result['stage'] == 'placement'
    proof = await host.submit(result, save=True)
    assert proof['verified'] and proof['saved'] and proof['changed_ids'] == ['B']
    assert host.writes[1:] == ['pcb_PrimitiveComponent.modify', 'pcb_Document.save']


@pytest.mark.asyncio
async def test_protected_fill_blocks_plan():
    host = Host()
    host.p['placements'][0].update(x_mm=10.16, y_mm=10.16)
    result = await host.pcb_placement_optimize(host.p)
    assert result['state'] == 'blocked' and 'plan_id' not in result
    assert result['issues'][0]['rule'] == 'protected_fill'


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['lost_lease', 'timeout', 'net', 'silk', 'fixed', 'pad'])
async def test_partial_stage_stops_without_save_or_replay(fault):
    host = Host(1000)
    result = await host.pcb_placement_optimize(host.p)
    host.fault = fault
    proof = await host.submit(result, save=True)
    assert proof['state'] == ('failed' if fault == 'lost_lease' else 'needs_review')
    assert host.writes == ([] if fault == 'lost_lease' else ['pcb_PrimitiveComponent.modify'])
    host.lease = 'held'
    with pytest.raises(ValueError):
        await host.submit(result)


def file_report(text):
    import base64
    return dict(kind='file', base64=base64.b64encode(text.encode('utf8')).decode('ascii'))


class NormalizingHost(Host):
    def __init__(self):
        super().__init__()
        self.scene['records'].insert(-1, row('LAYER', 'board', layerId=11, layerType='OUTLINE', use=True, locked=False))
        self.scene['records'][2]['properties'].update(layerId=3, keyVisible=False, valueVisible=False)
        self.data['snap'] = deepcopy(self.scene)
        self.text = '板子尺寸:   25.4mm x 25.4mm'
        self.layer_count = 1

    def job(self, key):
        return self.data[key]

    async def api(self, p, path, args=None):
        if path == 'pcb_PrimitivePolyline.getAll':
            poly = await super().api(p, 'pcb_PrimitivePolyline.get', ['outline'])
            return [dict(poly, PrimitiveType='Polyline')]*self.layer_count
        if path == 'pcb_Primitive.getPrimitivesBBox':
            return dict(minX=-5, minY=-505, maxX=1005, maxY=505)
        if path == 'pcb_ManufactureData.getPcbInfoFile':
            return file_report(self.text)
        r = await super().api(p, path, args)
        if path == 'pcb_PrimitivePolyline.modify':
            self.scene['records'][0]['properties']['polyType'] = 'NORMAL'
        if path == 'pcb_PrimitiveComponent.modify' and self.fault == 'unchanged_hidden':
            self.scene['records'][2]['properties'].update(x=810, y=-630)
        if path == 'pcb_Document.save':
            if self.fault == 'restore_role':
                self.scene['records'][0]['properties']['polyType'] = 'BOARD_OUTLINE'
            if self.fault == 'shift_after_save':
                self.scene['records'][2]['properties']['x'] += 2
            if self.fault == 'stale_size':
                self.text = '板子尺寸: 25.4mm x 12.7mm'
        return r

    async def old_job(self):
        before = deepcopy(self.scene)
        result = await self.pcb_placement_optimize(self.p)
        receipt = await self.submit(result)
        assert receipt['state'] == 'completed' and receipt['normalized_outline_verified']
        self.data['backup'] = before
        receipt.update(state='needs_review', error='Unverified PCB source change: POLY outline')
        receipt.pop('verified')
        self.data[receipt['receipt_id']] = self.data[receipt['artifact_id']] = {
            k: v for k, v in receipt.items() if k not in ('artifact_id', 'receipt_id')}
        params = dict(session='s', project_id='p', document_id='d')
        self.data['original'] = dict(**params, id='original', state='finished', operation='pcb.placement_apply',
                                     result=receipt, owner={'id': 'owner'}, input_artifact_id='args')
        self.data['args'] = dict(operation='pcb.placement_apply', parameters={
            **params, 'plan_id': result['plan_id'], 'stage': 'outline', 'exclusive_editor_control': True})
        self.p = dict(**params, snapshot_id=self.save('snap', self.scene), mode='preserve_fixed', outline_job_id='original')
        self.writes.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [None, 'restore_role', 'unchanged_hidden', 'shift_after_save', 'stale_size'])
async def test_read_only_old_outline_recovery_and_separate_placement(fault):
    h = NormalizingHost()
    await h.old_job()
    prior = deepcopy(h.data['original'])
    result = await h.pcb_placement_optimize(h.p)
    assert result['stage'] == 'placement' and result['outline_proof']['native_size_mm'] == [25.4, 25.4]
    assert h.writes == [] and h.data['original'] == prior
    h.fault = fault
    proof = await h.submit(result, save=True)
    assert h.writes == ['pcb_PrimitiveComponent.modify', 'pcb_Document.save']
    assert proof['saved'] and proof['saved_snapshot_id']
    if fault in ('shift_after_save', 'stale_size'):
        assert proof['state'] == 'needs_review'
    else:
        assert proof['verified']
        assert proof['retained_hidden_designators'] == (['attr'] if fault == 'unchanged_hidden' else [])


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['unproven', 'owner', 'pending', 'scope', 'revised', 'receipt', 'duplicate',
                                   'size', 'malformed', 'multiple', 'backup', 'layer', 'cutout', 'pose'])
async def test_recovery_requires_receipt_source_and_independent_native_board_size(fault):
    h = NormalizingHost()
    await h.old_job()
    job = h.data['original']
    if fault == 'unproven':
        h.p.update(h.data[job['result']['plan_id']]['spec'])
        h.p.pop('outline_job_id')
    if fault == 'owner':
        job['owner']['id'] = 'other'
    if fault == 'pending':
        job['result']['pending_id'] = 'outline'
    if fault == 'scope':
        job['project_id'] = 'other'
    if fault == 'revised':
        h.p['fixed_refs'] = ['B']
    if fault == 'receipt':
        job['result']['error'] = 'different'
    if fault == 'duplicate':
        h.layer_count = 2
    if fault == 'size':
        h.text = '板子尺寸: 25.4mm x 12.7mm'
    if fault == 'malformed':
        h.text = '板子尺寸: 25.4in x 25.4in'
    if fault == 'multiple':
        h.text += '\n'+h.text
    if fault == 'backup':
        h.data['backup']['records'][0]['properties']['width'] = 9
    if fault in ('layer', 'cutout'):
        for scene in [h.scene, h.data[h.p['snapshot_id']], h.data[job['result']['snapshot_id']]]:
            if fault == 'layer':
                scene['records'][-2]['properties']['layerType'] = 'OTHER'
            else:
                scene['records'][0]['properties']['polyType'] = 'BOARD_CUTOUT'
    if fault == 'pose':
        h.data[h.p['snapshot_id']]['devices'][0]['X'] += 1
    with pytest.raises(ValueError):
        await h.pcb_placement_optimize(h.p)
    assert not h.writes


class PadHost(NormalizingHost):
    """Two rounded reads with a true center 0.04 mil from the part origin."""
    def __init__(self):
        super().__init__()
        self.scene['record_counts'] = {'PAD_NET': 1}
        self.scene['records'][2]['properties']['x'] += .04
        self.scene['records'][-1]['properties']['x'] += .04
        moved = self.scene['devices'][1]
        moved['X'] += .04
        for k in ('minX', 'maxX'):
            moved['bbox'][k] += .04
        moved['pad_geometry'][0].update(PrimitiveType='ComponentPad', ParentComponentPrimitiveId='B',
                                        Pad=['RECT', 12, 12, 0], X=800.1, Rotation=0)
        self.data['snap'] = deepcopy(self.scene)
        self.offset = .04

    async def backup(self, p):
        return dict(backup_id=self.save('copy', self.scene), fingerprint=self.scene['fingerprint'])

    async def api(self, p, path, args=None):
        if path == 'pcb_Document.save' and self.fault == 'unconfirmed':
            self.writes.append(path)
            raise TimeoutError('No acknowledgement')
        result = await super().api(p, path, args)
        if path == 'pcb_PrimitiveComponent.modify':
            self.scene['devices'][1]['pad_geometry'][0].update(PrimitiveType='ComponentPad',
                ParentComponentPrimitiveId='B', Pad=['RECT', 12, 12, 0], Rotation=0)
        return result

    async def api_reads(self, p, calls):
        assert calls == [('pcb_Primitive.getPrimitivesBBox', [['Bp']])]
        return [dict(minX=494+self.offset, maxX=506+self.offset, minY=-206, maxY=-194)]

    async def old_placement(self):
        await self.old_job()
        ready = await self.pcb_placement_optimize(self.p)
        self.offset = .25
        result = await self.submit(ready, save=True)
        assert result['error'] == 'Unexpected pad_geometry change: Bp' and not result['save_attempted']
        self.offset = .04
        params = dict(session='s', project_id='p', document_id='d')
        self.data['job'] = dict(**params, id='job', operation='pcb.placement_apply', state='finished',
                                owner=dict(id='owner'), result=result, input_artifact_id='placement-input')
        self.data['placement-input'] = dict(operation='pcb.placement_apply', parameters=dict(
            **params, plan_id=ready['plan_id'], stage='placement', save=True, exclusive_editor_control=True))
        self.p = dict(**params, mode='preserve_fixed', placement_job_id='job', snapshot_id=self.save('snap', self.scene))
        self.writes.clear()

    async def save_plan(self, plan, **kw):
        args = dict(session='s', project_id='p', document_id='d', plan_id=plan['plan_id'],
                    stage='save_only', save=True, exclusive_editor_control=True)
        return await self.pcb_placement_apply({**args, **kw})


@pytest.mark.asyncio
async def test_new_placement_checks_native_centers_before_saving():
    h = PadHost()
    await h.old_job()
    plan = await h.pcb_placement_optimize(h.p)
    result = await h.submit(plan, save=True)
    assert result['verified'] and result['rounded_pad_count'] == 1
    assert h.writes == ['pcb_PrimitiveComponent.modify', 'pcb_Document.save']


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [None, 'unconfirmed', 'shift_after_save', 'stale_size', 'restore_role'])
async def test_one_save_never_replays_a_translation_or_uncertain_save(fault):
    h = PadHost()
    await h.old_placement()
    original = deepcopy(h.data['job'])
    first = await h.pcb_placement_optimize(h.p)
    second = await h.pcb_placement_optimize(h.p)
    assert h.writes == [] and first['stage'] == 'save_only' and first['changes'] == 0
    assert first['placement_proof']['rounded_pads'] == 1
    for overrides in [dict(save=False), dict(stage='placement'), dict(exclusive_editor_control=False),
                      dict(placements=[])]:
        with pytest.raises(ValueError):
            await h.save_plan(first, **overrides)
    assert not h.writes
    h.fault = fault
    result = await h.save_plan(first)
    assert result['save_attempted'] and result['changed_ids'] == []
    assert result['saved'] is (fault != 'unconfirmed')
    if fault in ('unconfirmed', 'shift_after_save', 'stale_size'):
        assert result['state'] == 'needs_review'
    else:
        assert result['verified'] and result['pad_nets_preserved']
    with pytest.raises(ValueError):
        await h.save_plan(second)
    assert h.writes == ['pcb_Document.save']
    assert h.data['job'] == original


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['bbox', 'unexplained', 'changed_pad', 'wrong_owner', 'already_attempted',
                                   'pending', 'partial', 'no_save_permission', 'fixed', 'board'])
async def test_save_plan_refuses_incomplete_placement_evidence(fault):
    h = PadHost()
    await h.old_placement()
    job = h.data['job']
    result = job['result']
    if fault == 'bbox':
        h.offset = .06
    if fault == 'unexplained':
        h.offset = -.04
    if fault == 'changed_pad':
        h.data[h.p['snapshot_id']]['devices'][1]['pad_geometry'][0]['Net'] = 'other'
    if fault == 'wrong_owner':
        job['owner']['id'] = 'foreign'
    if fault in ('already_attempted', 'pending', 'partial'):
        for receipt in (result, h.data[result['receipt_id']], h.data[result['artifact_id']]):
            if fault == 'already_attempted':
                receipt['save_attempted'] = True
            if fault == 'pending':
                receipt['pending_id'] = 'B'
            if fault == 'partial':
                receipt['changed_ids'] = []
    if fault == 'no_save_permission':
        h.data['placement-input']['parameters']['save'] = False
    if fault == 'fixed':
        h.data[h.p['snapshot_id']]['devices'][0]['Y'] += .1
    if fault == 'board':
        h.text = '板子尺寸: 25.4mm x 12.7mm'
    with pytest.raises(ValueError):
        await h.pcb_placement_optimize(h.p)
    assert not h.writes

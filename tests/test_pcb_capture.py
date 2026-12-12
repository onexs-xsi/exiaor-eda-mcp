from copy import deepcopy
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.capabilities import MIN_RUNTIME
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.workflows import Workflows


class PCBFixture(Workflows):
    def __init__(self, tmp_path, runtime=MIN_RUNTIME, count=35):
        self.requests = []
        self.captures = 0
        self.fingerprints = ['stable']
        self.components = [{'PrimitiveId': f'c{i}', 'Designator': f'U{i}',
                            'Pads': [{'primitiveId': 'p1', 'net': 'GND'}]} for i in range(count)]
        self.components[0]['Pads'].extend([
            {'primitiveId': 'v', 'net': 'GND'},
            {'primitiveId': 'wrong', 'net': 'GND'},
            {'primitiveId': 'graphic', 'net': 'GND'},
        ])
        self.attrs = [{'PrimitiveId': 'a1', 'Value': 'U1', 'ValueVisible': True},
                      {'PrimitiveId': 'a2', 'Value': 'hidden'},
                      {'PrimitiveId': 'a3', 'Value': 'R2', 'KeyVisible': True}]
        self.fail_batch = False
        super().__init__(SimpleNamespace(store=Store(tmp_path),
                                        extensions={'s': {'version': runtime}}, call=self.call))

    async def pcb_capture(self, p):
        fingerprint = self.fingerprints[min(self.captures, len(self.fingerprints) - 1)]
        self.captures += 1
        return {'fingerprint': fingerprint, 'document': {'id': 'd', 'project_id': 'p'},
                'kind': 'pcb', 'records': [], 'record_counts': {}, 'warnings': []}

    def result(self, path, args):
        if path == 'pcb_PrimitiveComponent.getAll':
            return deepcopy(self.components)
        if path == 'pcb_PrimitiveAttribute.getAll':
            return deepcopy(self.attrs)
        if path == 'pcb_Primitive.getPrimitivesBBox':
            key = args[0][0]
            coordinate = int(''.join(c for c in key if c.isdigit()) or '0') * 20
            return {'minX': coordinate, 'maxX': coordinate + 10, 'minY': 20, 'maxY': 30, '$handle': 'discard'}
        if path == 'pcb_PrimitiveComponent.getAllPinsByPrimitiveId':
            return [{'PrimitiveId': args[0] + 'p1', 'Net': 'GND', '$handle': 'discard'}]
        if path == 'pcb_PrimitiveVia.get':
            return {'PrimitiveId': args[0], 'PrimitiveType': 'Other' if args[0].endswith('graphic') else 'Via',
                    'Net': 'VCC' if args[0].endswith('wrong') else 'GND'}
        raise AssertionError(f'Unexpected API path: {path}')

    async def call(self, session, action, p):
        assert session == 's' and p['document_id'] == 'd'
        self.requests.append((action, deepcopy(p)))
        if action == 'api.read_batch':
            if self.fail_batch:
                return {'results': [{'ok': False, 'error': 'document switched'} for _ in p['calls']]}
            return {'results': [{'ok': True, 'result': self.result(c['path'], c['args'])} for c in p['calls']]}
        assert action == 'api.call'
        return self.result(p['path'], p['args'])


@pytest.fixture
def workflow(tmp_path):
    value = PCBFixture(tmp_path)
    yield value
    value.store.db.close()


@pytest.mark.asyncio
async def test_pcb_scene_batches_ordered_measurements_and_preserves_via_identity(workflow):
    result = await workflow.pcb_scene({'session': 's', 'document_id': 'd', 'include_pads': True})
    snapshot = workflow.store.get(result['snapshot_id'])
    batches = [p['calls'] for action, p in workflow.requests if action == 'api.read_batch']
    assert [len(batch) for batch in batches] == [64, 6]
    assert workflow.captures == 2  # No third full-source read without mechanical objects.
    for index, component in enumerate(snapshot['devices']):
        assert component['bbox']['minX'] == index * 20
        assert '$handle' not in component['bbox']
        assert component['pad_geometry'] == [{'PrimitiveId': f'c{index}p1', 'Net': 'GND'}]
    assert snapshot['devices'][0]['internal_vias'] == [{'PrimitiveId': 'c0v', 'PrimitiveType': 'Via', 'Net': 'GND'}]
    assert all(not component['internal_vias'] for component in snapshot['devices'][1:])
    assert all(p['path'] != 'pcb_PrimitiveVia.get' or p['args'][0] != 'c0p1'
               for action, p in workflow.requests if action == 'api.call')


@pytest.mark.asyncio
async def test_old_runtime_retains_individual_reads_and_mechanical_verification(tmp_path):
    workflow = PCBFixture(tmp_path, runtime='0.1.10', count=2)
    try:
        result = await workflow.pcb_scene({'session': 's', 'document_id': 'd', 'mechanical_ids': ['m7']})
        snapshot = workflow.store.get(result['snapshot_id'])
        assert workflow.captures == 3
        assert all(action == 'api.call' for action, _ in workflow.requests)
        assert snapshot['mechanical_obstacles'][0]['id'] == 'm7'
        assert snapshot['mechanical_obstacles'][0]['bbox']['minX'] == 140
    finally:
        workflow.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mechanical', [False, True])
async def test_changed_document_cannot_persist_a_pcb_snapshot(workflow, mechanical):
    workflow.fingerprints = ['stable', 'stable', 'changed'] if mechanical else ['stable', 'changed']
    parameters = {'session': 's', 'document_id': 'd', 'mechanical_ids': ['m1'] if mechanical else []}
    with pytest.raises(ValueError, match='PCB changed'):
        await workflow.pcb_scene(parameters)
    assert workflow.store.db.execute('SELECT count(*) FROM artifacts').fetchone()[0] == 0


@pytest.mark.asyncio
async def test_failed_batch_is_not_retried_or_persisted(workflow):
    workflow.fail_batch = True
    with pytest.raises(RuntimeError, match='document switched'):
        await workflow.pcb_scene({'session': 's', 'document_id': 'd'})
    assert workflow.captures == 1
    assert [action for action, _ in workflow.requests] == ['api.call', 'api.read_batch']
    assert workflow.store.db.execute('SELECT count(*) FROM artifacts').fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('assigned', [False, True])
async def test_host_null_pin_list_requires_a_padless_footprint(workflow, assigned):
    workflow.components = [{'PrimitiveId': 'c1', 'Designator': 'H1',
                            'Pads': [{'primitiveId': 'p1', 'net': 'GND'}] if assigned else None}]
    native_result = workflow.result
    workflow.result = lambda path, args: None if path.endswith('.getAllPinsByPrimitiveId') else native_result(path, args)
    params = {'session': 's', 'document_id': 'd', 'include_pads': True}
    if assigned:
        with pytest.raises(ValueError, match='Missing pad geometry for H1'):
            await workflow.pcb_scene(params)
    else:
        result = await workflow.pcb_scene(params)
        item = workflow.store.get(result['snapshot_id'])['devices'][0]
        assert result['pad_assignments'] == 0
        assert item['Pads'] == item['pad_geometry'] == item['internal_vias'] == []
        assert item['bbox']['maxX'] > item['bbox']['minX']


@pytest.mark.asyncio
async def test_visual_review_batches_only_visible_attributes_and_checks_final_source(workflow):
    result = await workflow.pcb_visual_review({'session': 's', 'document_id': 'd',
                                             'board': {'width_mm': 50, 'height_mm': 50}})
    assert result['visible_texts'] == 2
    assert workflow.captures == 3
    batches = [p['calls'] for action, p in workflow.requests if action == 'api.read_batch']
    assert [call['args'] for call in batches[-1]] == [[['a1']], [['a3']]]

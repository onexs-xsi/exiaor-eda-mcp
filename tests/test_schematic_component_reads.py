import pytest

from exiaor_eda_mcp.schematic_component_reads import current_page_components


class Native:
    def __init__(self, count=275):
        self.ids = [f'id-{i}' for i in range(count)]
        self.calls = []
        self.enumerations = 0
        self.mode = ''

    async def __call__(self, method, args):
        self.calls.append((method, args))
        if method.endswith('getAllPrimitiveId'):
            assert args[1] is False
            self.enumerations += 1
            if self.mode == 'drift' and self.enumerations == 2:
                return self.ids + ['new-id']
            if self.mode == 'bad-enumeration':
                return ['same', 'same']
            return list(self.ids)
        assert method == 'sch_PrimitiveComponent.get'
        assert len(args[0]) <= 20
        if self.mode == 'timeout':
            raise TimeoutError('native batch timeout')
        result = [{'PrimitiveId': i, 'ComponentType': 'part'} for i in reversed(args[0])]
        if self.mode == 'missing': result.pop()
        if self.mode == 'duplicate': result.append(result[0])
        if self.mode == 'wrong-id': result[0]['PrimitiveId'] = 'other'
        if self.mode == 'wrong-type': result[0]['ComponentType'] = 'netport'
        if self.mode == 'no-type': result[0].pop('ComponentType')
        return result


@pytest.mark.asyncio
async def test_large_page_is_complete_in_bounded_native_calls():
    native = Native()
    result = await current_page_components(native)
    assert [row['PrimitiveId'] for row in result] == native.ids
    assert native.enumerations == 2
    assert len(native.calls) == 16
    assert all(method != 'sch_PrimitiveComponent.getAll' for method, _ in native.calls)


@pytest.mark.asyncio
async def test_empty_page_is_enumerated_twice_without_get():
    native = Native(0)
    assert await current_page_components(native) == []
    assert native.enumerations == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['drift', 'bad-enumeration', 'missing', 'duplicate', 'wrong-id', 'wrong-type', 'no-type'])
async def test_incomplete_or_changed_coverage_fails(mode):
    native = Native(2)
    native.mode = mode
    with pytest.raises(RuntimeError):
        await current_page_components(native, 'part')


@pytest.mark.asyncio
async def test_timeout_is_propagated_without_replay():
    native = Native(2)
    native.mode = 'timeout'
    with pytest.raises(TimeoutError):
        await current_page_components(native)
    assert len(native.calls) == 2


@pytest.mark.parametrize('size', [0, 1, 20, 21, 275])
async def test_page_batch_uses_one_enumeration_for_each_boundary(size):
    native = Native(size)
    batches = []
    async def batch():
        batches.append(True)
        reply = dict(ids=await native('sch_PrimitiveComponent.getAllPrimitiveId', [None, False]))
        if size <= 20:
            reply['objects'] = await native('sch_PrimitiveComponent.get', [native.ids]) if size else []
            reply['after'] = await native('sch_PrimitiveComponent.getAllPrimitiveId', [None, False])
        return reply

    result = await current_page_components(native, batch=batch)
    assert len(batches) == 1 and native.enumerations == 2
    assert len(native.calls) == 2 + (size + 19)//20
    assert [row['PrimitiveId'] for row in result] == native.ids


@pytest.mark.parametrize('reply', [
    None, {}, {'ids': []}, {'ids': ['x'], 'after': ['x'], 'objects': []},
    {'ids': [], 'after': ['x'], 'objects': []},
    {'ids': ['a','a'], 'after': ['a','a'], 'objects': []},
    {'ids': ['a'], 'after': ['a'], 'objects': [{'PrimitiveId': 'a'}]},
    {'ids': ['a'], 'after': ['a'], 'objects': [{'PrimitiveId': 'b', 'ComponentType': 'part'}]},
    {'ids': ['a'], 'after': ['a','a'], 'objects': [{'PrimitiveId': 'a', 'ComponentType': 'part'}]},
    {'ids': [str(i) for i in range(21)], 'objects': []},
])
async def test_no_fallback_after_malformed_private_batch(reply):
    native = Native(1)
    async def batch():
        return reply
    with pytest.raises(RuntimeError):
        await current_page_components(native, batch=batch)
    assert not native.calls


async def test_no_replay_after_batch_timeout():
    native = Native(1)
    count = 0
    async def batch():
        nonlocal count
        count += 1
        raise TimeoutError()
    with pytest.raises(TimeoutError):
        await current_page_components(native, batch=batch)
    assert count == 1 and not native.calls


@pytest.mark.parametrize('mode', ['owned', 'visible', 'unscoped', 'filtered', 'another_session', 'cancel'])
async def test_only_unfiltered_private_page_uses_internal_mode(mode, tmp_path):
    from types import SimpleNamespace
    from exiaor_eda_mcp.jlc_hidden import PrivateWindow
    from exiaor_eda_mcp.workflows import Workflows

    calls = []
    async def call(sid, action, params):
        calls.append((action, params))
        if action == 'api.read_batch':
            return dict(ids=[], after=[], objects=[])
        assert params['path'] == 'sch_PrimitiveComponent.getAllPrimitiveId'
        return []
    def checkpoint(job):
        if mode == 'cancel':
            raise RuntimeError('cancelled')
    window = None if mode == 'visible' else PrivateWindow('s', 1, tmp_path/'copy.eprj3')
    service = SimpleNamespace(store=None, call=call, cli_host=SimpleNamespace(_private_window=window),
                              jobs=SimpleNamespace(checkpoint=checkpoint))
    w = Workflows(service)
    p = dict(session='t' if mode == 'another_session' else 's', document_id='page', _job_id='job')
    if mode != 'unscoped':
        p['project_id'] = 'project'
    if mode == 'cancel':
        with pytest.raises(RuntimeError, match='cancelled'):
            await w.api(p, 'sch_PrimitiveComponent.getAll')
        assert calls == []
        return
    result = await w.api(p, 'sch_PrimitiveComponent.getAll', ['part'] if mode == 'filtered' else [])
    assert result == []
    if mode == 'owned':
        assert calls == [('api.read_batch', dict(mode='schematic.components', project_id='project', document_id='page'))]
    else:
        assert [a for a,_ in calls] == ['api.call','api.call']

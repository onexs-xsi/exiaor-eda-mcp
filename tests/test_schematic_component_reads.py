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

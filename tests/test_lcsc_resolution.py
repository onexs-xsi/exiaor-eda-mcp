"""Exact C-number resolution uses the verified current-host property search."""
import pytest

from test_component_selection import device, selection


@pytest.mark.asyncio
async def test_batch_codes_resolve_in_requested_library_without_unstable_native_batch(selection):
    calls = []
    async def api(p, path, args):
        calls.append((path, args))
        assert path == 'lib_Device.searchByProperties'
        assert args[1] == 'official-library'
        code = args[0]['supplierId']
        return [device(int(code[1:]) - 1000)]
    selection.api = api
    result = await selection.component_search({'session': 's', 'library_uuid': 'official-library',
                                               'lcsc_ids': ['C1000', 'C1001', 'C1002']})
    assert [row['supplierId'] for row in result['items']] == ['C1000', 'C1001', 'C1002']
    assert len(calls) == 3 and result['state'] == 'exhausted'
    assert result['lcsc_lookup']['resolved'] == 3


@pytest.mark.asyncio
async def test_missing_code_does_not_stop_remaining_exact_queries(selection):
    async def api(p, path, args):
        assert path == 'lib_Device.searchByProperties'
        return [] if args[0]['supplierId'] == 'C1000' else [device(1)]
    selection.api = api
    result = await selection.component_search({'session': 's', 'lcsc_ids': ['C1000', 'C1001']})
    assert [row['supplierId'] for row in result['items']] == ['C1001']
    assert result['lcsc_lookup']['empty_queries'] == 1
    assert result['lcsc_lookup']['queried'] == 2


@pytest.mark.asyncio
async def test_each_native_row_must_match_its_own_requested_code(selection):
    async def api(p, path, args):
        assert path == 'lib_Device.searchByProperties'
        return [device(2, **{'Supplier Part': 'C1001'}) | {'supplierId': 'C1001'}] if args[0]['supplierId'] == 'C1000' else [device(1)]
    selection.api = api
    result = await selection.component_search({'session': 's', 'lcsc_ids': ['C1000', 'C1001']})
    assert [row['uuid'] for row in result['items']] == ['device-1']
    assert result['excluded']['mismatch'] == 1


@pytest.mark.asyncio
async def test_exact_code_multi_match_pagination_keeps_small_distinct_batches(selection):
    calls = []
    rows = [{**device(i), 'supplierId': 'C1000'} for i in range(21)]
    async def api(p, path, args):
        assert path == 'lib_Device.searchByProperties'
        calls.append(args[-1])
        size, page = args[-2:]
        return rows[(page - 1) * size:page * size]
    selection.api = api
    first = await selection.component_search({'session': 's', 'lcsc_ids': ['C1000']})
    second = await selection.component_search_more({'session': 's', 'cursor': first['next_cursor'],
                                                    'reason': 'All previous candidate footprints are unsuitable'})
    third = await selection.component_search_more({'session': 's', 'cursor': second['next_cursor'],
                                                   'reason': 'All previous candidate footprints are unsuitable'})
    assert [result['returned'] for result in (first, second, third)] == [10, 10, 1]
    assert calls == [1, 2]
    assert len({row['uuid'] for result in (first, second, third) for row in result['items']}) == 21


@pytest.mark.asyncio
async def test_many_codes_have_bounded_queries_and_explicit_continuation(selection):
    calls = []
    async def api(p, path, args):
        calls.append(args[0]['supplierId'])
        return []
    selection.api = api
    result = await selection.component_search({'session': 's', 'lcsc_ids': [f'C{i}' for i in range(100)]})
    assert len(calls) <= 10 and result['state'] == 'scan_limit' and result['next_cursor']

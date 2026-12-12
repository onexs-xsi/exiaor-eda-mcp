"""Selection contracts: small matched pages, truthful constraints and explicit continuation."""
import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.workflows import Workflows


def device(i, **attributes):
    return {'uuid': f'device-{i}', 'libraryUuid': 'official-library', 'name': f'Part-{i}',
            'supplierId': f'C{1000+i}', 'manufacturer': 'Maker', 'footprintName': 'SOT-23',
            'symbolUuid': f'symbol-{i}', 'description': 'A device',
            'otherProperty': {'Voltage': '30V', 'Current': '500mA', 'Datasheet': 'https://example.test/part.pdf',
                              '3D Model Transform': 'huge unneeded data'*500, **attributes}}


@pytest.fixture
def selection(tmp_path):
    store = Store(tmp_path)
    workflow = Workflows(SimpleNamespace(store=store, extensions={'s': {'version': '0.1.89'}}))
    yield workflow
    store.db.close()


def install_pages(workflow, rows):
    calls = []
    async def api(p, path, args):
        calls.append((path, args))
        assert path in ('lib_Device.search', 'lib_Device.searchByProperties')
        size, page = args[-2:]
        return rows[(page-1)*size:page*size]
    workflow.api = api
    return calls


@pytest.mark.asyncio
async def test_default_ten_compact_and_reasoned_continuation(selection):
    calls = install_pages(selection, [device(i) for i in range(25)])
    first = await selection.component_search({'session': 's', 'keyword': 'Part'})
    assert first['returned'] == 10
    assert len(json.dumps(first)) < 12000
    assert '3D Model Transform' not in json.dumps(first)
    assert first['next_cursor']
    before = len(calls)
    with pytest.raises(ValueError, match='reason'):
        await selection.component_search_more({'session': 's', 'cursor': first['next_cursor'], 'reason': ''})
    assert len(calls) == before
    second = await selection.component_search_more({'session': 's', 'cursor': first['next_cursor'],
                                                    'reason': 'All first ten have unsuitable mechanical dimensions'})
    assert second['returned'] == 10
    assert not {x['uuid'] for x in first['items']} & {x['uuid'] for x in second['items']}
    third = await selection.component_search_more({'session': 's', 'cursor': second['next_cursor'],
                                                   'reason': 'Second batch also fails the reviewed datasheet requirement'})
    assert third['returned'] == 5 and third['next_cursor'] is None


@pytest.mark.asyncio
async def test_filter_before_limit_and_missing_values_excluded(selection):
    rows = [device(i, Voltage='10V') for i in range(20)]
    rows += [device(20, Voltage=''), device(21, Voltage='20V~40V')]
    rows += [device(i, Voltage='30V') for i in range(22, 37)]
    install_pages(selection, rows)
    result = await selection.component_search({'session': 's', 'keyword': 'Part',
        'filters': [{'field': 'Voltage', 'op': 'gte', 'value': '25V'},
                    {'field': 'Current', 'op': 'gte', 'value': '0.4A'}]})
    assert result['returned'] == 10
    assert [row['uuid'] for row in result['items']] == [f'device-{i}' for i in range(22, 32)]
    assert result['excluded']['unknown'] == 1
    assert result['excluded']['mismatch'] >= 21  # A parsed range's lower bound fails gte.


@pytest.mark.asyncio
async def test_scan_budget_is_not_reported_as_exhaustion(selection):
    calls = install_pages(selection, [device(i, Voltage='1V') for i in range(220)])
    result = await selection.component_search({'session': 's', 'keyword': 'Part',
        'filters': [{'field': 'Voltage', 'op': 'gte', 'value': '25V'}]})
    assert result['returned'] == 0 and len(calls) <= 5
    assert result['state'] == 'scan_limit' and result['next_cursor']


@pytest.mark.asyncio
async def test_properties_and_lcsc_heterogeneous_results_are_hydrated(selection):
    paths = []
    async def api(p, path, args):
        paths.append(path)
        if path == 'lib_Device.searchByProperties':
            return [{'uuid': 'x', 'attributes': {'Supplier Part': 'C42459160', 'Manufacturer Part': 'CH224A',
                                                 'Supplier Footprint': 'SMD-10P'},
                     'footprint': {'name': 'ESSOP-10_L4.9-W3.9-P1.00-LS6.0-BL-EP', 'uuid': 'fp'},
                     'display_title': 'CH224A'}]
        assert path == 'lib_Device.get'
        return {'uuid': 'x', 'libraryUuid': 'lib', 'name': 'CH224A',
                'association': {'symbol': {'uuid': 'sym', 'libraryUuid': 'lib'},
                                'footprint': {'uuid': 'fp', 'libraryUuid': 'lib'}},
                'property': {'supplierId': 'C42459160', 'manufacturerId': 'CH224A',
                             'otherProperty': {'Supplier Footprint': 'SMD-10P'}}}
    selection.api = api
    by_property = await selection.component_search({'session': 's', 'properties': {'supplierId': 'C42459160'}})
    by_code = await selection.component_search({'session': 's', 'lcsc_ids': ['C42459160']})
    for result in (by_property, by_code):
        assert result['returned'] == 1
        assert result['items'][0]['libraryUuid'] == 'lib'
        assert result['items'][0]['name'] == 'CH224A'
        assert result['items'][0]['supplierId'] == 'C42459160'
        assert result['items'][0]['footprintName'] == 'ESSOP-10_L4.9-W3.9-P1.00-LS6.0-BL-EP'
    compared = selection.component_compare({'search_id': by_code['search_id'], 'uuids': ['x'],
                                            'fields': ['footprintName', 'supplierFootprint']})
    assert compared['items'][0]['values'] == {
        'footprintName': 'ESSOP-10_L4.9-W3.9-P1.00-LS6.0-BL-EP',
        'supplierFootprint': 'SMD-10P',
    }
    assert 'lib_Device.searchByProperties' in paths and 'lib_Device.getByLcscIds' not in paths


@pytest.mark.asyncio
async def test_exact_properties_rechecked_and_bad_identity_rejected(selection):
    install_pages(selection, [device(0), device(1)])
    result = await selection.component_search({'session': 's', 'properties': {'supplierId': 'C1001'}})
    assert [r['supplierId'] for r in result['items']] == ['C1001']


@pytest.mark.asyncio
async def test_compare_only_selected_candidates_and_requested_fields(selection):
    install_pages(selection, [device(i) for i in range(3)])
    first = await selection.component_search({'session': 's', 'keyword': 'Part'})
    comparison = selection.component_compare({'search_id': first['search_id'],
        'uuids': ['device-0', 'device-2'], 'fields': ['Voltage', 'Current', 'Price']})
    assert len(comparison['items']) == 2
    assert comparison['items'][0]['values'] == {'Voltage': '30V', 'Current': '500mA', 'Price': None}
    with pytest.raises(ValueError, match='candidate'):
        selection.component_compare({'search_id': first['search_id'], 'uuids': ['unrelated'], 'fields': ['Voltage']})


@pytest.mark.asyncio
@pytest.mark.parametrize('extra', [{'limit': 11}, {'page': 2}, {'properties': {'randomKey': 'x'}},
    {'filters': [{'field': 'Voltage', 'op': 'gte', 'value': 'not a number'}]},
    {'lcsc_ids': ['not-a-C-number']}, {'filters': [{'field': 'Voltage', 'op': 'invented', 'value': '1V'}]}])
async def test_invalid_or_unbounded_requests_fail_before_host(selection, extra):
    calls = install_pages(selection, [])
    with pytest.raises(ValueError):
        await selection.component_search({'session': 's', 'keyword': 'Part', **extra})
    assert not calls


@pytest.mark.asyncio
async def test_cursor_cannot_cross_session(selection):
    install_pages(selection, [device(i) for i in range(25)])
    first = await selection.component_search({'session': 's', 'keyword': 'Part'})
    with pytest.raises(ValueError, match='session'):
        await selection.component_search_more({'session': 'different', 'cursor': first['next_cursor'],
                                              'reason': 'All candidates unsuitable'})


@pytest.mark.asyncio
async def test_equality_respects_unit_prefix_case(selection):
    install_pages(selection, [device(0, Resistance='1mΩ'), device(1, Resistance='1MΩ')])
    result = await selection.component_search({'session': 's', 'keyword': 'Part',
        'filters': [{'field': 'Resistance', 'op': 'eq', 'value': '1MΩ'}]})
    assert [row['uuid'] for row in result['items']] == ['device-1']


@pytest.mark.asyncio
async def test_missing_library_is_verified_even_with_requested_library(selection):
    async def api(p, path, args):
        if path == 'lib_Device.searchByProperties':
            row = device(0)
            row.pop('libraryUuid')
            return [row]
        assert path == 'lib_Device.get'
        return {**device(0), 'libraryUuid': 'different-library'}
    selection.api = api
    result = await selection.component_search({'session': 's', 'library_uuid': 'requested-library',
                                               'properties': {'name': 'Part-0'}})
    assert result['returned'] == 0


@pytest.mark.asyncio
async def test_compare_caps_verbose_requested_fields(selection):
    install_pages(selection, [device(0)])
    result = await selection.component_search({'session': 's', 'keyword': 'Part'})
    comparison = selection.component_compare({'search_id': result['search_id'], 'uuids': ['device-0'],
                                              'fields': ['3D Model Transform']})
    assert len(json.dumps(comparison)) < 2000
    assert comparison['items'][0]['truncated'] == ['3D Model Transform']


@pytest.mark.asyncio
async def test_detail_lookup_budget_can_continue_without_skipping(selection):
    calls = []
    rows = [{**device(i), 'libraryUuid': None} for i in range(100)]
    async def api(p, path, args):
        calls.append(path)
        if path == 'lib_Device.get':
            return None
        size, page = args[-2:]
        return rows[(page-1)*size:page*size]
    selection.api = api
    result = await selection.component_search({'session': 's', 'keyword': 'Part'})
    assert calls.count('lib_Device.get') <= 20
    assert result['state'] == 'scan_limit' and result['next_cursor']


@pytest.mark.asyncio
async def test_duplicate_and_ignored_pagination_do_not_loop(selection):
    async def api(p, path, args):
        return [device(0, Voltage='1V') for _ in range(20)]
    selection.api = api
    with pytest.raises(ValueError, match='repeated'):
        await selection.component_search({'session': 's', 'keyword': 'Part',
            'filters': [{'field': 'Voltage', 'op': 'gte', 'value': '25V'}]})


async def test_detail_cannot_silently_change_library_identity(selection):
    async def api(p, path, args):
        if path == 'lib_Device.get':
            return {**device(0), 'libraryUuid': 'unrelated-library'}
        return [{**device(0), 'symbolUuid': None}]
    selection.api = api
    result = await selection.component_search({'session': 's', 'keyword': 'Part'})
    assert result['returned'] == 0 and result['excluded']['invalid_identity'] == 1


async def test_mcp_selection_schema_and_nested_models(tmp_path, monkeypatch):
    from exiaor_eda_mcp import mcp_server
    from exiaor_eda_mcp.config import Settings
    calls = []
    async def request(*args, **kwargs):
        calls.append((args[1], args[2]))
        return {'returned': 0}
    monkeypatch.setattr(mcp_server, 'transport_request', request)
    server = mcp_server.create_server(Settings(tmp_path, 12345, 'offline'))
    catalog = {item.name: item for item in await server.list_tools()}
    assert {'component_search', 'component_search_more', 'component_compare'} <= catalog.keys()
    assert catalog['component_search'].input_schema['properties']['limit']['default'] == 10
    for name in ('component_search', 'component_search_more', 'component_compare'):
        assert catalog[name].annotations.read_only_hint
    result = await server.call_tool('component_search', {'session': 's', 'properties': {'value': '100nF'},
        'filters': [{'field': 'Voltage', 'op': 'gte', 'value': '25V'}]})
    assert not result.is_error
    assert calls[-1][1]['properties'] == {'value': '100nF'}
    assert calls[-1][1]['filters'] == [{'field': 'Voltage', 'op': 'gte', 'value': '25V'}]
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError, match='Extra inputs'):
        await server.call_tool('component_search', {'session': 's', 'properties': {'invented': 'x'}})
    await server.call_tool('component_search_more', {'session': 's', 'cursor': 'next', 'reason': 'All candidates unsuitable'})
    assert calls[-1][0] == 'component.search_more'
    await server.call_tool('component_compare', {'search_id': 'result', 'uuids': ['x'], 'fields': ['Voltage']})
    assert calls[-1][0] == 'component.compare'


@pytest.mark.parametrize('actual,op,expected', [('100nF', 'lte', '0.1uF'),
    ('0.1uF', 'gte', '100nF'), ('3300mV', 'lte', '3.3V')])
async def test_equivalent_units_pass_inclusive_boundary(selection, actual, op, expected):
    install_pages(selection, [device(0, Rating=actual)])
    result = await selection.component_search({'session': 's', 'keyword': 'Part',
        'filters': [{'field': 'Rating', 'op': op, 'value': expected}]})
    assert result['returned'] == 1

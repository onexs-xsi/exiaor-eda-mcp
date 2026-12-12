import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.lcsc_workflows import LcscWorkflows
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp import lcsc_public


@pytest.fixture
def workflow(tmp_path):
    store = Store(tmp_path)
    obj = LcscWorkflows()
    obj.store = store
    yield obj
    store.db.close()


@pytest.mark.asyncio
async def test_public_snapshot_cached_but_quantity_price_recomputed(workflow, monkeypatch):
    calls = []
    def fetch(code, channel, quantity):
        calls.append((code, channel))
        return {'schema': 'lcsc-public-product-v1', 'code': code, 'channel': channel, 'product_id': 1,
                'mpn': 'Part', 'manufacturer': 'Maker', 'package': 'QFN', 'category': {},
                'inventory': {'quantity': 100, 'state': 'observed', 'observed_fields': {}},
                'pricing': {'currency': 'USD', 'advertised_price': None,
                            'tiers': [{'quantity': 1, 'unit_price': '2.5'}, {'quantity': 10, 'unit_price': '2.0'}]},
                'parameters': {f'parameter{i}': 'x'*500 for i in range(100)},
                'alternatives': [{'code': f'C{i}', 'mpn': 'Part'} for i in range(10)],
                'source_kind': 'anonymous_public_page', 'source_url': 'https://www.lcsc.com/product-detail/C1.html',
                'source_sha256': 'a'*64, 'raw_product': {'very_large': 'x'*50000}}
    monkeypatch.setattr(lcsc_public, 'fetch_product', fetch)
    first = await workflow.lcsc_product_info({'code': 'C1', 'channel': 'international', 'quantity': 1})
    second = await workflow.lcsc_product_info({'code': 'C1', 'channel': 'international', 'quantity': 10})
    assert first['pricing']['unit_price'] == '2.5' and second['pricing']['unit_price'] == '2.0'
    assert len(calls) == 1 and second['cache_hit'] is True
    assert len(first['parameter_preview']) == 10 and 'raw_product' not in first
    assert second['inventory']['request_status'] == 'observed_stock_covers_request'
    assert len(json.dumps(first)) < 5000
    details = workflow.lcsc_product_details({'artifact_id': first['artifact_id'], 'section': 'parameters', 'limit': 10})
    assert details['total'] == 100 and len(details['items']) == 10


@pytest.mark.asyncio
async def test_explicit_refresh_and_invalid_requests_before_network(workflow, monkeypatch):
    calls = []
    def fetch(*args):
        calls.append(args)
        raise RuntimeError('public page unavailable')
    monkeypatch.setattr(lcsc_public, 'fetch_product', fetch)
    with pytest.raises(ValueError):
        await workflow.lcsc_product_info({'code': 'not-a-code', 'channel': 'domestic', 'quantity': 1})
    assert not calls
    with pytest.raises(RuntimeError):
        await workflow.lcsc_product_info({'code': 'C1', 'channel': 'domestic', 'quantity': 1, 'refresh': True})
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_current_mcp_exposes_only_small_read_only_public_market_tools(tmp_path, monkeypatch):
    from exiaor_eda_mcp import mcp_server
    from exiaor_eda_mcp.config import Settings
    calls = []
    async def request(*args, **kwargs):
        calls.append((args[1], args[2]))
        return {'code': 'C1'}
    monkeypatch.setattr(mcp_server, 'transport_request', request)
    server = mcp_server.create_server(Settings(tmp_path, 12345, 'test'))
    tools = {tool.name: tool for tool in await server.list_tools()}
    assert tools['lcsc_product_info'].annotations.read_only_hint
    assert tools['lcsc_product_details'].input_schema['properties']['limit']['maximum'] == 10
    result = await server.call_tool('lcsc_product_info', {'code': 'C1', 'quantity': 10})
    assert not result.is_error and calls[-1][0] == 'lcsc.product'

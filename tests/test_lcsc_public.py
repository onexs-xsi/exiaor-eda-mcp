import json

import pytest

from exiaor_eda_mcp import lcsc_public


def page(data):
    return '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps({'props': {'pageProps': data}}) + '</script></html>'


def international():
    return {'webData': {'productId': 9243, 'productCode': 'C8734', 'productModel': 'STM32F103C8T6',
                       'brandNameEn': 'ST', 'encapStandard': 'LQFP-48', 'currencyType': 'USD',
                       'stockNumber': 87, 'minBuyNumber': 1, 'productUnit': 'Piece',
                       'productPriceList': [{'ladder': 1, 'currencyPrice': 1.6492},
                                            {'ladder': 10, 'currencyPrice': 1.4288},
                                            {'ladder': 1000, 'currencyPrice': 1.0375}],
                       'paramVOList': [{'paramNameEn': 'Voltage - Supply', 'paramValueEn': '2V~3.6V'}],
                       'alternatePartList': [{'productCode': 'C999', 'productModel': 'Similar MCU'}]}}


def test_quantity_selects_applicable_tier_instead_of_advertised_lowest():
    first = lcsc_public.parse_product(page(international()), 'C8734', 'international', 1)
    ten = lcsc_public.parse_product(page(international()), 'C8734', 'international', 10)
    assert first['pricing']['unit_price'] == '1.6492'
    assert ten['pricing']['unit_price'] == '1.4288'
    assert ten['pricing']['estimated_material_total'] == '14.2880'
    assert first['pricing']['binding_quote'] is False
    assert first['alternatives'][0]['interchangeability'] == 'unverified'


def test_domestic_stock_conflict_and_unqualified_price_remain_unknown():
    data = {'price': 6.31, 'webData': {'productRecord': {'productId': 9243, 'productCode': 'C8734',
            'productModel': 'STM32F103C8T6', 'stockNumber': 87, 'validStockNumber': 87, 'minBuyNumber': 1},
            'totalStockNumber': 12, 'brandVO': {'brandName': 'ST'}, 'paramList': []}}
    result = lcsc_public.parse_product(page(data), 'C8734', 'domestic', 1)
    assert result['inventory']['quantity'] is None
    assert result['inventory']['state'] == 'conflicting_public_values'
    assert result['pricing']['unit_price'] is None
    assert result['pricing']['advertised_price'] == '6.31'
    assert result['pricing']['currency'] == 'CNY'


def test_requested_identity_and_mpn_are_not_taken_from_alternatives():
    with pytest.raises(ValueError, match='identity'):
        lcsc_public.parse_product(page(international()), 'C999', 'international', 1)


@pytest.mark.parametrize('html', ['<html>Sign in</html>', '<html>Verify you are human</html>', '<script id="__NEXT_DATA__">broken</script>'])
def test_login_challenge_or_changed_page_never_becomes_product_data(html):
    with pytest.raises(ValueError):
        lcsc_public.parse_product(html, 'C8734', 'international', 1)


def test_currency_and_quantity_contracts_are_explicit():
    data = international()
    data['webData']['currencyType'] = 'EUR'
    data['webData']['productPriceList'][0]['currencyPrice'] = -1
    with pytest.raises(ValueError):
        lcsc_public.parse_product(page(data), 'C8734', 'international', 1)
    for amount in (0, -1, True, 1000001):
        with pytest.raises(ValueError):
            lcsc_public.parse_product(page(international()), 'C8734', 'international', amount)


def test_missing_applicable_tier_does_not_use_a_larger_quantity_price():
    data = international()
    data['webData']['productPriceList'] = [{'ladder': 1000, 'currencyPrice': 1.0375}]
    result = lcsc_public.parse_product(page(data), 'C8734', 'international', 1)
    assert result['pricing']['unit_price'] is None


def domestic():
    return {'webData': {'productRecord': {'productId': 9243, 'productCode': 'C8734',
            'productModel': 'STM32F103C8T6', 'stockNumber': 87, 'validStockNumber': 87},
            'totalStockNumber': 87, 'brandVO': {'brandName': 'ST'}, 'paramList': []}}


def test_domestic_lookup_uses_china_eda_before_domestic_product_page():
    visited = []
    def reader(url):
        visited.append(url)
        if url == 'https://lceda.cn/api/products/C8734/components?version=6.4.19.5':
            return json.dumps({'success': True, 'result': {'lcsc': {'number': 'C8734', 'id': 9243}}}), 'lookup_hash'
        if url == 'https://item.szlcsc.com/9243.html':
            return page(domestic()), 'page_hash'
        raise AssertionError(f'Unexpected network destination: {url}')
    result = lcsc_public.fetch_product('C8734', 'domestic', 1, reader=reader)
    assert result['code'] == 'C8734' and result['channel'] == 'domestic'
    assert result['inventory']['quantity'] == 87
    assert visited == ['https://lceda.cn/api/products/C8734/components?version=6.4.19.5',
                       'https://item.szlcsc.com/9243.html']


@pytest.mark.parametrize('lookup', [
    {'success': False},
    {'success': True, 'result': {'lcsc': {'number': 'C999', 'id': 9243}}},
    {'success': True, 'result': {'lcsc': {'number': 'C8734', 'id': True}}},
    {'success': True, 'result': {'lcsc': {'number': 'C8734', 'id': -1}}},
])
def test_domestic_lookup_rejects_missing_or_mismatched_identity(lookup):
    def reader(url):
        assert url.startswith('https://lceda.cn/')
        return json.dumps(lookup), 'lookup_hash'
    with pytest.raises(ValueError):
        lcsc_public.fetch_product('C8734', 'domestic', reader=reader)


def test_domestic_page_must_still_match_the_requested_number():
    def reader(url):
        if 'lceda.cn/' in url:
            return json.dumps({'success': True, 'result': {'lcsc': {'number': 'C8734', 'id': 9243}}}), 'lookup_hash'
        data = domestic()
        data['webData']['productRecord']['productCode'] = 'C999'
        return page(data), 'page_hash'
    with pytest.raises(ValueError, match='identity'):
        lcsc_public.fetch_product('C8734', 'domestic', reader=reader)


def test_domestic_access_denied_is_returned_without_international_fallback():
    import urllib.error
    visited = []
    def reader(url):
        visited.append(url)
        raise urllib.error.HTTPError(url, 418, 'access denied', {}, None)
    with pytest.raises(urllib.error.HTTPError) as error:
        lcsc_public.fetch_product('C8734', 'domestic', reader=reader)
    assert error.value.code == 418
    assert visited == ['https://lceda.cn/api/products/C8734/components?version=6.4.19.5']


def test_unpublished_storefront_pages_report_clear_domain_reason_without_cross_channel_fallback():
    import urllib.error
    visited = []
    def domestic_reader(url):
        visited.append(url)
        if url == 'https://lceda.cn/api/products/C3018654/components?version=6.4.19.5':
            return json.dumps({'success': True, 'result': {'lcsc': {'number': 'C3018654', 'id': 3531458}}}), 'lookup_hash'
        raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
    with pytest.raises(ValueError, match=r'C3018654.*not published on the domestic storefront.*component_search'):
        lcsc_public.fetch_product('C3018654', 'domestic', reader=domestic_reader)
    assert visited == ['https://lceda.cn/api/products/C3018654/components?version=6.4.19.5',
                       'https://item.szlcsc.com/3531458.html']
    null_page = page({'dataIsNull': True, 'webData': None})
    with pytest.raises(ValueError, match=r'C3018654.*not published on the international storefront.*dataIsNull=true'):
        lcsc_public.parse_product(null_page, 'C3018654', 'international', 1)


def test_china_eda_allowlist_is_limited_to_product_lookup():
    assert lcsc_public.valid_url('https://lceda.cn/api/products/C8734/components?version=6.4.19.5')
    assert not lcsc_public.valid_url('https://lceda.cn/api/account')
    assert not lcsc_public.valid_url('https://lceda.cn/api/products/C8734/components?version=6.4.19.5&x=1')
    assert not lcsc_public.valid_url('https://lceda.cn.evil.example/api/products/C8734/components?version=6.4.19.5')


def test_domestic_page_product_id_must_match_lookup():
    def reader(url):
        if 'lceda.cn/' in url:
            return json.dumps({'success': True, 'result': {'lcsc': {'number': 'C8734', 'id': 9243}}}), 'lookup_hash'
        data = domestic()
        data['webData']['productRecord']['productId'] = 9244
        return page(data), 'page_hash'
    with pytest.raises(ValueError, match='identity'):
        lcsc_public.fetch_product('C8734', 'domestic', reader=reader)


def test_redirect_outside_approved_hosts_is_rejected():
    import urllib.request
    req = urllib.request.Request('https://lceda.cn/api/products/C8734/components?version=6.4.19.5')
    with pytest.raises(ValueError, match='outside'):
        lcsc_public._Redirects().redirect_request(req, None, 302, 'Found', {}, 'https://example.org/')


def test_domestic_lookup_rejects_html_response_even_if_http_success(monkeypatch):
    class Response:
        url = 'https://lceda.cn/api/products/C8734/components?version=6.4.19.5'
        headers = {'Content-Type': 'text/html; charset=utf-8'}
        def __enter__(self): return self
        def __exit__(self, *args): return None
    class Opener:
        def open(self, *args, **kwargs): return Response()
    monkeypatch.setattr(lcsc_public.urllib.request, 'build_opener', lambda *args: Opener())
    with pytest.raises(ValueError, match='content type'):
        lcsc_public.read_page(Response.url)

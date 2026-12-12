"""Read anonymous published product pages; never use account or private APIs."""
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 2 * 1024 * 1024
HOSTS = {'www.lcsc.com', 'lcsc.com', 'item.szlcsc.com'}


class _NextData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.capture = False
        self.blocks = []
        self.current = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and dict(attrs).get('id') == '__NEXT_DATA__':
            self.capture = True
            self.current = []

    def handle_data(self, text):
        if self.capture:
            self.current.append(text)

    def handle_endtag(self, tag):
        if tag == 'script' and self.capture:
            self.blocks.append(''.join(self.current))
            self.capture = False


def validate_code(code):
    if not isinstance(code, str) or not re.fullmatch(r'C[0-9]{1,12}', code):
        raise ValueError('An exact LCSC C number is required')
    return code


def money(value):
    if isinstance(value, bool):
        raise ValueError('Invalid public price')
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError('Invalid public price') from None
    if not result.is_finite() or result < 0:
        raise ValueError('Invalid public price')
    return result


def _stock(fields):
    known = {key: value for key, value in fields.items() if type(value) is int and value >= 0}
    values = set(known.values())
    return {'quantity': next(iter(values)) if len(values) == 1 else None,
            'state': 'conflicting_public_values' if len(values) > 1 else 'observed' if known else 'unavailable',
            'observed_fields': known}


def _pricing(rows, currency, quantity, advertised=None):
    if currency not in {'CNY', 'USD', 'EUR', 'HKD'}:
        raise ValueError('Unknown public-page currency')
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError('Invalid public price tiers')
    tiers = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get('ladder')) is not int or row['ladder'] < 1:
            raise ValueError('Invalid quantity threshold')
        amount = money(row.get('currencyPrice'))
        if row['ladder'] in tiers and tiers[row['ladder']] != amount:
            raise ValueError('Conflicting public price tier')
        tiers[row['ladder']] = amount
    thresholds = [n for n in tiers if n <= quantity]
    selected = max(thresholds) if thresholds else None
    price = tiers[selected] if selected is not None else None
    return {'currency': currency, 'requested_quantity': quantity,
            'unit_price': str(price) if price is not None else None,
            'applicable_threshold': selected,
            'estimated_material_total': str(price * quantity) if price is not None else None,
            'tiers': [{'quantity': n, 'unit_price': str(tiers[n])} for n in sorted(tiers)],
            'advertised_price': str(money(advertised)) if advertised is not None else None,
            'state': 'observed_quantity_tier' if selected is not None else 'quantity_price_unavailable',
            'binding_quote': False, 'shipping_tax_account_discounts': 'not_evaluated'}


def parse_product(html, code, channel, quantity=1):
    validate_code(code)
    if type(quantity) is not int or not 1 <= quantity <= 1000000:
        raise ValueError('Quantity must be an integer from 1 to 1000000')
    if channel not in {'domestic', 'international'} or not isinstance(html, str) or len(html.encode('utf-8')) > MAX_BYTES:
        raise ValueError('Invalid public product input')
    parser = _NextData()
    parser.feed(html)
    if len(parser.blocks) != 1:
        raise ValueError('Public product data is unavailable; no login/challenge was bypassed')
    try:
        props = json.loads(parser.blocks[0])['props']['pageProps']
        web = props['webData']
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError('Unrecognized current public-page structure') from None
    if props.get('dataIsNull') is True and web is None:
        raise ValueError(f'Public product {code} is not published on the {channel} storefront (dataIsNull=true); '
                         'use component_search or component_inspect for EDA library metadata')
    if not isinstance(web, dict):
        raise ValueError('Invalid public product structure')
    domestic = channel == 'domestic'
    product = web.get('productRecord') if domestic else web
    if not isinstance(product, dict) or product.get('productCode') != code:
        raise ValueError('Public product identity differs from requested C number')
    product_id = product.get('productId')
    if isinstance(product_id, str) and re.fullmatch(r'[0-9]{1,15}', product_id):
        product_id = int(product_id)
    if type(product_id) is not int or product_id <= 0 or not product.get('productModel'):
        raise ValueError('Incomplete public product identity')
    stock = {'product.stockNumber': product.get('stockNumber')}
    if domestic:
        stock.update({'product.validStockNumber': product.get('validStockNumber'),
                      'page.totalStockNumber': web.get('totalStockNumber')})
    params = web.get('paramList', []) if domestic else web.get('paramVOList', [])
    if not isinstance(params, list) or len(params) > 200:
        raise ValueError('Invalid public parameter list')
    attributes = {}
    for row in params:
        if not isinstance(row, dict):
            raise ValueError('Invalid public parameter')
        key = row.get('parameterName') if domestic else row.get('paramNameEn')
        value = row.get('parameterValue') if domestic else row.get('paramValueEn')
        if isinstance(key, str) and isinstance(value, (str, int, float)):
            if key in attributes and attributes[key] != value:
                raise ValueError('Conflicting public parameter')
            attributes[key] = value
    alternatives = web.get('alternatePartList', []) if not domestic else props.get('similarProductRecommend', [])
    if not isinstance(alternatives, list):
        alternatives = []
    alternate_summary = [{'code': row.get('productCode'), 'mpn': row.get('productModel'),
                           'interchangeability': 'unverified'} for row in alternatives[:10] if isinstance(row, dict)]
    pdf = web.get('pdfFileDetailVO', {}) if domestic else None
    datasheet = ('https://atta.szlcsc.com' + pdf['fileUrl']
                 if isinstance(pdf, dict) and isinstance(pdf.get('fileUrl'), str) and pdf['fileUrl'].startswith('/upload/public/pdf/')
                 else web.get('pdfUrl') if not domestic else None)
    pricing = _pricing([], 'CNY', quantity, props.get('price')) if domestic else _pricing(web.get('productPriceList', []), web.get('currencyType'), quantity)
    return {'schema': 'lcsc-public-product-v1', 'code': code, 'channel': channel, 'product_id': product_id,
            'mpn': product['productModel'], 'manufacturer': (web.get('brandVO') or {}).get('brandName') if domestic else web.get('brandNameEn'),
            'package': product.get('encapsulationModel') if domestic else web.get('encapStandard'),
            'category': web.get('currentCatalog') if domestic else {'name': web.get('catalogName'), 'id': web.get('catalogId')},
            'sales_unit': product.get('productUnit'), 'minimum_quantity': product.get('minBuyNumber'),
            'standard_pack_quantity': product.get('productMinEncapsulationNumber') if domestic else product.get('minPacketNumber'),
            'lifecycle_raw': product.get('productCycle'), 'inventory': _stock(stock), 'pricing': pricing,
            'parameters': attributes, 'datasheet': datasheet, 'alternatives': alternate_summary,
            'page_generated_at': props.get('pageGeneratedAt'), 'source_kind': 'anonymous_public_page',
            'raw_product': product}


def valid_url(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or parsed.username or parsed.port not in (None, 443):
        return False
    if parsed.hostname == 'lceda.cn':
        return (re.fullmatch(r'/api/products/C[0-9]{1,12}/components', parsed.path) is not None
                and parsed.query == 'version=6.4.19.5' and not parsed.fragment)
    return parsed.hostname in HOSTS


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not valid_url(newurl):
            raise ValueError('Public request redirected outside the approved merchant hosts')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_page(url):
    if not valid_url(url):
        raise ValueError('Unsupported public merchant URL')
    opener = urllib.request.build_opener(_Redirects())
    accept = 'application/json' if urllib.parse.urlsplit(url).hostname == 'lceda.cn' else 'text/html'
    request = urllib.request.Request(url, headers={'User-Agent': 'EXIAOR EDA public product reader', 'Accept': accept})
    with opener.open(request, timeout=20) as response:
        if not valid_url(response.url) or accept not in response.headers.get('Content-Type', ''):
            raise ValueError('Public product response is not an approved content type')
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError('Public product response exceeds the bounded limit')
        return body.decode('utf-8'), hashlib.sha256(body).hexdigest()


def fetch_product(code, channel='domestic', quantity=1, product_id=None, reader=read_page):
    validate_code(code)
    if channel not in {'domestic', 'international'}:
        raise ValueError('Unknown merchant channel')
    if channel == 'international':
        discovery_url = f'https://www.lcsc.com/product-detail/{code}.html'
        try:
            html, digest = reader(discovery_url)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise ValueError(f'Public product {code} is not published on the international storefront '
                                 f'(HTTP 404 at {discovery_url}); use component_search or component_inspect for EDA library metadata') from None
            raise
        discovery = parse_product(html, code, 'international', quantity)
        return {**discovery, 'source_url': discovery_url, 'source_sha256': digest}
    if product_id is None:
        discovery_url = f'https://lceda.cn/api/products/{code}/components?version=6.4.19.5'
        lookup, _ = reader(discovery_url)
        try:
            data = json.loads(lookup)
            lcsc = data['result']['lcsc']
            if data.get('success') is not True or lcsc['number'] != code:
                raise ValueError('Domestic lookup identity differs from requested C number')
            product_id = lcsc['id']
        except (TypeError, KeyError, json.JSONDecodeError):
            raise ValueError('Domestic lookup did not provide a valid product identity') from None
    if type(product_id) is not int or product_id <= 0:
        raise ValueError('Invalid domestic product identity')
    url = f'https://item.szlcsc.com/{product_id}.html'
    try:
        html, digest = reader(url)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise ValueError(f'Public product {code} (product_id={product_id}) is not published on the domestic storefront '
                             f'(HTTP 404 at {url}); use component_search or component_inspect for EDA library metadata') from None
        raise
    product = parse_product(html, code, channel, quantity)
    if product['product_id'] != product_id:
        raise ValueError('Domestic product page identity differs from lookup')
    return {**product, 'source_url': url, 'source_sha256': digest}

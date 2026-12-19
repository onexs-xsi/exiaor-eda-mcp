"""Frozen market/BOM/PDF acceptance with isolated local packaging fixtures."""
import base64
import hashlib
from io import BytesIO
import json
import struct
import time
from pypdf import PdfWriter
from exiaor_eda_mcp.store import now

TOOLS = {'lcsc_product_info', 'lcsc_product_details', 'lcsc_datasheet_read',
         'lcsc_datasheet_view_image', 'lcsc_bom_audit', 'lcsc_bom_lines', 'lcsc_bom_product'}

def seed_market(store, folder):
    url = 'https://datasheet.lcsc.com/lcsc/ExiaorPackagingFixture.pdf'
    record = {'schema': 'lcsc-public-product-v1', 'code': 'C1', 'channel': 'international',
              'product_id': 1, 'mpn': 'ExiaorPackagingFixture', 'manufacturer': 'PackagingFixture',
              'package': 'Fixture', 'category': {'name': 'Packaging fixture'},
              'inventory': {'quantity': 100, 'state': 'observed', 'observed_fields': {}},
              'pricing': {'currency': 'USD', 'advertised_price': None,
                          'tiers': [{'quantity': 1, 'unit_price': '2.5'}, {'quantity': 10, 'unit_price': '2.0'}]},
              'parameters': {f'parameter{i}': f'value{i}' for i in range(15)}, 'alternatives': [],
              'datasheet': url, 'checked_at': now(), 'source_kind': 'local_packaging_fixture',
              'source_url': 'https://www.lcsc.com/product-detail/C1.html', 'source_sha256': 'a'*64}
    key = store.save('lcsc-public-product', record)
    store.db.execute('CREATE TABLE lcsc_public_cache (code TEXT, channel TEXT, artifact_id TEXT, checked REAL, PRIMARY KEY(code,channel))')
    store.db.execute('INSERT INTO lcsc_public_cache VALUES (?,?,?,?)', ('C1', 'international', key, time.time()))
    stream = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.write(stream)
    data = stream.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    cache = folder/'lcsc-documents'
    cache.mkdir()
    file = cache/(digest+'.pdf')
    file.write_bytes(data)
    meta = dict(schema='lcsc-datasheet-v1', source_url=url, checked_at=now(), path=str(file),
                sha256=digest, bytes=len(data), page_count=1, retrieved_from_product_artifact_id=key)
    document_key = store.save('lcsc-datasheet', meta)
    store.db.execute('CREATE TABLE lcsc_document_cache (url TEXT PRIMARY KEY, artifact_id TEXT, checked REAL)')
    store.db.execute('INSERT INTO lcsc_document_cache VALUES (?,?,?)', (url, document_key, time.time()))
    store.db.commit()
    (folder/'bom.csv').write_text('Supplier Part,Quantity,MPN,Designator\nC1,2,ExiaorPackagingFixture,"R1,R2"\n', encoding='utf-8-sig')

async def verify_market(client, folder):
    async def call(name, args):
        result = await client.call_tool(name, args)
        assert not result.is_error, f'Frozen {name} failed'
        return result.structured_content
    product = await call('lcsc_product_info', dict(code='C1', channel='international', quantity=10))
    assert product['cache_hit'] and product['pricing']['unit_price'] == '2.0' and len(product['parameter_preview']) == 10
    details = await call('lcsc_product_details', dict(artifact_id=product['artifact_id'], offset=10, limit=10))
    assert len(details['items']) == 5 and details['total'] == 15
    bom = await call('lcsc_bom_audit', dict(path=str(folder/'bom.csv')))
    assert bom['summary']['total_quantity'] == 2
    lines = await call('lcsc_bom_lines', dict(artifact_id=bom['artifact_id']))
    assert len(lines['items']) == 1
    check = await call('lcsc_bom_product', dict(artifact_id=bom['artifact_id'], line_index=0, channel='international'))
    assert check['identity'] == 'mpn_matches'
    document = await call('lcsc_datasheet_read', dict(product_artifact_id=product['artifact_id'], pages=[1]))
    assert document['page_count'] == 1
    viewed = await client.call_tool('lcsc_datasheet_view_image', dict(product_artifact_id=product['artifact_id'], page=1))
    assert not viewed.is_error
    images = [block for block in viewed.content if block.type == 'image']
    assert len(images) == 1
    png = base64.b64decode(images[0].data, validate=True)
    assert png[:8] == b'\x89PNG\r\n\x1a\n' and max(struct.unpack('>II', png[16:24])) <= 1400
    return dict(tools=7, public_cache='verified', bom='verified', pdf_text='verified', pdfium_image='verified',
                network_used=False, eda_writes=False, evidence_kind='isolated packaging fixtures')

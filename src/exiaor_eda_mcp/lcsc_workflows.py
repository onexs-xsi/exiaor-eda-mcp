"""Small public-product summaries, immutable evidence and bounded detail reads."""
import asyncio
from copy import deepcopy
import time

from . import lcsc_public
from . import lcsc_bom
from .store import now

CACHE_SECONDS = 900


class LcscWorkflows:
    @staticmethod
    def _bom_line(row):
        return {'code': row['code'], 'quantity': row['quantity'], 'state': row['state'],
                'mpns': [value[:120] for value in row['mpns'][:3]],
                'manufacturers': [value[:120] for value in row['manufacturers'][:3]],
                'packages': [value[:120] for value in row['packages'][:3]],
                'source_rows': len(row['rows']), 'designators': row['designators'][:10],
                'designator_count': len(row['designators'])}

    def lcsc_bom_audit(self, p):
        record = lcsc_bom.analyze(p['path'], p.get('sheet', ''), p.get('encoding', 'auto'))
        record['checked_at'] = now()
        key = self.store.save('lcsc-bom-audit', record)
        return {'artifact_id': key, 'source_sha256': record['source_sha256'], 'summary': record['summary'],
                'preview': [self._bom_line(row) for row in record['lines'][:10]],
                'scope': record['scope'], 'read_hint': 'Use lcsc_bom_lines for another <=10 lines. Invalid raw rows remain in the artifact.'}

    def lcsc_bom_lines(self, p):
        record = self.store.get(p['artifact_id'])
        if record.get('schema') != 'lcsc-bom-audit-v1':
            raise ValueError('Expected a saved local BOM audit')
        offset, limit = p.get('offset', 0), p.get('limit', 10)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError('offset >= 0 and limit 1..10 required')
        rows = record['lines']
        return {'artifact_id': p['artifact_id'], 'total': len(rows), 'offset': offset,
                'items': [self._bom_line(row) for row in rows[offset:offset+limit]],
                'next_offset': offset + limit if offset + limit < len(rows) else None}

    async def lcsc_bom_product(self, p):
        record = self.store.get(p['artifact_id'])
        index = p['line_index']
        if record.get('schema') != 'lcsc-bom-audit-v1' or type(index) is not int or not 0 <= index < len(record['lines']):
            raise ValueError('Select an existing local BOM line')
        line = record['lines'][index]
        if line['state'] != 'resolved' or not line['code']:
            raise ValueError('Resolve missing C number or local identity conflicts before enrichment')
        product = await self.lcsc_product_info({'code': line['code'], 'quantity': line['quantity'],
                                               'channel': p.get('channel', 'domestic'), 'refresh': p.get('refresh', False)})
        mpn_match = not line['mpns'] or product['mpn'].casefold() == line['mpns'][0].casefold()
        if not mpn_match:
            product = deepcopy(product)
            product['pricing'].update(unit_price=None, estimated_material_total=None, state='unresolved_bom_identity')
        result = {'bom_artifact_id': p['artifact_id'], 'line_index': index, 'line': self._bom_line(line),
                  'product': product, 'identity': 'mpn_matches' if mpn_match and line['mpns'] else
                  'mpn_not_stated' if mpn_match else 'mpn_conflict',
                  'scope': 'One selected C number sent to the public merchant; original BOM stays local. Not a purchase or quote.'}
        result['artifact_id'] = self.store.save('lcsc-bom-product-check', result)
        return result

    def _lcsc_cache(self):
        self.store.db.execute('''CREATE TABLE IF NOT EXISTS lcsc_public_cache
            (code TEXT, channel TEXT, artifact_id TEXT, checked REAL, PRIMARY KEY(code,channel))''')
        self.store.db.commit()

    async def lcsc_product_info(self, p):
        code = lcsc_public.validate_code(p['code'])
        channel, quantity = p.get('channel', 'domestic'), p.get('quantity', 1)
        if channel not in {'domestic', 'international'} or type(quantity) is not int or not 1 <= quantity <= 1000000:
            raise ValueError('Valid channel and quantity 1..1000000 required')
        if type(p.get('refresh', False)) is not bool:
            raise ValueError('refresh must be boolean')
        self._lcsc_cache()
        if not hasattr(self, '_lcsc_fetch_lock'):
            self._lcsc_fetch_lock = asyncio.Lock()
        async with self._lcsc_fetch_lock:
            cached = self.store.db.execute('SELECT artifact_id,checked FROM lcsc_public_cache WHERE code=? AND channel=?',
                                           (code, channel)).fetchone()
            cache_hit = bool(cached and not p.get('refresh') and 0 <= time.time() - cached[1] <= CACHE_SECONDS)
            if cache_hit:
                key, checked = cached
                record = self.store.get(key)
            else:
                record = await asyncio.to_thread(lcsc_public.fetch_product, code, channel, 1)
                checked = time.time()
                record['checked_at'] = now()
                key = self.store.save('lcsc-public-product', record)
                self.store.db.execute('INSERT OR REPLACE INTO lcsc_public_cache VALUES (?,?,?,?)', (code, channel, key, checked))
                self.store.db.execute('DELETE FROM lcsc_public_cache WHERE rowid NOT IN (SELECT rowid FROM lcsc_public_cache ORDER BY checked DESC LIMIT 64)')
                self.store.db.commit()
        if record.get('schema') != 'lcsc-public-product-v1' or record['code'] != code or record['channel'] != channel:
            raise ValueError('Cached public-product identity differs')
        price = record['pricing']
        tiers = [{'ladder': row['quantity'], 'currencyPrice': row['unit_price']} for row in price['tiers']]
        pricing = lcsc_public._pricing(tiers, price['currency'], quantity, price.get('advertised_price'))
        inventory = deepcopy(record['inventory'])
        observed_stock = inventory.get('quantity')
        inventory['request_status'] = ('unknown' if observed_stock is None else
                                       'observed_stock_covers_request' if observed_stock >= quantity else 'insufficient_observed_stock')
        minimum = record.get('minimum_quantity')
        if type(minimum) is int and quantity < minimum:
            pricing.update(unit_price=None, estimated_material_total=None, state='below_stated_minimum_quantity')
        preview = [{'field': name[:80], 'value': str(value)[:120]} for name, value in list(record.get('parameters', {}).items())[:10]]
        return {name: record.get(name) for name in ('code', 'channel', 'mpn', 'manufacturer', 'package', 'category',
                'sales_unit', 'minimum_quantity', 'standard_pack_quantity', 'lifecycle_raw', 'datasheet')} | {
            'artifact_id': key, 'inventory': inventory,
            'pricing': {k: v for k, v in pricing.items() if k != 'tiers'},
            'parameter_preview': preview, 'parameter_count': len(record.get('parameters', {})),
            'alternatives_count': len(record.get('alternatives', [])),
            'checked_at': record['checked_at'], 'cache_hit': cache_hit, 'age_seconds': round(time.time() - checked),
            'source': {'kind': record['source_kind'], 'url': record['source_url'], 'sha256': record['source_sha256']},
            'scope': 'Anonymous published page snapshot; channel-specific, not an authenticated real-time quote or verified replacement.',
            'read_hint': 'Use lcsc_product_details for parameters, prices or alternatives; full record is in the artifact.'}

    def lcsc_product_details(self, p):
        record = self.store.get(p['artifact_id'])
        if record.get('schema') != 'lcsc-public-product-v1':
            raise ValueError('Expected a public LCSC product artifact')
        offset, limit = p.get('offset', 0), p.get('limit', 10)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError('offset >= 0 and limit 1..10 required')
        section = p.get('section', 'parameters')
        if section == 'parameters':
            rows = [{'field': key, 'value': value, 'source': 'merchant_public_spec'} for key, value in record.get('parameters', {}).items()]
        elif section == 'prices':
            rows = record['pricing']['tiers']
        elif section == 'alternatives':
            rows = record.get('alternatives', [])
        else:
            raise ValueError('Use parameters, prices or alternatives')
        items = [{key: value[:240] if isinstance(value, str) else value for key, value in row.items()} for row in deepcopy(rows[offset:offset+limit])]
        return {'artifact_id': p['artifact_id'], 'code': record['code'], 'channel': record['channel'],
                'checked_at': record['checked_at'], 'section': section, 'total': len(rows), 'offset': offset,
                'items': items, 'next_offset': offset + limit if offset + limit < len(rows) else None}

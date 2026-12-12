"""Bounded device selection. Keep full attributes local; expose ten matching summaries."""
from collections import Counter
from datetime import datetime, timezone
import math

from .selection_models import SearchQuery, quantity_interval, canonical_field, parameter_key
from .selection_parameters import extra_sources

UNDEFINED = {'$undefined': True}
SOURCE_PAGE_SIZE = 20
MAX_SOURCE_PAGES = 5
MAX_C_LOOKUPS = 10
MAX_DETAIL_READS = 20
MAX_SCANNED = 100
CURSOR_SCHEMA = 'component-selection-cursor-v2'
RESULT_SCHEMA = 'component-selection-result-v1'
ALIASES = {
    'manufacturer': ('Manufacturer',), 'manufacturerId': ('Manufacturer Part', 'MPN'),
    'supplierId': ('Supplier Part', 'LCSC Part', 'LCSC'), 'supplier': ('Supplier',),
    'footprintName': ('Footprint Name', 'FootprintName'),
    'supplierFootprint': ('Supplier Footprint',), 'value': ('Value',),
    'partNumber': ('Manufacturer Part', 'Part Number'), 'partCode': ('Part Code',),
    'datasheet': ('Datasheet',), 'symbolName': ('Symbol Name', 'SymbolName'),
}
DEFAULT_PARAMETERS = ('Value', 'Resistance', 'Capacitance', 'Voltage Rating', 'Voltage', 'Current', 'Power Rating', 'Power', 'Type',
                      'Output Voltage', 'Output Power', 'Operating Temperature', 'Tolerance')


def first(*values):
    return next((v for v in values if v is not None and v != ''), None)


def normalize(raw, library=''):
    if not isinstance(raw, dict):
        raise ValueError('Official device search returned a non-object')
    prop = raw.get('property') if isinstance(raw.get('property'), dict) else {}
    attributes = {}
    for source in (raw.get('attributes'), raw.get('otherProperty'), prop.get('otherProperty')):
        if isinstance(source, dict):
            attributes.update({k: v for k, v in source.items() if isinstance(k, str) and isinstance(v, (str, int, float, bool))})
    association = raw.get('association') if isinstance(raw.get('association'), dict) else {}
    symbol = first(association.get('symbol'), raw.get('symbol'), {})
    footprint = first(association.get('footprint'), raw.get('footprint'), {})
    symbol = symbol if isinstance(symbol, dict) else {}
    footprint = footprint if isinstance(footprint, dict) else {}
    item = {'uuid': raw.get('uuid'), 'libraryUuid': first(raw.get('libraryUuid'), library),
            'name': first(raw.get('name'), prop.get('name'), raw.get('display_title'),
                          attributes.get('Manufacturer Part'), attributes.get('LCSC Part Name')),
            'description': first(raw.get('description'), attributes.get('Description')),
            'symbolUuid': first(symbol.get('uuid'), association.get('symbolUuid'), raw.get('symbolUuid'), attributes.get('Symbol')),
            'footprintUuid': first(footprint.get('uuid'), association.get('footprintUuid'), raw.get('footprintUuid'), attributes.get('Footprint')),
            'parameters': attributes}
    for field, aliases in ALIASES.items():
        item[field] = first(raw.get(field), prop.get(field), *(attributes.get(k) for k in aliases))
    item['symbolName'] = first(raw.get('symbolName'), prop.get('symbolName'),
                               symbol.get('name'), symbol.get('display_title'), item['symbolName'])
    item['footprintName'] = first(raw.get('footprintName'), prop.get('footprintName'),
                                  footprint.get('name'), footprint.get('display_title'), item['footprintName'])
    item['parameter_sources'] = extra_sources(item)
    return item


def equivalent(left, right, field=''):
    a, b = quantity_interval(left, field), quantity_interval(right, field)
    if a is not None and b is not None:
        return a[2] == b[2] and all(math.isclose(a[i], b[i], rel_tol=1e-12, abs_tol=0) for i in (0, 1))
    return str(left).strip().casefold() == str(right).strip().casefold()


def resolve_field(item, field):
    canonical = canonical_field(field)
    values = {key: value for key, value in item.get('parameters', {}).items()
              if canonical_field(key) == canonical or parameter_key(key) == parameter_key(field)}
    source_types = {key: 'native_attribute' for key in values}
    for key in (canonical, field):
        if key in item and key not in ('parameters', 'constraint_evidence'):
            values[key] = item[key]
            source_types[key] = 'native_metadata'
    for row in item.get('parameter_sources', []):
        if row['field'] == canonical:
            values[row['key']] = row['value']
            source_types[row['key']] = row['source']
    values = {key: value for key, value in values.items() if value is not None and value != ''}
    result = {'canonical_field': canonical, 'source_keys': list(values), 'actual': next(iter(values.values()), None)}
    result['sources'] = [{'source': source_types[key], 'key': key, 'value': value} for key, value in values.items()]
    result['reason'] = ('missing_parameter' if not values else 'conflicting_alias_values'
                        if not all(equivalent(result['actual'], value, canonical) for value in values.values()) else None)
    return result


def field_value(item, field):
    result = resolve_field(item, field)
    return None if result['reason'] else result['actual']


def constraint_evidence(item, filters, properties):
    """Evaluate all requested conditions; absence and contradictions never pass."""
    conditions = [dict(field=k, op='eq', value=v) for k, v in properties.items()] + filters
    evidence = []
    for rule in conditions:
        resolved = resolve_field(item, rule['field'])
        row = {**rule, **resolved, 'state': 'unknown'}
        actual, expected, operation = row['actual'], rule['value'], rule['op']
        if not row['reason']:
            left, right = quantity_interval(actual, row['canonical_field']), quantity_interval(expected, row['canonical_field'])
            if operation in ('gte', 'lte', 'covers', 'within') or (operation == 'eq' and right is not None):
                if left is None or right is None:
                    row['reason'] = 'unparseable_scalar'
                elif left[2] != right[2]:
                    row['reason'] = 'incompatible_units'
                else:
                    equal = equivalent(actual, expected, row['canonical_field'])
                    ok = {'gte': left[0] >= right[0], 'lte': left[1] <= right[1],
                          'covers': left[0] <= right[0] and left[1] >= right[1],
                          'within': left[0] >= right[0] and left[1] <= right[1], 'eq': equal}[operation]
                    row.update(state='pass' if ok or equal else 'fail', reason='interval_comparison')
            else:
                ok = str(expected).casefold() in str(actual).casefold() if operation == 'contains' else equivalent(actual, expected)
                row.update(state='pass' if ok else 'fail', reason='text_contains' if operation == 'contains' else 'equality')
        evidence.append(row)
    return evidence


def matches(item, filters, properties):
    rows = constraint_evidence(item, filters, properties)
    if any(row['state'] == 'fail' for row in rows):
        return False, 'mismatch'
    if any(row['state'] == 'unknown' for row in rows):
        return False, 'unknown'
    return True, None


def compact_evidence(rows):
    result = [{key: value[:120] if isinstance(value, str) else value for key, value in row.items()} for row in rows]
    for row in result:
        keys = row['source_keys']
        row['source_keys'] = [key[:120] for key in keys[:8]]
        if row.get('sources'):
            row['sources'] = [{**source, 'key': source['key'][:120],
                               'value': source['value'][:120] if isinstance(source['value'], str) else source['value']}
                              for source in row['sources'][:4]]
        if len(keys) > 8:
            row['source_key_count'] = len(keys)
    return result


def summary(item, filters):
    result = {key: str(item[key])[:180] for key in
              ('uuid', 'libraryUuid', 'name', 'manufacturer', 'manufacturerId', 'supplierId', 'footprintName')
              if item.get(key) is not None}
    result['description'] = str(item.get('description') or '')[:180]
    keys = list(dict.fromkeys([rule['field'] for rule in filters] + list(DEFAULT_PARAMETERS)))
    result['parameters'] = {key: str(field_value(item, key))[:120] for key in keys
                            if field_value(item, key) not in (None, '')}
    result['parameters'] = dict(list(result['parameters'].items())[:12])
    result['has_datasheet'] = bool(item.get('datasheet'))
    result['constraint_evidence'] = compact_evidence(item.get('constraint_evidence', []))
    return result


def query_parameters(p):
    keys = SearchQuery.model_fields
    data = {key: p[key] for key in keys if key in p and p[key] is not None}
    return SearchQuery.model_validate(data).model_dump(exclude_none=True)


def load_cursor(store, p):
    reason = p.get('reason')
    if not isinstance(reason, str) or not 8 <= len(reason.strip()) <= 800:
        raise ValueError('Provide a reason (8..800 characters) explaining why all previous candidates are unsuitable')
    state = store.get(p['cursor'])
    if state.get('schema') != CURSOR_SCHEMA:
        raise ValueError('Not a component selection cursor')
    if state['session'] != p['session']:
        raise ValueError('Search cursor belongs to another EDA session; start a fresh search')
    state['continuation_reason'] = reason.strip()
    return state


class ComponentSelection:
    async def component_search(self, p):
        query = query_parameters(p)
        state = {'schema': CURSOR_SCHEMA, 'session': p['session'], 'query': query, 'source_page': 1,
                 'buffer': [], 'seen': [], 'exhausted': False, 'page': 1, 'source_pages': [],
                 'code_index': 0, 'code_page': 1, 'lcsc_queries': {}, 'resolved_codes': []}
        return await self._selection_page(p, state)

    async def component_search_more(self, p):
        state = load_cursor(self.store, p)
        return await self._selection_page(p, state)

    async def _selection_fetch(self, p, state):
        query, page = state['query'], state['source_page']
        library = query.get('library_uuid') or UNDEFINED
        code = None
        if query.get('lcsc_ids'):
            if state['code_index'] >= len(query['lcsc_ids']):
                state['exhausted'] = True
                return []
            code = query['lcsc_ids'][state['code_index']]
            page = state['code_page']
            # The current host's C-number batch method yields unstable/foreign
            # library identities. Exact property search is verified on this PC.
            rows = await self.api(p, 'lib_Device.searchByProperties',
                                  [{'supplierId': code}, library, UNDEFINED, UNDEFINED, SOURCE_PAGE_SIZE, page])
        else:
            precise = not query.get('keyword')
            path = 'lib_Device.searchByProperties' if precise else 'lib_Device.search'
            selector = query.get('properties', {}) if precise else query['keyword']
            rows = await self.api(p, path, [selector, library, UNDEFINED, UNDEFINED, SOURCE_PAGE_SIZE, page])
        if not isinstance(rows, list) or len(rows) > SOURCE_PAGE_SIZE:
            raise ValueError('Host returned unsupported search pagination; no unbounded result is accepted')
        if code:
            evidence = state['lcsc_queries'].setdefault(code, {'pages': 0, 'native_rows': 0, 'completed': False})
            evidence['pages'] += 1
            evidence['native_rows'] += len(rows)
            if len(rows) < SOURCE_PAGE_SIZE:
                evidence['completed'] = True
                state['code_index'] += 1
                state['code_page'] = 1
            else:
                state['code_page'] += 1
            state['exhausted'] = state['code_index'] >= len(query['lcsc_ids'])
        else:
            state['exhausted'] = len(rows) < SOURCE_PAGE_SIZE
        state['source_page'] += 1
        # Detect a host that ignores page arguments instead of endlessly repeating page one.
        fingerprint = {'scope': code or 'search', 'ids': [row.get('uuid') for row in rows if isinstance(row, dict)]}
        if rows and fingerprint in state['source_pages']:
            raise ValueError('Host repeated a search page; pagination is unsupported or the library changed')
        if rows:
            state['source_pages'].append(fingerprint)
        return [{'item': row, 'lookup_code': code} for row in rows] if code else rows

    async def _selection_page(self, p, state):
        query = state['query']
        selected, raw_selected, excluded, assessments = [], [], Counter(), []
        counts = [dict(pass_=0, fail=0, unknown=0) for _ in list(query.get('properties', {})) + query.get('filters', [])]
        seen = set(state['seen'])
        scanned, fetched, detail_reads = 0, 0, 0
        fetch_limit = MAX_C_LOOKUPS if query.get('lcsc_ids') else MAX_SOURCE_PAGES
        while len(selected) < query['limit'] and scanned < MAX_SCANNED:
            if not state['buffer']:
                if state['exhausted'] or fetched >= fetch_limit:
                    break
                state['buffer'] = await self._selection_fetch(p, state)
                fetched += 1
                if not state['buffer']:
                    continue
            entry = state['buffer'].pop(0)
            lookup_code = entry['lookup_code'] if query.get('lcsc_ids') else None
            raw = entry['item'] if lookup_code else entry
            scanned += 1
            item = normalize(raw, query.get('library_uuid', ''))
            if not isinstance(item['uuid'], str) or not item['uuid']:
                excluded['invalid_identity'] += 1
                continue
            # Resolve incomplete search metadata through the current native getter.
            if not raw.get('libraryUuid') or not item.get('name') or not item.get('symbolUuid'):
                if detail_reads >= MAX_DETAIL_READS:
                    state['buffer'].insert(0, entry)
                    scanned -= 1
                    break
                detail_reads += 1
                detail = await self.api(p, 'lib_Device.get', [item['uuid'], query.get('library_uuid') or item.get('libraryUuid') or UNDEFINED])
                if not isinstance(detail, dict) or detail.get('uuid') != item['uuid']:
                    excluded['invalid_identity'] += 1
                    continue
                fresh = normalize(detail)
                if raw.get('libraryUuid') and fresh.get('libraryUuid') != raw['libraryUuid']:
                    excluded['invalid_identity'] += 1
                    continue
                item = {**item, **{k: v for k, v in fresh.items() if v is not None and k != 'parameters'},
                        'parameters': {**item['parameters'], **fresh['parameters']}}
                raw = {'search': raw, 'detail': detail}
            if not isinstance(item.get('libraryUuid'), str) or not item['libraryUuid']:
                excluded['invalid_identity'] += 1
                continue
            if query.get('library_uuid') and item['libraryUuid'] != query['library_uuid']:
                excluded['invalid_identity'] += 1
                continue
            identity = item['libraryUuid'] + ':' + item['uuid']
            if identity in seen:
                excluded['duplicate'] += 1
                continue
            seen.add(identity)
            if lookup_code and item.get('supplierId') != lookup_code:
                excluded['mismatch'] += 1
                continue
            if lookup_code and lookup_code not in state['resolved_codes']:
                state['resolved_codes'].append(lookup_code)
            evidence = constraint_evidence(item, query.get('filters', []), query.get('properties', {}))
            item['constraint_evidence'] = evidence
            for count, row in zip(counts, evidence):
                count['pass_' if row['state'] == 'pass' else row['state']] += 1
            matched = all(row['state'] == 'pass' for row in evidence)
            why = 'mismatch' if any(row['state'] == 'fail' for row in evidence) else 'unknown'
            assessments.append({'uuid': item['uuid'], 'libraryUuid': item['libraryUuid'],
                                'matched': matched, 'constraint_evidence': evidence})
            if not matched:
                excluded[why] += 1
                continue
            selected.append(item)
            raw_selected.append(raw)
        state['seen'] = sorted(seen)
        more = bool(state['buffer']) or not state['exhausted']
        page = state['page']
        state['page'] += 1
        cursor = self.store.save('component-selection-cursor', state) if more else None
        record = {'schema': RESULT_SCHEMA, 'query': query, 'session': p['session'], 'page': page,
                  'items': selected, 'raw_items': raw_selected, 'assessments': assessments,
                  'checked_at': datetime.now(timezone.utc).isoformat(),
                  'continuation_reason': state.get('continuation_reason'),
                  'lcsc_queries': state['lcsc_queries']}
        artifact = self.store.save('component-selection', record)
        lookup = ({'requested': len(query['lcsc_ids']), 'queried': len(state['lcsc_queries']),
                   'resolved': len(state['resolved_codes']),
                   'empty_queries': sum(v['completed'] and v['native_rows'] == 0 for v in state['lcsc_queries'].values())}
                  if query.get('lcsc_ids') else None)
        return {'search_id': artifact, 'artifact_id': artifact, 'page': page, 'returned': len(selected),
                'items': [summary(item, query.get('filters', [])) for item in selected], 'next_cursor': cursor,
                'state': 'scan_limit' if more and len(selected) < query['limit'] else 'candidates' if more else 'exhausted',
                'scanned': scanned, 'excluded': dict(excluded),
                'condition_counts': [{('pass' if key == 'pass_' else key): value for key, value in count.items()} for count in counts],
                **({'lcsc_lookup': lookup} if lookup else {}),
                'evidence_scope': 'Every declared property/filter was evaluated for each valid distinct candidate; rejected evidence is in the search artifact assessments.',
                'matching': 'Declared properties/filters only; native relevance order, not a global best-part ranking.',
                'details': 'Full attributes stay in the artifact. Inspect finalists; request more only if this batch is unsuitable.'}

    def component_compare(self, p):
        ids, fields = p.get('uuids'), p.get('fields')
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 10 or
                any(not isinstance(value, str) or not value for value in ids) or len(set(ids)) != len(ids)):
            raise ValueError('Choose 1..10 unique candidate UUIDs')
        if (not isinstance(fields, list) or not 1 <= len(fields) <= 12 or
                any(not isinstance(value, str) or not 1 <= len(value) <= 80 for value in fields)):
            raise ValueError('Choose 1..12 parameter field names')
        record = self.store.get(p['search_id'])
        if record.get('schema') != RESULT_SCHEMA:
            raise ValueError('Not a component candidate search')
        index = {item['uuid']: item for item in record['items']}
        if any(key not in index for key in ids):
            raise ValueError('Only candidates from this search_id can be compared')
        items = []
        for key in ids:
            item = index[key]
            values = {field: field_value(item, field) for field in fields}
            truncated = [k for k, value in values.items() if isinstance(value, str) and len(value) > 240]
            values = {k: value[:240] + '…' if k in truncated else value for k, value in values.items()}
            items.append({'uuid': key, 'name': item['name'], 'supplierId': item.get('supplierId'),
                          'values': values, 'missing': [k for k, value in values.items() if value in (None, '')],
                          'truncated': truncated})
        return {'search_id': p['search_id'], 'checked_at': record['checked_at'], 'items': items,
                'scope': 'Captured library attributes, not live stock/prices or verified electrical interchangeability.'}

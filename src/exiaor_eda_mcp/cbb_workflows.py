"""Explicit CBB lookup and one-shot placement with saved provenance and read-back."""
import math

from .store import fingerprint
from .cbb_export import capture_cbb
from .jobs import JobCancelled


def choices(item):
    pages, symbols = [], []
    for board in item.get('boards', []):
        schematic = board.get('schematic') or {}
        for page in schematic.get('page', []):
            pages.append({'uuid': page['uuid'], 'name': page.get('name', ''), 'schematic_uuid': schematic.get('uuid')})
        symbol = schematic.get('cbbSymbol')
        if isinstance(symbol, dict) and symbol.get('uuid'):
            symbols.append({'uuid': symbol['uuid'], 'name': symbol.get('name', ''), 'schematic_uuid': schematic.get('uuid')})
    return pages, symbols


async def cbb_search(w, p):
    page, limit = p.get('page', 1), p.get('limit', 10)
    if type(page) is not int or page < 1 or type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError('page >=1 and limit 1..10 required')
    if page > 1 and not str(p.get('reason', '')).strip():
        raise ValueError('More CBB candidates require a reason why current candidates are unsuitable')
    raw = await w.api(p, 'lib_Cbb.search', [p['keyword'], p.get('library_uuid') or {'$undefined': True},
                                         {'$undefined': True}, limit, page])
    if not isinstance(raw, list):
        raise ValueError('Host returned no CBB search list')
    key = w.store.save('cbb-search', {'query': p['keyword'], 'page': page, 'items': raw})
    return {'artifact_id': key, 'page': page, 'items': [{k: r.get(k) for k in ('uuid', 'libraryUuid', 'name', 'description')}
            for r in raw[:limit]], 'more_may_exist': len(raw) >= limit,
            'next_page': page+1 if len(raw) >= limit else None}


async def get_cbb(w, p):
    raw = await w.api(p, 'lib_Cbb.get', [p['cbb_uuid'], p['library_uuid']])
    if not isinstance(raw, dict) or raw.get('uuid') != p['cbb_uuid'] or raw.get('libraryUuid') != p['library_uuid']:
        raise ValueError('CBB UUID/library identity could not be verified')
    return raw


async def cbb_inspect(w, p):
    item = await get_cbb(w, p)
    pages, symbols = choices(item)
    key = w.store.save('cbb-inspection', item)
    return {'artifact_id': key, 'cbb_uuid': item['uuid'], 'library_uuid': item['libraryUuid'], 'name': item.get('name'),
            'pages': pages[:10], 'pages_total': len(pages), 'symbols': symbols[:10], 'symbols_total': len(symbols),
            'source_fingerprint': fingerprint(item), 'scope': 'schematic CBB pages/symbols; project is not opened'}


async def cbb_plan(w, p):
    mode = p.get('mode', 'symbol')
    if mode not in ('symbol', 'page'):
        raise ValueError('CBB mode must be symbol or page')
    for key in ('x', 'y'):
        if type(p.get(key)) not in (int, float) or not math.isfinite(p[key]):
            raise ValueError('CBB x/y must be finite native schematic coordinates')
    await w.check_target(p)
    item = await get_cbb(w, p)
    pages, symbols = choices(item)
    matches = [r for r in (symbols if mode == 'symbol' else pages) if r['uuid'] == p['asset_uuid']]
    if len(matches) != 1:
        raise ValueError('Selected asset is missing or ambiguous within the verified CBB')
    content = await capture_cbb(w, {**p, 'mode': mode})
    if content['metadata_fingerprint'] != fingerprint(item):
        raise ValueError('CBB metadata changed during planning')
    before = await w.capture(p)
    values = {k: p[k] for k in ('project_id', 'document_id', 'library_uuid', 'cbb_uuid', 'asset_uuid', 'x', 'y')}
    plan = {'artifact_type': 'cbb-placement-plan', 'values': {**values, 'mode': mode},
            'fingerprint': before['fingerprint'], 'cbb_fingerprint': fingerprint(item),
            'content_fingerprint': content['content_fingerprint'], 'content_evidence': content, 'asset': matches[0]}
    key = w.store.save('cbb-placement-plan', plan)
    return {'state': 'planned', 'plan_id': key, **plan,
            'verification_scope': 'Existing page records unchanged and selected CBB materialized. Expanded page electrical design requires review.'}


def saved(w, key):
    plan = w.store.get(key)
    if plan.get('artifact_type') != 'cbb-placement-plan':
        raise ValueError('Expected a CBB placement plan')
    return plan


def record_map(snapshot):
    rows = {}
    for row in snapshot.get('records', []):
        if row['type'] == 'DOCHEAD':
            continue
        key = (row['type'], str(row.get('id')))
        if not isinstance(row.get('properties'), dict) or key in rows:
            raise ValueError('Unsupported ambiguous native record identity')
        rows[key] = row.get('properties')
    return rows


async def cbb_apply(w, p):
    plan = saved(w, p['plan_id']); values = plan['values']
    if any(values[k] != p.get(k) for k in ('project_id', 'document_id')):
        raise ValueError('CBB plan belongs to another target')
    receipt_key = 'cbb:' + p['plan_id']
    existing = w.store.operation_receipt(receipt_key)
    if existing:
        return {**existing, 'replayed': False, 'recovery': 'Placement was already attempted; inspect result and backup, then create a new plan if needed.'}
    q = {**p, **values}
    await w.check_target(q)
    before = await w.capture(q)
    if before['fingerprint'] != plan['fingerprint']:
        raise ValueError('Page changed since CBB plan')
    if fingerprint(await get_cbb(w, q)) != plan['cbb_fingerprint']:
        raise ValueError('CBB changed since plan; inspect and plan again')
    content = await capture_cbb(w, q)
    if content['content_fingerprint'] != plan['content_fingerprint'] or content['metadata_fingerprint'] != plan['cbb_fingerprint']:
        raise ValueError('CBB content changed since plan; inspect and plan again')
    before_rows = record_map(before)
    backup = await w.backup(q)
    if backup.get('fingerprint', before['fingerprint']) != before['fingerprint']:
        raise ValueError('Page changed while backing up')
    result = {'state': 'partial', 'plan_id': p['plan_id'], **backup, 'current_state_verified': False}
    w.store.operation_receipt(receipt_key, result)
    try:
        await w.check_target(q)
        if (await w.capture(q))['fingerprint'] != before['fingerprint']:
            raise ValueError('Page changed immediately before CBB write')
        path = 'sch_PrimitiveComponent.createCbbSymbol' if values['mode'] == 'symbol' else 'sch_PrimitiveComponent.placeCbbSchematicPage'
        ref = {'libraryUuid': values['library_uuid'], 'cbbUuid': values['cbb_uuid'], 'uuid': values['asset_uuid']}
        native = await w.api(q, path, [ref, values['x'], values['y']])
        if native is None or native is False:
            raise ValueError('Host did not confirm CBB placement')
        await w.check_target(q)
        after = await w.capture(q)
        after_rows = record_map(after)
        if any(after_rows.get(key) != val for key, val in before_rows.items()):
            raise ValueError('An existing page record changed during CBB placement')
        added = sorted(key[1] for key in after_rows.keys()-before_rows.keys() if key[0] == 'COMPONENT')
        if not added:
            raise ValueError('CBB placement produced no new component records')
        if values['mode'] == 'symbol':
            if not isinstance(native, dict) or native.get('PrimitiveId') not in added:
                raise ValueError('CBB symbol result does not identify a newly added object')
            actual = await w.api(q, 'sch_PrimitiveComponent.get', [native['PrimitiveId']])
            if not isinstance(actual, dict) or not isinstance(actual.get('CbbSymbol'), dict) or any(actual['CbbSymbol'].get(k) != v for k, v in ref.items()):
                raise ValueError('Placed CBB symbol identity could not be read back')
        snapshot_id = w.store.save('snapshot', after)
        result.update(state='needs_review', snapshot_id=snapshot_id, after_fingerprint=after['fingerprint'],
                      added_primitive_ids=added[:100], added_component_count=len(added), existing_records_preserved=True,
                      cbb_identity={'library_uuid': values['library_uuid'], 'cbb_uuid': values['cbb_uuid'], 'asset_uuid': values['asset_uuid']},
                      content_evidence=content,
                      next_action='Run schematic_design_review and inspect a native page image; CBB electrical equivalence and bus/hierarchy behavior require explicit checks.')
    except BaseException as error:
        result['error'] = str(error)
        w.store.operation_receipt(receipt_key, result)
        if isinstance(error, JobCancelled) or not isinstance(error, Exception):
            raise
    w.store.operation_receipt(receipt_key, result)
    return result

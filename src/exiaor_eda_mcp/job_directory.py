"""Recover durable job IDs without reading result bodies into the service event loop."""
from contextlib import closing
import math
import sqlite3

STATES = ('queued', 'running', 'cancelling', 'finished', 'failed', 'interrupted', 'cancelled')


def list_jobs(directory, parameters):
    state = parameters.get('state', '')
    limit = parameters.get('limit', 20)
    cursor = parameters.get('before', '')
    include_others = parameters.get('include_other_clients', False)
    owner = (parameters.get('_client') or {}).get('id')
    if type(limit) is not int or not 1 <= limit <= 50 or state not in ('', *STATES):
        raise ValueError('Invalid state or limit (1..50)')
    if type(include_others) is not bool or (not owner and not include_others):
        raise ValueError('Specify a caller to list its jobs')
    if not isinstance(cursor, str) or len(cursor) > 240:
        raise ValueError('Invalid pagination cursor')
    conditions, values = [], []
    if cursor:
        raw, _, key = cursor.partition(':')
        stamp = float(raw)
        if not key or not math.isfinite(stamp):
            raise ValueError('Invalid pagination cursor')
        conditions.append('(submitted_at, id) < (?, ?)')
        values.extend((stamp, key))
    for field in ('session', 'project_id', 'document_id', 'state'):
        value = parameters.get(field, '')
        if not isinstance(value, str) or len(value) > 256:
            raise ValueError('Invalid job filter')
        if value:
            conditions.append(field + ' = ?')
            values.append(value)
    if not include_others:
        conditions.append('owner_id = ?')
        values.append(owner)
    # Use the immutable creation timestamp + job ID. Store.job replaces rows on every update.
    where = (' WHERE ' + ' AND '.join(conditions)) if conditions else ''
    query = """
        WITH metadata AS (
            SELECT id, state, coalesce(cast(json_extract(value,'$.submitted_at') as REAL),0.0) AS submitted_at,
              json_extract(value,'$.owner.id') AS owner_id,
              json_extract(value,'$.operation') AS operation,
              json_extract(value,'$.session') AS session,
              json_extract(value,'$.project_id') AS project_id,
              json_extract(value,'$.document_id') AS document_id,
              json_extract(value,'$.finished_at') AS finished_at,
              json_extract(value,'$.result.state') AS result_state,
              coalesce(json_extract(value,'$.result.backup_id'),json_extract(value,'$.progress.edit_backup_id'),
                       json_extract(value,'$.backup_id')) AS backup_id
            FROM jobs WHERE json_valid(value)
        )
        SELECT * FROM metadata""" + where + ' ORDER BY submitted_at DESC, id DESC LIMIT ?'
    uri = (directory / 'state.sqlite3').resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        result = [dict(row) for row in db.execute(query, [*values, limit + 1])]
    items = result[:limit]
    next_before = f"{items[-1]['submitted_at']}:{items[-1]['id']}" if len(result) > limit else None
    for item in items:
        item['job_id'] = item.pop('id')
        item['owned'] = item.pop('owner_id') == owner
    return {'items': items, 'next_before': next_before, 'scope': 'all' if include_others else 'caller'}

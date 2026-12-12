"""Bound MCP responses without changing internal workflow/CLI result contracts."""
import hashlib
import json

DEFAULT_BUDGET = 48 * 1024
SUMMARY_KEYS = {'state', 'execution_state', 'result_state', 'requires_attention', 'acceptance',
                'execution_id', 'calls_total',
                'job_id', 'id', 'plan_id', 'assembly_id', 'backup_id', 'snapshot_id', 'artifact_id',
                'after_fingerprint', 'fingerprint', 'current_state_verified'}


def serialized(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def summary(value):
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items() if key in SUMMARY_KEYS
            and (item is None or type(item) in (bool, int, float) or isinstance(item, str) and len(item) <= 256)}


def pack(store, value, budget=DEFAULT_BUDGET, metrics=None):
    if type(budget) is not int or not 4096 <= budget <= DEFAULT_BUDGET:
        raise ValueError('response_budget_bytes must be 4096..49152')
    raw = serialized(value)
    data = raw.encode('utf-8')
    if metrics is not None: metrics.update(raw_response_bytes=len(data), response_mode='inline', dedup_hit=False)
    if len(data) <= budget:
        return value
    digest = hashlib.sha256(data).hexdigest()
    row = store.db.execute('SELECT artifact_id FROM response_artifacts WHERE digest=?', (digest,)).fetchone()
    if row:
        key = row[0]
    else:
        key = store.save_serialized('large-response', raw)
        store.db.execute('INSERT INTO response_artifacts VALUES (?,?)', (digest, key))
        store.db.commit()
    if metrics is not None: metrics.update(response_mode='artifact', artifact_id=key, dedup_hit=bool(row))
    result = {'response_mode': 'artifact', 'artifact_id': key, 'sha256': digest,
              'bytes': len(data), 'value_type': type(value).__name__, 'summary': summary(value),
              'read_with': 'artifact_slice; path selects nested values, offset/limit page text, arrays or object members',
              'complete': True}
    # Keep job execution/acceptance readable even when its detailed result is large.
    result.update({k: v for k, v in summary(value).items() if k != 'artifact_id'})
    if isinstance(value, dict) and isinstance(value.get('result'), dict):
        result['result'] = summary(value['result'])
    return result


def slice_artifact(store, key, path=None, offset=0, limit=50, mode='value'):
    from .artifact_access import slice_projected, NonstandardJson
    try:
        result=slice_projected(store,key,[] if path is None else path,max(0,int(offset)),max(1,min(8192,int(limit))),mode)
    except NonstandardJson:
        result=_slice_python(store,key,path,offset,limit)
    if len(serialized(result).encode('utf-8'))>45000 and isinstance(result.get('text'),str):
        text=result['text'];low,high=0,len(text)
        while low<high:
            mid=(low+high+1)//2;result['text']=text[:mid]
            if len(serialized(result).encode('utf-8'))<=45000:low=mid
            else:high=mid-1
        result['text']=text[:low]
        if not low and text:raise ValueError('Path metadata exceeds the response budget; read root JSON or export the artifact')
        end=result['offset']+low;result['next_offset']=end if end<result['total'] else None
    if len(serialized(result).encode('utf-8'))>48000:
        raise ValueError('Path metadata exceeds the response budget; read root JSON or export the artifact')
    return result


def _slice_python(store, key, path=None, offset=0, limit=50):
    path = [] if path is None else path
    if (not isinstance(path, list) or len(path) > 20 or any(type(p) not in (str, int) for p in path)
            or any(isinstance(p, str) and len(p) > 1024 or type(p) is int and p < 0 for p in path)):
        raise ValueError('path must contain at most 20 literal keys/nonnegative indices')
    offset, limit = max(0, int(offset)), max(1, min(8192, int(limit)))
    value = store.get(key)
    for part in path:
        if isinstance(value, dict) and isinstance(part, str) or isinstance(value, list) and type(part) is int:
            value = value[part]
        else:
            raise ValueError('Artifact path does not match the stored value type')
    result = {'artifact_id': key, 'path': path, 'offset': offset, 'value_type': type(value).__name__}

    def entry(item, item_path):
        if len(serialized(item).encode('utf-8')) <= 1024:
            return {'path': item_path, 'value': item, 'inline': True}
        return {'path': item_path, 'value_type': type(item).__name__, 'inline': False,
                'length': len(item) if isinstance(item, (str, list, dict)) else None,
                'summary': summary(item)}

    if isinstance(value, str):
        result.update(total=len(value), text=value[offset:offset + limit], unit='unicode_code_points')
        count = len(result['text'])
    elif isinstance(value, (list, dict)):
        limit = min(limit, 20)
        keys = range(len(value)) if isinstance(value, list) else list(value)
        result.update(total=len(value), items=[])
        for part in keys[offset:offset + limit]:
            result['items'].append(entry(value[part], [*path, part]))
        count = len(result['items'])
    else:
        result.update(total=1, value=value if offset == 0 else None)
        count = int(offset == 0)
    result['next_offset'] = offset + count if offset + count < result['total'] else None
    return result

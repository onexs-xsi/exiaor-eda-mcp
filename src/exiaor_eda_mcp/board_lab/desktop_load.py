"""Bounded, immutable page reuse and non-editable previews in the desktop worker."""
from collections import OrderedDict
import json
from threading import Lock
from time import perf_counter

from .. import __version__

_cache = OrderedDict()
_lock = Lock()
_MAX_BYTES = 32 * 1024 * 1024


def _key(profile, header):
    health = header.get('capture_health') or {}
    if (header.get('branch_id') or header.get('candidate') or health.get('requires_attention', True)
            or health.get('sections', {}).get('source', {}).get('state') != 'verified'):
        return None
    fields = ('project_id', 'document_id', 'source_fingerprint', 'schema_version',
              'rule_digest', 'mirror_id', 'captured_at')
    if any(not header.get(k) for k in fields):
        return None
    return (str(profile), __version__, *(header[k] for k in fields), header['feature_count'])


def _remember(key, data):
    if len(data) <= _MAX_BYTES:
        with _lock:
            _cache[key] = data
            _cache.move_to_end(key)
            while len(_cache) > 3 or sum(map(len, _cache.values())) > _MAX_BYTES:
                _cache.popitem(last=False)


async def open_snapshot(local, params, profile, progress=None):
    started = perf_counter()
    scope = {k: params[k] for k in ('mirror_id', 'branch_id') if params.get(k)}
    header = await local('board_lab.header', scope)
    if any(header.get(k) != scope.get(k) for k in ('mirror_id', 'branch_id')):
        raise RuntimeError('设计或候选身份不一致。')
    expected = header['feature_count']
    timing = dict(header_ms=round((perf_counter()-started)*1000,2), pages=0, payload_bytes=0)
    key = _key(profile, header)
    with _lock:
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
    timing['cache_hit'] = cached is not None
    net = params.get('preview_net') or ''
    last = 0.
    outlines, tracks = [], []
    features = []

    def preview():
        nonlocal last
        if progress and not params.get('studio_action'):
            last = perf_counter()
            progress(dict(preview=True, bounds=header.get('outline_bounds_mm'), net=net,
                          outlines=tuple(outlines), tracks=tuple(tracks), total=expected, read=len(features)))

    page_start = perf_counter()
    if cached is not None:
        features = json.loads(cached)
    else:
        preview()
        ids = set()
        while len(features) < expected:
            page = await local('board_lab.features', {**scope, 'offset':len(features)})
            items = page.get('items')
            if (page.get('total') != expected or not isinstance(items, list) or not items
                    or len(features)+len(items) > expected):
                raise RuntimeError('设计分页缺少图元或数量不一致，请重新打开设计。')
            timing['pages'] += 1
            timing['payload_bytes'] += len(json.dumps(page, ensure_ascii=False, separators=(',', ':')).encode())
            for f in items:
                uid = f.get('id')
                if not uid or uid in ids:
                    raise RuntimeError('设计图元身份无效或分页重复。')
                ids.add(uid)
                if f['kind'] == 'outline' and len(outlines) < 128:
                    outlines.append(f)
                elif net and f.get('net') == net and len(tracks) < 320:
                    tracks.append(f)
            features.extend(items)
            if timing['pages'] == 1 or perf_counter()-last >= .075:
                preview()
        if key:
            _remember(key, json.dumps(features, ensure_ascii=False, separators=(',', ':')).encode())
    timing['pages_ms'] = round((perf_counter()-page_start)*1000, 2)
    return dict(header=header, features=features, load_timing=timing)

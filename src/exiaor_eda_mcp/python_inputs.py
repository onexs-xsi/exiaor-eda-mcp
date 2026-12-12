"""Validate executor payloads and project large artifacts before worker startup."""
import json
import re

from .store import CAS_ENVELOPE_LEN, CAS_PREFIX, CAS_SUFFIX

INPUT_LIMIT = 8 * 1024 * 1024


def json_bytes(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, TypeError) as error:
        raise ValueError('Expected finite JSON data') from error


def prepare(store, parameters):
    code = parameters.get('code')
    timeout = parameters.get('timeout_seconds', 60)
    if not isinstance(code, str) or len(code.encode('utf-8')) > 128 * 1024:
        raise ValueError('code must be UTF-8 text of at most 128 KiB')
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise ValueError('timeout_seconds must be an integer from 1 to 300')
    inputs = parameters.get('inputs', {})
    if len(json_bytes(inputs)) > INPUT_LIMIT:
        raise ValueError('JSON inputs exceed 8 MiB; select artifact path/offset/limit or read with artifact_slice')
    selected = parameters.get('artifact_inputs', {})
    if (not isinstance(selected, dict) or len(selected) > 10
            or any(not isinstance(k, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', k) for k in selected)):
        raise ValueError('artifact_inputs must map up to 10 simple names to artifact IDs or bounded projections')
    # Query stored byte lengths before materializing whole selected artifacts.
    # Projections use SQLite-backed slicing below and never load the whole value.
    minimum_size = len(json_bytes(inputs))
    for selection in selected.values():
        if isinstance(selection, str):
            if not selection or len(selection) > 128:
                raise ValueError('Artifact IDs must be nonempty strings of at most 128 characters')
            prefix_len, suffix_len = len(CAS_PREFIX), len(CAS_SUFFIX)
            suffix_pos, digest_pos = CAS_ENVELOPE_LEN - suffix_len + 1, prefix_len + 1
            row = store.db.execute(
                f"SELECT CASE WHEN length(value)=? AND substr(value,1,?)=? AND substr(value,?,?)=? "
                f"THEN coalesce((SELECT raw_bytes FROM artifact_blobs WHERE digest=substr(value,?,64)), length(CAST(value AS BLOB))) "
                f"ELSE length(CAST(value AS BLOB)) END FROM artifacts WHERE id=?",
                (CAS_ENVELOPE_LEN, prefix_len, CAS_PREFIX, suffix_pos, suffix_len, CAS_SUFFIX, digest_pos, selection),
            ).fetchone()
            if row is None:
                raise ValueError('Unknown artifact ID')
            minimum_size += row[0]
    if minimum_size > INPUT_LIMIT:
        raise ValueError('Combined JSON inputs and artifacts exceed 8 MiB; use artifact path/offset/limit projections')
    artifacts, pages = {}, {}
    for name, selection in selected.items():
        if isinstance(selection, str):
            artifacts[name] = store.get(selection)
            continue
        if (not isinstance(selection, dict) or not isinstance(selection.get('artifact_id'), str)
                or not selection['artifact_id'] or len(selection['artifact_id']) > 128
                or set(selection) - {'artifact_id', 'path', 'offset', 'limit', 'mode'}):
            raise ValueError('Artifact projection needs artifact_id and optional path/offset/limit/mode')
        path = selection.get('path', [])
        offset, limit, mode = selection.get('offset', 0), selection.get('limit', 50), selection.get('mode', 'value')
        if (not isinstance(path, list) or len(path) > 20
                or any(type(v) not in (str, int) or type(v) is int and v < 0
                       or isinstance(v, str) and len(v) > 1024 for v in path)
                or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 8192
                or mode not in ('value', 'json')):
            raise ValueError('Invalid bounded artifact projection path/offset/limit/mode')
        from .responses import slice_artifact
        value = slice_artifact(store, selection['artifact_id'], path, offset, limit, mode)
        artifacts[name] = value
        pages[name] = {k: value[k] for k in ('artifact_id', 'path', 'offset', 'total', 'next_offset', 'unit', 'value_type') if k in value}
    size = len(json_bytes({'inputs': inputs, 'artifacts': artifacts}))
    if size > INPUT_LIMIT:
        raise ValueError('Combined JSON inputs and artifacts exceed 8 MiB; use artifact path/offset/limit projections')
    allowed = parameters.get('allowed_tools', [])
    if not isinstance(allowed, list) or len(allowed) > 128 or any(not isinstance(v, str) for v in allowed):
        raise ValueError('allowed_tools must be a list of up to 128 tool names')
    if any(name.startswith('python_') for name in allowed):
        raise ValueError('Python tools cannot be allowed: recursive execution/control is prohibited')
    return {'code': code, 'timeout': timeout, 'inputs': inputs, 'artifacts': artifacts,
            'allowed': allowed, 'input_bytes': size, 'artifact_pages': pages}

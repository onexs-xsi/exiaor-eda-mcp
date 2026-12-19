"""Parse bounded, audit-only native effects carried through legacy error strings."""
import json
import re


MARKER = 'EXIAOR_EDA_MCP_NATIVE_EFFECT_V1='
_ID = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
_CREATE = re.compile(r'(?:sch|pcb)_Primitive[A-Za-z]{1,48}\.create\Z')
_FIELDS = {'primitive_id', 'api_path', 'expected_document_id', 'observed_document_id'}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate native effect field')
        result[key] = value
    return result


def parse_native_effect(error, expected_document_id, api_path):
    """Return a matching summary, never authorization to delete or retry a write."""
    text = str(error)
    if len(text) > 8192 or text.count(MARKER) != 1:
        return None
    lines = text.splitlines()
    if not lines or not lines[-1].startswith(MARKER):
        return None
    payload = lines[-1][len(MARKER):]
    if len(payload) > 1024:
        return None
    try:
        value = json.loads(payload, object_pairs_hook=_object)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or set(value) != _FIELDS:
        return None
    if any(not isinstance(value[key], str) or not _ID.fullmatch(value[key])
           for key in ('primitive_id', 'expected_document_id')):
        return None
    observed = value['observed_document_id']
    if observed is not None and (not isinstance(observed, str) or not _ID.fullmatch(observed)):
        return None
    if not isinstance(value['api_path'], str) or not _CREATE.fullmatch(value['api_path']):
        return None
    if value['expected_document_id'] != expected_document_id or value['api_path'] != api_path:
        return None
    return value

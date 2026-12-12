"""Bounded host compatibility probes and geometry read batches."""
from . import catalog
from .updates import version

MIN_RUNTIME = '0.1.13'
BATCH_LIMIT = 64
READ_PATHS = frozenset(
    f'{kind}_{suffix}' for kind in ('sch', 'pcb') for suffix in (
        'PrimitiveComponent.getAllPinsByPrimitiveId', 'Primitive.getPrimitivesBBox'))
DEFAULT_PATHS = (
    'sch_PrimitiveComponent.getAllPinsByPrimitiveId', 'sch_Primitive.getPrimitivesBBox',
    'pcb_PrimitiveComponent.getAllPinsByPrimitiveId', 'pcb_Primitive.getPrimitivesBBox',
    'sch_Drc.check', 'pcb_Drc.check', 'sch_Document.autoLayout', 'sch_Document.autoRouting',
    # The legacy pour-rebuild adapter is not declared in pro-api-types 0.4.25.
    'sys_FileManager.getDocumentSource',
)


def supports_reads(peer):
    try:
        return version(peer.get('version', '')) >= version(MIN_RUNTIME)
    except (ValueError, TypeError):
        return False


def validate_paths(paths):
    if not isinstance(paths, list) or not 1 <= len(paths) <= 100:
        raise ValueError('Provide 1..100 official API paths')
    result = []
    for path in paths:
        if not isinstance(path, str) or not catalog.allowed(path.removeprefix('eda.')):
            raise ValueError(f'Path is not in the installed official API index: {path}')
        result.append(path.removeprefix('eda.'))
    return list(dict.fromkeys(result))


def validate_calls(calls):
    if not isinstance(calls, list) or not 1 <= len(calls) <= BATCH_LIMIT:
        raise ValueError(f'Provide 1..{BATCH_LIMIT} geometry reads per batch')
    for call in calls:
        if (not isinstance(call, dict) or not isinstance(call.get('path'), str)
                or call['path'] not in READ_PATHS or not isinstance(call.get('args'), list)):
            raise ValueError('Batch only supports component pins and primitive bounding-box reads')
    return calls

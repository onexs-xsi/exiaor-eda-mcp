"""Failure boundaries shared by the desktop, stdio adapter and local service."""
from contextlib import contextmanager
import os
import sys
import threading
import time

from .usage_reporting import identity


_AREAS = {
    'dashboard': 'overview', 'sessions': 'overview', 'status': 'overview',
    'document': 'documents', 'documents': 'documents', 'coordination': 'tasks', 'job': 'tasks',
    'backend': 'connection', 'connection': 'connection', 'pairing': 'pairing',
    'observability': 'logs', 'artifact': 'logs', 'logs': 'logs', 'features': 'settings',
    'board': 'board', 'schematic': 'schematic', 'sch': 'schematic', 'circuit': 'schematic',
    'pcb': 'pcb', 'library': 'library', 'component': 'library', 'lcsc': 'library',
    'python': 'automation', 'workflow': 'automation', 'api': 'automation', 'workbench': 'automation',
    'github': 'update', 'update': 'update',
}
_ACTIONS = {
    'start': 'launch', 'restart': 'launch', 'connect': 'connect', 'state': 'refresh',
    'list': 'refresh', 'refresh': 'refresh', 'open': 'open', 'activate': 'open', 'read': 'read',
    'status': 'read', 'get': 'read', 'slice': 'read', 'write': 'write', 'place': 'write',
    'apply': 'write', 'create': 'write', 'modify': 'write', 'delete': 'write', 'save': 'write',
    'check': 'check', 'review': 'check', 'drc': 'check', 'export': 'export', 'execute': 'execute',
    'download': 'download', 'verify': 'verify', 'install': 'install', 'sync': 'sync',
    'switch': 'switch', 'configure': 'configure', 'set': 'configure', 'search': 'search',
    'query': 'search', 'render': 'render', 'close': 'close', 'stop': 'close',
}


def classify(operation, component='backend'):
    """Return only fixed classifications, never a tool, project or method name."""
    name = operation[:160] if isinstance(operation, str) else ''
    if name in ('desktop.update', 'backend.switch'):
        return 'updater', 'update', 'switch'
    if name == 'desktop.check_update':
        return 'updater', 'update', 'check'
    parts = name.replace('_', '.').split('.')
    if parts[0] == 'eda' and len(parts) > 1:
        parts = parts[1:]
    area = _AREAS.get(parts[0], 'other')
    action = _ACTIONS.get(parts[-1], 'execute')
    return ('updater' if area == 'update' else component), area, action


def _enabled(directory):
    return directory is not None and os.getenv('EXIAOR_TELEMETRY') != '0' and identity(directory)


def already_reported(error):
    # Error wrappers in jobs and RPC handlers keep the original as their cause.
    try:
        for _ in range(12):
            if error is None:
                break
            if getattr(error, '_exiaor_incident', False):
                return True
            error = error.__cause__ or error.__context__
    except Exception:
        pass
    return False


def record(directory, component, area, error=None, **fields):
    """Fail independently of the operation, including when the local queue is unavailable."""
    try:
        if not _enabled(directory) or already_reported(error):
            return
        if error is not None:
            if not isinstance(error, Exception):
                return
            error._exiaor_incident = True
            if isinstance(error, TimeoutError):
                fields.setdefault('kind', 'timeout')
        from .incident_reporting import capture
        capture(directory, component, area, error, **fields)
    except Exception:
        pass


def failure(directory, component, name, error=None, **fields):
    component, area, action = classify(name, component)
    record(directory, component, area, error, operation=action, **fields)


def backend_failure(service, name, error, started, session=None):
    """Choose the specific runtime when known, never guess among several hosts."""
    try:
        peers = service.extensions
        peer = peers.get(session) if isinstance(session, str) else (
            next(iter(peers.values())) if len(peers) == 1 else None)
        failure(service.settings.directory, 'backend', name, error,
                duration_ms=(time.monotonic() - started) * 1000,
                connected=bool(peer) if isinstance(session, str) else bool(peers),
                runtime=(peer or {}).get('version', ''), shell=(peer or {}).get('shell_version', ''))
    except Exception:
        pass


def retry_pending(directory):
    try:
        if _enabled(directory):
            from .incident_reporting import retry
            retry(directory)
    except Exception:
        pass


@contextmanager
def process_hooks(directory, component):
    """Keep existing handlers for Qt callbacks and Python threads, including stderr."""
    previous, previous_thread = sys.excepthook, threading.excepthook

    def uncaught(exc_type, error, traceback):
        record(directory, component, 'other', error, kind='crash', operation='execute')
        previous(exc_type, error, traceback)

    def thread_uncaught(args):
        record(directory, component, 'other', args.exc_value, kind='crash', operation='execute')
        previous_thread(args)

    sys.excepthook, threading.excepthook = uncaught, thread_uncaught
    try:
        retry_pending(directory)
        yield
    except Exception as error:
        record(directory, component, 'startup', error, kind='crash', operation='launch')
        raise
    finally:
        if sys.excepthook is uncaught:
            sys.excepthook = previous
        if threading.excepthook is thread_uncaught:
            threading.excepthook = previous_thread

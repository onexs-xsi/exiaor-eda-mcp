"""Discover the current user's running service through a local, secret-free record."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from uuid import uuid4

from .config import Settings, default_directory, read_token


def record_path(port):
    # Registry is shared even for explicitly isolated data profiles. Keeping it
    # beside the canonical profile avoids creating that profile during tests.
    return default_directory().parent / 'service-instances' / f'{port}.json'


@contextmanager
def published_service(settings, service_id, version):
    path = record_path(settings.port)
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {'schema': 1, 'pid': os.getpid(), 'port': settings.port, 'service_id': service_id,
             'directory': str(settings.directory.resolve()), 'version': version}
    temporary = path.with_name(f'{path.name}.{uuid4().hex}.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)
    try:
        yield
    finally:
        try:
            if json.loads(path.read_text(encoding='utf-8')).get('service_id') == service_id:
                path.unlink()
        except (FileNotFoundError, ValueError, OSError):
            pass


def process_alive(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def connection_candidates(current):
    """No credentials come from network discovery, and no token file is created."""
    candidates = []
    try:
        path = record_path(current.port)
        if path.stat().st_size > 8192:
            raise ValueError('Oversized service record')
        record = json.loads(path.read_text(encoding='utf-8'))
        directory = Path(record['directory'])
        if (record.get('schema') != 1 or record.get('port') != current.port
                or not directory.is_absolute() or not isinstance(record.get('service_id'), str)
                or not record['service_id'] or not process_alive(record.get('pid'))):
            raise ValueError('Stale or invalid service record')
        candidates.append(Settings(directory, current.port, read_token(directory), record['service_id']))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        candidates.append(Settings(current.directory, current.port, read_token(current.directory)))
    except (OSError, ValueError):
        pass
    # Legacy services have no record. Respect the same port, and only consider
    # this user's standard legacy profile as a compatibility fallback.
    if current.directory.resolve() != default_directory().resolve():
        try:
            candidates.append(Settings(default_directory(), current.port, read_token(default_directory())))
        except (OSError, ValueError):
            pass
    unique = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique

"""Locate and verify the explicitly bundled CPython executor; never search PATH."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from . import __version__


PYTHON_VERSION = '3.15.2'
ARCHITECTURE = 'amd64'
SOURCE_URL = 'https://www.python.org/ftp/python/3.15.2/python-3.15.2-embed-amd64.zip'
ARCHIVE_SHA256 = 'd012f3aa29cf07436dae8aea1fec0fd195c2612a0b059b1f915ae0afb9ad1f62'
MANIFEST_FILENAME = 'runtime-manifest.json'
REQUIRED_FILES = frozenset({'python.exe', 'python315.dll', 'python315.zip',
                            'python315._pth', 'LICENSE.txt'})
# The application worker is verified by the application release manifest. It is
# not part of the unmodified, hash-pinned upstream CPython distribution.
APPLICATION_FILES = frozenset({'exiaor_eda_mcp_worker.py'})
LIMITS = {
    'timeout_seconds': 60, 'min_timeout_seconds': 1, 'max_timeout_seconds': 300,
    'concurrent_executions': 2, 'source_bytes': 128 * 1024,
    'json_bytes': 8 * 1024 * 1024, 'stdout_bytes': 1024 * 1024,
    'stderr_bytes': 1024 * 1024, 'preview_bytes': 16 * 1024,
    'file_bytes': 20 * 1024 * 1024, 'total_file_bytes': 50 * 1024 * 1024,
    'job_memory_bytes': 1024 * 1024 * 1024,
    'process_memory_bytes': 512 * 1024 * 1024, 'job_processes': 8,
    'os_security_sandbox': False, 'third_party_packages': False,
}


def runtime_directory() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent / 'python'
    return Path(__file__).resolve().parents[2] / '.exiaor-eda-mcp' / 'python'


def file_sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_runtime(directory: Path) -> dict:
    """Verify offline core file inventory and hashes, without executing files."""
    directory = Path(directory)
    report = {'valid': False, 'manifest': str(directory / MANIFEST_FILENAME),
              'missing': [], 'mismatched': [], 'unexpected': [], 'errors': [],
              'verified_files': 0, 'scope': 'official_cpython_files',
              'application_files_separate': sorted(APPLICATION_FILES)}
    try:
        manifest = json.loads((directory / MANIFEST_FILENAME).read_text(encoding='utf-8'))
        expected = {'schema_version': 1, 'implementation': 'CPython',
                    'version': PYTHON_VERSION, 'architecture': ARCHITECTURE,
                    'source_url': SOURCE_URL, 'archive_sha256': ARCHIVE_SHA256}
        if not isinstance(manifest, dict):
            raise ValueError('Runtime manifest must be an object')
        for name, value in expected.items():
            if manifest.get(name) != value:
                report['errors'].append(f'Runtime manifest {name} does not match the pinned distribution')
        files = manifest.get('files')
        if not isinstance(files, dict) or not REQUIRED_FILES.issubset(files):
            raise ValueError('Runtime manifest does not contain all required interpreter and license files')
        for name, digest in files.items():
            # Upstream embeddable distribution is a flat directory. Reject
            # traversal, NTFS alternate streams, nested paths and link targets.
            if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', name) or name in {'.', '..', MANIFEST_FILENAME}:
                raise ValueError('Runtime manifest contains an invalid file name')
            if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
                raise ValueError(f'Runtime manifest has an invalid SHA-256 for {name}')
            path = directory / name
            if not path.is_file():
                report['missing'].append(name)
            elif path.is_symlink() or path.is_junction() or file_sha256(path) != digest:
                report['mismatched'].append(name)
            else:
                report['verified_files'] += 1
        for path in directory.iterdir():
            if path.name not in files and path.name not in APPLICATION_FILES and path.name != MANIFEST_FILENAME:
                report['unexpected'].append(path.name)
        report['valid'] = not any(report[key] for key in ('errors', 'missing', 'mismatched', 'unexpected'))
    except (OSError, ValueError, TypeError) as error:
        report['errors'].append(f'{type(error).__name__}: {error}')
    return report


_PROBE = '''import importlib, importlib.util, json, platform, struct, sys
for name in ('json', 'ssl', 'sqlite3', 'ctypes', 'asyncio', 'hashlib', 'compression.zstd'):
    importlib.import_module(name)
modules = []
for name in sorted(sys.stdlib_module_names):
    if importlib.util.find_spec(name) is not None:
        modules.append(name)
print(json.dumps({'version': platform.python_version(), 'bits': struct.calcsize('P') * 8,
                  'implementation': platform.python_implementation(),
                  'isolated': bool(sys.flags.isolated), 'modules': modules}))
'''


def runtime_info() -> dict:
    directory = runtime_directory()
    executable = directory / 'python.exe'
    integrity = verify_runtime(directory)
    report = {'available': False, 'version': None, 'expected_version': PYTHON_VERSION,
              'backend_version': __version__, 'executable': str(executable),
              'path': str(executable), 'directory': str(directory),
              'implementation': 'CPython', 'architecture': ARCHITECTURE,
              'modules': [], 'sdk': {'name': 'exiaor_eda_mcp', 'context': 'python_execute'},
              'limits': dict(LIMITS), 'integrity': integrity, 'error': None}
    if not integrity['valid']:
        report['error'] = 'Bundled Python runtime is missing or failed integrity verification'
        return report
    try:
        completed = subprocess.run([str(executable), '-I', '-B', '-c', _PROBE],
                                   capture_output=True, text=True, encoding='utf-8',
                                   timeout=15, check=True, cwd=directory,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        probe = json.loads(completed.stdout)
        report['version'] = probe['version']
        if probe['version'] != PYTHON_VERSION or probe['bits'] != 64 or probe['implementation'] != 'CPython' or not probe['isolated']:
            raise ValueError(f'Interpreter does not match isolated CPython {PYTHON_VERSION} x64')
        report['modules'] = probe['modules']
        report['available'] = True
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        report['error'] = f'Bundled Python runtime probe failed: {type(error).__name__}: {error}'
    return report


def runtime_executable() -> Path:
    info = runtime_info()
    if not info['available']:
        raise RuntimeError(info['error'])
    return Path(info['executable'])

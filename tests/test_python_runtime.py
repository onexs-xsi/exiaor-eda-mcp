"""Runtime trust boundary: no ambient interpreter, altered payload or loose manifest."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile

import pytest


PROJECT = Path(__file__).resolve().parents[1]


def runtime_module():
    from exiaor_eda_mcp import python_runtime
    return python_runtime


def fixture_runtime(directory):
    directory.mkdir(parents=True, exist_ok=True)
    files = {
        'python.exe': b'interpreter', 'python315.dll': b'dll',
        'python315.zip': b'stdlib', 'python315._pth': b'python315.zip\n.\n',
        'LICENSE.txt': b'PSF license',
    }
    for name, data in files.items():
        (directory / name).write_bytes(data)
    manifest = {
        'schema_version': 1, 'implementation': 'CPython', 'version': '3.15.2',
        'architecture': 'amd64',
        'source_url': 'https://www.python.org/ftp/python/3.15.2/python-3.15.2-embed-amd64.zip',
        'archive_sha256': 'd012f3aa29cf07436dae8aea1fec0fd195c2612a0b059b1f915ae0afb9ad1f62',
        'files': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    (directory / 'runtime-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return manifest


def test_runtime_paths_use_prepared_and_frozen_sibling(monkeypatch, tmp_path):
    runtime = runtime_module()
    monkeypatch.delattr(sys, 'frozen', raising=False)
    assert runtime.runtime_directory() == PROJECT / '.exiaor-eda-mcp' / 'python'
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'exiaor-eda-mcp.exe'))
    assert runtime.runtime_directory() == tmp_path / 'python'


def test_missing_runtime_never_falls_back_to_path(monkeypatch, tmp_path):
    runtime = runtime_module()
    monkeypatch.setattr(runtime, 'runtime_directory', lambda: tmp_path / 'missing')
    monkeypatch.setenv('PATH', str(Path(sys.executable).parent))
    report = runtime.runtime_info()
    assert report['available'] is False
    assert report['integrity']['valid'] is False
    assert report['version'] is None
    with pytest.raises(RuntimeError, match='runtime'):
        runtime.runtime_executable()


def test_integrity_detects_changes_and_missing_files(tmp_path):
    runtime = runtime_module()
    fixture_runtime(tmp_path)
    assert runtime.verify_runtime(tmp_path)['valid'] is True
    (tmp_path / 'python315.zip').write_bytes(b'altered')
    (tmp_path / 'LICENSE.txt').unlink()
    report = runtime.verify_runtime(tmp_path)
    assert report['valid'] is False
    assert 'python315.zip' in report['mismatched']
    assert 'LICENSE.txt' in report['missing']


@pytest.mark.parametrize('field,value', [
    ('version', '3.13.9'), ('archive_sha256', '0' * 64),
    ('architecture', 'win32'), ('files', {}),
    ('files', {'../escape.dll': '0' * 64}),
])
def test_integrity_rejects_invalid_manifest(tmp_path, field, value):
    runtime = runtime_module()
    manifest = fixture_runtime(tmp_path)
    manifest[field] = value
    (tmp_path / 'runtime-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    assert runtime.verify_runtime(tmp_path)['valid'] is False


def test_unlisted_files_fail_integrity(tmp_path):
    runtime = runtime_module()
    fixture_runtime(tmp_path)
    (tmp_path / 'sitecustomize.py').write_text('raise RuntimeError("polluted")', encoding='utf-8')
    report = runtime.verify_runtime(tmp_path)
    assert report['valid'] is False
    assert 'sitecustomize.py' in report['unexpected']


def test_prepare_rejects_wrong_archive_before_extracting(tmp_path):
    script = PROJECT / 'scripts' / 'prepare_python_runtime.py'
    archive = tmp_path / 'tampered.zip'
    with zipfile.ZipFile(archive, 'w') as output:
        output.writestr('python.exe', b'wrong')
    destination = tmp_path / 'python'
    completed = subprocess.run([sys.executable, str(script), '--archive', str(archive),
                                '--destination', str(destination)], capture_output=True, text=True)
    assert completed.returncode != 0
    assert 'SHA-256' in completed.stderr
    assert not destination.exists()


def build_module():
    spec = importlib.util.spec_from_file_location('runtime_build_desktop', PROJECT / 'scripts' / 'build_desktop.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_copies_runtime_with_separate_application_worker(tmp_path):
    source = tmp_path / 'project'
    prepared = source / '.exiaor-eda-mcp' / 'python'
    manifest = fixture_runtime(prepared)
    worker = source / 'src' / 'exiaor_eda_mcp' / 'python_worker.py'
    worker.parent.mkdir(parents=True)
    worker.write_text('print("worker")', encoding='utf-8')
    target = tmp_path / 'bundle'
    target.mkdir()
    build_module().copy_python_runtime(source, target)
    copied = target / 'python'
    assert (copied / 'python.exe').read_bytes() == b'interpreter'
    assert (copied / 'exiaor_eda_mcp_worker.py').read_text(encoding='utf-8') == 'print("worker")'
    assert json.loads((copied / 'runtime-manifest.json').read_text(encoding='utf-8')) == manifest
    assert runtime_module().verify_runtime(copied)['valid'] is True


def test_build_rejects_corrupt_prepared_runtime(tmp_path):
    source = tmp_path / 'project'
    fixture_runtime(source / '.exiaor-eda-mcp' / 'python')
    (source / '.exiaor-eda-mcp' / 'python' / 'python.exe').write_bytes(b'corrupt')
    target = tmp_path / 'bundle'
    target.mkdir()
    with pytest.raises(RuntimeError, match='integrity'):
        build_module().copy_python_runtime(source, target)
    assert not (target / 'python').exists()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows Job Objects')
def test_job_close_terminates_descendants(tmp_path):
    from exiaor_eda_mcp.windows_job import WindowsJob
    import ctypes
    from ctypes import wintypes
    job = WindowsJob()
    gate = tmp_path / 'go'
    child_pid = tmp_path / 'child.pid'
    source = (
        'import pathlib,subprocess,sys,time\n'
        f'while not pathlib.Path({str(gate)!r}).exists(): time.sleep(.01)\n'
        'p=subprocess.Popen([sys.executable,"-I","-c","import time; time.sleep(60)"])\n'
        f'tmp=pathlib.Path({str(child_pid.with_suffix(".tmp"))!r}); tmp.write_text(str(p.pid)); tmp.replace({str(child_pid)!r})\n'
        'time.sleep(60)\n'
    )
    process = subprocess.Popen([sys.executable, '-I', '-c', source])
    handle = None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    try:
        job.attach(process.pid)
        gate.touch()
        deadline = time.monotonic() + 10
        while not child_pid.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert child_pid.exists()
        handle = kernel.OpenProcess(0x00100000, False, int(child_pid.read_text()))
        assert handle
        job.close()
        job.close()
        process.wait(timeout=10)
        assert kernel.WaitForSingleObject(handle, 10000) == 0
    finally:
        job.close()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
        if handle:
            kernel.CloseHandle(handle)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows embeddable distribution')
def test_prepared_runtime_ignores_hostile_environment(tmp_path):
    runtime = runtime_module()
    if not runtime.runtime_directory().exists():
        pytest.skip('Run scripts/prepare_python_runtime.py for the real-runtime integration test')
    executable = runtime.runtime_executable()
    script = tmp_path / 'probe.py'
    script.write_text(
        'import json,sys,ssl,sqlite3,ctypes,asyncio,hashlib,compression.zstd,importlib.util\n'
        'print(json.dumps({"version":list(sys.version_info[:3]),"isolated":sys.flags.isolated,'
        '"pip":importlib.util.find_spec("pip") is not None,"paths":sys.path}))\n', encoding='utf-8')
    environment = {**os.environ, 'PATH': '', 'PYTHONHOME': str(tmp_path / 'hostile'),
                   'PYTHONPATH': str(tmp_path / 'polluted'), 'PYTHONSTARTUP': str(tmp_path / 'evil.py')}
    completed = subprocess.run([str(executable), '-I', str(script)], env=environment,
                               cwd=tmp_path, capture_output=True, text=True, timeout=20, check=True)
    report = json.loads(completed.stdout)
    assert report['version'] == [3, 15, 2]
    assert report['isolated'] == 1
    assert report['pip'] is False
    assert all('polluted' not in path and 'hostile' not in path for path in report['paths'])
    info = runtime.runtime_info()
    assert info['available'] is True
    assert info['version'] == '3.15.2'
    assert info['integrity']['valid'] is True
    assert info['limits']['timeout_seconds'] == 60
    assert 'json' in info['modules']

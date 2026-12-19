"""Development-channel updates from adjacent, complete version directories."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from . import APP_ID, CLI_EXE, GUI_EXE, __version__
from .updates import version


_RELEASE_FOLDER = re.compile(r'(?P<version>[0-9]+\.[0-9]+\.[0-9]+)(?P<staging>-staging)?', re.IGNORECASE)


def _launch_workbench(command, environment, directory):
    if os.name == 'nt':
        from .service_launch import _launch_windows
        from .local_connection import process_alive
        pid = _launch_windows(command, environment, directory, show_window=1)
        class IndependentWindow:
            def poll(self):
                return None if process_alive(pid) else 1
        return IndependentWindow()
    return subprocess.Popen(command, cwd=directory, env=environment, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _complete_bundle(bundle, release_version):
    program = bundle / GUI_EXE
    try:
        if (not program.is_file() or not (bundle / CLI_EXE).is_file()
                or not (bundle / '_internal').is_dir() or program.resolve() != program):
            return False
        release = json.loads((bundle / 'desktop-release.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return (isinstance(release, dict) and release.get('version') == release_version
            and type(release.get('handoff_protocol')) is int and release['handoff_protocol'] == 1
            and release.get('complete') is True)


def _update_root(bundle, current_version):
    for folder in (bundle, bundle.parent):
        if _RELEASE_FOLDER.fullmatch(folder.name):
            return folder.parent
    if _complete_bundle(bundle, current_version):
        return bundle.parent
    return None


def available_update(executable=None, current_version=__version__):
    executable = Path(executable or sys.executable).resolve()
    if (not getattr(sys, 'frozen', False)
            and executable.name.casefold() not in {GUI_EXE, CLI_EXE}):
        return {'available': False, 'message': '当前从源码运行，工作台更新适用于 Windows 发布包。'}
    root = _update_root(executable.parent, current_version)
    if root is None:
        return {'available': False, 'state': 'unavailable', 'message': '无法定位本机更新目录。请检查当前工作台的发布目录和清单。'}
    try:
        folders = list(root.iterdir())
    except OSError:
        return {'available': False, 'state': 'unavailable', 'message': '无法读取本机更新目录。', 'root': str(root)}

    running_version = version(current_version)
    candidates = []
    for folder in folders:
        match = _RELEASE_FOLDER.fullmatch(folder.name)
        if match is None:
            continue
        release_version = match['version']
        revision = version(release_version)
        if revision <= running_version:
            continue
        candidates.append((revision, not match['staging'], release_version, folder))

    for _, formal, release_version, folder in sorted(candidates, key=lambda item: item[:2], reverse=True):
        for bundle in (folder, folder / APP_ID):
            if getattr(sys, 'frozen', False) and not (bundle.parent / 'exiaor-release.json').is_file():
                continue
            if _complete_bundle(bundle, release_version):
                label = '新版本' if formal else '暂存版'
                return {'available': True, 'version': release_version, 'executable': str(bundle / GUI_EXE),
                        'directory': str(bundle), 'message': f'发现本机{label} v{release_version}'}
    return {'available': False, 'message': f'当前 v{current_version} 已是本机最新可用版本。', 'root': str(root)}


async def launch_update(settings, selected, *, executable=None, timeout=90):
    # Recheck at click time; never use an arbitrary path supplied by stale UI state.
    latest = await asyncio.to_thread(available_update, executable)
    if (not latest.get('available') or latest['version'] != selected.get('version')
            or latest['executable'] != selected.get('executable')):
        raise RuntimeError('可用版本已变化，请重新检查更新。')
    if getattr(sys, 'frozen', False):
        from .github_updates import verify_tree
        await asyncio.to_thread(verify_tree, Path(latest['directory']), latest['version'])
    with tempfile.TemporaryDirectory(prefix='exiaor-eda-mcp-handoff-') as folder:
        receipt = Path(folder) / 'ready.json'
        environment = {**os.environ, 'EXIAOR_EDA_MCP_DATA_DIR': str(settings.directory), 'EXIAOR_EDA_MCP_PORT': str(settings.port),
                       'PYINSTALLER_RESET_ENVIRONMENT': '1', 'EXIAOR_HANDOFF_FROM': __version__}
        if selected.get('show_center'):
            environment['EXIAOR_SHOW_UPDATE_CENTER'] = '1'
        process = await asyncio.to_thread(_launch_workbench,
            [latest['executable'], 'ui', '--upgrade-receipt', str(receipt)], environment, latest['directory'])
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            try:
                result = json.loads(receipt.read_text(encoding='utf-8'))
            except FileNotFoundError:
                result = None
            if result:
                if result.get('state') != 'ready' or result.get('version') != latest['version']:
                    raise RuntimeError(result.get('error') or '新版工作台未通过启动核验。')
                if process.poll() is not None:
                    raise RuntimeError('新版工作台在接管完成前退出。旧窗口已保留。')
                return result
            if process.poll() is not None:
                raise RuntimeError('新版程序启动失败，旧窗口已保留。')
            await asyncio.sleep(.1)
        # Do not kill a process that may still be completing a guarded service request.
        raise RuntimeError('新版启动核验超时，旧窗口已保留。请检查后台状态；不会自动重试切换。')


def write_handoff(path, *, error=None):
    if path is None:
        return
    path = Path(path)
    if not path.parent.is_dir():
        return  # Parent timed out or closed; never recreate abandoned temporary work.
    result = {'state': 'failed' if error else 'ready', 'version': __version__, 'pid': os.getpid()}
    if error:
        result['error'] = error
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)

"""GitHub stable releases. Only a signed, version-bound archive can be installed."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import APP_ID, __version__
from .desktop_update import _complete_bundle, _update_root
from .updates import version

REPOSITORY = 'onexs-xsi/exiaor-eda-mcp'
PUBLIC_KEY = bytes.fromhex('f76a11670322548fcc74fdbe344bac94988e2640d1089d7142f7efbaa084201f')
RELEASES = f'https://github.com/{REPOSITORY}/releases'
MANIFEST = 'exiaor-release.json'
MAX_ARCHIVE = 512 * 1024**2
MAX_EXPANDED = 1536 * 1024**2
TAG = re.compile(r'v(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})')
DIGEST = re.compile('[a-f0-9]{64}')


def canonical(payload):
    return json.dumps(payload, separators=(',', ':'), sort_keys=True, ensure_ascii=True).encode('ascii')


def asset_names(revision, *, schema=2):
    names = {'windows': f'exiaor-eda-mcp-{revision}-windows-x64.zip',
             'source': f'exiaor-eda-mcp-{revision}-source.zip'}
    if schema == 1:  # Old signed tags can still be displayed, never installed.
        names['plugin'] = f'otool-eda-link-{revision}.eext'
    return names


def verify_manifest(data, tag):
    try:
        envelope = json.loads(data)
        payload = envelope['payload']
        Ed25519PublicKey.from_public_bytes(PUBLIC_KEY).verify(
            base64.b64decode(envelope['signature'], validate=True), canonical(payload))
        schema = payload['schema']
        if (type(schema) is not int or schema not in (1, 2) or not TAG.fullmatch(tag)
                or payload['repository'] != REPOSITORY or payload['version'] != tag[1:]
                or not DIGEST.fullmatch(payload['bundle_sha256'])):
            raise ValueError
        names = asset_names(tag[1:], schema=schema)
        if set(payload['assets']) != set(names):
            raise ValueError
        if schema == 1:
            if (version(payload['min_shell_version']) > version(tag[1:])
                    or not DIGEST.fullmatch(payload['runtime_sha256'])):
                raise ValueError
        elif not DIGEST.fullmatch(payload['cli_host_sha256']):
            raise ValueError
        for kind, name in names.items():
            info = payload['assets'][kind]
            limit = 4 * 1024**2 if kind == 'plugin' else MAX_ARCHIVE
            if (info['name'] != name or not DIGEST.fullmatch(info['sha256'])
                    or type(info['bytes']) is not int or not 0 < info['bytes'] <= limit):
                raise ValueError
        return payload
    except (InvalidSignature, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError('GitHub 版本签名、来源或清单无效，已拒绝更新。') from exc


def _api(endpoint, output, *, limit, binary=False):
    """Use the local GitHub CLI credential store, or anonymous HTTPS for public repositories."""
    api = f'/repos/{REPOSITORY}/releases/{endpoint}'
    accept = 'application/octet-stream' if binary else 'application/vnd.github+json'
    timeout = 300 if limit > 1024**2 else 12
    gh = shutil.which('gh')
    if gh:
        # Never put credentials in the project, process arguments or exception text.
        with output.open('wb') as dst:
            run = subprocess.run([gh, 'api', '--hostname', 'github.com', '-H', f'Accept: {accept}', api],
                                 stdin=subprocess.DEVNULL, stdout=dst, stderr=subprocess.DEVNULL,
                                 timeout=timeout, env={**os.environ, 'GH_PROMPT_DISABLED': '1'},
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if run.returncode == 0:
            if not 0 < output.stat().st_size <= limit:
                raise ValueError('GitHub 返回内容大小无效')
            return
    request = urllib.request.Request('https://api.github.com' + api,
                                     headers={'Accept': accept, 'User-Agent': 'exiaor-eda-mcp'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, output.open('wb') as dst:
            total = 0
            while block := response.read(256 * 1024):
                total += len(block)
                if total > limit:
                    raise ValueError('GitHub 文件超过允许大小')
                dst.write(block)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403, 404):
            raise RuntimeError('暂时无法获取公开发布包，请稍后重试或前往 GitHub 最新正式版页面。') from None
        raise RuntimeError(f'GitHub 查询失败（HTTP {error.code}）') from None


def _json(endpoint, binary=False):
    with tempfile.TemporaryDirectory(prefix='exiaor-version-') as temp:
        output = Path(temp) / 'data'
        _api(endpoint, output, limit=1024**2, binary=binary)
        return output.read_bytes()


def _asset(release, name):
    rows = [x for x in release['assets'] if x['name'] == name and x['state'] == 'uploaded']
    if len(rows) != 1 or type(rows[0]['id']) is not int or rows[0]['id'] <= 0:
        raise ValueError('GitHub Release 文件缺失或未上传完成')
    return f"assets/{rows[0]['id']}"


def _latest():
    release = json.loads(_json('latest'))
    tag = release['tag_name']
    if not isinstance(tag, str) or not TAG.fullmatch(tag) or release['draft'] or release['prerelease']:
        raise ValueError('没有可用的正式版本')
    envelope = _json(_asset(release, MANIFEST), binary=True)
    signed = verify_manifest(envelope, tag)
    paths = {k: _asset(release, info['name']) for k, info in signed['assets'].items()}
    return signed, paths, envelope


def latest():
    signed, paths, _ = _latest()
    return signed, paths


def check():
    try:
        release, _ = latest()
        revision = release['version']
        newer = version(revision) > version(__version__)
        if newer and release['schema'] != 2:
            return {'state': 'unavailable', 'available': False, 'message': '该发布未包含官方 CLI 适配器。'}
        return {'state': 'available' if newer else 'current', 'version': revision,
                'available': newer, 'url': f'{RELEASES}/tag/v{revision}',
                'message': f'GitHub 有新版本 v{revision}' if newer else f'GitHub 最新正式版 v{revision}'}
    except (RuntimeError, ValueError) as exc:
        return {'state': 'unavailable', 'available': False, 'message': str(exc)[:180]}
    except (OSError, subprocess.SubprocessError, TypeError, KeyError):
        return {'state': 'unavailable', 'available': False, 'message': 'GitHub 暂时无法访问，请检查网络和发布清单。'}


def file_digest(path):
    with path.open('rb') as fp:
        return hashlib.file_digest(fp, 'sha256').hexdigest()


def tree_digest(folder):
    """Bind every executable, DLL and resource, including file names, to the release."""
    records = {}
    for path in folder.rglob('*'):
        if path.is_symlink() or path.is_junction():
            raise ValueError('版本目录内不允许链接。')
        if path.is_file():
            records[path.relative_to(folder).as_posix()] = file_digest(path)
    return hashlib.sha256(canonical(records)).hexdigest()


def verify_tree(bundle, rev):
    release = verify_manifest((bundle.parent / MANIFEST).read_bytes(), 'v' + rev)
    if release.get('bundle_sha256') != tree_digest(bundle):
        raise ValueError('本机更新目录内容已改变，拒绝启动。')


def download(release, paths, kind, folder):
    info = release['assets'][kind]
    target = folder / info['name']
    _api(paths[kind], target, binary=True, limit=info['bytes'])
    if target.stat().st_size != info['bytes'] or file_digest(target) != info['sha256']:
        raise ValueError('发布文件的长度或 SHA-256 与签名清单不符。')
    return target


def unpack(archive, folder, release):
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        if len(entries) > 10000 or sum(m.file_size for m in entries) > MAX_EXPANDED:
            raise ValueError('更新包超出解压上限')
        names = set()
        for entry in entries:
            name = entry.orig_filename
            parts = PurePosixPath(name).parts
            if (not name.startswith(APP_ID + '/') or '\\' in name or ':' in name or '\x00' in name
                    or any(p in ('..', '.') or p.endswith((' ', '.')) or os.path.isreserved(p)
                           for p in parts) or stat.S_ISLNK(entry.external_attr >> 16) or entry.flag_bits & 1
                    or name.casefold() in names or PurePosixPath(name).as_posix() != name.rstrip('/')):
                raise ValueError('更新包含无效路径或重复文件')
            names.add(name.casefold())
        z.extractall(folder)
    bundle = folder / APP_ID
    rev = release['version']
    if (release.get('schema') != 2 or not _complete_bundle(bundle, rev)
            or (bundle / 'updates').exists() or any(bundle.rglob('*.eext'))):
        raise ValueError('工作台包不符合官方 CLI 直连版本要求。')
    adapter = bundle / '_internal/exiaor_eda_mcp/data/cli-host.js'
    metadata = json.loads((bundle / 'desktop-release.json').read_bytes())
    if (not adapter.is_file() or file_digest(adapter) != release['cli_host_sha256']
            or metadata.get('cli_host_sha256') != release['cli_host_sha256']):
        raise ValueError('官方 CLI 适配器未通过验证。')
    return bundle


def stage(selected, *, executable=None):
    """Download into a sibling staging directory. Never run or replace a partial release."""
    release, paths, envelope = _latest()
    rev = release['version']
    if release.get('schema') != 2 or rev != selected or version(rev) <= version(__version__):
        raise ValueError('版本已变化或没有更新，请重新检查。')
    if executable is None and not getattr(sys, 'frozen', False):
        raise ValueError('源码运行请在核实标签后使用 Git 更新，再同步依赖和构建工作台。')
    root = _update_root(Path(executable or sys.executable).resolve().parent, __version__)
    if root is None or (root / rev).exists():
        raise ValueError('目标目录不可用或已存在，请重新检查本机版本。')
    with tempfile.TemporaryDirectory(prefix='.exiaor-', dir=root) as tmp:
        work = Path(tmp)
        archive = download(release, paths, 'windows', work)
        bundle = unpack(archive, work / 'bundle', release)
        (work / 'bundle' / MANIFEST).write_bytes(envelope)
        verify_tree(bundle, rev)
        (work / 'bundle').rename(root / rev)
    return {'version': rev, 'message': f'v{rev} 校验完成，可以切换工作台和后台。'}


class ReleaseMonitor:
    """Non-blocking checks, shared by the backend and all paired editor sessions."""
    def __init__(self, directory=None):
        self.directory = directory
        self.status = {'state': 'pending', 'available': False, 'message': '尚未检查 GitHub'}
        self.next_check = 0.
        self.task = None

    def schedule(self):
        if os.getenv('EXIAOR_UPDATE_CHECK') == '0' or time.monotonic() < self.next_check:
            return
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.refresh())

    async def refresh(self):
        self.status = await asyncio.to_thread(check)
        if self.directory is not None:
            from .incident_hooks import record, retry_pending
            retry_pending(self.directory)
            if self.status['state'] == 'unavailable':
                record(self.directory, 'updater', 'update', operation='check', code='unavailable')
        self.next_check = time.monotonic() + (1800 if self.status['state'] == 'unavailable' else 21600)
        return self.status

"""Preview and apply one user-level Codex MCP entry without rewriting other settings."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import difflib
import os
from pathlib import Path
import shutil
import sys
from uuid import uuid4

import tomlkit
from PySide6.QtCore import QLockFile

from . import APP_ID as SERVER, CLI_EXE
LIMIT = 2 * 1024 * 1024


def config_path():
    return (Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser() / 'config.toml').resolve()


def launch_config(settings):
    if getattr(sys, 'frozen', False):
        executable = Path(sys.executable).with_name(CLI_EXE)
        arguments = ['serve']
    else:
        executable = Path(sys.executable)
        arguments = ['-m', 'exiaor_eda_mcp', 'serve']
    if not executable.is_file():
        raise ValueError('未找到 MCP 启动程序，请保留完整的 EXIAOR EDA 发布目录。')
    return {'command': str(executable.resolve()), 'args': arguments,
            'cwd': str(executable.resolve().parent), 'enabled': True,
            'startup_timeout_sec': 30, 'tool_timeout_sec': 120,
            'env': {'EXIAOR_EDA_MCP_DATA_DIR': str(settings.directory.resolve()), 'EXIAOR_EDA_MCP_PORT': str(settings.port)}}


def _read(path):
    try:
        with path.open('rb') as stream:
            value = stream.read(LIMIT + 1)
        if len(value) > LIMIT:
            raise ValueError('Codex 配置文件过大，无法安全预览。')
        return value
    except FileNotFoundError:
        return None


def _parse(raw):
    try:
        document = tomlkit.parse((raw or b'').decode('utf-8-sig'))
        if 'mcp_servers' in document and not isinstance(document['mcp_servers'], dict):
            raise ValueError()
        return document
    except Exception as error:
        raise ValueError('Codex 配置不是有效的 UTF-8 TOML；请先修正，原文件未修改。') from error


def _ours(entry):
    if not isinstance(entry, dict) or 'url' in entry:
        return False
    command = str(entry.get('command', '')).replace('\\', '/').rsplit('/', 1)[-1].lower()
    arguments = entry.get('args')
    return (command == CLI_EXE and arguments == ['serve']
            or command in {'python', 'python.exe', 'python3', 'python3.exe'}
            and arguments == ['-m', 'exiaor_eda_mcp', 'serve'])


def _previous_entry(servers):
    # Only a matching local stdio command is eligible for an explicit rename.
    entry = servers.get('otool_eda')
    if not isinstance(entry, dict) or 'url' in entry:
        return None
    command = str(entry.get('command', '')).replace('\\', '/').rsplit('/', 1)[-1].lower()
    if command == 'otool-eda-cli.exe' and entry.get('args') == ['serve']:
        return entry
    return entry if _ours(entry) else None


def _visible(entry, name=SERVER):
    if entry is None:
        return ''
    # Show this entire entry, including deletions of custom tool policy, but
    # never expose environment secrets or unrelated MCP server configuration.
    def redact(value):
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if key == 'env' and isinstance(item, dict):
                    result[key] = {k: v if k in {'EXIAOR_EDA_MCP_DATA_DIR', 'EXIAOR_EDA_MCP_PORT'} else '[已隐藏]'
                                   for k, v in item.items()}
                elif any(word in key.lower() for word in ('token', 'secret', 'password', 'authorization', 'api_key', 'headers')):
                    result[key] = '[已隐藏]'
                else:
                    result[key] = redact(item)
            return result
        if isinstance(value, list):
            return [redact(item) for item in value]
        return value
    selected = redact(entry.unwrap() if hasattr(entry, 'unwrap') else entry)
    return tomlkit.dumps({'mcp_servers': {name: selected}})


@dataclass(frozen=True)
class Preview:
    path: Path
    action: str
    before: bytes | None = field(repr=False)
    after: bytes = field(repr=False)
    diff: str
    before_text: str
    after_text: str

    @property
    def changed(self):
        return (self.before or b'') != self.after


class CodexConfig:
    def __init__(self, path=None):
        self.path = Path(path).resolve() if path is not None else config_path()

    def status(self):
        raw = _read(self.path)
        document = _parse(raw)
        entry = document.get('mcp_servers', {}).get(SERVER)
        if entry is None:
            return '尚未添加 EXIAOR EDA MCP' + (' · 确认后创建配置文件' if raw is None else '')
        if not _ours(entry):
            return '同名条目属于其他程序，已阻止覆盖或删除'
        return '已配置 EXIAOR EDA MCP' + (' · 当前已禁用' if entry.get('enabled') is False else '')

    def preview(self, action, settings):
        if action not in {'add', 'remove'}:
            raise ValueError('不支持的 MCP 配置操作')
        original = _read(self.path)
        document = _parse(original)
        servers = document.get('mcp_servers', {})
        existing = servers.get(SERVER)
        if existing is not None and not _ours(existing):
            raise ValueError('exiaor-eda-mcp 已被其他程序使用；不会覆盖或删除该条目。')
        previous = _previous_entry(servers) if action == 'add' else None
        if previous is not None:
            if existing is not None:
                raise ValueError('同时存在新旧 MCP 服务，请先核对两项配置。')
            old_text = _visible(previous, 'otool_eda')
            existing = servers.pop('otool_eda')
            env = existing.get('env', {})
            for key in ('OTOOL_DATA_DIR', 'OTOOL_PORT'):
                env.pop(key, None)
            servers[SERVER] = existing
        else:
            old_text = _visible(existing)
        if action == 'add':
            desired = launch_config(settings)
            if 'mcp_servers' not in document:
                document['mcp_servers'] = tomlkit.table()
            servers = document['mcp_servers']
            if existing is None:
                servers[SERVER] = desired
            else:
                for key in ('command', 'args', 'cwd'):
                    existing[key] = desired[key]
                existing.setdefault('enabled', True)
                for key in ('startup_timeout_sec', 'tool_timeout_sec'):
                    existing.setdefault(key, desired[key])
                if 'env' not in existing:
                    existing['env'] = tomlkit.table()
                for key, value in desired['env'].items():
                    existing['env'][key] = value
            new_text = _visible(servers[SERVER])
        else:
            if existing is not None:
                del servers[SERVER]
            new_text = ''
        rendered = tomlkit.dumps(document)
        # Match the original line ending and optional BOM.
        if original and b'\r\n' in original:
            rendered = rendered.replace('\r\n', '\n').replace('\n', '\r\n')
        result = rendered.encode('utf-8')
        if original and original.startswith(b'\xef\xbb\xbf'):
            result = b'\xef\xbb\xbf' + result
        if action == 'remove' and existing is None:
            result = original or b''
        diff = ''.join(difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True),
                                           fromfile='当前 EXIAOR EDA 条目', tofile='确认后的 EXIAOR EDA 条目'))
        return Preview(self.path, action, original, result, diff or '配置已符合要求，没有需要写入的变更。', old_text, new_text)

    def apply(self, preview):
        """Called only by the page's explicit confirmation button."""
        if preview.path != self.path or not preview.changed:
            raise ValueError('请先生成有效的变更预览。')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path) + '.exiaor-eda-mcp.lock')
        if not lock.tryLock(0):
            raise RuntimeError('另一个工作台正在修改配置，请稍后重新预览。')
        temporary = self.path.with_name(f'.config.exiaor-eda-mcp-{uuid4().hex}.tmp')
        backup = None
        try:
            if _read(self.path) != preview.before:
                raise ValueError('配置文件在预览后发生了变化。请重新预览，再确认。')
            _parse(preview.after)
            if preview.before is not None:
                backup_dir = self.path.parent / 'exiaor-eda-mcp-backups'
                backup_dir.mkdir(mode=0o700, exist_ok=True)
                stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
                backup = backup_dir / f'config-{stamp}-{uuid4().hex[:8]}.toml'
                with backup.open('xb') as stream:
                    stream.write(preview.before)
                shutil.copystat(self.path, backup)
            with temporary.open('xb') as stream:
                stream.write(preview.after)
                stream.flush()
                os.fsync(stream.fileno())
            if preview.before is not None:
                shutil.copystat(self.path, temporary)
            if _read(self.path) != preview.before:
                raise ValueError('配置文件在写入前发生了变化。请重新预览，再确认。')
            if preview.before is None:
                # Never overwrite a file that another program just created.
                if os.name == 'nt':
                    os.rename(temporary, self.path)
                else:
                    os.link(temporary, self.path)
                    temporary.unlink()
            else:
                os.replace(temporary, self.path)
            if _read(self.path) != preview.after:
                raise RuntimeError('配置已写入，但随后又被其他程序修改，请重新检测。')
            return backup
        finally:
            temporary.unlink(missing_ok=True)
            lock.unlock()

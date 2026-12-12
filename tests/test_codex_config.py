from dataclasses import replace
from pathlib import Path
import os
import sys
import tomllib

import pytest
from PySide6.QtCore import QLockFile

from exiaor_eda_mcp.codex_config import CodexConfig, config_path, launch_config
from exiaor_eda_mcp.config import Settings


@pytest.fixture
def case(tmp_path):
    return CodexConfig(tmp_path / 'codex/config.toml'), Settings(tmp_path / '数据目录', 18768, 'DO-NOT-EXPOSE')


def test_preview_add_remove_never_writes_and_apply_backs_up(case):
    manager, settings = case
    preview = manager.preview('add', settings)
    assert not manager.path.parent.exists()
    assert settings.token not in preview.diff
    assert preview.changed
    assert manager.apply(preview) is None
    original = manager.path.read_bytes()
    parsed = tomllib.loads(original.decode())
    entry = parsed['mcp_servers']['otool_eda']
    assert entry['env']['OTOOL_PORT'] == '18768'
    assert entry['args'][-1] == 'serve'
    assert not manager.preview('add', settings).changed
    removal = manager.preview('remove', settings)
    assert manager.path.read_bytes() == original
    backup = manager.apply(removal)
    assert backup.read_bytes() == original
    assert 'otool_eda' not in tomllib.loads(manager.path.read_text()).get('mcp_servers', {})
    assert not manager.preview('remove', settings).changed


def test_other_settings_comments_crlf_bom_and_custom_options_preserved(case):
    manager, settings = case
    manager.path.parent.mkdir()
    base = b'\xef\xbb\xbf# user comment\r\nmodel = "test"\r\n\r\n[mcp_servers.other]\r\ncommand = "untouched" # important\r\n'
    manager.path.write_bytes(base)
    manager.apply(manager.preview('add', settings))
    assert manager.path.read_bytes().startswith(base)
    text = manager.path.read_bytes().decode('utf-8-sig')
    text += '\r\n[mcp_servers.otool_eda.tools.read]\r\napproval_mode = "prompt"\r\n'
    manager.path.write_bytes(b'\xef\xbb\xbf' + text.encode())
    plan = manager.preview('add', replace(settings, port=18769))
    manager.apply(plan)
    result = manager.path.read_bytes()
    assert result.startswith(base)
    assert b'\n' not in result.replace(b'\r\n', b'')
    assert tomllib.loads(result.decode('utf-8-sig'))['mcp_servers']['otool_eda']['tools']['read']['approval_mode'] == 'prompt'
    removal = manager.preview('remove', settings)
    assert 'approval_mode' in removal.diff
    manager.apply(removal)
    assert manager.path.read_bytes().startswith(base)


def test_stale_preview_refuses_without_overwriting(case):
    manager, settings = case
    plan = manager.preview('add', settings)
    manager.path.parent.mkdir()
    manager.path.write_text('model="concurrent"', encoding='utf-8')
    with pytest.raises(ValueError, match='预览后发生'):
        manager.apply(plan)
    assert manager.path.read_text() == 'model="concurrent"'
    assert not (manager.path.parent / 'otool-backups').exists()


def test_invalid_toml_and_foreign_name_collision_are_untouched(case):
    manager, settings = case
    manager.path.parent.mkdir()
    for content in ('{invalid', '[mcp_servers.otool_eda]\ncommand="another-tool"\n'):
        manager.path.write_text(content)
        for action in ('add', 'remove'):
            with pytest.raises(ValueError):
                manager.preview(action, settings)
        assert manager.path.read_text() == content


def test_write_failure_preserves_original_and_cleans_temp(case, monkeypatch):
    manager, settings = case
    manager.path.parent.mkdir()
    manager.path.write_text('model="keep"')
    plan = manager.preview('add', settings)
    def fail(*args):
        raise PermissionError('read only')
    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(PermissionError):
        manager.apply(plan)
    assert manager.path.read_text() == 'model="keep"'
    assert not list(manager.path.parent.glob('*.tmp'))
    assert list((manager.path.parent / 'otool-backups').glob('*.toml'))[0].read_text() == 'model="keep"'


def test_other_workbench_lock_refuses_write(case):
    manager, settings = case
    plan = manager.preview('add', settings)
    manager.path.parent.mkdir()
    lock = QLockFile(str(manager.path) + '.otool.lock')
    assert lock.tryLock(0)
    try:
        with pytest.raises(RuntimeError, match='另一个工作台'):
            manager.apply(plan)
        assert not manager.path.exists()
    finally:
        lock.unlock()


def test_custom_codex_home_and_frozen_cli(case, monkeypatch, tmp_path):
    _, settings = case
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'custom codex'))
    assert config_path() == tmp_path / 'custom codex/config.toml'
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'OTool-EDA.exe'))
    with pytest.raises(ValueError, match='启动程序'):
        launch_config(settings)
    (tmp_path / 'OTool-EDA-CLI.exe').touch()
    desired = launch_config(settings)
    assert desired['command'] == str(tmp_path / 'OTool-EDA-CLI.exe')
    assert desired['args'] == ['serve']


def test_preview_redacts_credentials_and_preserves_them_when_updating(case):
    manager, settings = case
    manager.apply(manager.preview('add', settings))
    with manager.path.open('a', encoding='utf-8') as stream:
        stream.write('\nPRIVATE_API_KEY="user-secret"\n')
    update = manager.preview('add', replace(settings, port=19000))
    assert 'user-secret' not in update.diff + update.before_text + update.after_text
    manager.apply(update)
    assert tomllib.loads(manager.path.read_text(encoding='utf-8'))['mcp_servers']['otool_eda']['env']['PRIVATE_API_KEY'] == 'user-secret'
    removal = manager.preview('remove', settings)
    assert 'user-secret' not in removal.diff
    assert '[已隐藏]' in removal.diff

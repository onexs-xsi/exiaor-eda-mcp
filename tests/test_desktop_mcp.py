import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import tomlkit

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.desktop_mcp import FORMAT_ITEMS, McpConfigPage


@pytest.fixture
def mcp_page(tmp_path, qapp):
    state = {'settings': Settings(tmp_path / 'profile', 18767, 'super-secret-token-never-show')}
    page = McpConfigPage(lambda: state['settings'])
    page.show()
    yield page, state, tmp_path
    page.close()
    qapp.processEvents()


def test_mcp_page_is_read_only_generic_and_covers_claude_google_chatgpt(mcp_page, monkeypatch):
    page, state, tmp_path = mcp_page
    codex_home = tmp_path / 'codex_home'
    monkeypatch.setenv('CODEX_HOME', str(codex_home))
    page.refresh_info()

    assert not codex_home.exists()
    assert not hasattr(page, 'confirm_button')
    assert not hasattr(page, 'add_button')
    assert not hasattr(page, 'remove_button')

    assert [page.format_combo.itemData(i) for i in range(page.format_combo.count())] == [
        'json', 'claude', 'google', 'chatgpt', 'cli',
    ]
    assert page.format_combo.count() == len(FORMAT_ITEMS)

    data_dir = str((tmp_path / 'profile').resolve())
    assert page.fields['server'].text() == 'exiaor-eda-mcp'
    assert page.fields['transport'].text() == 'stdio'
    assert page.fields['port'].text() == '18767'
    assert page.fields['data_dir'].text() == data_dir
    assert all(field.isReadOnly() for field in page.fields.values())

    # 1. Generic JSON snippet (mcpServers with cwd)
    json_text = page.snippet_text.toPlainText()
    parsed = json.loads(json_text)
    entry = parsed['mcpServers']['exiaor-eda-mcp']
    assert 'cwd' in entry
    assert entry['env'] == {'EXIAOR_EDA_MCP_DATA_DIR': data_dir, 'EXIAOR_EDA_MCP_PORT': '18767'}
    assert 'super-secret-token-never-show' not in json_text

    # 2. Claude Desktop / Claude Code JSON (omits unsupported cwd for Desktop compatibility)
    page.format_combo.setCurrentIndex(page.format_combo.findData('claude'))
    claude_text = page.snippet_text.toPlainText()
    claude_entry = json.loads(claude_text)['mcpServers']['exiaor-eda-mcp']
    assert 'cwd' not in claude_entry
    assert claude_entry['env'] == {'EXIAOR_EDA_MCP_DATA_DIR': data_dir, 'EXIAOR_EDA_MCP_PORT': '18767'}
    assert 'claude_desktop_config.json' in page.format_hint.text()
    assert '.mcp.json' in page.format_hint.text()
    assert 'super-secret-token-never-show' not in claude_text

    # 3. Google Antigravity / Gemini CLI JSON (includes cwd and millisecond timeout)
    page.format_combo.setCurrentIndex(page.format_combo.findData('google'))
    google_text = page.snippet_text.toPlainText()
    google_entry = json.loads(google_text)['mcpServers']['exiaor-eda-mcp']
    assert 'cwd' in google_entry
    assert google_entry['timeout'] == 120000
    assert google_entry['env'] == {'EXIAOR_EDA_MCP_DATA_DIR': data_dir, 'EXIAOR_EDA_MCP_PORT': '18767'}
    assert 'mcp_config.json' in page.format_hint.text()
    assert 'settings.json' in page.format_hint.text()
    assert 'super-secret-token-never-show' not in google_text

    # 4. ChatGPT Desktop / OpenAI Codex TOML
    page.format_combo.setCurrentIndex(page.format_combo.findData('chatgpt'))
    toml_text = page.snippet_text.toPlainText()
    toml_doc = tomlkit.parse(toml_text)
    toml_entry = toml_doc['mcp_servers']['exiaor-eda-mcp']
    assert toml_entry['env']['EXIAOR_EDA_MCP_PORT'] == '18767'
    assert toml_entry['startup_timeout_sec'] == 30
    assert toml_entry['tool_timeout_sec'] == 120
    assert 'config.toml' in page.format_hint.text()
    assert '网页端' in page.format_hint.text()
    assert 'super-secret-token-never-show' not in toml_text

    # 5. CLI snippet contains ready-to-run commands for Claude, Gemini, Codex, and generic stdio
    page.format_combo.setCurrentIndex(page.format_combo.findData('cli'))
    cli_text = page.snippet_text.toPlainText()
    assert 'claude mcp add' in cli_text
    assert '--transport stdio exiaor-eda-mcp --' in cli_text
    assert 'gemini mcp add exiaor-eda-mcp' in cli_text
    assert 'codex mcp add exiaor-eda-mcp' in cli_text
    assert 'EXIAOR_EDA_MCP_PORT=18767' in cli_text
    assert 'serve' in cli_text
    assert 'super-secret-token-never-show' not in cli_text
    assert not codex_home.exists()


def test_mcp_page_copy_actions_and_dynamic_profile_refresh(mcp_page, qapp):
    page, state, tmp_path = mcp_page
    page.copy_buttons['port'].click()
    assert qapp.clipboard().text() == '18767'
    assert 'EXIAOR_EDA_MCP_PORT' in page.feedback.text()

    page.format_combo.setCurrentIndex(page.format_combo.findData('google'))
    page.copy_snippet_button.click()
    copied = json.loads(qapp.clipboard().text())['mcpServers']['exiaor-eda-mcp']
    assert copied['env']['EXIAOR_EDA_MCP_PORT'] == '18767'
    assert copied['timeout'] == 120000

    page.copy_summary_button.click()
    summary = qapp.clipboard().text()
    assert '服务名称: exiaor-eda-mcp' in summary
    assert '传输协议: stdio' in summary
    assert 'super-secret-token-never-show' not in summary

    # Dynamic port / profile update refreshes fields & keeps chosen snippet format
    page.format_combo.setCurrentIndex(page.format_combo.findData('chatgpt'))
    spaced_dir = tmp_path / 'profile with spaces'
    state['settings'] = Settings(spaced_dir, 19999, 'another-secret')
    page.refresh_info()
    assert page.fields['port'].text() == '19999'
    assert page.fields['data_dir'].text() == str(spaced_dir.resolve())
    assert page.format_combo.currentData() == 'chatgpt'
    assert '19999' in page.snippet_text.toPlainText()
    assert 'another-secret' not in page.snippet_text.toPlainText()

    # Paths with spaces are safely quoted in CLI commands
    page.format_combo.setCurrentIndex(page.format_combo.findData('cli'))
    cli_text = page.snippet_text.toPlainText()
    assert f'"EXIAOR_EDA_MCP_DATA_DIR={spaced_dir.resolve()}"' in cli_text


def test_mcp_page_handles_missing_launch_executable_gracefully(tmp_path, qapp):
    def broken(_settings):
        raise ValueError('未找到 MCP 启动程序')

    page = McpConfigPage(lambda: Settings(tmp_path, 18767, 'secret'), launch_provider=broken)
    try:
        assert not page.copy_snippet_button.isEnabled()
        assert not page.copy_summary_button.isEnabled()
        assert all(not btn.isEnabled() for btn in page.copy_buttons.values())
        assert '未找到 MCP 启动程序' in page.feedback.text()
    finally:
        page.close()
        qapp.processEvents()


@pytest.mark.parametrize('fmt,title', FORMAT_ITEMS)
def test_copy_for_agent_uses_only_selected_preview_and_tracks_changes(mcp_page, qapp, fmt, title):
    page, state, tmp_path = mcp_page
    page.format_combo.setCurrentIndex(page.format_combo.findData(fmt))
    assert page.agent_text.isReadOnly()
    for folder, port in [('profile', 18767), ('带 空格', 20177)]:
        state['settings'] = Settings(tmp_path / folder, port, 'do-not-send')
        page.refresh_info()
        page.copy_agent_button.click()
        text = qapp.clipboard().text()
        assert text == page.agent_text.toPlainText()
        assert text.endswith(page.snippet_text.toPlainText())
        assert all(value in text for value in (title, folder, str(port), 'exiaor-eda-mcp', '备份', 'eda_sessions'))
        assert 'do-not-send' not in text and 'super-secret-token' not in text
        if fmt == 'cli':
            assert '只选对应的一种' in text
        page.copy_snippet_button.click()
        assert qapp.clipboard().text() == page.snippet_text.toPlainText()
    page.launch_provider = lambda _: (_ for _ in ()).throw(ValueError('unavailable'))
    page.refresh_info()
    assert not page.copy_agent_button.isEnabled() and not page.agent_text.toPlainText()
    page.format_combo.setCurrentIndex((page.format_combo.currentIndex() + 1) % len(FORMAT_ITEMS))
    assert not page.agent_text.toPlainText()

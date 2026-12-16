"""Public product identity is independent of installed profile and transport IDs."""
import json
from pathlib import Path
import re

from exiaor_eda_mcp import BRAND, MCP_TITLE, WORKBENCH_CAPTION, WORKBENCH_TITLE
from exiaor_eda_mcp.codex_config import SERVER
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server

ROOT = Path(__file__).resolve().parents[1]


def test_cli_adapter_and_workbench_product_identity():
    ext = ROOT / 'extension'
    package = json.loads((ext / 'package.json').read_bytes())
    assert package['private'] is True
    assert package['scripts']['build'] == 'node build.mjs'
    assert BRAND == 'EXIAOR'
    assert WORKBENCH_TITLE == 'EXIAOR EDA 工作台'
    assert WORKBENCH_CAPTION == f'{WORKBENCH_TITLE} · by onexs'
    entry = (ext / 'src/cli-host.ts').read_text('utf-8')
    assert 'dispatchAction(context, request)' in entry
    assert not any(term in entry for term in ('sys_WebSocket', 'sys_Storage', 'headerMenus'))


def test_mcp_presents_correct_name_and_keeps_existing_client_key(tmp_path):
    server = create_server(Settings(tmp_path, 18767, 'test-only'))
    assert server.title == MCP_TITLE == 'EXIAOR EDA MCP'
    assert server.name == 'exiaor-eda-mcp'
    assert SERVER == 'otool_eda'


def test_no_previous_product_labels_in_desktop_or_host_sources():
    # Use a narrow list of persisted names, never a blanket exemption for a UI module.
    package = ROOT / 'src/exiaor_eda_mcp'
    sources = [*package.glob('desktop*.py'), *package.glob('workbench*.py'),
               *package.glob('*dialog*.py'), package / 'codex_config.py',
               package / 'update_center.py', package / 'usage_choice.py',
               ROOT / 'scripts/build_desktop.py', *(ROOT / 'extension/src').rglob('*.ts')]
    exceptions = {'desktop_board_studio.py': ["QSettings('OTool','BoardLabWorkspace')"],
                  'library-ops.ts': ['OTool Origin', 'OTool Plan', 'OTool plan ']}
    for source in sources:
        text = source.read_text('utf-8')
        for persisted in exceptions.get(source.name, []):
            text = text.replace(persisted, '')
        text = re.sub(r'OTool-EDA(?:-CLI)?(?:\.exe)?|OToolEDA', '', text)
        assert 'OTool' not in text, source.name

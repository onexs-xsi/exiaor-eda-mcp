"""Public product identity is independent of installed profile and transport IDs."""
import json
from pathlib import Path
import re

from exiaor_eda_mcp import BRAND, LINK_TITLE, MCP_TITLE, WORKBENCH_TITLE
from exiaor_eda_mcp.codex_config import SERVER
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.shell_updates import UUID

ROOT = Path(__file__).resolve().parents[1]


def test_host_menus_and_pairing_use_product_name_without_changing_identity():
    ext = ROOT / 'extension'
    manifest = json.loads((ext / 'extension.json').read_bytes())
    assert manifest['name'] == 'otool-eda-link' and manifest['uuid'] == UUID
    assert manifest['publisher'] == BRAND == 'EXIAOR'
    assert manifest['displayName'] == LINK_TITLE == 'EXIAOR EDA Link'
    runtime = (ext / 'src/index.ts').read_text('utf-8')
    assert "const LINK_CAPTION = 'EXIAOR EDA Link · by onexs'" in runtime
    assert 'LINK_CAPTION' in runtime.split('export function status(): void {')[1].split('export async')[0]
    menus = manifest['headerMenus']
    assert set(menus) >= {'home', 'sch', 'pcb'}
    for entries in menus.values():
        assert entries[0]['title'] == BRAND
        assert entries[0]['id'] == 'otool'
    page = (ext / 'iframe/settings.html').read_text('utf-8')
    assert WORKBENCH_TITLE in page and LINK_TITLE in page
    assert '开启配对并复制' in page and 'OTool' not in page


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
                  'bootstrap.ts': ['OToolRuntime'],
                  'library-ops.ts': ['OTool Origin', 'OTool Plan', 'OTool plan ']}
    for source in sources:
        text = source.read_text('utf-8')
        for persisted in exceptions.get(source.name, []):
            text = text.replace(persisted, '')
        text = re.sub(r'OTool-EDA(?:-CLI)?(?:\.exe)?|OToolEDA', '', text)
        assert 'OTool' not in text, source.name

"""Keep public product identity, distribution and transport names synchronized."""
import json
from pathlib import Path

from exiaor_eda_mcp import BRAND, MCP_TITLE, WORKBENCH_CAPTION, WORKBENCH_TITLE
from exiaor_eda_mcp.codex_config import SERVER
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server

ROOT = Path(__file__).resolve().parents[1]


def test_cli_adapter_and_workbench_product_identity():
    ext = ROOT / 'extension'
    package = json.loads((ext / 'package.json').read_bytes())
    lock = json.loads((ext / 'package-lock.json').read_bytes())
    assert package['name'] == lock['name'] == lock['packages']['']['name'] == SERVER
    assert package['private'] is True
    assert package['scripts']['build'] == 'node build.mjs'
    assert BRAND == 'EXIAOR'
    assert WORKBENCH_TITLE == 'EXIAOR EDA 工作台'
    assert WORKBENCH_CAPTION == f'{WORKBENCH_TITLE} · by onexs'
    entry = (ext / 'src/cli-host.ts').read_text('utf-8')
    assert 'dispatchAction(context, request)' in entry
    assert not any(term in entry for term in ('sys_WebSocket', 'sys_Storage', 'headerMenus'))


def test_mcp_presents_correct_name_and_matches_client_key(tmp_path):
    server = create_server(Settings(tmp_path, 18767, 'test-only'))
    assert server.title == MCP_TITLE == 'EXIAOR EDA MCP'
    assert server.name == 'exiaor-eda-mcp'
    assert SERVER == server.name


def test_no_previous_product_labels_in_desktop_or_host_sources():
    package = ROOT / 'src/exiaor_eda_mcp'
    sources = [*package.glob('desktop*.py'), *package.glob('workbench*.py'),
               *package.glob('*dialog*.py'), package / 'codex_config.py',
               package / 'update_center.py', package / 'usage_choice.py',
               ROOT / 'scripts/build_desktop.py', *(ROOT / 'extension/src').rglob('*.ts')]
    for source in sources:
        text = source.read_text('utf-8').casefold()
        if source.name == 'codex_config.py':
            for legacy in ('otool_eda', 'otool-eda-cli.exe', 'otool_data_dir', 'otool_port'):
                text = text.replace("'" + legacy + "'", '')
        if source.name == 'library-ops.ts':
            text = text.replace("const owners = ['exiaor-eda-mcp', 'otool'];", '')
        assert 'otool' not in text, source.name

"""Phase 4 decoupling contracts for the official CLI adapter."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / 'extension'
RUNTIME_DIR = EXT / 'src' / 'runtime'
EXPECTED_MODULES = (
    'context.ts',
    'command-context.ts',
    'documents.ts',
    'schematic-mutations.ts',
    'pcb-artwork.ts',
    'library-ops.ts',
    'action-router.ts',
    'selection.ts',
)


def test_cli_entry_is_slim_and_delegates_to_runtime_modules():
    index_path = EXT / 'src' / 'cli-host.ts'
    text = index_path.read_text(encoding='utf-8')
    lines = text.splitlines()
    assert len(lines) <= 180, f'extension/src/cli-host.ts grew too large: {len(lines)} lines'
    assert "from './runtime/context'" in text
    assert "from './runtime/action-router'" in text
    assert 'dispatchAction(context, request)' in text
    assert 'const readOnly = isReadOnlyRequest(request)' in text
    assert 'createCommandContext(state, p, project, version, readOnly)' in text
    assert 'createNativeInvoker(context)' in (RUNTIME_DIR / 'command-context.ts').read_text('utf-8')
    assert 'SUPPORTED_ACTIONS.includes(request.action)' in text
    assert 'sys_WebSocket' not in text

    forbidden_inline_defs = (
        'function libraryOperation',
        'function preservingPcbLocalGraphicSource',
        'function preservingComponentPatch',
        'function verifiedWirePatch',
        'function scopedComponentReplacement',
        'function listDocuments',
        'function activateDocument',
        'function closeDocument',
        'function addLocalNpth',
        'function clearCompletedProgress',
        'function snapshot(',
        'function readBatch(',
    )
    for snippet in forbidden_inline_defs:
        assert snippet not in text, f'Domain adapter leaked back into src/cli-host.ts: {snippet}'


def test_runtime_domain_modules_and_declarative_action_router_exist():
    for name in EXPECTED_MODULES:
        path = RUNTIME_DIR / name
        assert path.is_file(), f'Missing extracted runtime module: {path}'
        assert path.stat().st_size > 1000

    router_text = (RUNTIME_DIR / 'action-router.ts').read_text(encoding='utf-8')
    for symbol in (
        'createNativeInvoker',
        'DIRECT_ACTIONS',
        'PROGRESS_PRECHECK_ACTIONS',
        'DOCUMENT_SCOPED_ACTIONS',
        'SUPPORTED_ACTIONS',
        'isReadOnlyRequest',
        'dispatchAction',
    ):
        assert symbol in router_text, f'action-router.ts missing {symbol}'


@pytest.mark.parametrize('entry', ['test-build.mjs', 'test-cli-host.mjs'])
def test_compiled_cli_adapter_in_node(entry):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable in PATH')
    proc = subprocess.run([node, entry], cwd=EXT, capture_output=True, text=True,
                          encoding='utf-8', check=False, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert ' OK:' in proc.stdout

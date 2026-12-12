"""Phase 4 decoupling contracts for the EDA TypeScript extension runtime."""
from __future__ import annotations

import hashlib
import json
from exiaor_eda_mcp import __version__
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / 'extension'
RUNTIME_DIR = EXT / 'src' / 'runtime'
EXPECTED_MODULES = (
    'context.ts',
    'documents.ts',
    'schematic-mutations.ts',
    'pcb-artwork.ts',
    'library-ops.ts',
    'action-router.ts',
)


def test_extension_index_is_slim_and_delegates_to_runtime_modules():
    index_path = EXT / 'src' / 'index.ts'
    text = index_path.read_text(encoding='utf-8')
    lines = text.splitlines()
    assert len(lines) <= 620, f'extension/src/index.ts grew too large: {len(lines)} lines'
    assert "from './runtime/context'" in text
    assert "from './runtime/action-router'" in text
    assert 'dispatchAction(runtimeContext, request)' in text
    assert 'createNativeInvoker(runtimeContext)' in text
    assert 'isReadOnlyRequest(message)' in text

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
        assert snippet not in text, f'Domain adapter leaked back into src/index.ts: {snippet}'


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


def test_release_manifest_preserves_compatible_shell_and_matches_runtime_bundle():
    release = json.loads((EXT / 'release.json').read_text(encoding='utf-8'))
    latest = json.loads((ROOT / 'dist' / __version__ / 'updates' / 'latest.json').read_text(encoding='utf-8'))

    # The shared EXIAOR logo is a static resource loaded only on full installation.
    import zipfile
    assert release['min_shell_version'] == '0.3.12'
    with zipfile.ZipFile(ROOT / 'dist' / __version__ / f'otool-eda-link-{__version__}.eext') as package:
        config = json.loads(package.read('extension.json'))
        assert config['images']['logo'] == './images/logo.png'
        assert package.read('images/logo.png') == (ROOT / 'src/exiaor_eda_mcp/data/exiaor.png').read_bytes()
    assert latest['version'] == release['version']
    assert latest['sha256'] == release['sha256']
    assert latest['bytes'] == release['bytes']
    assert latest['min_shell_version'] == release['min_shell_version']

    bundle_path = ROOT / 'dist' / __version__ / 'updates' / latest['filename']
    assert bundle_path.is_file(), f'Missing compiled runtime bundle: {bundle_path}'
    raw = bundle_path.read_bytes()
    assert len(raw) == release['bytes']
    assert hashlib.sha256(raw).hexdigest() == release['sha256']


def test_compiled_runtime_bundle_smoke_executes_in_node():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable in PATH')

    latest = json.loads((ROOT / 'dist' / __version__ / 'updates' / 'latest.json').read_text(encoding='utf-8'))
    bundle_path = ROOT / 'dist' / __version__ / 'updates' / latest['filename']

    script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const [bundlePath, expectedVersion] = process.argv.slice(1);
const code = fs.readFileSync(bundlePath, 'utf8');
const sent = [];
let receiver = null;

const eda = {
  sys_Storage: {
    getExtensionUserConfig() { return { url: 'ws://127.0.0.1:18767/extension', token: 'smoke-token' }; },
    async setExtensionUserConfig() { return true; },
  },
  sys_Timer: {
    setTimeoutTimer() { return true; },
    clearTimeoutTimer() {},
    setIntervalTimer() { return true; },
    clearIntervalTimer() {},
  },
  sys_WebSocket: {
    register(_id, _url, onMessage, onOpen) { receiver = onMessage; onOpen?.(); },
    send(_id, raw) { sent.push(JSON.parse(raw)); return true; },
    close() {},
  },
  sys_Environment: {
    getEditorCurrentVersion() { return '4.1.126'; },
  },
  dmt_SelectControl: {
    async getCurrentDocumentInfo() {
      return { uuid: 'doc-1', tabId: 'doc-1@proj-1', documentType: 1, parentProjectUuid: 'proj-1' };
    },
  },
  dmt_Project: {
    async getCurrentProjectInfo() {
      return { uuid: 'proj-1', friendlyName: 'Smoke Project', data: [] };
    },
  },
  dmt_EditorControl: {
    async getSplitScreenTree() {
      return { id: 'split-1', tabs: [{ tabId: 'doc-1@proj-1', title: 'Sheet1', documentType: 1, uuid: 'doc-1', parentProjectUuid: 'proj-1', isUnSaved: false }] };
    },
  },
  sch_PrimitiveComponent: {
    async getAll() { const items = [{ id: 'c1' }]; return items; },
    async getPlaceholder() { return []; },
  },
};

const sandbox = { eda };
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

const rt = sandbox.OToolRuntime;
assert.ok(rt, 'OToolRuntime global exported');
assert.equal(rt.VERSION, expectedVersion);
for (const fn of ['setBridge', 'idle', 'activate', 'deactivate', 'prepareUninstall', 'configure', 'status', 'selfCheck']) {
  assert.equal(typeof rt[fn], 'function', `Missing export ${fn}`);
}

(async () => {
  rt.activate();
  for (let i = 0; i < 10; i++) await Promise.resolve();
  assert.equal(typeof receiver, 'function');
  await receiver({ data: JSON.stringify({ type: 'welcome', authorized:true }) });

  await receiver({ data: JSON.stringify({
    type: 'execute', id: 'req-cap', action: 'api.capabilities',
    parameters: { paths: ['sch_PrimitiveComponent.getAll', 'sch_PrimitiveComponent.getPlaceholder', 'sch_PrimitiveComponent.nonexistent'] },
  }) });
  const capRes = sent.find(m => m.type === 'result' && m.id === 'req-cap');
  assert.equal(capRes?.ok, true);
  assert.equal(capRes.result.runtime_version, expectedVersion);
  assert.equal(capRes.result.methods[0].available, true);
  assert.equal(capRes.result.methods[1].available, false);
  assert.equal(capRes.result.methods[1].implementation, 'placeholder');
  assert.equal(capRes.result.methods[2].available, false);

  await receiver({ data: JSON.stringify({
    type: 'execute', id: 'req-docs', action: 'documents.list',
    parameters: { include_projects: false },
  }) });
  const docsRes = sent.find(m => m.type === 'result' && m.id === 'req-docs');
  assert.equal(docsRes?.ok, true);
  assert.equal(docsRes.result.current.id, 'doc-1');
  assert.equal(docsRes.result.tabs.length, 1);

  await receiver({ data: JSON.stringify({
    type: 'execute', id: 'req-unknown', action: 'unknown.phase4.action',
    parameters: { document_id: 'doc-1' },
  }) });
  const unknownRes = sent.find(m => m.type === 'result' && m.id === 'req-unknown');
  assert.equal(unknownRes?.ok, false);
  assert.match(unknownRes.error, /Unknown EXIAOR action/);

  assert.equal(rt.idle(), true);
  rt.deactivate();
  console.log('PHASE4_RUNTIME_SMOKE_OK');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node, '-e', script, str(bundle_path), latest['version']],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, f'Node runtime smoke failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
    assert 'PHASE4_RUNTIME_SMOKE_OK' in proc.stdout

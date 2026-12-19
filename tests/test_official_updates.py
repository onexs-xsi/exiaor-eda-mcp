import base64
import json
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from exiaor_eda_mcp import github_updates as updates
from exiaor_eda_mcp import usage_reporting as usage
from exiaor_eda_mcp.board_lab.runtime import active_runtime


@pytest.fixture
def signed(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(updates, 'PUBLIC_KEY', key.public_key().public_bytes_raw())
    payload = dict(schema=1, repository=updates.REPOSITORY, version='1.0.0', min_shell_version='0.2.53',
                   runtime_sha256='1'*64, bundle_sha256='2'*64, assets={
                       kind: dict(name=name, sha256='3'*64, bytes=10)
                       for kind, name in updates.asset_names('1.0.0', schema=1).items()})

    def sign(value):
        signature = base64.b64encode(key.sign(updates.canonical(value))).decode()
        return json.dumps(dict(payload=value, signature=signature)).encode()
    return payload, sign


def test_manifest_and_release_binding(signed):
    payload, sign = signed
    data = sign(payload)
    assert updates.verify_manifest(data, 'v1.0.0') == payload
    for invalid in [data.replace(b'1.0.0', b'1.0.1'), sign(dict(payload, repository='fork/project')),
                    sign(dict(payload, min_shell_version='1.0.1')), b'{}']:
        with pytest.raises(ValueError):
            updates.verify_manifest(invalid, 'v1.0.0')
    with pytest.raises(ValueError):
        updates.verify_manifest(data, 'v1.0.1')


def test_failed_download_and_tampered_installation(signed, tmp_path, monkeypatch):
    payload, sign = signed
    folder = tmp_path / 'exiaor-eda-mcp'
    folder.mkdir()
    exe = folder / 'app.exe'
    exe.write_bytes(b'good')
    payload['bundle_sha256'] = updates.tree_digest(folder)
    (tmp_path / updates.MANIFEST).write_bytes(sign(payload))
    updates.verify_tree(folder, '1.0.0')
    exe.write_bytes(b'bad')
    with pytest.raises(ValueError):
        updates.verify_tree(folder, '1.0.0')
    monkeypatch.setattr(updates, '_api', lambda endpoint, dst, **kw: dst.write_bytes(b'bad'))
    with pytest.raises(ValueError):
        updates.download(payload, {'windows':'fixture'}, 'windows', tmp_path)


@pytest.mark.parametrize('path', ['../escape', 'exiaor-eda-mcp/../escape', 'exiaor-eda-mcp/C:/app.exe', 'exiaor-eda-mcp/CON'])
def test_reject_invalid_archives_before_extraction(path, tmp_path):
    archive = tmp_path / 'bad.zip'
    with zipfile.ZipFile(archive, 'w') as stream:
        stream.writestr(path, b'bad')
    with pytest.raises(ValueError):
        updates.unpack(archive, tmp_path / 'target', {})
    assert not (tmp_path / 'target').exists()


def test_no_update_on_network_error_or_older_version(monkeypatch, signed):
    def fail():
        raise TimeoutError
    monkeypatch.setattr(updates, 'latest', fail)
    assert updates.check()['state'] == 'unavailable'
    payload, sign = signed
    monkeypatch.setattr(updates, '_latest', lambda: (payload, {}, sign(payload)))
    monkeypatch.setattr(updates, '__version__', '1.1.0')
    with pytest.raises(ValueError):
        updates.stage('1.0.0')


def test_telemetry_consent_minimization_retry_and_revocation(tmp_path, monkeypatch):
    monkeypatch.delenv('EXIAOR_TELEMETRY', raising=False)
    sent = []
    monkeypatch.setattr(usage, '_send', lambda event: sent.append(event) or len(sent) > 1)
    usage.observe(tmp_path, 'desktop')
    assert not sent and not usage.identity(tmp_path)
    usage.consent(tmp_path, True)
    ident = usage.identity(tmp_path)
    assert ident
    for version in ('0.2.1','0.2.1','0.2.1','0.3.1'):
        usage._process(tmp_path, 'plugin', version, 'active', ident)
    assert [x['kind'] for x in sent] == ['install','install','active','upgrade','active']
    assert sent[0]['event_id'] == sent[1]['event_id']
    assert sent[3]['previous'] == '0.2.1'
    assert set(sent[0]) == {'device','installation','event_id','kind','version','previous','day','schema','component','platform'}
    usage.consent(tmp_path, False)
    usage._process(tmp_path, 'plugin', '0.4.0', 'active', ident)
    assert len(sent) == 5 and not usage.identity(tmp_path) and (tmp_path / usage.CONSENT).read_text() == 'off'
    usage.consent(tmp_path, True)
    assert usage.identity(tmp_path) != ident
    monkeypatch.setenv('EXIAOR_TELEMETRY', '0')
    assert usage.identity(tmp_path)
    usage.observe(tmp_path, "desktop")
    assert len(sent) == 5


def test_experimental_environment_stays_in_root(tmp_path):
    marker = tmp_path / 'current.json'
    marker.write_text('{"release":"../bad"}')
    assert active_runtime(tmp_path) == tmp_path / 'unavailable'
    marker.write_text(json.dumps({'release':'a'*64}))
    assert active_runtime(tmp_path) == tmp_path / 'releases' / ('a'*64)


def test_update_dialog_uses_explicit_actions_and_real_versions(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QWidget
    from types import SimpleNamespace
    from exiaor_eda_mcp.update_center import UpdateCenter
    monkeypatch.delenv('EXIAOR_TELEMETRY', raising=False)
    owner = QWidget()
    owner.settings = SimpleNamespace(directory=tmp_path)
    owner.state = {'service': {'version':'0.2.1'}}
    owner._busy = set()
    owner.loaded = True
    owner._available_update = {}
    owner._github = {'available':True,'version':'1.0.0','message':'GitHub 1.0.0'}
    calls = []
    owner._submit = lambda op, args: calls.append((op,args))
    owner._check_update = lambda: None
    dialog = UpdateCenter(owner)
    dialog.result('update.status', {'editor':dict(state='ready', version='4.1.128')})
    assert not dialog.metrics.isChecked()
    assert '4.1.128' in dialog.rows['官方 CLI'].text()
    dialog.switch.click()
    dialog.inspect_cli.click()
    dialog.apply()
    assert [a for a,_ in calls] == ['backend.switch','update.status','github.download']
    owner.close()


@pytest.mark.parametrize('variant', ['ok', 'digest', 'plugin', 'missing', 'extra_asset'])
def test_cli_bundle_requires_signed_adapter_and_no_extension(signed, tmp_path, variant):
    import hashlib
    base, sign = signed
    digest = hashlib.sha256(b'editor-adapter').hexdigest()
    payload = dict(schema=2, version=base['version'], repository=base['repository'],
                   bundle_sha256=base['bundle_sha256'], cli_host_sha256=digest,
                   assets={k: base['assets'][k] for k in updates.asset_names('1.0.0')})
    if variant == 'extra_asset':
        payload['assets']['plugin'] = base['assets']['plugin']
        with pytest.raises(ValueError):
            updates.verify_manifest(sign(payload), 'v1.0.0')
        return
    verified = updates.verify_manifest(sign(payload), 'v1.0.0')
    archive = tmp_path / 'bundle.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        for exe in ('exiaor-eda-mcp.exe', 'exiaor-eda-mcp-cli.exe'):
            z.writestr('exiaor-eda-mcp/' + exe, b'fixture')
        z.writestr('exiaor-eda-mcp/desktop-release.json', json.dumps(dict(
            version='1.0.0', complete=True, handoff_protocol=1, cli_host_sha256=digest)))
        z.writestr('exiaor-eda-mcp/_internal/runtime', b'runtime')
        if variant != 'missing':
            z.writestr('exiaor-eda-mcp/_internal/exiaor_eda_mcp/data/cli-host.js',
                       b'wrong' if variant == 'digest' else b'editor-adapter')
        if variant == 'plugin':
            z.writestr('exiaor-eda-mcp/link.eext', b'obsolete')
    if variant == 'ok':
        assert updates.unpack(archive, tmp_path / 'check', verified).name == 'exiaor-eda-mcp'
    else:
        with pytest.raises(ValueError):
            updates.unpack(archive, tmp_path / 'check', verified)

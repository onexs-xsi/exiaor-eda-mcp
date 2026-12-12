import asyncio
import base64
import copy
import io
import json
import time
import zipfile

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.shell_updates import (UUID, HOST, ShellFeed, ShellUpdater, atomic_json,
                                             digest, validate_package)
from exiaor_eda_mcp.updates import RuntimeFeed


def package(number='0.1.101', **extra):
    stream = io.BytesIO()
    manifest = dict(uuid=UUID, name='otool-eda-link', version=number, entry='/dist/index.js')
    manifest.update(extra)
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('extension.json', json.dumps(manifest))
        archive.writestr('dist/index.js', f'var SHELL = "{number}"; /* shell */')
        archive.writestr('dist/settings.js', '/* settings */')
        archive.writestr('iframe/settings.html', '<p>settings</p>')
    return stream.getvalue()


def publish(folder):
    folder.mkdir(exist_ok=True)
    code = b'/* runtime publication */'
    sha = digest(code)
    runtime = dict(version='0.1.101', sha256=sha, bytes=len(code), updater_protocol=1,
                   min_shell_version='0.1.101', filename=f'runtime-{sha}.js')
    (folder / runtime['filename']).write_bytes(code)
    atomic_json(folder / 'latest.json', runtime)
    data = package()
    shell = dict(**validate_package(data), installer_protocol=1, host_version=HOST,
                 filename=f'shell-{digest(data)}.eext', runtime_sha256=sha, min_shell_version='0.1.101')
    (folder / shell['filename']).write_bytes(data)
    atomic_json(folder / 'shell.json', shell)
    return {**shell, 'data': data}


@pytest.mark.parametrize('extra', [{'uuid': 'f' * 32}, {'version': '1.0'}, {'entry': '../outside.js'}])
def test_package_identity_and_entry_are_checked(extra):
    with pytest.raises(ValueError):
        validate_package(package(**extra))


@pytest.mark.parametrize('name', ['../escape.js', '/absolute.js', 'x\\bad.js', 'x:bad.js', 'extension.json'])
def test_package_rejects_unsafe_or_duplicate_entries(name):
    stream = io.BytesIO(package())
    with zipfile.ZipFile(stream, 'a') as archive:
        archive.writestr(name.replace('\\', '/'), 'unexpected')
    data = stream.getvalue()
    if '\\' in name:
        data = data.replace(name.replace('\\', '/').encode(), name.encode())
    with pytest.raises(ValueError):
        validate_package(data)


def test_shell_feed_requires_exact_runtime_and_package_integrity(tmp_path):
    publication = publish(tmp_path)
    feed = ShellFeed(RuntimeFeed(tmp_path))
    assert feed.read()['sha256'] == publication['sha256']
    (tmp_path / publication['filename']).write_bytes(b'tampered')
    assert feed.read() is None
    publish(tmp_path)
    value = json.loads((tmp_path / 'shell.json').read_text())
    value['runtime_sha256'] = 'f' * 64
    atomic_json(tmp_path / 'shell.json', value)
    assert feed.read() is None and 'do not match' in feed.error


class NativeHost:
    def __init__(self, service, publication):
        self.service = service
        self.publication = publication
        self.data = package('0.1.100')
        self.original = self.data
        self.configs = {'otool.connection.v1': {'token': 'private-fixture', 'url': 'ws://127.0.0.1:1/extension'}}
        self.flags = {'isEnable': True, 'isAllowExternalInteractions': True, 'isAutoUpdate': False,
                      'isOnlineSync': False, 'isShowAtHeaderMenu': True}
        self.imports = []
        self.transactions = {}
        self.healthy = True
        self.uncertain = False
        self.reloads = 0

    def inspect(self, backup=False):
        meta = validate_package(self.data)
        result = {**meta, 'installed': True, 'host_version': HOST, 'flags': dict(self.flags), 'config_sha256': 'durable'}
        if backup:
            result.update(package_base64=base64.b64encode(self.data).decode(), configs=copy.deepcopy(self.configs))
        return result

    async def call(self, record, action, **p):
        if action in {'inspect', 'backup'}:
            return self.inspect(action == 'backup')
        if action == 'transaction':
            return self.transactions.get(p['transaction'], {'state': 'unknown'})
        if self.uncertain:
            self.transactions[p['transaction']] = {'state': 'running'}
            raise TimeoutError('native import still running')
        assert p['expected_sha256'] == digest(self.data)
        if action == 'install':
            data = base64.b64decode(p['package_base64'])
            assert digest(data) == p['sha256']
            self.imports.append(p['sha256'])
            self.data = data
            if 'restore_configs' in p:
                self.configs = copy.deepcopy(p['restore_configs'])
        elif action == 'reload':
            self.reloads += 1
        else:
            raise AssertionError(action)
        meta = self.inspect()
        peer = self.service.extensions['eda']
        if self.healthy or self.data == self.original:
            peer.update(version=meta['version'], shell_version=meta['version'],
                        runtime_hash=self.publication['runtime_sha256'] if self.data != self.original else 'old-runtime',
                        update_state='自动更新已启用', update_error='', native_document_heartbeat=time.time())
        result = {'state': 'completed', 'result': meta}
        self.transactions[p['transaction']] = result
        return result


@pytest.fixture
def setup(tmp_path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    publication = publish(tmp_path / 'feed')
    service.runtime_feed = RuntimeFeed(tmp_path / 'feed')
    updater = service.shell_updater
    updater.feed = ShellFeed(service.runtime_feed)
    updater.health_timeout = .03
    updater.command_timeout = .03
    service.extensions['eda'] = {'instance_id': 'host', 'version': '0.1.100', 'shell_version': '0.1.100',
        'runtime_hash': 'old-runtime', 'updater_protocol': 1, 'document': None, 'socket': None, 'last_seen': 0}
    updater.peers['host'] = {'host_version': HOST}
    host = NativeHost(service, publication)
    updater.call = host.call
    yield service, updater, host, publication
    service.store.db.close()


@pytest.mark.asyncio
async def test_native_full_install_health_receipt_and_reload(setup):
    service, updater, host, publication = setup
    updater.begin('eda')
    with pytest.raises(ValueError, match='maintenance'):
        await service.dispatch('api.call', {'session': 'eda', 'path': 'sys_Environment.getEditorCurrentVersion'})
    with pytest.raises(ValueError, match='active'):
        await service.dispatch('stop', {})
    await updater.task
    assert updater.last['state'] == 'completed' and not updater.busy
    assert host.imports == [publication['sha256']]
    assert updater.last['before']['sha256'] == digest(host.original)
    assert 'private-fixture' not in json.dumps(updater.summary())
    updater.begin('eda', reload=True)
    await updater.task
    assert updater.last['state'] == 'completed' and host.reloads == 1
    assert len(host.imports) == 1


@pytest.mark.asyncio
async def test_failed_health_restores_exact_native_package_config_and_blocks_release(setup):
    service, updater, host, publication = setup
    host.healthy = False
    updater.begin('eda')
    await updater.task
    assert updater.last['state'] == 'rolled_back'
    assert host.data == host.original and host.flags['isAllowExternalInteractions']
    assert host.configs['otool.connection.v1']['token'] == 'private-fixture'
    assert host.imports == [publication['sha256'], digest(host.original)]
    with pytest.raises(ValueError, match='previously failed'):
        updater.begin('eda')
    assert updater.summary()['blocked'][publication['sha256']]
    assert service.extensions['eda']['update_status'] == 'failed_shell_release_blocked'


@pytest.mark.asyncio
async def test_unsettled_import_has_no_second_write_and_survives_backend_restart(setup):
    service, updater, host, publication = setup
    host.uncertain = True
    updater.begin('eda')
    await updater.task
    assert updater.last['state'] == 'uncertain' and updater.busy
    assert host.imports == []
    restored = ShellUpdater(service)
    assert restored.busy and restored.active['id'] == updater.last['id']
    restored.call = host.call
    restored.command_timeout = .01
    await restored.recover(restored.active)
    assert restored.last['state'] == 'uncertain' and host.imports == []


@pytest.mark.asyncio
async def test_unknown_reconnected_native_transaction_is_not_replayed(setup):
    service, updater, host, publication = setup
    updater.active = record = {'id': 'a' * 32, 'state': 'uncertain', 'instance_id': 'host',
                              'native_transaction': 'b' * 32}
    updater.save(record)
    await updater.recover(record)
    assert updater.busy and record['state'] == 'uncertain' and not host.imports


@pytest.mark.asyncio
@pytest.mark.parametrize('blocker', ['active_operations', 'unsettled_writes', 'pending'])
async def test_shell_update_waits_for_entire_workflow_and_unresolved_writes(setup, blocker):
    service, updater, host, publication = setup
    getattr(service, blocker)['eda'] = 1
    with pytest.raises(ValueError, match='waits'):
        updater.begin('eda')
    assert not host.imports


@pytest.mark.asyncio
async def test_corrupt_rollback_package_is_not_sent_to_native_host(setup):
    service, updater, host, publication = setup
    record = {'id': 'c' * 32, 'instance_id': 'host', 'state': 'preflight',
              'target': {k: v for k, v in publication.items() if k != 'data'}}
    await updater.backup(record)
    from pathlib import Path
    Path(record['backup_path']).write_bytes(b'corrupt')
    with pytest.raises(ValueError):
        await updater.rollback(record)
    assert not host.imports


@pytest.mark.asyncio
async def test_real_reload_fault_exercises_recovery_without_blocking_healthy_release(setup):
    service, updater, host, publication = setup
    updater.begin('eda')
    await updater.task
    updater.begin('eda', reload=True, test_rollback=True)
    await updater.task
    assert updater.last['state'] == 'rolled_back' and updater.last['verification_fault']
    assert host.reloads == 1 and host.imports == [publication['sha256'], publication['sha256']]
    assert publication['sha256'] not in updater.blocked
    assert service.extensions['eda']['update_status'] == 'current'


@pytest.mark.asyncio
async def test_corrupt_configuration_backup_is_refused_before_rollback_write(setup):
    service, updater, host, publication = setup
    record = {'id': 'd' * 32, 'instance_id': 'host', 'state': 'preflight',
              'target': {k: v for k, v in publication.items() if k != 'data'}}
    await updater.backup(record)
    from pathlib import Path
    Path(record['config_path']).write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='configuration backup hash'):
        await updater.rollback(record)
    assert not host.imports


@pytest.mark.asyncio
async def test_failed_rollback_retains_barrier_and_recovery_journal(setup):
    service, updater, host, publication = setup
    host.healthy = False
    original_call = host.call
    async def fail_restore(record, action, **parameters):
        if 'restore_configs' in parameters:
            return {'state': 'failed', 'error': 'injected native restoration failure'}
        return await original_call(record, action, **parameters)
    updater.call = fail_restore
    updater.begin('eda')
    await updater.task
    assert updater.last['state'] == 'rollback_failed' and updater.busy
    restored = ShellUpdater(service)
    assert restored.busy and restored.active['state'] == 'rollback_failed'
    with pytest.raises(ValueError, match='maintenance'):
        await service.dispatch('api.call', {'session': 'eda', 'path': 'sys_Environment.getEditorCurrentVersion'})


@pytest.mark.asyncio
async def test_native_socket_authentication_and_request_identity(tmp_path):
    from websockets.asyncio.server import serve
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed
    service = Service(Settings(tmp_path, 18768, 'socket-fixture-token'))
    try:
        async with serve(service.connection, '127.0.0.1', 0) as server:
            address = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/shell-maintenance'
            async with connect(address, proxy=None) as socket:
                await socket.send(json.dumps({'protocol': 1, 'token': 'incorrect'}))
                with pytest.raises(ConnectionClosed):
                    await socket.recv()
                assert not service.shell_updater.peers
            async with connect(address, proxy=None) as socket:
                await socket.send(json.dumps({'protocol': 1, 'token': 'socket-fixture-token',
                    'instance_id': 'host', 'installer_protocol': 1, 'host_version': HOST}))
                assert json.loads(await socket.recv())['type'] == 'welcome'
                await asyncio.sleep(0)
                task = asyncio.create_task(service.shell_updater.call({'instance_id': 'host'}, 'inspect'))
                message = json.loads(await socket.recv())
                assert message['uuid'] == UUID and message['action'] == 'inspect'
                await socket.send(json.dumps({'type': 'shell.result', 'id': 'foreign', 'ok': True, 'result': {'bad': True}}))
                await asyncio.sleep(0)
                assert not task.done()
                await socket.send(json.dumps({'type': 'shell.result', 'id': message['id'], 'ok': True, 'result': {'installed': True}}))
                assert await task == {'installed': True}
        assert not service.shell_updater.peers
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_compatible_shell_follows_runtime_except_development(setup):
    service, updater, host, pub = setup
    for name in ('latest.json', 'shell.json'):
        path = service.runtime_feed.directory / name
        data = json.loads(path.read_text())
        atomic_json(path, dict(data, min_shell_version='0.1.100'))
    peer = service.extensions['eda']
    peer.update(version=pub['version'], runtime_hash=pub['runtime_sha256'])
    assert service.sync_shell
    service.sync_shell = False
    await service.offer_update('eda')
    assert peer['update_status'] == 'current' and not updater.busy
    service.sync_shell = True
    service.jobs.tasks['test'] = object()
    await service.offer_update('eda')
    assert peer['update_status'] == 'waiting_for_idle' and not updater.busy
    service.jobs.tasks.clear()
    await service.offer_update('eda')
    assert updater.busy
    await updater.task
    assert updater.last['state'] == 'completed' and len(host.imports) == 1
    await service.offer_update('eda')
    assert not updater.busy

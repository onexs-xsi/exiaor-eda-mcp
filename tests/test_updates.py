import asyncio
import hashlib
import json
import socket

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.updates import RuntimeFeed
from exiaor_eda_mcp.transport import request
from websockets.asyncio.client import connect


def publish(path, version='0.1.6'):
    code = b'/* independently built update fixture */'
    digest = hashlib.sha256(code).hexdigest()
    manifest = dict(version=version, sha256=digest, bytes=len(code), updater_protocol=1,
                    min_shell_version='0.1.5', filename=f'runtime-{digest}.js')
    (path / manifest['filename']).write_bytes(code)
    (path / 'latest.json').write_text(json.dumps(manifest), encoding='utf-8')
    return manifest


def test_feed_integrity_and_path(tmp_path):
    manifest = publish(tmp_path)
    feed = RuntimeFeed(tmp_path)
    assert feed.read()['version'] == '0.1.6'
    assert 'code' not in feed.summary()['published']
    (tmp_path / manifest['filename']).write_bytes(b'changed')
    assert RuntimeFeed(tmp_path).read() is None
    manifest['filename'] = '../outside.js'
    (tmp_path / 'latest.json').write_text(json.dumps(manifest), encoding='utf-8')
    assert RuntimeFeed(tmp_path).read() is None


def test_backend_only_publication_selection_is_exact_and_integrity_checked(tmp_path):
    from exiaor_eda_mcp import __version__
    publication = tmp_path / 'publication'
    publication.mkdir()
    manifest = publish(publication)
    choice = dict(directory=str(publication.resolve()), backend_version=__version__,
                  version=manifest['version'], sha256=manifest['sha256'])
    selection = tmp_path / 'runtime-publication.json'
    selection.write_text(json.dumps(choice), encoding='utf-8')
    feed = RuntimeFeed(profile_directory=tmp_path)
    assert feed.read()['sha256'] == manifest['sha256']
    assert feed.summary()['selection']['backend_version'] == __version__
    manifest['version'] = '0.1.7'
    (publication / 'latest.json').write_text(json.dumps(manifest), encoding='utf-8')
    rejected = RuntimeFeed(profile_directory=tmp_path)
    assert rejected.read() is None and 'verified selection' in rejected.error
    choice['backend_version'] = '0.0.0'
    selection.write_text(json.dumps(choice), encoding='utf-8')
    assert RuntimeFeed(profile_directory=tmp_path).selection is None


def test_invalid_publication_selection_cannot_offer_default_update(tmp_path):
    from exiaor_eda_mcp import __version__
    (tmp_path / 'runtime-publication.json').write_text(json.dumps({
        'backend_version': __version__, 'directory': 'relative', 'version': '0.1.6', 'sha256': 'a'*64}), encoding='utf-8')
    feed = RuntimeFeed(profile_directory=tmp_path)
    assert feed.read() is None and 'absolute' in feed.error


@pytest.mark.asyncio
async def test_update_waits_for_whole_workflow(tmp_path):
    class Socket:
        def __init__(self): self.sent = []
        async def send(self, text): self.sent.append(json.loads(text))
    service = Service(Settings(tmp_path, 18768, 'test-only'))
    try:
        publish(tmp_path)
        service.runtime_feed = RuntimeFeed(tmp_path)
        peer = {'socket': Socket(), 'version': '0.1.5', 'shell_version': '0.1.5', 'updater_protocol': 1,
                'runtime_hash': 'old', 'document': {}, 'last_seen': 0}
        service.extensions['eda'] = peer
        started, finish = asyncio.Event(), asyncio.Event()
        async def workflow(operation, params):
            started.set()
            await finish.wait()  # Between two RPCs: pending is empty, but the workflow is active.
            return {'ok': True}
        service.workflows.dispatch = workflow
        work = asyncio.create_task(service.dispatch('layout.apply', {'session': 'eda'}))
        await started.wait()
        assert not service.pending
        await service.offer_update('eda')
        assert not peer['socket'].sent and peer['update_status'] == 'waiting_for_idle'
        finish.set()
        await work
        await service.offer_update('eda')
        assert peer['socket'].sent[0]['type'] == 'runtime.update'
        assert peer['updating']
        with pytest.raises(ValueError, match='runtime is updating'):
            await service.dispatch('layout.apply', {'session': 'eda'})
        assert not service.active_operations
        await service.offer_update('eda')
        assert len(peer['socket'].sent) == 1
        peer['updating'] = False
        peer['failed_hash'] = service.runtime_feed.read()['sha256']
        await service.offer_update('eda')
        assert peer['update_status'] == 'failed_release_blocked'
        peer['shell_version'] = '0.1.4'
        await service.offer_update('eda')
        assert peer['update_status'] == 'shell_upgrade_required'
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_delivery_reconnect_and_actual_version_ack(tmp_path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    settings = Settings(tmp_path, port, 'test-only')
    service = Service(settings)
    release = publish(tmp_path)
    service.runtime_feed = RuntimeFeed(tmp_path)
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(.1)
    hello = dict(type='hello', protocol=1, token=settings.token, version='0.1.5',
                 shell_version='0.1.5', runtime_hash='old', updater_protocol=1,
                 update_state='自动更新已启用', document={'id': 'test-sheet'})
    try:
        async with connect(settings.url+'/extension') as ws:
            await ws.send(json.dumps(hello))
            assert json.loads(await ws.recv())['type'] == 'welcome'
            offered = json.loads(await ws.recv())
            assert offered['type'] == 'runtime.update'  # Delivery does not depend on a background timer heartbeat.
            await ws.send(json.dumps({**hello, 'type': 'heartbeat'}))
            assert json.loads(await ws.recv())['type'] == 'heartbeat_ack'
            peer = next(iter(service.extensions.values()))
            assert peer['version'] == '0.1.5' and peer['updating']
            # A queued old heartbeat must not unlock the update barrier or claim success.
            await ws.send(json.dumps({**hello, 'type': 'heartbeat'}))
            assert json.loads(await ws.recv())['type'] == 'heartbeat_ack'
            assert peer['updating'] and peer['version'] == '0.1.5'
        for _ in range(20):
            if not service.extensions: break
            await asyncio.sleep(.01)
        async with connect(settings.url+'/extension') as ws:
            updated = {**hello, 'version': '0.1.6', 'runtime_hash': release['sha256'], 'update_state': '正在切换运行版本'}
            await ws.send(json.dumps(updated))
            await ws.recv()
            peer = next(iter(service.extensions.values()))
            assert peer['updating']
            await ws.send(json.dumps({**updated, 'type': 'heartbeat', 'update_state': '自动更新已启用'}))
            await ws.recv()
            status = await request(settings, 'update.status', autostart=False)
            assert status['sessions'][0]['version'] == '0.1.6'
            assert status['sessions'][0]['shell_version'] == '0.1.5'
            assert status['sessions'][0]['update_status'] == 'current'
            assert not peer['updating']
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        service.store.db.close()

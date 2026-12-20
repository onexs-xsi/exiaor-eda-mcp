"""Exercise the production control path with the signed client boundary simulated."""
import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import cli_host
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.fixture
async def editor(tmp_path, monkeypatch):
    monkeypatch.delenv("EXIAOR_CLI_OFFLINE", raising=False)
    svc = Service(Settings(tmp_path, 0, "fixture"))
    fake = SimpleNamespace(
        rows=[dict(sessionId='live', renderId=11, origin='user', status='alive', headless=False),
              dict(sessionId='hidden', renderId=12, origin='cli', status='alive', headless=True)],
        document=dict(id='page', project_id='project', tab_id='tab', type=1),
        calls=[], closed=[], corrupt=False, error=None, scan=lambda: None)
    monkeypatch.setattr(cli_host, "adapter_source", lambda: "fixed adapter")

    class Editor(cli_host.EditorClient):
        version = "4.1.128"

        def __enter__(self):
            return self

        def _close(self, *, abort):
            fake.closed.append(abort)

        def _call(self, name, fields):
            if name == 'session.list':
                fake.scan()
                return fake.rows
            assert name == 'invoke' and fields['session'] == 'live'
            if fields['code'] == cli_host._CURRENT:
                return dict(document=fake.document, **getattr(fake, 'observation', {}))
            assert fields['code'] == 'fixed adapter'
            args = fields['args']
            fake.calls.append(args)
            request = args['request']
            return dict(id='wrong' if fake.corrupt else request['id'], scope=args['scope'],
                        action=request['action'], document=fake.document, ok=not fake.error,
                        error=fake.error, result=['id'])

    monkeypatch.setattr(cli_host, 'EditorClient', Editor)
    try:
        await svc.cli_host.refresh()
        yield svc, fake
    finally:
        await svc.cli_host.close()
        await svc.python_executions.close()
        svc.store.db.close()


READ = dict(document_id='page', path='sch_SelectControl.getAllSelectedPrimitives_PrimitiveId', args=[])
WRITE = dict(document_id='page', path='sch_SelectControl.clearSelected', args=[])


async def test_active_index_uses_only_the_visible_window_and_its_exact_tab(editor, tmp_path):
    svc, fake = editor
    path = tmp_path / 'current.eprj3'
    path.write_text('{}')
    fake.rows[0]['path'] = str(path)
    fake.document['tab_id'] = 'page@project'
    target = dict(session='live', document_id='page', project_id='project', path='ignored')
    assert await svc.cli_host.active_index(target) == path
    for change in (dict(document_id='other'), dict(project_id='other'), dict(session='hidden')):
        with pytest.raises(ValueError):
            await svc.cli_host.active_index({**target, **change})
    fake.rows[0]['path'] = 'relative.eprj3'
    with pytest.raises(ValueError, match='local CLI'):
        await svc.cli_host.active_index(target)
    fake.rows[0].update(path=str(path), renderId=99)
    with pytest.raises(ValueError, match='original CLI'):
        await svc.cli_host.active_index(target)


async def test_visible_only_and_durable_receipt(editor):
    svc, fake = editor
    state = await svc.dispatch('status', {})
    assert state['editor']['state'] == 'ready'
    assert [s['id'] for s in state['sessions']] == ['live']
    dashboard = await svc.dispatch('dashboard.state', {})
    assert dashboard['editor'] == state['editor'] and 'pairing' not in dashboard
    assert await svc.call('live', 'api.call', READ) == ['id']
    args, = fake.calls
    assert (args['tab'], args['project']) == ('tab', 'project')
    key = args['request']['id']
    assert svc.host_receipts.get(key)['receipt']['id'] == 'cli-' + key
    assert not svc.pending and not svc.store.host_blocks()


@pytest.mark.parametrize('path', ['/extension', '/pairing', '/shell-maintenance'])
async def test_no_plugin_connections(editor, path):
    svc, _ = editor
    socket = SimpleNamespace(request=SimpleNamespace(path=path), close=AsyncMock())
    await svc.connection(socket)
    assert socket.close.await_args.args[0] == 1008


@pytest.mark.parametrize('op', ['pairing.open', 'pairing.close', 'update.sync', 'update.shell.apply'])
async def test_no_plugin_rpc(editor, op):
    svc, _ = editor
    with pytest.raises(ValueError):
        await svc.dispatch(op, {})


async def test_active_window_reuse_never_redirects_a_write(editor):
    svc, fake = editor
    fake.rows[0]['renderId'] = 20
    with pytest.raises(ValueError, match='窗口'):
        await svc.call('live', 'api.call', WRITE)
    assert not fake.calls and not svc.store.host_blocks()
    assert svc.store.db.execute('SELECT state FROM host_requests').fetchone()[0] == 'not_sent'
    from exiaor_eda_mcp.host_receipts import HostReceipts
    HostReceipts(svc.store)
    assert not svc.store.host_blocks()
    fake.rows.append(fake.rows[0])
    await svc.cli_host.refresh(force=True)
    assert svc.cli_host.health['state'] == 'unavailable'
    assert not svc.extensions


async def test_invalid_receipt_blocks_write_and_never_replays(editor):
    svc, fake = editor
    fake.corrupt = True
    with pytest.raises(TimeoutError, match='not retried'):
        await svc.call('live', 'api.call', WRITE)
    assert svc.store.host_blocks()[0]['write_uncertain']
    with pytest.raises(RuntimeError, match='unresolved'):
        await svc.call('live', 'api.call', WRITE)
    assert len(fake.calls) == 1 and fake.closed == [True]


async def test_native_failure_is_received_without_retry(editor):
    svc, fake = editor
    fake.error = 'Tab mismatch'
    with pytest.raises(RuntimeError, match='Tab mismatch'):
        await svc.call('live', 'api.call', WRITE)
    assert len(fake.calls) == 1 and not svc.store.host_blocks()
    assert svc.host_receipts.get(fake.calls[0]['request']['id'])['receipt']['artifact_id']


@pytest.mark.parametrize('cause', ['revocation', 'cancellation'])
async def test_cancel_during_preflight_does_not_dispatch_late(editor, cause):
    svc, fake = editor
    arrived, release = threading.Event(), threading.Event()

    def scan():
        arrived.set()
        assert release.wait(3)

    fake.scan = scan
    task = asyncio.create_task(svc.call('live', 'api.call', WRITE))
    try:
        assert await asyncio.to_thread(arrived.wait, 1)
        if cause == 'revocation':
            svc.authorized = lambda: False
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        release.set()
    if cause == 'revocation':
        with pytest.raises(PermissionError):
            await task
    await svc.cli_host.close()
    assert not fake.calls
    assert not svc.store.host_blocks()


def test_packaged_adapter_checks_digest_before_invoking(tmp_path, monkeypatch):
    import hashlib
    import json
    directory = tmp_path / 'data'
    directory.mkdir()
    monkeypatch.setattr(cli_host.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(cli_host, '__file__', str(tmp_path / 'cli_host.py'))
    body = b'return await ExiaorHost.run(__CLI__.args);'
    adapter = directory / 'cli-host.js'
    adapter.write_bytes(body)
    (directory / 'build-info.json').write_text(json.dumps(dict(
        version=cli_host.__version__, cli_host_sha256=hashlib.sha256(body).hexdigest())))
    assert cli_host.adapter_source.__wrapped__() == body.decode()
    adapter.write_bytes(b'changed;' + body)
    with pytest.raises(ValueError, match='digest'):
        cli_host.adapter_source.__wrapped__()



async def test_unconfirmed_document_not_misreported_as_missing_window(editor):
    svc, fake = editor
    fake.observation = dict(unconfirmed=True)
    await svc.cli_host.refresh(force=True)
    assert not svc.extensions
    assert svc.cli_host.health['state'] == 'unavailable'
    assert svc.cli_host.health['reason'] == 'document_unconfirmed'
    assert svc.cli_host.health['unconfirmed_windows'] == 1
    assert svc.cli_host.health['visible_windows'] == 1


async def test_active_page_scope_invalidates_old_directory_and_recovers(editor):
    svc, fake = editor
    svc.workspaces['live'] = {'projects': []}
    fake.observation = dict(proof='active_page')
    await svc.cli_host.refresh(force=True)
    assert 'live' not in svc.workspaces
    for route in ('status', 'dashboard.state'):
        state = await svc.dispatch(route, {})
        assert state['editor']['active_page_only_windows'] == 1
        assert state['sessions'][0]['active_page_only'] is True
        assert state['sessions'][0]['document_read_only'] is True
    with pytest.raises(ValueError, match='仅可复核'):
        await svc.call('live', 'documents.activate', {'project_id': 'project', 'document_id': 'page'})
    assert not fake.calls
    svc.workspaces['live'] = {'projects': []}
    fake.document = dict(fake.document, id='next', tab_id='next@project')
    await svc.cli_host.refresh(force=True)
    assert 'live' not in svc.workspaces
    svc.workspaces['live'] = {'projects': []}
    fake.observation = {}
    await svc.cli_host.refresh(force=True)
    assert 'live' not in svc.workspaces
    assert not svc.extensions['live']['document_read_only']
    assert not svc.cli_host.health.get('active_page_only_windows')


async def test_verified_read_does_not_grant_edit_permission(editor):
    svc, fake = editor
    fake.observation = dict(proof=True)
    await svc.cli_host.refresh(force=True)
    assert svc.cli_host.health['verified_schematic_windows'] == 1
    assert svc.cli_host.health['read_only_windows'] == 1
    with pytest.raises(ValueError, match='仅可复核'):
        await svc.call('live','api.call',WRITE)
    assert not fake.calls and not svc.store.host_blocks()
    fake.observation = {}
    await svc.cli_host.refresh(force=True)
    assert 'read_only_windows' not in svc.cli_host.health
    await svc.call('live','api.call',WRITE)
    assert len(fake.calls)==1


@pytest.mark.parametrize('patch', [
    {'session':'different'}, {'instance_id':'other'}, {'request_id':'wrong'},
    {'action':'documents.activate'}, {'write_uncertain':True}, {'time':10**12}, {'path':'other'}, {},
])
async def test_stalled_read_requires_same_record_window_and_action(editor, patch):
    import time
    svc, fake = editor
    key = 'f'*32
    prior = dict(request_id=key,session='live',action='documents.list',path='',time=time.time()-90,
                 write_uncertain=False,instance_id=svc.extensions['live']['instance_id'])
    svc.host_receipts.dispatched(key, {**prior, **patch})
    fake.observation = dict(busyId=key)
    await svc.cli_host.refresh(force=True)
    assert await svc.call('live','documents.list',{})==['id']
    assert fake.calls[-1].get('stalledRead') == (None if patch else key)
    if not patch:
        with pytest.raises(ValueError, match='仅可复核'):
            await svc.call('live','api.call',WRITE)
        svc.host_receipts.not_sent(key)
        await svc.cli_host.refresh(force=True)
        assert not svc.cli_host._stalled_reads


async def test_late_bound_cli_response_is_collected_once(editor, monkeypatch):
    from exiaor_eda_mcp.native_scope import pin_target
    svc, fake = editor
    peer = svc.extensions['live']
    target = dict(session='live', instance_id=peer['instance_id'], project_id='project',
                  document_id='page', tab_id='tab', document_type=1)
    called, release = threading.Event(), threading.Event()
    keys = []

    def journal(key, path):
        keys.append(key)
        return dict(native_phase='save')

    original = cli_host.EditorClient._call

    def slow(self, name, fields):
        if name == 'invoke' and fields['code'] == 'fixed adapter':
            called.set()
            release.wait(4)
        return original(self, name, fields)

    monkeypatch.setattr(cli_host.EditorClient, '_call', slow)
    try:
        with pin_target(svc, target, writing=True, journal=journal):
            with pytest.raises(TimeoutError):
                await svc.call('live', 'api.call', WRITE, timeout=.75)
        assert called.is_set() and len(keys) == 1
    finally:
        release.set()
    for _ in range(100):
        if svc.host_receipts.get(keys[0]).get('receipt'):
            break
        await asyncio.sleep(.02)
    assert svc.host_receipts.get(keys[0])['receipt']['id'] == 'cli-'+keys[0]
    assert len(fake.calls) == 1

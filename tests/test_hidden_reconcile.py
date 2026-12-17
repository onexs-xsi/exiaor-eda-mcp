from time import monotonic

import pytest

from exiaor_eda_mcp import jlc_cli as cli, jlc_hidden as host


@pytest.mark.parametrize('mode', ['list', 'idle', 'tree', 'page', 'changed', 'close', 'missing', 'late'])
def test_timeout_only_repeats_read_only_probes(tmp_path, monkeypatch, mode):
    index = tmp_path/'private.eprj3'
    row = dict(sessionId='123', renderId=8, headless=True, origin='cli', path=str(index), status='alive')
    calls = []
    def command(self, name, fields):
        op = name.removeprefix('session.')
        calls.append(op)
        if op == 'list':
            if mode == 'idle' and calls[-2:] == ['invoke', 'list']:
                raise cli.JlcCliError('process gone', 'process_exit')
            if mode == 'list' and len(calls) == 1:
                raise cli.JlcCliError('timeout', 'timeout')
            if 'open' not in calls or mode == 'missing' and 'close' in calls:
                return []
            return [row.copy()]
        if op == 'open':
            return row.copy()
        if op == 'invoke':
            if calls.count('invoke') == 1 and mode in ('tree', 'page', 'changed'):
                if mode == 'changed':
                    row['renderId'] += 1
                raise cli.JlcCliError('no result', 'request_timeout')
            return {'ok': True}
        assert op == 'close'
        if mode != 'late':
            row['status'] = 'closed'
        if mode in ('close', 'missing', 'late'):
            raise cli.JlcCliError('timeout', 'timeout')
        return row.copy()

    def enter(client):
        client.version = '4.1.128'
        return client

    monkeypatch.setattr(host, '_STARTUP', 0)
    monkeypatch.setattr(host._RendererClient, '__enter__', enter)
    monkeypatch.setattr(host._RendererClient, '_close', lambda *args, **kw: None)
    monkeypatch.setattr(host._RendererClient, 'request', command)

    def run():
        with host.renderer(index, None, monotonic()+80) as (_, invoke):
            assert invoke(host._PAGE if mode == 'page' else host._TREE)['ok']
    if mode in ('changed', 'page', 'missing', 'late'):
        with pytest.raises(cli.JlcCliError) as exc:
            run()
        assert exc.value.code == {'changed':'unowned', 'page':'request_timeout'}.get(mode, 'close_uncertain')
    else:
        run()
    assert calls.count('open') == 1
    assert calls.count('invoke') == (2 if mode == 'tree' else 1)
    assert calls.count('close') == (0 if mode == 'changed' else 1)


@pytest.mark.parametrize('name,fields', [
    ('session.list', {'extra': 0}), ('session.close', {'session':'1','destroy':False}),
    ('open', {'path':'relative.eprj3','headless':True}), ('invoke', {}), ('arbitrary', {}),
])
def test_renderer_rejects_unknown_inputs(name, fields, monkeypatch):
    client = host._RendererClient(monotonic()+1, None)
    monkeypatch.setattr(client, '_tool', lambda *_: pytest.fail('untrusted call'))
    with pytest.raises(cli.JlcCliError):
        client.request(name, fields)


@pytest.mark.parametrize('value', [
    {'path':'open','ok':True,'data':[]},
    {'path':'session.list','ok':False,'data':[]},
    {'path':'session.list','ok':True},
])
def test_renderer_checks_reply_command(value, monkeypatch):
    client = host._RendererClient(monotonic()+1, None)
    monkeypatch.setattr(client, '_tool', lambda *_: value)
    with pytest.raises(cli.JlcCliError):
        client.request('session.list', {})


def test_batch_scopes_signed_process_and_requires_fresh_probe_after_failure(monkeypatch):
    clients, exits = [], []
    def enter(self):
        clients.append(self)
        self.version = '4.1.128' if len(clients) == 1 else 'changed'
        return self

    def request(self, name, fields):
        if name == 'invoke':
            raise cli.JlcCliError('timeout', 'timeout')
        return []

    monkeypatch.setattr(host._RendererClient, '__enter__', enter)
    monkeypatch.setattr(host._RendererClient, '_close', lambda self, abort: exits.append(abort))
    monkeypatch.setattr(host._RendererClient, 'request', request)
    with host.batch() as channel:
        for _ in range(2):
            assert channel.command('probe', 'session.list') == []
        assert len(clients) == 1
        for name, expected in [('invoke','timeout'), ('invoke','unowned'), ('session.list','version_mismatch')]:
            with pytest.raises(cli.JlcCliError) as err:
                channel.command('probe', name)
            assert err.value.code == expected
        assert exits == [True, True]
    assert host._current.get() is None
    with pytest.raises(cli.JlcCliError):
        channel.command('probe', 'session.list')
    assert len(clients) == 2
    with host.batch() as separate:
        separate.command('probe', 'session.list')
    assert exits == [True, True, False]


def test_batch_rejects_failed_shutdown_and_releases_context(monkeypatch):
    def fail(*args, **kwargs):
        raise cli.JlcCliError('exit', 'process_exit')
    monkeypatch.setattr(host._Channel, 'close', fail)
    with pytest.raises(cli.JlcCliError):
        with host.batch():
            pass
    assert host._current.get() is None


def test_renderer_timeout_error_does_not_echo_payload(monkeypatch):
    client = host._RendererClient(monotonic()+2, None)
    payload = '{"ok":false,"error":{"code":"REQUEST_TIMEOUT","detail":"private data"}}'
    monkeypatch.setattr(client, '_rpc', lambda *_: dict(content=[dict(type='text',text=payload)],isError=True))
    with pytest.raises(cli.JlcCliError) as exc:
        client.request('session.list', {})
    assert exc.value.code == 'request_timeout'
    assert 'private data' not in str(exc.value)


def test_cancellation_during_startup_still_destroys_only_owned_renderer(monkeypatch, tmp_path):
    from threading import Event
    index = tmp_path/'editor.eprj3'
    cancel = Event()
    row = dict(sessionId='111', renderId=3, headless=True, origin='cli', path=str(index), status='alive')
    calls = []
    def command(self, stage, name, **fields):
        calls.append(name)
        if name == 'session.list':
            return [row.copy()] if 'open' in calls else []
        if name == 'open':
            self.version = '4.1.128'
            return row.copy()
        assert name == 'session.close' and fields == dict(session='111', destroy=True)
        row['status'] = 'closed'
        return row.copy()
    monkeypatch.setattr(host._Channel, 'command', command)
    monkeypatch.setattr(host, 'sleep', lambda _: cancel.set())
    with pytest.raises(cli.JlcCliError) as exc:
        with host.renderer(index, cancel, monotonic()+10) as (_,invoke):
            invoke(host._TREE)
    assert exc.value.code == 'cancelled'
    assert calls == ['session.list','open','session.list','session.close','session.list']

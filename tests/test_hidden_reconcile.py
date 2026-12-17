from time import monotonic

import pytest

from exiaor_eda_mcp import jlc_cli as cli, jlc_hidden as host


@pytest.mark.parametrize('mode', ['list', 'tree', 'page', 'changed', 'close', 'missing', 'late'])
def test_timeout_only_repeats_read_only_probes(tmp_path, monkeypatch, mode):
    index = tmp_path/'private.eprj3'
    row = dict(sessionId='123', renderId=8, headless=True, origin='cli', path=str(index), status='alive')
    calls = []
    monkeypatch.setattr(cli, '_discover', lambda **kw: ('program', '4.1'))

    def command(args, **kw):
        op = args[1] if args[0] == 'session' else args[0]
        calls.append(op)
        if op == 'list':
            if mode == 'list' and len(calls) == 1:
                raise cli.JlcCliError('timeout', 'timeout')
            if 'open' not in calls or mode == 'missing' and 'close' in calls:
                return '4.1', []
            return '4.1', [row.copy()]
        if op == 'open':
            return '4.1', row.copy()
        if op == 'invoke':
            if calls.count('invoke') == 1 and mode in ('tree', 'page', 'changed'):
                if mode == 'changed':
                    row['renderId'] += 1
                raise cli.JlcCliError('no result', 'request_timeout')
            return '4.1', {'ok': True}
        assert op == 'close'
        if mode != 'late':
            row['status'] = 'closed'
        if mode in ('close', 'missing', 'late'):
            raise cli.JlcCliError('timeout', 'timeout')
        return '4.1', row.copy()

    monkeypatch.setattr(cli, '_command', command)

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

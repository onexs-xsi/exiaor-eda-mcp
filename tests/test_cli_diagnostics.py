from exiaor_eda_mcp import cli_diagnostics as check
from exiaor_eda_mcp.config import Settings


async def test_same_version_wrong_transport_or_runtime(tmp_path, monkeypatch):
    config = Settings(tmp_path, 0, 'unused')
    build = {'build_id': 'current', 'source_sha256': 'current'}
    status = {'version': check.__version__, 'sessions': [{'id': 'legacy'}], 'build': build}

    async def request(configuration, operation, *, autostart):
        assert configuration is config and not autostart and operation == 'status'
        return status

    monkeypatch.setattr(check, 'runtime_build_info', lambda: build)
    monkeypatch.setattr(check, 'request', request)
    monkeypatch.setattr(check, '_adapter', lambda: {'state': 'ready', 'sha256': 'a'})
    monkeypatch.setattr(check.jlc_cli, 'session_report', lambda: {'state': 'ready', 'visible': 1})
    result = await check.diagnose(config, autostart=False, editor=True)
    assert result['diagnostics']['issues'][0]['reason'] == 'incompatible_backend'
    assert 'sessions' not in result
    status.update(editor={'transport': 'official-cli', 'state': 'ready'},
                  cli_host_sha256='b', build={'source_sha256': 'other'})
    result = await check.diagnose(config, autostart=False, editor=True)
    assert [issue['reason'] for issue in result['diagnostics']['issues']] == ['build_mismatch', 'adapter_mismatch']
    status.update(cli_host_sha256='a', build=build)
    result = await check.diagnose(config, autostart=False, editor=True)
    assert result['diagnostics']['state'] == 'ready'


def test_no_visible_targets_when_only_hidden_window(monkeypatch):
    monkeypatch.setattr(check.jlc_cli, 'list_sessions', lambda: dict(
        sessions=[dict(status='alive', headless=True, session_id='1')], alive=1, state='ready'))
    result = check.jlc_cli.session_report()
    assert result['state'] == 'no_windows' and not result['sessions'] and result['excluded'] == 1

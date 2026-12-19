import io
import json
import sys

import pytest

from exiaor_eda_mcp import mcp_server, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.job_directory import list_jobs
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.tool_commands import tool_command


@pytest.fixture
def configuration(tmp_path, monkeypatch):
    monkeypatch.delenv('EXIAOR_EDA_MCP_CLIENT_ID', raising=False)
    usage_reporting.consent(tmp_path, True)
    return Settings(tmp_path, 0, 'private-test-token')


def run(configuration, capsys, *args):
    code = tool_command(args, configuration)
    streams = capsys.readouterr()
    return code, json.loads(streams.out or streams.err)


def test_tools_and_schema_use_live_filtered_catalog(configuration, capsys):
    code, value = run(configuration, capsys, 'tools', '--domain', 'jobs', '--query', 'engineering_jobs')
    assert code == 0 and value['items'][0]['read_only']
    code, value = run(configuration, capsys, 'schema', 'eda_document_claim')
    assert code == 0 and set(value['inputSchema']['required']) == {'session', 'project_id', 'document_id'}
    assert run(configuration, capsys, 'call', 'job.submit')[0] == 2
    usage_reporting.consent(configuration.directory, False)
    assert run(configuration, capsys, 'tools')[0] == 2


def test_explicit_client_input_and_output_reservation(configuration, monkeypatch, capsys):
    calls = []

    async def request(settings, operation, parameters, **kwargs):
        calls.append((operation, parameters, kwargs['client']))
        return {'ok': True}
    monkeypatch.setattr(mcp_server, 'request', request)
    path = configuration.directory / 'in.json'
    path.write_text('{"session":"窗","project_id":"p","document_id":"d"}', encoding='utf-8-sig')
    args = ('call', 'eda_document_claim', '--input', str(path), '--client', 'project')
    dest = configuration.directory / 'out.json'
    assert tool_command([*args, '--output', str(dest)], configuration) == 0
    assert json.loads(dest.read_text()) == {'ok': True}
    assert calls[0][1]['session'] == '窗' and calls[0][2]['id'] == 'cli-project'
    assert run(configuration, capsys, *args, '--output', str(dest))[0] == 2
    assert run(configuration, capsys, *args, '--session', 'other')[0] == 2
    assert len(calls) == 1
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(b'{"session":"s"}')))
    assert run(configuration, capsys, 'call', 'eda_documents', '--input', '-')[0] == 0
    assert run(configuration, capsys, 'documents', '--session', 's', '--current')[0] == 0
    assert calls[-1][1]['include_projects'] is False and calls[-1][2] == calls[-2][2]


@pytest.mark.parametrize('raw', ['{"x":5}', '[1,2]', '{"session":1,"session":2}', '{"session":1e999}',
                                 '{"session":NaN}', '{"session": "\\udfff"}', '{'])
def test_invalid_input_rejected(configuration, monkeypatch, capsys, raw):
    async def fail(*_, **kwargs):
        pytest.fail('Unexpected dispatch')
    monkeypatch.setattr(mcp_server, 'request', fail)
    assert run(configuration, capsys, 'call', 'eda_documents', '--json', raw)[0] == 2


def test_polling_one_submission_and_attention(configuration, monkeypatch, capsys):
    operations = []

    async def request(settings, operation, parameters, **kwargs):
        operations.append(operation)
        if operation == 'job.submit':
            return {'state': 'queued', 'job_id': 'x'}
        return {'id': 'x', 'state': 'finished', 'result_state': 'needs_review', 'requires_attention': True}
    monkeypatch.setattr(mcp_server, 'request', request)
    args = ['call', 'eda_schematic_page_create', '--wait', '5', '--progress', '--session', 's', '--project-id', 'p',
            '--document-id', 'd', '--json', '{"name":"n","schematic_id":"x"}']
    assert tool_command(args, configuration) == 3
    out, err = capsys.readouterr()
    assert json.loads(out)['job_id'] == 'x'
    assert [json.loads(line)['state'] for line in err.splitlines()] == ['queued', 'finished']
    assert operations == ['job.submit', 'job.status']


def test_timeout_and_lost_connection_leave_job_id(configuration, monkeypatch, capsys):
    async def request(settings, operation, parameters, **kwargs):
        assert operation == 'job.status'
        return {'id': 'x', 'state': 'running'}
    monkeypatch.setattr(mcp_server, 'request', request)
    code, result = run(configuration, capsys, 'job', 'x', '--wait', '0.01')
    assert code == 4 and result['job_id'] == 'x' and result['observation'] == 'timeout'

    async def fail(*a, **kw):
        raise RuntimeError(configuration.token)
    monkeypatch.setattr(mcp_server, 'request', fail)
    code, error = run(configuration, capsys, 'job', 'x')
    assert code == 2 and error['job_id'] == 'x' and configuration.token not in str(error)


def test_jobs_paging_survives_progress_updates(configuration):
    db = Store(configuration.directory)
    try:
        for key in 'abcd':
            db.job(key, dict(id=key, state='running', owner={'id': 'ours' if key != 'c' else 'theirs'},
                             operation='review', submitted_at=1.0, session='s', result={'raw': 'private'}))
        params = {'_client': {'id': 'ours'}, 'limit': 1}
        first = list_jobs(configuration.directory, params)
        assert first['items'][0]['job_id'] == 'd' and 'private' not in str(first)
        db.job('a', {**db.job('a'), 'state': 'finished'})
        more = list_jobs(configuration.directory, dict(params, before=first['next_before'], limit=5))
        assert [item['job_id'] for item in more['items']] == ['b', 'a'] and more['next_before'] is None
        all_rows = list_jobs(configuration.directory, dict(params, include_other_clients=True, limit=5, state='running'))
        assert [item['owned'] for item in all_rows['items']] == [True, False, True]
        assert not list_jobs(configuration.directory, dict(params, session='missing'))['items']
        with pytest.raises(ValueError):
            list_jobs(configuration.directory, {'include_other_clients': 'false'})
    finally:
        db.db.close()


def test_export_returns_exact_bytes(configuration, capsys, monkeypatch):
    import hashlib
    from pathlib import Path
    from exiaor_eda_mcp.artifact_access import export_artifact
    db = Store(configuration.directory)
    data = {'value': '测量' * 60000}
    key = db.save('snapshot', data)
    db.db.close()

    async def request(settings, operation, parameters, **kwargs):
        assert operation == 'artifact.export'
        return export_artifact(settings.directory, parameters['id'])

    monkeypatch.setattr(mcp_server, 'request', request)
    code, result = run(configuration, capsys, 'artifact', key)
    raw = Path(result['path']).read_bytes()
    assert code == 0 and result['sha256'] == hashlib.sha256(raw).hexdigest()
    assert result['bytes'] == len(raw) and json.loads(raw) == data

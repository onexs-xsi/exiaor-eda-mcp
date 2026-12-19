import io
import json
import sys

import pytest

from exiaor_eda_mcp import mcp_server, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.tool_commands import tool_command
from exiaor_eda_mcp.transport import RequestError

QUERY = dict(id='read', tool='eda_sessions')


@pytest.fixture
def target(tmp_path, monkeypatch):
    usage_reporting.consent(tmp_path, True)
    monkeypatch.delenv('EXIAOR_EDA_MCP_CLIENT_ID', raising=False)
    return Settings(tmp_path, 0, 'fake-private-token')


def run(target, capsys, monkeypatch, rows, *options):
    raw = b'\n'.join(item if isinstance(item, bytes) else json.dumps(item).encode() for item in rows)
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(raw)))
    status = tool_command(['pipe', '--client', 'bench', *options], target)
    captured = capsys.readouterr()
    return status, [json.loads(line) for line in captured.out.splitlines()], captured.err


def test_reuse_registry_flush_and_stop_on_first_error(target, capsys, monkeypatch):
    builds, seen = [], []
    create = mcp_server.create_server

    def register(*args, **kwargs):
        builds.append(1)
        return create(*args, **kwargs)

    async def request(settings, operation, parameters, **kwargs):
        seen.append((operation, kwargs['client']['id']))
        if len(seen) == 2:
            raise RequestError(dict(code='busy', message='Target busy. token=fake-private-token', trace_id='trace'))
        return dict(sessions=['窗'])

    monkeypatch.setattr(mcp_server, 'create_server', register)
    monkeypatch.setattr(mcp_server, 'request', request)
    code, rows, err = run(target, capsys, monkeypatch, [QUERY, dict(QUERY, id='next'), dict(QUERY, id='not-run')])
    assert code == 2 and len(builds) == 1 and len(seen) == 2
    assert all(k == 'cli-bench' for _, k in seen)
    assert [r['id'] for r in rows] == ['read', 'next']
    assert rows[0] == dict(id='read', line=1, exit_code=0, result=dict(sessions=['窗']))
    result = rows[1]['result']
    assert result['reason'] == 'busy' and result['trace_id'] == 'trace'
    assert 'Target busy.' in result['message'] and target.token not in str(rows) + err


@pytest.mark.parametrize('line', [
    QUERY, b'', b'{"id":"second","id":"2","tool":"eda_sessions"}', b'\xff', b'{}', b'[]',
    dict(QUERY, id='second', wait=True), dict(QUERY, id='second', wait=90999),
    dict(QUERY, id='second', arguments=['invalid']), dict(QUERY, id='bad id'),
    dict(QUERY, id='second', arguments=dict(_client={})), dict(QUERY, id='second', unknown=1),
    dict(QUERY, id='second', tool='job.submit'), dict(QUERY, id='second', tool='eda_document_claim'),
])
def test_invalid_line_or_duplicate_id_stops_before_dispatch(target, capsys, monkeypatch, line):
    seen = []

    async def request(*args, **kwargs):
        seen.append(True)
        return {'ok': True}

    monkeypatch.setattr(mcp_server, 'request', request)
    code, rows, _ = run(target, capsys, monkeypatch, [QUERY, line, dict(QUERY, id='last')])
    assert len(seen) == 1 and len(rows) == 2 and rows[1]['line'] == 2 and code == rows[1]['exit_code'] == 2


def test_secret_validation_input_not_echoed(target, capsys, monkeypatch):
    bad = dict(id='bad', tool='eda_document_claim',
               arguments=dict(session='s', project_id='p', document_id='d', ttl_seconds='raw confidential value'))
    code, rows, err = run(target, capsys, monkeypatch, [bad])
    assert code == 2 and 'raw confidential' not in str(rows) + err
    assert rows[0]['result']['reason'] == 'invalid_arguments'
    assert 'ttl_seconds' in rows[0]['result']['message']


def test_revocation_between_requests_prevents_new_dispatch(target, capsys, monkeypatch):
    seen = []

    async def request(settings, operation, parameters, **kwargs):
        seen.append(True)
        usage_reporting.consent(settings.directory, False)
        return {'ok': True}

    monkeypatch.setattr(mcp_server, 'request', request)
    code, rows, _ = run(target, capsys, monkeypatch, [QUERY, dict(QUERY, id='last')])
    assert code == 2 and seen == [True] and rows[-1]['exit_code'] == 2


def test_file_output_reserved_once_and_progress_kept_separate(target, capsys, monkeypatch):
    calls = []

    async def request(settings, operation, parameters, **kwargs):
        calls.append(operation)
        if operation == 'job.submit':
            return dict(job_id='x', state='queued')
        return dict(id='x', state='finished', result_state='needs_review', requires_attention=True)

    monkeypatch.setattr(mcp_server, 'request', request)
    path = target.directory / 'requests.jsonl'
    output = target.directory / 'results.jsonl'
    request_row = dict(id='submit', tool='eda_schematic_page_create', wait=10,
                       arguments=dict(session='s', project_id='p', document_id='d', name='新图', schematic_id='a'))
    path.write_text(json.dumps(request_row) + '\n' + json.dumps(QUERY), encoding='utf-8-sig')
    args = ['pipe', '--input', str(path), '--output', str(output), '--progress']
    assert tool_command(args, target) == 3
    result = json.loads(output.read_text(encoding='utf8'))
    assert result['exit_code'] == 3 and result['result']['job_id'] == 'x'
    assert [json.loads(l)['state'] for l in capsys.readouterr().err.splitlines()] == ['queued','finished']
    assert tool_command(args, target) == 2
    assert calls == ['job.submit', 'job.status']


def test_invalid_job_identifier_never_appears_in_receipt(target, capsys, monkeypatch):
    bad = dict(id='bad', tool='engineering_job_status', arguments=dict(job_id={'private': 'untrusted'}))
    code, rows, err = run(target, capsys, monkeypatch, [bad])
    assert code == 2 and 'untrusted' not in str(rows) + err and 'job_id' not in rows[0]['result']


def test_default_wait_and_explicit_zero_are_independent(target, capsys, monkeypatch):
    seen = []

    async def request(settings, operation, parameters, **kwargs):
        seen.append(operation)
        if operation == 'job.submit':
            return dict(job_id=str(len(seen)), state='queued')
        return dict(id='2', state='finished', result_state='created')

    monkeypatch.setattr(mcp_server, 'request', request)
    row = dict(id='first', tool='eda_schematic_page_create', arguments=dict(
        session='s', project_id='p', document_id='d', name='新图', schematic_id='a'))
    code, rows, err = run(target, capsys, monkeypatch, [dict(row, wait=0), dict(row, id='second')])
    assert code == 0 and not err and seen == ['job.submit', 'job.submit', 'job.status']
    assert [r['result']['state'] for r in rows] == ['queued', 'finished']

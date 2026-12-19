import asyncio
import json
import sys

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service

OWNER = {'id': 'python-test-owner', 'name': 'Python test'}


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from exiaor_eda_mcp.python_execution import PythonExecutions
    monkeypatch.setattr('exiaor_eda_mcp.python_execution.runtime_executable', lambda: sys.executable)
    service = Service(Settings(tmp_path, 0, 'test-not-for-worker'))
    return service.python_executions


async def finished(runner, code, **parameters):
    submitted = await runner.submit({'code': code, **parameters}, OWNER)
    await asyncio.wait_for(runner.tasks[submitted['execution_id']], 15)
    return runner.status(submitted['execution_id'], OWNER)


async def test_python_json_unicode_and_print_do_not_corrupt_tool_protocol(runner):
    value = await finished(runner, 'print("中文输出")\nr = exiaor_eda_mcp.call("eda_sessions")\nresult = {"n": inputs["n"] * 2, "version": r["version"]}',
                           inputs={'n': 21}, allowed_tools=['eda_sessions'])
    assert value['state'] == 'completed'
    assert value['result']['n'] == 42
    assert value['result']['version']
    assert value['stdout'] == '中文输出\n'
    assert value['calls'][0]['tool'] == 'eda_sessions'
    assert value['calls'][0]['state'] == 'completed'


async def test_python_exception_is_reported_and_service_survives(runner):
    failure = await finished(runner, 'print("before")\nraise ValueError("bad input")')
    assert failure['state'] == 'failed'
    assert 'ValueError: bad input' in failure['error']
    assert failure['stdout'] == 'before\n'
    success = await finished(runner, 'result = 7')
    assert success['result'] == 7


async def test_python_stdout_flood_is_drained_and_bounded(runner):
    result = await finished(runner, 'print("x" * 1500000)\nresult = "done"')
    assert result['state'] == 'completed'
    assert result['stdout_truncated'] is True
    assert len(result['stdout'].encode()) <= 8192
    report = runner.service.store.get(result['artifact_id'])
    assert len(report['stdout'].encode()) <= 1024 * 1024


async def test_timeout_terminates_worker_without_blocking_backend(runner):
    result = await finished(runner, 'while True: pass', timeout_seconds=1)
    assert result['state'] == 'timed_out'
    assert (await finished(runner, 'result = 1'))['result'] == 1


async def test_execution_status_and_cancel_belong_to_original_client(runner):
    submitted = await runner.submit({'code': 'import time; time.sleep(30)'}, OWNER)
    key = submitted['execution_id']
    stranger = {'id': 'other', 'name': 'Other'}
    with pytest.raises(ValueError, match='owner'):
        runner.status(key, stranger)
    with pytest.raises(ValueError, match='owner'):
        runner.cancel(key, stranger)
    runner.cancel(key, OWNER)
    await asyncio.wait_for(runner.tasks[key], 10)
    assert runner.status(key, OWNER)['state'] == 'cancelled'


async def test_python_artifacts_and_generated_files(runner):
    key = runner.service.store.save('test', {'values': [1, 2, 3]})
    result = await finished(runner, 'from pathlib import Path\nPath("结果.txt").write_text("测试", encoding="utf-8")\nresult = sum(artifacts["data"]["values"])',
                            artifact_inputs={'data': key})
    assert result['result'] == 6
    assert result['files'][0]['name'] == '结果.txt'
    assert result['files'][0]['bytes'] == 6


async def test_large_artifact_projection_enters_worker_without_loading_whole_input(runner):
    key = runner.service.store.save('large-fixture', {'text': 'x' * (9 * 1024 * 1024), 'numbers': [1, 2, 3]})
    value = await finished(runner, 'result = {"text": artifacts["part"]["text"], "next": artifacts["part"]["next_offset"]}',
                           artifact_inputs={'part': {'artifact_id': key, 'path': ['text'], 'offset': 1024, 'limit': 12}})
    assert value['state'] == 'completed' and value['result'] == {'text': 'x' * 12, 'next': 1036}


async def test_python_preflight_reports_budget_and_capacity_without_registering_execution(runner):
    key = runner.service.store.save('preflight-fixture', {'text': 'abc' * 100})
    report = await runner.preflight({'code': 'result = 1', 'artifact_inputs': {'part': {
        'artifact_id': key, 'path': ['text'], 'limit': 7}}}, OWNER)
    assert report['state'] == 'ready' and report['available_slots'] == 2
    assert report['input_bytes'] < 1024 and report['input_limit_bytes'] == 8 * 1024 * 1024
    assert report['artifact_pages']['part']['next_offset'] == 7
    assert report['job_slots_available'] == 4
    assert report['eda_coordination'] == {'active': [], 'queued': [], 'leases': [], 'blocks': []}
    assert not runner.tasks and not runner.active
    assert runner.service.store.db.execute('SELECT count(*) FROM python_executions').fetchone()[0] == 0
    assert not (runner.service.settings.directory / 'python-executions').exists()


async def test_python_preflight_rejects_oversize_before_worker_and_offers_artifact_paging(runner):
    report = await runner.preflight({'code': 'result = 1', 'inputs': {'huge': 'x' * (8 * 1024 * 1024)}}, OWNER)
    assert report['state'] == 'rejected' and '8 MiB' in report['reason']
    assert report['next_action'] == 'project_artifact_inputs'
    assert not runner.tasks and not (runner.service.settings.directory / 'python-executions').exists()


async def test_full_large_artifact_is_rejected_from_size_metadata_before_decoding(runner, monkeypatch):
    # Highly repetitive 9 MiB JSON compresses easily into CAS blobs; prepare() must still reject from raw_bytes metadata without calling Store.get.
    key = runner.service.store.save('large-input', {'text': 'x' * (9 * 1024 * 1024)})
    assert runner.service.store.storage_usage()['cas_unique_blobs'] == 1
    def forbid_materialization(artifact):
        raise AssertionError('Oversized artifacts must be rejected before Store.get materializes them')
    monkeypatch.setattr(runner.service.store, 'get', forbid_materialization)
    report = await runner.preflight({'code': '', 'artifact_inputs': {'large': key}}, OWNER)
    assert report['state'] == 'rejected' and report['next_action'] == 'project_artifact_inputs'


@pytest.mark.parametrize('selection', [
    {'artifact_id': 'missing', 'path': ['text'], 'limit': 9000},
    {'artifact_id': 'missing', 'path': [True], 'limit': 10},
    {'artifact_id': 'missing', 'path': [], 'offset': -1},
    {'artifact_id': 'missing', 'path': [], 'extra': True},
])
async def test_projection_validation_happens_before_any_worker_or_native_dispatch(runner, selection):
    report = await runner.preflight({'code': '', 'artifact_inputs': {'part': selection}}, OWNER)
    assert report['state'] == 'rejected'
    assert not runner.tasks


async def test_python_preflight_validates_tool_names_and_cannot_bypass_capacity(runner):
    bad = await runner.preflight({'code': '', 'allowed_tools': ['missing_tool']}, OWNER)
    assert bad['state'] == 'rejected' and 'Unknown allowed_tools' in bad['reason']
    first = await runner.submit({'code': 'import time; time.sleep(30)'}, OWNER)
    second = await runner.submit({'code': 'import time; time.sleep(30)'}, OWNER)
    try:
        report = await runner.preflight({'code': 'result = 1'}, OWNER)
        assert report['state'] == 'busy' and report['available_slots'] == 0
        assert report['next_action'] == 'wait_for_execution_status'
        with pytest.raises(ValueError, match='two Python'):
            await runner.submit({'code': 'result = 1'}, OWNER)
    finally:
        for row in (first, second): runner.cancel(row['execution_id'], OWNER)
        await asyncio.gather(*(runner.tasks[row['execution_id']] for row in (first, second)))


async def test_tool_allowlist_and_reserved_identity_cannot_be_bypassed(runner):
    denied = await finished(runner, 'result = exiaor_eda_mcp.call("eda_sessions")')
    assert denied['state'] == 'failed' and 'allowed_tools' in denied['error']
    spoofed = await finished(runner, 'result = exiaor_eda_mcp.call("eda_sessions", _client={"id":"other"})', allowed_tools=['eda_sessions'])
    assert spoofed['state'] == 'failed' and 'internal' in spoofed['error'].lower()
    with pytest.raises(ValueError, match='recursive'):
        await runner.submit({'code': '', 'allowed_tools': ['python_execute']}, OWNER)


async def test_sdk_reuses_existing_schema_and_original_owner(runner):
    result = await finished(runner, 'result = exiaor_eda_mcp.call("artifact_slice", artifact_id="missing", limit=9000)', allowed_tools=['artifact_slice'])
    assert result['state'] == 'failed'
    assert result['calls'][0]['state'] == 'failed'
    schema = await finished(runner, 'result = exiaor_eda_mcp.schema("eda_sessions")', allowed_tools=['eda_sessions'])
    assert schema['result']['name'] == 'eda_sessions'


async def test_cancel_preserves_in_flight_tool_receipt(runner):
    entered, release = asyncio.Event(), asyncio.Event()
    original = runner.service.dispatch
    async def dispatch(operation, parameters):
        if operation == 'status':
            assert parameters['_client']['id'] == OWNER['id']
            entered.set()
            await release.wait()
            return {'accepted': True}
        return await original(operation, parameters)
    runner.service.dispatch = dispatch
    submitted = await runner.submit({'code': 'result = exiaor_eda_mcp.call("eda_sessions")', 'allowed_tools': ['eda_sessions']}, OWNER)
    key = submitted['execution_id']
    await asyncio.wait_for(entered.wait(), 5)
    runner.cancel(key, OWNER)
    release.set()
    await asyncio.wait_for(runner.tasks[key], 10)
    value = runner.status(key, OWNER)
    assert value['state'] == 'cancelled'
    assert value['calls'][0]['state'] == 'completed'
    assert value['calls'][0]['result'] == {'accepted': True}


async def test_malformed_arguments_and_concurrency_are_rejected(runner):
    for payload in ({'code': 'x' * (128 * 1024 + 1)}, {'code': '', 'timeout_seconds': True},
                    {'code': '', 'inputs': {'x': float('nan')}}):
        with pytest.raises(ValueError):
            await runner.submit(payload, OWNER)
    a = await runner.submit({'code': 'import time; time.sleep(30)'}, OWNER)
    b = await runner.submit({'code': 'import time; time.sleep(30)'}, OWNER)
    with pytest.raises(ValueError, match='two'):
        await runner.submit({'code': ''}, OWNER)
    tasks = list(runner.tasks.values())
    runner.cancel(a['execution_id'], OWNER)
    runner.cancel(b['execution_id'], OWNER)
    await asyncio.gather(*tasks)


async def test_worker_system_exit_and_non_json_results_fail_explicitly(runner):
    assert (await finished(runner, 'raise SystemExit(4)'))['state'] == 'failed'
    value = await finished(runner, 'result = {1,2,3}')
    assert value['state'] == 'failed'
    assert 'JSON' in value['error']


async def test_real_embedded_runtime_and_service_routes(runner, monkeypatch):
    from exiaor_eda_mcp.python_runtime import runtime_executable
    monkeypatch.setattr('exiaor_eda_mcp.python_execution.runtime_executable', runtime_executable)
    service = runner.service
    submitted = await service.dispatch('python.submit', {'code': 'import sys\nresult = {"version": list(sys.version_info[:3]), "sessions": exiaor_eda_mcp.call("eda_sessions")}',
                                      'allowed_tools': ['eda_sessions'], '_client': OWNER})
    await runner.tasks[submitted['execution_id']]
    result = await service.dispatch('python.status', {'execution_id': submitted['execution_id'], '_client': OWNER})
    assert result['state'] == 'completed'
    assert result['result']['version'] == [3, 15, 2]
    assert result['result']['sessions']['sessions'] == []


async def test_backend_stop_refuses_active_execution(runner):
    value = await runner.submit({'code': 'import time; time.sleep(30)'}, OWNER)
    with pytest.raises(ValueError, match='active Python'):
        await runner.service.dispatch('stop', {})
    task = runner.tasks[value['execution_id']]
    runner.cancel(value['execution_id'], OWNER)
    await task


async def test_sdk_write_tool_keeps_schema_validation_and_owner(runner):
    received = []
    original = runner.service.dispatch
    async def dispatch(operation, parameters):
        if operation == 'netlabel.modify':
            received.append(parameters)
            return {'state': 'verified', 'new_net': parameters['new_net']}
        return await original(operation, parameters)
    runner.service.dispatch = dispatch
    result = await finished(runner, 'result = exiaor_eda_mcp.call("netlabel_modify", session="s", project_id="p", document_id="d", primitive_id="e1", new_net="TEST")',
                            allowed_tools=['netlabel_modify'])
    assert result['state'] == 'completed'
    assert result['result']['new_net'] == 'TEST'
    assert received == [{'session': 's', 'project_id': 'p', 'document_id': 'd', 'primitive_id': 'e1', 'new_net': 'TEST', '_client': OWNER}]
    by_dict = await finished(runner, 'result = exiaor_eda_mcp.call("netlabel_modify", {"session": "s", "project_id": "p", "document_id": "d", "primitive_id": "e1", "new_net": "DICT_OK"})',
                             allowed_tools=['netlabel_modify'])
    assert by_dict['state'] == 'completed' and by_dict['result']['new_net'] == 'DICT_OK'
    mixed = await finished(runner, 'result = exiaor_eda_mcp.call("netlabel_modify", {"session": "s"}, new_net="BAD")',
                           allowed_tools=['netlabel_modify'])
    assert mixed['state'] == 'failed' and 'TypeError' in mixed['error']


async def test_success_cleans_descendant_inheriting_output_pipes(runner):
    value = await finished(runner, 'import subprocess, sys\nsubprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\nresult = "parent complete"', timeout_seconds=2)
    assert value['state'] == 'completed'
    assert value['result'] == 'parent complete'


async def test_invalid_utf8_output_remains_within_retention_limit(runner):
    value = await finished(runner, 'import sys\nsys.stdout.buffer.write(b"\\xff" * 600000)')
    report = runner.service.store.get(value['artifact_id'])
    assert len(report['stdout'].encode('utf-8')) <= 1024 * 1024
    assert report['stdout_truncated']


@pytest.mark.parametrize(('tool', 'operation', 'arguments'), [
    ('schematic_view_image', 'visual.image', {'session': 's', 'document_id': 'd'}),
    ('pcb_view_image', 'visual.image', {'session': 's', 'document_id': 'd'}),
    ('library_preview', 'library.preview', {'plan_id': 'p'}),
])
async def test_sdk_large_images_are_packed_after_tool_wrapper(runner, tool, operation, arguments):
    import base64
    data = base64.b64encode(b'image bytes' * 6000).decode('ascii')
    original = runner.service.dispatch
    async def dispatch(name, parameters):
        if name == operation:
            return {'base64': data, 'mime': 'image/png'}
        return await original(name, parameters)
    runner.service.dispatch = dispatch
    value = await finished(runner, 'result = exiaor_eda_mcp.call(inputs["tool"], **inputs["arguments"])',
                           inputs={'tool': tool, 'arguments': arguments}, allowed_tools=[tool])
    assert value['state'] == 'completed', value.get('error')
    content = runner.service.store.get(value['result']['artifact_id'])['content']
    assert any(block.get('type') == 'image' and block['data'] == data for block in content)


async def test_sdk_unwraps_wrapped_tool_errors_and_wait_job_timeout(runner):
    failed = await finished(runner, 'result = exiaor_eda_mcp.call("artifact_slice", {"artifact_id": "nonexistent_probe"})',
                            allowed_tools=['artifact_slice'])
    assert failed['state'] == 'failed'
    assert failed['calls'][0]['error'].startswith('ValueError:')
    assert 'Unknown artifact: nonexistent_probe' in failed['calls'][0]['error']
    assert 'UnexpectedToolError' not in failed['calls'][0]['error']
    assert 'ValueError: Unknown artifact: nonexistent_probe' in failed['error']

    original = runner.service.dispatch
    polls = 0

    async def dispatch(operation, parameters):
        nonlocal polls
        if operation == 'job.status':
            if parameters['job_id'] == 'job-hang':
                return {'job_id': 'job-hang', 'state': 'running'}
            polls += 1
            return {'job_id': parameters['job_id'], 'state': 'running' if polls < 3 else 'finished'}
        return await original(operation, parameters)

    runner.service.dispatch = dispatch
    timed_out = await finished(
        runner,
        'result = exiaor_eda_mcp.wait_job("job-hang", poll_seconds=0.1, timeout_seconds=0.15)',
        allowed_tools=['engineering_job_status'],
    )
    assert timed_out['state'] == 'failed' and 'Timed out waiting for job job-hang' in timed_out['error']

    polls = 0
    completed = await finished(
        runner,
        'result = exiaor_eda_mcp.wait_job("job-ok", poll_seconds=0.1, timeout_seconds=5.0)',
        allowed_tools=['engineering_job_status'],
    )
    assert completed['state'] == 'completed' and completed['result']['state'] == 'finished'


async def test_sdk_formats_is_error_text_content_cleanly(runner, monkeypatch):
    from mcp.types import TextContent
    from types import SimpleNamespace
    import exiaor_eda_mcp.mcp_server as mcp_server_mod

    original_create = mcp_server_mod.create_server

    async def fake_call_tool(name, arguments):
        return SimpleNamespace(is_error=True, content=[TextContent(type='text', text='Clean domain error')], structured_content=None)

    def wrapped_create(settings, request_handler=None):
        server = original_create(settings, request_handler=request_handler)
        monkeypatch.setattr(server, 'call_tool', fake_call_tool)
        return server

    monkeypatch.setattr(mcp_server_mod, 'create_server', wrapped_create)
    failed = await finished(runner, 'result = exiaor_eda_mcp.call("eda_sessions")', allowed_tools=['eda_sessions'])
    assert failed['state'] == 'failed'
    assert failed['calls'][0]['error'] == 'RuntimeError: Clean domain error'

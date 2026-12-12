"""Test bundled GUI autostart and MCP CLI against an isolated local profile."""
import asyncio
import argparse
import base64
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile

from mcp import Client, StdioServerParameters
from exiaor_eda_mcp import __version__
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.transport import request
from verify_windows_bundle_lcsc import TOOLS as MARKET_TOOLS, seed_market, verify_market
from verify_windows_bundle_lifetime import verify_stdio_backend_lifetime


LIBRARY_TOOLS = {
    'schematic_drc', 'drc_findings', 'python_runtime_info', 'python_execute',
    'python_execution_status', 'python_execution_cancel',
    'library_libraries', 'library_plan', 'library_preview', 'library_apply',
    'library_inspect', 'library_remove_test_assets',
    'library_model_search', 'library_model_inspect', 'library_model_import_plan', 'library_model_import_apply',
    'library_device_update_plan', 'library_device_update_apply',
    'library_device_footprint_plan', 'library_device_footprint_apply',
    'library_file_plan', 'library_model_fit_plan',
    'library_device_delete_plan', 'library_device_delete_apply',
    'library_symbol_inspect', 'library_symbol_edit_plan', 'library_symbol_edit_apply',
    'schematic_connected_plan', 'schematic_connected_apply', 'schematic_cleanup_plan', 'schematic_cleanup_apply',
    'schematic_review_compare', 'schematic_finding_focus', 'schematic_project_index', 'schematic_project_query',
    'schematic_export', 'eda_schematic_page_manage', 'schematic_cbb_search', 'schematic_cbb_inspect',
    'schematic_cbb_plan', 'schematic_cbb_apply',
}

AUTOMATION_TOOLS = {
    'python_execution_preflight', 'engineering_resume_plan',
    'schematic_auto_layout_plan', 'schematic_auto_layout_apply',
    'schematic_layout_view_capture', 'schematic_layout_compare', 'schematic_export_view_capture',
}


async def verify_library_preview(client, folder):
    """Exercise packaged geometry/Qt dependencies without any EDA connection.

    The UUID is deliberately a local planning placeholder. This routine never
    invokes apply or removal; its only writes are inside the temporary profile.
    """
    spec = {
        'kind': 'device', 'name': 'OTool_Test_Bundle_双脚连接器',
        'source': 'Offline packaging fixture: 2.54 mm pitch, 2 mm pads, 1 mm finished holes; not a manufacturer part.',
        'classification': ['OTool', 'BundleCheck'], 'designator': 'J',
        'symbol': {'pins': [
            {'number': '1', 'name': '输入', 'side': 'left', 'type': 'Passive'},
            {'number': '2', 'name': '输出', 'side': 'right', 'type': 'Passive'},
        ]},
        'footprint': {
            'pads': [
                {'number': '1', 'x': -1.27, 'y': 0, 'width': 2, 'height': 2, 'kind': 'tht', 'drill': 1},
                {'number': '2', 'x': 1.27, 'y': 0, 'width': 2, 'height': 2, 'kind': 'tht', 'drill': 1},
            ],
            'holes': [{'x': 0, 'y': 3, 'diameter': 1}],
            'body': {'width': 6, 'height': 8, 'chamfer': {'corner': 'bottom_left', 'size': .8}},
        },
    }
    result = await client.call_tool('library_plan', {'spec': spec, 'library_uuid': '00000000000000000000000000000000'})
    assert not result.is_error, 'Frozen MCP library_plan failed'
    plan = result.structured_content
    assert isinstance(plan, dict) and plan['state'] == 'planned' and plan['kind'] == 'device'
    assert plan['pins'] == 2 and plan['pads'] == 2 and plan['plan_id']
    from exiaor_eda_mcp.symbol_design import RULES_VERSION
    assert plan['symbol_design_review']['rules_version'] == RULES_VERSION
    assert plan['symbol_design_review']['native_visual_verified'] is False
    guidance = await client.call_tool('otool_guidance', {'topic': 'library'})
    assert not guidance.is_error and 'top_pin_reason' in guidance.structured_content['guidance']
    svg_path = Path(plan['preview_path']).resolve()
    assert svg_path.is_relative_to(folder.resolve()) and svg_path.is_file()
    svg = svg_path.read_text(encoding='utf-8')
    assert '<svg' in svg and spec['name'] in svg and '输入' in svg
    preview = await client.call_tool('library_preview', {'plan_id': plan['plan_id']})
    assert not preview.is_error, 'Frozen MCP library_preview failed'
    images = [item for item in preview.content if item.type == 'image']
    descriptions = [json.loads(item.text) for item in preview.content if item.type == 'text']
    assert len(images) == 1 and images[0].mime_type == 'image/png'
    assert len(descriptions) == 1 and descriptions[0]['plan_id'] == plan['plan_id']
    assert descriptions[0]['state'] == 'planned'
    png = base64.b64decode(images[0].data, validate=True)
    assert png[:8] == b'\x89PNG\r\n\x1a\n' and png[12:16] == b'IHDR'
    assert struct.unpack('>II', png[16:24]) == (1100, 560)
    png_path = Path(descriptions[0]['path']).resolve()
    assert png_path.is_relative_to(folder.resolve()) and png_path.read_bytes() == png
    # A real manufacturing mismatch must fail locally, before a host could write.
    invalid = json.loads(json.dumps(spec))
    invalid['footprint']['pads'][1]['number'] = '3'
    rejected = await client.call_tool('library_plan', {'spec': invalid, 'library_uuid': '00000000000000000000000000000000'})
    assert rejected.is_error, 'Pin/pad mismatch unexpectedly accepted by packaged library_plan'
    return {'plan': 'verified', 'preview': 'verified', 'png_dimensions': [1100, 560],
            'pin_pad_mismatch_rejected': True, 'eda_writes': False}


async def main(bundle_override=None, report_override=None):
    root = Path(__file__).resolve().parents[1]
    bundle = Path(bundle_override).resolve() if bundle_override else root / 'dist' / __version__ / 'OToolEDA'
    report_path = Path(report_override).resolve() if report_override else root / '.otool/windows-bundle-verification.json'
    if not bundle.resolve().is_relative_to(root) or not report_path.resolve().is_relative_to(root):
        raise ValueError('Bundle verification paths must stay inside the project')
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix='otool-exe-check-', dir=root / '.otool') as temporary:
        folder = Path(temporary)
        assert folder.resolve().is_relative_to((root / '.otool').resolve())
        from exiaor_eda_mcp.usage_reporting import consent
        consent(folder, True)
        stdio_lifetime = await verify_stdio_backend_lifetime(bundle, folder)
        # A populated profile exposed the 0.1.87 dashboard failure: DRC warnings
        # are integer counts rather than the lists used by earlier workflows.
        from exiaor_eda_mcp.store import Store
        seed = Store(folder)
        try:
            seed_market(seed, folder)
            seed.job('bundle-drc-history', {'id': 'bundle-drc-history', 'state': 'finished',
                     'operation': 'schematic.drc', 'document_id': 'offline', 'client': {},
                     'progress': {}, 'result': {'state': 'violations_found', 'warnings': 31}})
        finally:
            seed.db.close()
        env = {**os.environ, 'EXIAOR_TELEMETRY':'0', 'EXIAOR_UPDATE_CHECK':'0', 'OTOOL_DATA_DIR': str(folder), 'OTOOL_PORT': str(port),
               'CODEX_HOME': str(folder / 'codex'),
               'PYINSTALLER_RESET_ENVIRONMENT': '1', 'OTOOL_DEBUG_STARTUP': '1'}
        env.update(PATH=str(Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'System32'),
                   PYTHONHOME=str(folder / 'missing-python'), PYTHONPATH=str(folder / 'missing-python-path'))
        env.pop('QT_QPA_PLATFORM', None)
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        process_log = (folder / 'process.log').open('wb')
        gui = subprocess.Popen([str(bundle / 'OTool-EDA.exe')], env=env,
                               startupinfo=startup,
                               creationflags=subprocess.CREATE_NO_WINDOW, stdout=process_log, stderr=process_log)
        config = None
        status = None
        try:
            for _ in range(100):
                if gui.poll() is not None:
                    detail = (folder / 'desktop.log').read_text(encoding='utf-8') if (folder / 'desktop.log').exists() else ''
                    raise RuntimeError(f'Bundled GUI exited during startup: {detail[-3000:]}')
                if (folder / 'token').exists():
                    config = Settings(folder, port, (folder / 'token').read_text().strip())
                    try:
                        status = await request(config, 'dashboard.state', autostart=False)
                        break
                    except OSError:
                        pass
                await asyncio.sleep(.15)
            if status is None:
                detail = (folder / 'desktop.log').read_text(encoding='utf-8') if (folder / 'desktop.log').exists() else ''
                for name in ['startup-trace.log', 'service.log', 'process.log']:
                    if (folder / name).exists():
                        detail += '\n' + name + '\n' + (folder / name).read_text(encoding='utf-8', errors='replace')
                detail += '\nfiles: ' + repr([f.name for f in folder.iterdir()])
                raise RuntimeError(f'Bundled GUI did not start a functional service: {detail[-3000:]}')
            assert status['service']['version'] == __version__
            assert status['sessions'] == []
            historical = next(job for job in status['jobs'] if job['id'] == 'bundle-drc-history')
            assert historical['summary'] == '已完成，31 条提示'
            assert historical['result_state'] == 'violations_found'
            expected_runtime = json.loads((root / 'dist' / __version__ / 'updates/latest.json').read_text(encoding='utf-8'))['version']
            assert status['updates']['published']['version'] == expected_runtime
            shell_status = await request(config, 'update.status', autostart=False)
            assert shell_status['shell']['published']['version'] == __version__
            assert shell_status['shell']['published']['runtime_sha256'] == shell_status['published']['sha256']
            assert shell_status['shell']['hosts'] == [] and shell_status['shell']['error'] is None
            async with Client(StdioServerParameters(command=str(bundle / 'OTool-EDA-CLI.exe'), args=['serve'], env=env)) as client:
                listed = (await client.list_tools()).tools
                available = {t.name for t in listed}
                assert {'eda_documents', 'eda_document_activate', 'eda_document_claim', 'eda_coordination'} <= available
                assert {'extension_shell_update', 'extension_update_status'} <= available
                shell_tool = next(t for t in listed if t.name == 'extension_shell_update')
                assert shell_tool.input_schema['properties']['action']['enum'] == ['apply', 'reload', 'self_test', 'rollback_test']
                assert shell_tool.annotations.read_only_hint is False
                offline_shell = await client.call_tool('extension_shell_update', {'session': 'offline'})
                assert offline_shell.is_error, 'Shell maintenance requires a real paired host'
                assert LIBRARY_TOOLS <= available, f'Missing library MCP tools: {sorted(LIBRARY_TOOLS - available)}'
                assert AUTOMATION_TOOLS <= available, f'Missing automation MCP tools: {sorted(AUTOMATION_TOOLS - available)}'
                layout_capture = next(t for t in listed if t.name == 'schematic_layout_view_capture')
                capture_properties = layout_capture.input_schema['properties']
                assert capture_properties['capture_method']['enum'] == ['viewport', 'native_svg_projection']
                assert {'pixel_width', 'pixel_height', 'font_profile_id'} <= capture_properties.keys()
                export_capture = next(t for t in listed if t.name == 'schematic_export_view_capture')
                assert export_capture.annotations.read_only_hint is False
                assert MARKET_TOOLS <= available
                assert {'component_inspect_instance', 'component_pin_no_connect', 'schematic_text_patch'} <= available
                assert {'component_search', 'component_search_more', 'component_compare'} <= available
                assert {'otool_tool_catalog', 'library_model_search_more'} <= available
                assert not any(name.startswith('board_lab_') for name in available), 'Experimental board_lab tools must default OFF'
                nav_tool = next(t for t in listed if t.name == 'workbench_navigate')
                nav_page_enum = next(b['enum'] for b in nav_tool.input_schema['properties']['page']['anyOf'] if 'enum' in b)
                assert 'board_lab' not in nav_page_enum
                disabled_board_call = await client.call_tool('board_lab_library', {})
                assert disabled_board_call.is_error, 'Disabled experimental tool must be refused'
                directory = await client.call_tool('otool_tool_catalog', {'domain':'pcb'})
                assert not directory.is_error and len(directory.structured_content['items']) == 10 and directory.structured_content['total'] == 18
                rejected_geometry = await client.call_tool('schematic_component_transform_plan', {
                    'session':'offline', 'project_id':'offline', 'document_id':'offline',
                    'changes':[{'primitive_id':'part','x':False}]})
                assert rejected_geometry.is_error
                assert {'schematic_port_layout_plan', 'schematic_port_layout_apply'} <= available
                assert {'engineering_workflow_submit', 'engineering_job_steps', 'performance_read',
                        'storage_usage', 'artifact_slice', 'otool_guidance', 'activity_query'} <= available
                result = await client.call_tool('api_search', {'query': 'getPrimitivesBBox'})
                assert not result.is_error and result.structured_content['total'] >= 2
                result = await client.call_tool('eda_sessions')
                assert not result.is_error and result.structured_content['version'] == __version__
                assert result.structured_content['sessions'] == []
                library = await verify_library_preview(client, folder)
                market = await verify_market(client, folder)
                observability = await verify_observability(client, folder)
                python_executor = await verify_python_executor(client, folder)
                executor_budget = await verify_executor_budget(client, folder)
                isolated = await request(config, 'dashboard.state', autostart=False)
                assert isolated['sessions'] == [], 'The isolated package check must not connect to live EDA'
            report = {'state': 'verified', 'version': __version__, 'market': market, 'gui_stayed_running': True,
                      'drc_history_dashboard_verified': True,
                      'gui_started_backend': True, 'bundled_updates_loaded': True, 'mcp_stdio_verified': True,
                      'shell_publication_verified': True, 'shell_tool_schema_verified': True, 'offline_shell_write_refused': True,
                      'isolated_profile': True, 'mcp_tools': len(available),
                      'experimental_board_lab_default_off': True,
                      'library_tools': sorted(LIBRARY_TOOLS), 'library_offline_check': library,
                      'observability_offline_check': observability,
                      'python_executor': python_executor,
                      'stdio_backend_lifetime': stdio_lifetime,
                      'executor_budget': executor_budget,
                      'automation_tools': sorted(AUTOMATION_TOOLS),
                      'scope': 'Frozen EXEs, native Windows Qt startup and offline custom-library planning/preview; no live EDA writes'}
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
            print(json.dumps(report, indent=2))
        finally:
            # Stop the GUI poller before stopping only its isolated backend.
            gui.terminate()
            gui.wait(timeout=10)
            process_log.close()
            if config is not None and status is not None:
                await request(config, 'stop', autostart=False)
                # The service owns its log until process exit; a fixed 300ms
                # delay races Windows file cleanup on slower packaged starts.
                from exiaor_eda_mcp.local_connection import process_alive
                service_pid=status['service'].get('pid')
                for _ in range(100):
                    if not process_alive(service_pid):break
                    await asyncio.sleep(.1)
                else:raise RuntimeError('Isolated verification backend did not exit')


async def verify_observability(client, folder):
    from exiaor_eda_mcp.store import Store
    store = Store(folder)
    source = 'Offline source fixture 原理图😀\n' * 10000
    try:
        key = store.save('bundle-response-fixture', {'source': source})
    finally:
        store.db.close()
    result = await client.call_tool('artifact_read', {'artifact_id': key})
    assert not result.is_error
    descriptor = result.structured_content['data']
    assert descriptor['response_mode'] == 'artifact'
    assert descriptor['bytes'] > 49152
    again = await client.call_tool('artifact_read', {'artifact_id': key})
    assert again.structured_content['data']['artifact_id'] == descriptor['artifact_id']
    segment = await client.call_tool('artifact_slice', {
        'artifact_id': descriptor['artifact_id'], 'path': ['source'], 'limit': 8192})
    assert not segment.is_error and segment.structured_content['text'] == source[:8192]
    assert segment.structured_content['next_offset'] == 8192
    guide = await client.call_tool('otool_guidance', {'topic': 'workflow'})
    assert not guide.is_error and 'component.place' in guide.structured_content['operations']
    timing = await client.call_tool('performance_read', {'stage': 'request', 'limit': 10})
    assert not timing.is_error and timing.structured_content['total'] > 0
    usage = await client.call_tool('storage_usage')
    assert not usage.is_error and usage.structured_content['indexed_artifacts'] > 0
    assert usage.structured_content['response_dedup_entries'] > 0
    history = await client.call_tool('activity_query', {'query': 'api_search'})
    assert not history.is_error and history.structured_content['total'] > 0
    assert any(row.get('tool_name') == 'api_search' for row in history.structured_content['items'])
    return {'large_response_reference': True, 'response_dedup': True, 'unicode_slice': True,
            'persistent_timing': True, 'storage_usage': True, 'workflow_guidance': True,
            'persistent_tool_history': True,
            'source_bytes': descriptor['bytes'], 'eda_writes': False}


async def verify_python_executor(client, folder):
    runtime = await client.call_tool('python_runtime_info')
    assert not runtime.is_error, runtime
    info = runtime.structured_content
    assert info['available'] and info['version'] == '3.15.2' and info['integrity']['valid']
    submitted = await client.call_tool('python_execute', {
        'code': 'import sys, json\nfrom pathlib import Path\nresult = {"python": list(sys.version_info[:3]), "sum": sum(inputs["values"]), "backend": otool.call("eda_sessions")["version"]}\nPath("结果.json").write_text(json.dumps(result), encoding="utf-8")\nprint("内置 Python 正常")',
        'inputs': {'values': [1, 2, 3]}, 'allowed_tools': ['eda_sessions']})
    assert not submitted.is_error, submitted
    key = submitted.structured_content['execution_id']
    for _ in range(100):
        response = await client.call_tool('python_execution_status', {'execution_id': key})
        assert not response.is_error, response
        value = response.structured_content
        if value['state'] in {'completed', 'failed', 'timed_out', 'cancelled', 'interrupted'}:
            break
        await asyncio.sleep(.1)
    assert value['state'] == 'completed', value
    assert value['result'] == {'python': [3, 15, 2], 'sum': 6, 'backend': __version__}
    assert '内置 Python 正常' in value['stdout']
    output = Path(value['files'][0]['path'])
    assert output.resolve().is_relative_to(folder.resolve())
    assert json.loads(output.read_text(encoding='utf-8')) == value['result']
    return {'version': info['version'], 'core_files_verified': info['integrity']['verified_files'],
            'sdk_backend_call': True, 'unicode_file_and_stdout': True, 'no_external_python_path': True}


async def verify_executor_budget(client, folder):
    """Exercise the frozen preflight/projection/capacity paths without EDA calls."""
    from exiaor_eda_mcp.store import Store
    store = Store(folder)
    try:
        text = '0123456789ABCDEF' * (9 * 1024 * 1024 // 16)
        key = store.save('bundle-budget-fixture', {'source': text})
        def count():
            return store.db.execute('SELECT count(*) FROM python_executions').fetchone()[0]
        before = count()
        whole = {'code':'result=1', 'artifact_inputs':{'page':key}}
        result = await client.call_tool('python_execution_preflight', whole)
        assert not result.is_error, result
        rejected = result.structured_content
        assert rejected['state'] == 'rejected' and not rejected['execution_started']
        assert rejected['next_action'] == 'project_artifact_inputs'
        result = await client.call_tool('python_execute', whole)
        assert result.is_error and count() == before
        selected = {'code':'result={"text":artifacts["page"]["text"],"next_offset":artifacts["page"]["next_offset"]}',
            'artifact_inputs':{'page':{'artifact_id':key,'path':['source'],'offset':1024,'limit':16}}}
        result = await client.call_tool('python_execution_preflight', selected)
        assert not result.is_error
        ready = result.structured_content
        assert ready['state'] == 'ready' and not ready['execution_started']
        assert ready['input_bytes'] < 8192 and ready['input_limit_bytes'] == 8 * 1024 * 1024
        assert ready['artifact_pages']['page']['total'] == len(text)
        assert ready['artifact_pages']['page']['next_offset'] == 1040
        assert 'eda_coordination' in ready and ready['job_slots_available'] == 4
        assert count() == before
        submitted = await client.call_tool('python_execute', selected)
        assert not submitted.is_error
        for _ in range(100):
            status = await client.call_tool('python_execution_status', {'execution_id':submitted.structured_content['execution_id']})
            assert not status.is_error
            if status.structured_content['state'] in {'completed','failed','timed_out','cancelled','interrupted'}:
                break
            await asyncio.sleep(.1)
        assert status.structured_content['state'] == 'completed'
        assert status.structured_content['result'] == {'text':text[1024:1040],'next_offset':1040}
        active = []
        try:
            for _ in range(2):
                result = await client.call_tool('python_execute', {
                    'code':'import time\ntime.sleep(240)\nresult=1', 'timeout_seconds':300})
                assert not result.is_error
                active.append(result.structured_content['execution_id'])
            registered = count()
            result = await client.call_tool('python_execution_preflight', {'code':'result=1'})
            assert not result.is_error
            busy = result.structured_content
            assert busy['state'] == 'busy' and busy['available_slots'] == 0
            assert set(busy['active_execution_ids']) == set(active)
            assert busy['next_action'] == 'wait_for_execution_status'
            assert not busy['execution_started'] and count() == registered
            result = await client.call_tool('python_execute', {'code':'result=1'})
            assert result.is_error and count() == registered
        finally:
            for execution in active:
                await client.call_tool('python_execution_cancel', {'execution_id':execution})
            for execution in active:
                for _ in range(100):
                    result = await client.call_tool('python_execution_status', {'execution_id':execution})
                    if result.structured_content['state'] in {'completed','failed','timed_out','cancelled','interrupted'}:
                        break
                    await asyncio.sleep(.1)
                assert result.structured_content['state'] == 'cancelled'
        return {'artifact_bytes':len(text),'projection_input_bytes':ready['input_bytes'],
            'oversize_rejected_before_registration':True,'preflight_did_not_start_execution':True,
            'bounded_projection_worker_result':True,'two_worker_capacity_enforced':True,
            'busy_preflight_next_action':'wait_for_execution_status','eda_calls':0}
    finally:
        store.db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, help='Verify this rebuilt bundle instead of the installed version directory')
    parser.add_argument('--report', type=Path, help='Save the isolated verification receipt here')
    args = parser.parse_args()
    asyncio.run(main(args.bundle, args.report))

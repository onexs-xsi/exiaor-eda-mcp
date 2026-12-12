import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server


@pytest.fixture
def routes(tmp_path):
    calls = []
    async def request(settings, operation, parameters=None, **kwargs):
        calls.append((operation, parameters or {}))
        return {'job_id': 'job', 'state': 'queued'}
    return create_server(Settings(tmp_path, 0, 'test-only'), request_handler=request), calls


async def test_auto_layout_plan_and_apply_are_persistent_jobs_with_explicit_target(routes):
    server, calls = routes
    target = {'session':'s','project_id':'p','document_id':'d'}
    await server.call_tool('schematic_auto_layout_plan', {**target, 'candidate_limit':4})
    assert calls[-1][0] == 'job.submit'
    assert calls[-1][1]['operation'] == 'schematic.auto.plan'
    assert calls[-1][1]['parameters']['candidate_limit'] == 4
    assert all(calls[-1][1]['parameters'][k] == v for k,v in target.items())
    await server.call_tool('schematic_auto_layout_apply', {**target,'plan_id':'plan'})
    assert calls[-1] == ('job.submit', {'operation':'schematic.auto.apply','parameters':{**target,'plan_id':'plan'}})


@pytest.mark.parametrize('extra', [
    {'candidate_limit': True}, {'evaluation_budget': 10001},
    {'region': {'minX':0,'maxX':1,'minY':0,'maxY':1,'extra':2}},
    {'region': {'minX':1,'maxX':0,'minY':0,'maxY':1}},
])
async def test_layout_invalid_budget_or_region_never_reaches_backend(routes, extra):
    server, calls = routes
    with pytest.raises(Exception):
        await server.call_tool('schematic_auto_layout_plan', {'session':'s','project_id':'p','document_id':'d',**extra})
    assert not calls


async def test_native_comparison_requires_explicit_lineage_and_exact_viewport(routes):
    server, calls = routes
    await server.call_tool('schematic_layout_view_capture', {'session':'s','project_id':'p','document_id':'d',
        'baseline_plan_id':'base','variant':'native','native_plan_id':'native','native_result_id':'native-result',
        'region':{'left':0,'right':100,'top':100,'bottom':0}})
    assert calls[-1][0] == 'job.submit' and calls[-1][1]['operation'] == 'schematic.auto.view'
    assert calls[-1][1]['parameters']['native_result_id'] == 'native-result'
    with pytest.raises(Exception):
        await server.call_tool('schematic_layout_view_capture', {'session':'s','project_id':'p','document_id':'d',
            'baseline_plan_id':'base','variant':'baseline','region':{'left':100,'right':0,'top':100,'bottom':0}})
    assert len(calls) == 1
    await server.call_tool('schematic_layout_compare', {'baseline_view_id':'b','custom_view_id':'c','native_view_id':'n'})
    assert calls[-1] == ('schematic.auto.compare', {'baseline_view_id':'b','custom_view_id':'c','native_view_id':'n'})


async def test_layout_projection_is_explicit_and_preserves_dimensions_and_frozen_fonts(routes):
    server, calls = routes
    args = dict(session='s', project_id='p', document_id='d', baseline_plan_id='base',
                variant='baseline', region={'left': 0, 'right': 100, 'bottom': 0, 'top': 100},
                capture_method='native_svg_projection', pixel_width=300, pixel_height=200,
                font_profile_id='shared-profile')
    await server.call_tool('schematic_layout_view_capture', args)
    assert calls == [('job.submit', {'operation': 'schematic.auto.view', 'parameters': args})]


@pytest.mark.parametrize('options', [
    {'capture_method': 'automatic_fallback'},
    {'capture_method': 'native_svg_projection', 'pixel_width': True},
    {'capture_method': 'native_svg_projection', 'pixel_width': 8192, 'pixel_height': 8192},
    {'capture_method': 'viewport', 'pixel_width': 300},
    {'capture_method': 'viewport', 'font_profile_id': 'ignored-fonts'},
])
async def test_invalid_or_unused_layout_capture_options_do_not_reach_backend(routes, options):
    server, calls = routes
    with pytest.raises(Exception):
        await server.call_tool('schematic_layout_view_capture', dict(session='s', project_id='p',
            document_id='d', baseline_plan_id='base', variant='baseline',
            region={'left': 0, 'right': 100, 'bottom': 0, 'top': 100}, **options))
    assert not calls


async def test_resume_plan_route_does_not_submit_or_apply_any_job(routes):
    server, calls = routes
    await server.call_tool('engineering_resume_plan', {'session':'s','plan_id':'partial-plan'})
    assert calls[-1] == ('recovery.plan', {'session':'s','job_id':'','plan_id':'partial-plan'})


async def test_python_preflight_route_and_projection_contract(routes):
    server, calls = routes
    await server.call_tool('python_execution_preflight', {'code':'result=1', 'artifact_inputs':{
        'part':{'artifact_id':'a','path':['text'],'offset':10,'limit':100}}})
    assert calls[-1][0] == 'python.preflight'
    assert calls[-1][1]['artifact_inputs']['part']['offset'] == 10

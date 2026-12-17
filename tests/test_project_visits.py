from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import project_delivery as delivery, project_edit_session as jobs
from test_project_delivery import project
from test_jlc_review import demo
from test_project_edit import GRAPHIC


def test_return_to_page_and_cumulative_limit(project):
    _, source, request, _ = project
    uid = request['layout']['pages'][1]['document_id']
    original = dict(document_id=uid, steps=[GRAPHIC]*6)
    other = dict(new_page='New', steps=[GRAPHIC])
    request['edits'] = [original, other, original]
    def prepare():
        return delivery.prepare(source, delivery.assets.scan(source), delivery.validate(request), 'f'*64)[1]
    targets = prepare()
    assert targets[0][0] == targets[2][0] == uid != targets[1][0]
    request['edits'].append(dict(document_id=uid, steps=[GRAPHIC]))
    with pytest.raises(ValueError, match='12 steps'):
        prepare()


@pytest.mark.parametrize('stage', ['reopening', 'saving', 'bad/private/path', None])
async def test_private_jobs_redact_native_messages(stage):
    async def submit(*args):
        return dict(job_id='a')
    service = SimpleNamespace(dispatch=submit, jobs=SimpleNamespace(tasks={}, status=lambda k: dict(
        state='failed', progress=dict(stage=stage), error='do not leak')))
    with pytest.raises(jobs.CopyError) as exc:
        await jobs._job(service, {}, 'schematic.save_reopen_verify', {})
    text = str(exc.value)
    assert 'private' not in text and 'do not leak' not in text
    assert (stage if stage in ('saving', 'reopening') else 'job') in text


async def test_sessions_detect_live_version_mismatch():
    from exiaor_eda_mcp import __version__, eda_core_tools
    handlers = {}

    class Registry:
        def tool(self, **kw):
            def register(function):
                handlers[function.__name__] = function
                return function
            return register

    async def request(_, operation, options):
        assert operation == 'status' and options['mcp_version'] == __version__
        return dict(version='0.0.1', sessions=[])

    eda_core_tools.register(Registry(), None, request)
    response = await handlers['eda_sessions']()
    assert response['mcp_version'] == __version__
    assert not response['version_match'] and response['reconnect_required']

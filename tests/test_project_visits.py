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


def test_twenty_four_ordered_blocks_use_previous_page_bytes(monkeypatch):
    import hashlib
    import time
    calls = []
    files = {f'sch/{n}.esch2':bytes([n]) for n in range(16)}
    before = files.copy()
    modules = [(str(i%16),dict(operation='module', steps=[GRAPHIC])) for i in range(24)]
    def edit(profile,index,doc,**kw):
        rel = f'sch/{doc}.esch2'
        data = (index.parent/rel).read_bytes()
        assert data == before[rel] + b'a' * calls.count(doc)
        calls.append(doc)
        new = data + b'a'
        response = dict(eda_version='v', state='planned', verified_page_sha256=hashlib.sha256(new).hexdigest(),
                        schematic_id='g', plan=dict(electrical=dict(before={},after={})), step_receipts=[{}])
        return response, rel, new
    monkeypatch.setattr(delivery.project_edit,'edit',edit)
    plans, receipts, _ = delivery.edit_blocks(None,'demo.eprj3',files,modules,lambda:None,None,
                                             'v',time.monotonic()+20)
    assert calls == [uid for uid,_ in modules] == [r['document_id'] for r in plans]
    assert len(receipts)==24 and files['sch/0.esch2']==before['sch/0.esch2']+b'aa'


def test_revisit_cannot_reset_page_timeout(monkeypatch):
    import hashlib
    import time
    start = time.monotonic()
    now = [start]
    calls = []
    files = {'sch/a.esch2':b'a', 'sch/b.esch2':b'b'}
    def edit(profile,index,doc,**kw):
        calls.append(doc)
        rel = f'sch/{doc}.esch2'
        new = files[rel]+b'x'
        now[0]+=301
        return dict(eda_version='v',state='planned',verified_page_sha256=hashlib.sha256(new).hexdigest(),
                    schematic_id='g',plan=dict(electrical=dict(before={},after={})),step_receipts=[{}]),rel,new
    monkeypatch.setattr(delivery,'monotonic',lambda:now[0])
    monkeypatch.setattr(delivery.host,'monotonic',lambda:now[0])
    monkeypatch.setattr(delivery.project_edit,'edit',edit)
    modules=[(doc,dict(steps=[GRAPHIC])) for doc in 'aba']
    with pytest.raises((TimeoutError,ValueError)):
        delivery.edit_blocks(None,'demo.eprj3',files,modules,lambda:None,None,'v',start+2400)
    assert calls==list('aba')

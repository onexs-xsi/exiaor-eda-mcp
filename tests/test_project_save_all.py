"""Explicit project-wide saving must preserve every auxiliary document."""
from copy import deepcopy

import pytest

from exiaor_eda_mcp.document_persistence import close_schematic
from exiaor_eda_mcp.project_save_all import project_editor_scope, prepare, verify
from test_document_persistence import Host, P, tab


class ProjectHost(Host):
    def __init__(self):
        super().__init__()
        self.tree['tabs'] += [tab('c', schematic='other'), {
            'tabId': 'pcb@project', 'data': {'doctype': 3, 'pid': 'project'}}]
        self.sources.update(c='fp-c', pcb='fp-pcb')
        self.captured = []; self.drift = None; self.expand = False
        self.workflows.check_target = self.check

    async def check(self, p):
        assert self.active == p['document_id']
        return {'uuid': self.active, 'parentProjectUuid': 'project',
                'tabId': self.active+'@project', 'documentType': 3 if self.active == 'pcb' else 1}

    async def capture(self, p):
        self.captured.append((p['document_id'], p.get('kind')))
        return await super().capture(p)

    async def backup(self, p):
        self.captured.append((p['document_id'], p.get('kind')))
        return await super().backup(p)

    async def api(self, p, path, args=None, *, result_projection=None):
        value = await super().api(p, path, args, result_projection=result_projection)
        if path == 'sch_Document.save':
            if self.drift:
                self.sources[self.drift] = 'unexpected change'
            if self.expand:
                self.tree['tabs'].append(tab('new', schematic='other'))
        return value


@pytest.mark.asyncio
async def test_explicit_opt_in_backs_up_verifies_and_keeps_auxiliary_schematic_and_pcb():
    host = ProjectHost()
    result = await close_schematic(host, {**P, 'allow_project_save_all': True})
    assert result['closed'] and result['saved'] and result['verified']
    assert result['save_scope_document_ids'] == ['a', 'b', 'c', 'pcb']
    assert set(result['backup_ids']) == {'a', 'b', 'c', 'pcb'}
    assert ('pcb', 'pcb') in host.captured and ('c', 'sch') in host.captured
    assert host.calls.count('sch_Document.save') == host.calls.count('dmt_EditorControl.closeDocument') == 1
    assert {t['tabId'] for t in host.tree['tabs']} == {'b@project', 'c@project', 'pcb@project'}


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['c', 'pcb'])
async def test_auxiliary_source_drift_after_save_blocks_close_without_retry(drift):
    host = ProjectHost(); host.drift = drift
    with pytest.raises(ValueError, match='source drift'):
        await close_schematic(host, {**P, 'allow_project_save_all': True})
    assert host.calls.count('sch_Document.save') == 1
    assert 'dmt_EditorControl.closeDocument' not in host.calls


@pytest.mark.asyncio
async def test_new_tab_during_save_blocks_close():
    host = ProjectHost(); host.expand = True
    with pytest.raises(ValueError, match='scope proof'):
        await close_schematic(host, {**P, 'allow_project_save_all': True})
    assert host.calls.count('sch_Document.save') == 1
    assert 'dmt_EditorControl.closeDocument' not in host.calls


@pytest.mark.asyncio
async def test_opt_in_does_not_allow_foreign_project_or_library_editors():
    for bad in [tab('foreign', project='other'),
                {'tabId': 'symbol@project', 'data': {'doctype': 2, 'pid': 'project'}}]:
        host = ProjectHost(); host.tree['tabs'].append(bad)
        with pytest.raises(ValueError, match='foreign or unsupported'):
            await close_schematic(host, {**P, 'allow_project_save_all': True})
        assert 'sch_Document.save' not in host.calls


@pytest.mark.asyncio
async def test_default_still_refuses_cross_schematic_scope():
    host = ProjectHost()
    with pytest.raises(ValueError, match='outside'):
        await close_schematic(host, P)
    assert 'sch_Document.save' not in host.calls


@pytest.mark.asyncio
async def test_project_proof_must_be_complete_exact_and_still_authorized():
    host = ProjectHost(); p = {**P, 'allow_project_save_all': True}
    proof = await prepare(host.workflows, p)
    damaged = deepcopy(proof); damaged['backup_ids'].pop('pcb')
    with pytest.raises(ValueError, match='incomplete'):
        await verify(host.workflows, p, damaged)
    with pytest.raises(ValueError, match='explicit'):
        await verify(host.workflows, P, proof)
    assert 'sch_Document.save' not in host.calls


@pytest.mark.parametrize('change', [
    {'tabId': 'pcb@foreign'},
    {'data': {'doctype': 3, 'pid': 'project', 'data-model-sheet-uuid': 'wrong'}},
    {'data': {'doctype': 1, 'pid': 'project'}},
])
def test_project_tab_metadata_contradictions_are_rejected(change):
    pcb = {'tabId': 'pcb@project', 'data': {'doctype': 3, 'pid': 'project'}}
    with pytest.raises(ValueError):
        project_editor_scope({'tabs': [tab(), {**pcb, **change}]}, 'project', 'a')


@pytest.mark.asyncio
async def test_failed_save_never_closes_or_retries():
    host = ProjectHost(); host.save_ok = False
    with pytest.raises(ValueError, match='not confirmed'):
        await close_schematic(host, {**P, 'allow_project_save_all': True})
    assert host.calls.count('sch_Document.save') == 1
    assert 'dmt_EditorControl.closeDocument' not in host.calls

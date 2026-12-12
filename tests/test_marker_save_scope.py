"""Current V4 Save All is bounded and proved even without dirty flags."""
from types import SimpleNamespace
import pytest
from test_document_persistence import Host, P, tab
from exiaor_eda_mcp.document_persistence import prepare_schematic_save, save_prepared_schematic

def host_and_workflows():
    host=Host();host.workflows.service=host
    return host,host.workflows

@pytest.mark.asyncio
async def test_current_host_without_dirty_flags_backs_up_all_and_saves_once():
    host,w=host_and_workflows();proof=await prepare_schematic_save(w,P)
    host.sources['a']='edited-a'
    result=await save_prepared_schematic(w,P,proof,'edited-a')
    assert result['saved'] and result['save_scope_document_ids']==['a','b']
    assert result['backup_ids']=={'a':'backup-a','b':'backup-b'}
    assert result['source_fingerprints']=={'a':'edited-a','b':'fp-b'}
    assert host.calls.count('sch_Document.save')==1 and host.active=='a'

@pytest.mark.asyncio
@pytest.mark.parametrize('bad',[tab('b',project='foreign'),tab('b',schematic='other'),dict(tabId='pcb',data=dict(doctype=3))])
async def test_foreign_save_scope_is_refused_before_mutation(bad):
    host,w=host_and_workflows();host.tree['tabs']=[tab(),bad]
    with pytest.raises(ValueError,match='outside'):await prepare_schematic_save(w,P)
    assert 'sch_Document.save' not in host.calls

@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['changed_scope','changed_target','changed_other','during_save','save_failed'])
async def test_source_or_scope_drift_refuses_or_detects_save_without_replay(failure):
    host,w=host_and_workflows();proof=await prepare_schematic_save(w,P)
    if failure=='changed_scope':host.tree['tabs'].pop()
    if failure=='changed_target':host.sources['a']='unexpected'
    if failure=='changed_other':host.sources['b']='unexpected'
    if failure=='during_save':host.change_during_save=True
    if failure=='save_failed':host.save_ok=False
    with pytest.raises(ValueError):await save_prepared_schematic(w,P,proof,'fp-a')
    assert host.calls.count('sch_Document.save')==(1 if failure in {'during_save','save_failed'} else 0)
    assert host.active=='a'

@pytest.mark.asyncio
async def test_backup_failure_restores_target_without_saving():
    host,w=host_and_workflows()
    async def failing_backup(p):raise ValueError('backup failed')
    w.backup=failing_backup
    with pytest.raises(ValueError,match='backup failed'):await prepare_schematic_save(w,P)
    assert host.active=='a' and 'sch_Document.save' not in host.calls

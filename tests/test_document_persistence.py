"""Saving must never close an unverified or foreign-scope document."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from exiaor_eda_mcp.document_persistence import close_schematic,save_scope
from exiaor_eda_mcp import document_persistence
from exiaor_eda_mcp.library_native import SYSTEM_LIBRARY

P=dict(session='host',project_id='project',document_id='a',save_before_close=True)
def tab(doc='a',project='project',schematic='sch'):
    return dict(tabId=f'{doc}@{project}',data=dict(doctype=1,pid=project,**{'data-schematic-uuid':schematic,'data-model-sheet-uuid':doc}))

def stock_preview():
    return dict(tabId='stock@'+SYSTEM_LIBRARY,title='Stock footprint',data=dict(
        doctype=4,owner=SYSTEM_LIBRARY,creator=SYSTEM_LIBRARY,pid=None))

class Host:
    def __init__(self):
        self.tree=dict(id='main',tabs=[tab('a'),tab('b')]);self.active='a'
        self.sources={'a':'fp-a','b':'fp-b'};self.calls=[];self.save_ok=True;self.change_during_save=False;self.close_ok=True
        self.reject_deep_tree=False;self.compact_override=None;self.raw_override=None;self.inventory_reads=0
        self.persistence_state='not_applicable'
        self.workflows=SimpleNamespace(api=self.api,check_target=self.check,backup=self.backup,capture=self.capture,
                                       schematic_native=self.schematic_native,
                                       service=self,store=SimpleNamespace(save=lambda *_:'audit'))
    async def activate_target(self,s,p,d,*,tab_id=None):self.active=d
    async def check(self,p):assert self.active==p['document_id']
    async def capture(self,p):return dict(fingerprint=self.sources[p['document_id']])
    async def backup(self,p):return dict(backup_id='backup-'+p['document_id'],fingerprint=self.sources[p['document_id']])
    async def schematic_native(self,p,mode,*,doc_ids):
        assert mode=='persist' and p['document_id'] in doc_ids
        self.calls.append(('persist', tuple(doc_ids)))
        return {'persistence':{'state':self.persistence_state}}
    async def api(self,p,path,args=None,*,result_projection=None):
        self.calls.append(path)
        if path=='dmt_Schematic.getCurrentSchematicInfo':return dict(uuid='sch',parentProjectUuid='project',page=[dict(uuid='a'),dict(uuid='b')])
        if path=='dmt_EditorControl.getSplitScreenTree':
            if self.reject_deep_tree:raise RuntimeError('Result nesting exceeds supported depth')
            return deepcopy(self.tree)
        if path=='dmt_EditorControl.getTabsBySplitScreenId':
            nodes=[self.tree]
            while nodes:
                node=nodes.pop();nodes.extend(node.get('children',[]))
                if node['id']==args[0]:
                    values=deepcopy(node.get('tabs',[]))
                    values=self.raw_override(values) if self.raw_override else values
                    assert result_projection=='editor-tab-identity-v1'
                    return {'projection':result_projection,'tabs':values}
            raise AssertionError(args)
        if path=='sch_Document.save':
            if self.change_during_save:self.sources['b']='changed'
            return self.save_ok
        raise AssertionError(path)
    async def call(self,s,action,p):
        if action=='documents.list':
            self.calls.append(action);self.inventory_reads+=1
            nodes=[self.tree];tabs=[]
            while nodes:
                node=nodes.pop();nodes.extend(node.get('children',[]))
                for value in node.get('tabs',[]):
                    data=value.get('data',{})
                    tabs.append(dict(tab_id=value['tabId'],type=data.get('doctype'),
                                     document_id=data.get('data-model-sheet-uuid'),project_id=data.get('pid'),
                                     split_screen_id=node['id'],unsaved=value.get('isUnSaved')))
            active=next((v for v in tabs if v['document_id']==self.active),None)
            current=({key:active[value] for key,value in (('id','document_id'),('tab_id','tab_id'),('type','type'),('project_id','project_id'))}
                     if active else None)
            result={'tabs':tabs,'warnings':[],'current':current}
            return {**result,**self.compact_override(tabs)} if self.compact_override else result
        assert action=='api.call' and p['path']=='dmt_EditorControl.closeDocument' and p['project_id']=='project'
        self.calls.append(p['path'])
        if self.close_ok:self.tree['tabs']=[v for v in self.tree['tabs'] if v['tabId']!=p['args'][0]]
        return self.close_ok

@pytest.mark.asyncio
async def test_omitted_v4_dirty_flags_require_bounded_save_and_fingerprint_proof():
    host=Host();result=await close_schematic(host,P)
    assert result['closed'] and result['saved'] and result['save_scope_document_ids']==['a','b']
    assert result['backup_ids']=={'a':'backup-a','b':'backup-b'}
    assert result['native_persistence']=={'state':'not_applicable'}
    assert host.calls.index('sch_Document.save')<host.calls.index(('persist',('a','b')))<host.calls.index('dmt_EditorControl.closeDocument')
    assert host.calls.count('sch_Document.save')==host.calls.count('dmt_EditorControl.closeDocument')==1

@pytest.mark.parametrize('bad',[tab('b',project='foreign'),tab('b',schematic='other'),dict(tabId='pcb',data=dict(doctype=3))])
def test_foreign_schematic_project_or_pcb_is_not_part_of_save_all(bad):
    with pytest.raises(ValueError,match='outside'):
        save_scope(dict(tabs=[tab(),bad]),'project','sch',{'a','b'},'a')

@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['no_save','scope','save_failed','source_drift','close_failed','persist_timeout'])
async def test_failure_preserves_target_and_never_retries_writes(failure):
    host=Host();p=dict(P)
    if failure=='no_save':p['save_before_close']=False
    if failure=='scope':host.tree['tabs'].append(tab('c',project='foreign'))
    if failure=='save_failed':host.save_ok=False
    if failure=='source_drift':host.change_during_save=True
    if failure=='close_failed':host.close_ok=False
    if failure=='persist_timeout':host.persistence_state='unconfirmed'
    with pytest.raises(ValueError):await close_schematic(host,p)
    assert any(v['tabId']=='a@project' for v in host.tree['tabs'])
    assert host.calls.count('sch_Document.save')<=1
    assert host.calls.count('dmt_EditorControl.closeDocument')==(1 if failure=='close_failed' else 0)


@pytest.mark.asyncio
async def test_schematic_close_keeps_strict_read_only_previews_open_without_backing_them_up():
    host=Host()
    previews=[stock_preview(),dict(tabId='2d-pcb@project',data=dict(doctype=15,pcbid='pcb@project'))]
    host.tree['tabs'].extend(deepcopy(previews))
    result=await close_schematic(host,P)
    assert result['closed'] and result['save_scope_document_ids']==['a','b']
    assert set(result['backup_ids'])=={'a','b'}
    assert host.tree['tabs']==[tab('b'),*previews]


@pytest.mark.parametrize('change',[
    {'isUnSaved':True}, {'isUnSaved':'unknown'},
    {'data':dict(doctype=4,owner='personal',creator=SYSTEM_LIBRARY,pid=None)},
    {'data':dict(doctype=4,owner=SYSTEM_LIBRARY,creator='personal',pid=None)},
    {'data':dict(doctype=4,owner=SYSTEM_LIBRARY,creator=SYSTEM_LIBRARY,pid='project')},
    {'tabId':'stock@personal'},
])
def test_unsafe_preview_rejection_identifies_the_conflicting_tab(change):
    bad={**stock_preview(),**change}
    with pytest.raises(ValueError) as error:
        save_scope({'tabs':[tab(),bad]},'project','sch',{'a'},'a')
    assert bad['tabId'] in str(error.value)
    assert 'Stock footprint' in str(error.value)


def test_save_scope_reports_all_foreign_tabs_in_one_rejection():
    foreign=tab('foreign',project='other')
    personal=dict(tabId='personal-symbol@personal',title='Personal symbol',data=dict(doctype=2))
    with pytest.raises(ValueError) as error:
        save_scope({'tabs':[tab(),foreign,personal]},'project','sch',{'a'},'a')
    assert 'foreign@other' in str(error.value) and 'personal-symbol@personal' in str(error.value)
    assert 'Personal symbol' in str(error.value)


class DelayedCloseHost(Host):
    def __init__(self,delay):
        super().__init__();self.delay=delay;self.close_tab=None;self.close_polls=0
    async def call(self,s,action,p):
        if action=='documents.list':
            if self.close_tab:
                self.close_polls+=1
                if self.close_polls>self.delay:
                    self.tree['tabs']=[v for v in self.tree['tabs'] if v['tabId']!=self.close_tab]
            return await super().call(s,action,p)
        assert action=='api.call' and p['path']=='dmt_EditorControl.closeDocument'
        self.calls.append(p['path']);self.close_tab=p['args'][0]
        return True
    async def api(self,p,path,args=None,*,result_projection=None):
        if path=='dmt_EditorControl.getSplitScreenTree' and self.close_tab:
            self.close_polls+=1
            if self.close_polls>self.delay:
                self.tree['tabs']=[v for v in self.tree['tabs'] if v['tabId']!=self.close_tab]
        return await super().api(p,path,args,result_projection=result_projection)


@pytest.mark.asyncio
async def test_native_close_ack_waits_for_disappearance_without_replaying_close(monkeypatch):
    monkeypatch.setattr(document_persistence,'CLOSE_POLL_INTERVAL',0,raising=False)
    host=DelayedCloseHost(delay=2)
    result=await close_schematic(host,P)
    assert result['closed'] and host.close_polls==3
    assert host.calls.count('dmt_EditorControl.closeDocument')==1


@pytest.mark.asyncio
async def test_native_close_that_never_disappears_has_bounded_observation_and_no_replay(monkeypatch):
    monkeypatch.setattr(document_persistence,'CLOSE_POLL_INTERVAL',0,raising=False)
    monkeypatch.setattr(document_persistence,'CLOSE_MAX_POLLS',3,raising=False)
    host=DelayedCloseHost(delay=100)
    with pytest.raises(TimeoutError,match='remains'):
        await close_schematic(host,P)
    assert host.close_polls==3 and host.calls.count('dmt_EditorControl.closeDocument')==1


@pytest.mark.asyncio
async def test_close_observation_native_read_timeout_never_replays_close(monkeypatch):
    import asyncio
    monkeypatch.setattr(document_persistence,'CLOSE_WAIT_SECONDS',.01,raising=False)
    host=DelayedCloseHost(delay=100)
    original=host.call
    async def stalled(s,action,p):
        if host.close_tab and action=='documents.list':
            await asyncio.sleep(1)
        return await original(s,action,p)
    host.call=stalled
    with pytest.raises(TimeoutError):
        await close_schematic(host,P)
    assert host.calls.count('dmt_EditorControl.closeDocument')==1


@pytest.mark.asyncio
async def test_save_and_close_uses_shallow_split_tabs_when_native_tree_cannot_be_encoded():
    host=Host();host.reject_deep_tree=True
    host.tree={'id':'root','children':[{'id':'left','tabs':[tab()]},{'id':'right','tabs':[tab('b'),stock_preview()]}]}
    # Model close independently for a target in a child split.
    original=host.call
    async def close_child(s,action,p):
        if action=='api.call' and p['path']=='dmt_EditorControl.closeDocument':
            host.calls.append(p['path']);host.tree['children'][0]['tabs']=[];return True
        return await original(s,action,p)
    host.call=close_child
    result=await close_schematic(host,P)
    assert result['closed'] and result['save_scope_document_ids']==['a','b']
    assert 'dmt_EditorControl.getSplitScreenTree' not in host.calls
    assert host.tree['children'][1]['tabs']==[tab('b'),stock_preview()]


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['missing_split','duplicate_compact','missing_raw','duplicate_raw',
                                  'raw_identity','wrong_split','drift','warning','too_many'])
async def test_incomplete_or_drifting_shallow_scope_never_saves_or_closes(failure):
    host=Host()
    if failure=='missing_split':host.compact_override=lambda tabs:{'tabs':[{**tabs[0],'split_screen_id':None},tabs[1]]}
    if failure=='duplicate_compact':host.compact_override=lambda tabs:{'tabs':tabs+[tabs[0]]}
    if failure=='missing_raw':host.raw_override=lambda tabs:tabs[:1]
    if failure=='duplicate_raw':host.raw_override=lambda tabs:tabs+[tabs[0]]
    if failure=='raw_identity':
        host.raw_override=lambda tabs:[{**tabs[0],'data':{**tabs[0]['data'],'pid':'other'}},*tabs[1:]]
    if failure=='wrong_split':
        host.raw_override=lambda tabs:[{**tabs[0],'data':{**tabs[0]['data'],'containerId':'other'}},*tabs[1:]]
    if failure=='drift':host.compact_override=lambda tabs:{'tabs':tabs if host.inventory_reads==1 else tabs[:1]}
    if failure=='warning':host.compact_override=lambda tabs:{'tabs':tabs,'warnings':['dmt_EditorControl.getSplitScreenTree: failed']}
    if failure=='too_many':host.compact_override=lambda tabs:{'tabs':tabs*101}
    with pytest.raises(ValueError,match='inventory|scope|identity|split|bound'):
        await close_schematic(host,P)
    assert 'sch_Document.save' not in host.calls and 'dmt_EditorControl.closeDocument' not in host.calls


@pytest.mark.asyncio
async def test_close_observation_retries_only_the_known_focus_transition(monkeypatch):
    monkeypatch.setattr(document_persistence,'CLOSE_POLL_INTERVAL',0)
    host=DelayedCloseHost(delay=0)
    original=host.call;transitions=[]
    async def changing_focus(s,action,p):
        if host.close_tab and action=='documents.list' and not transitions:
            transitions.append(True)
            raise RuntimeError('Error: EDA 焦点在读取文档列表期间发生变化，请刷新列表。')
        return await original(s,action,p)
    host.call=changing_focus
    result=await close_schematic(host,P)
    assert result['closed'] and len(transitions)==1 and host.close_polls==1
    assert host.calls.count('dmt_EditorControl.closeDocument')==1


@pytest.mark.asyncio
async def test_other_post_close_inventory_errors_are_not_retried(monkeypatch):
    monkeypatch.setattr(document_persistence,'CLOSE_POLL_INTERVAL',0)
    host=DelayedCloseHost(delay=0)
    original=host.call;failures=[]
    async def unavailable(s,action,p):
        if host.close_tab and action=='documents.list':
            failures.append(True)
            raise RuntimeError('Native tab inventory transport failed')
        return await original(s,action,p)
    host.call=unavailable
    with pytest.raises(RuntimeError,match='transport failed'):
        await close_schematic(host,P)
    assert len(failures)==1 and host.calls.count('dmt_EditorControl.closeDocument')==1


@pytest.mark.asyncio
@pytest.mark.parametrize('broken',[
    {'tabs':[],'warnings':[],'current':{'id':'a','project_id':'project','tab_id':'a@project','type':1}},
    {'tabs':[],'warnings':[],'current':None},
    {'tabs':[],'current':None},
    {'tabs':[{'tab_id':'b@project','document_id':'b','project_id':'project','type':1,'split_screen_id':'main'}],
     'warnings':[],'current':{'id':'a','project_id':'project','tab_id':'b@project','type':1}},
])
async def test_incomplete_post_close_inventory_never_proves_disappearance(broken):
    host=DelayedCloseHost(delay=0);original=host.call
    async def incomplete(s,action,p):
        if host.close_tab and action=='documents.list':return broken
        return await original(s,action,p)
    host.call=incomplete
    with pytest.raises(ValueError,match='inventory'):
        await close_schematic(host,P)
    assert host.calls.count('dmt_EditorControl.closeDocument')==1



class ReopenHost(Host):
    def __init__(self, failure=None):
        super().__init__()
        self.failure = failure
        self.writes = []
        self.reads = 0
        self.reopened = False
        self.proof = dict(schematic_id='sch', opened=[('a', 'a@project'), ('b', 'b@project')],
                          source_fingerprints=dict(self.sources))

    async def check(self, p):
        await super().check(p)
        return dict(tabId=self.active + '@project', documentType=1)

    async def activate_target(self, s, project, doc, *, tab_id=None, explicit=False):
        if not explicit:
            assert tab_id == f'{doc}@{project}'
            return await super().activate_target(s, project, doc, tab_id=tab_id)
        assert self.tree['tabs'] == [tab('b')]
        if self.failure == 'open':
            raise TimeoutError('Open receipt lost')
        self.reopened = True
        self.active = doc
        self.tree['tabs'].append(tab(doc))
        if self.failure == 'source':
            self.sources[doc] = 'different'
        return dict(id=doc, type=1, project_id=project, tab_id='other' if self.failure == 'tab' else 'a@project')

    async def schematic_native(self, p, mode, **kwargs):
        assert self.reopened and mode == 'canvas'
        return {'canvas': {'state': 'timeout' if self.failure == 'canvas' else 'ready'}}

    async def api(self, p, path, *args, **kwargs):
        if self.reopened and path == 'dmt_Schematic.getCurrentSchematicInfo' and self.failure == 'group':
            return dict(uuid='other', parentProjectUuid='project', page=[dict(uuid='a'), dict(uuid='b')])
        if path == 'sch_PrimitiveComponent.getAll':
            assert self.reopened
            self.reads += 1
            if self.failure == 'components':
                return [{'PrimitiveId':'a'}] * 2
            if self.failure == 'late':
                self.sources['a'] = 'changed'
            rows = [{'PrimitiveId': 'c1', 'X': 0 if self.reads == 1 else 10},
                    {'PrimitiveId': 'c2', '$handle': self.reads}]
            return rows if self.reads % 2 else rows[::-1]
        return await super().api(p, path, *args, **kwargs)

    async def step(self, path, args, callback):
        self.writes.append(path)
        result = await callback()
        if self.failure == 'alias' and path.endswith('closeDocument'):
            self.tree['tabs'].append({**tab(), 'tabId':'alias'})
        return result


async def test_reopen_observes_disappearance_then_two_stable_native_reads():
    from exiaor_eda_mcp.schematic_reopen import reopen_saved
    host = ReopenHost()
    result = await reopen_saved(host.workflows, P, host.proof, 'fp-a', host.step)
    assert result['reopened'] and result['fingerprint'] == 'fp-a' and result['canvas'] == 'ready'
    assert result['stable_reads'] == result['component_count'] == 2
    assert host.reads == 3
    assert host.writes == ['dmt_EditorControl.closeDocument', 'document.reopen']


@pytest.mark.parametrize(('failure', 'count', 'message'), [
    ('sibling', 0, 'source changed'), ('target', 0, 'target or editor scope'),
    ('close', 1, 'confirm closing'), ('alias', 1, 'another tab'),
    ('open', 2, 'receipt lost'), ('tab', 2, 'exact reopened'), ('group', 2, 'outside'),
    ('canvas', 2, 'canvas'), ('source', 2, 'source differs'), ('late', 2, 'source differs'),
    ('components', 2, 'Duplicate'),
])
async def test_reopen_stops_at_first_unproven_transition(failure, count, message):
    from exiaor_eda_mcp.schematic_reopen import reopen_saved
    host = ReopenHost(failure)
    if failure == 'sibling':
        host.sources['b'] = 'drift'
    if failure == 'target':
        host.sources['a'] = 'drift'
    host.close_ok = failure != 'close'
    with pytest.raises((ValueError, TimeoutError), match=message):
        await reopen_saved(host.workflows, P, host.proof, 'fp-a', host.step)
    assert host.writes == ['dmt_EditorControl.closeDocument', 'document.reopen'][:count]

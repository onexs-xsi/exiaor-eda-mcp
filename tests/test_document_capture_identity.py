"""Native activation must remain usable when an older heartbeat arrives."""
import json

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


P={'session':'s','project_id':'project','document_id':'a','kind':'sch'}
CURRENT={'uuid':'a','parentProjectUuid':'project','tabId':'a@project','documentType':1}
SOURCE=json.dumps({'type':'DOCHEAD'})+'||'+json.dumps({'uuid':'a','docType':'SCH_PAGE'})


@pytest.fixture
def host(tmp_path):
    service=Service(Settings(tmp_path,0,'capture-identity'))
    service.extensions['s']={'version':'0.1.124','document':{'id':'a','project_id':'project','tab_id':'a@project','type':1}}
    state={'native':dict(CURRENT),'heartbeat':{'id':'previous','project_id':'project','tab_id':'previous@project','type':1},'calls':[]}
    async def call(session,action,p):
        assert session=='s' and action=='api.call'
        state['calls'].append(p['path'])
        if p['path']=='dmt_SelectControl.getCurrentDocumentInfo':return dict(state['native'])
        assert p['path']=='sys_FileManager.getDocumentSource'
        # Same ordering as a stale cachedDocument heartbeat arriving while the
        # real editor has already activated the requested page.
        service.extensions['s']['document']=dict(state['heartbeat'])
        return SOURCE
    service.call=call
    yield service,state
    service.store.db.close()


@pytest.mark.asyncio
async def test_backup_survives_old_heartbeat_by_verifying_current_native_identity(host):
    service,state=host
    result=await service.workflows.backup(P)
    saved=service.store.get(result['backup_id'])
    assert saved['document']=={'id':'a','project_id':'project','tab_id':'a@project','type':1}
    assert (service.settings.directory/'backups'/f"{result['backup_id']}.native").read_text(encoding='utf-8')==SOURCE
    assert state['calls']==['dmt_SelectControl.getCurrentDocumentInfo','sys_FileManager.getDocumentSource','dmt_SelectControl.getCurrentDocumentInfo']


@pytest.mark.asyncio
async def test_capture_does_not_inherit_wrong_project_from_cached_heartbeat(host):
    service,state=host
    state['heartbeat']={'id':'a','project_id':'other','tab_id':'a@other','type':1}
    result=await service.workflows.capture(P)
    assert result['document']=={'id':'a','project_id':'project','tab_id':'a@project','type':1}


@pytest.mark.asyncio
@pytest.mark.parametrize('change',[{'uuid':'other'},{'parentProjectUuid':'other'}])
async def test_native_identity_change_still_refuses_capture_without_reactivation(host,change):
    service,state=host
    state['native'].update(change)
    with pytest.raises(ValueError,match='differs'):
        await service.workflows.capture(P)
    assert state['calls']==['sys_FileManager.getDocumentSource','dmt_SelectControl.getCurrentDocumentInfo']

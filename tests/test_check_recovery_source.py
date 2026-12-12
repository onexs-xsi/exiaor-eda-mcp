"""Recovery source stability at the real Store/exporter/native-call boundary."""
import base64
import hashlib
import json
from types import SimpleNamespace

import pytest

import exiaor_eda_mcp.check_recovery as recovery
from test_check_recovery import make_service


def native_source(client='a',clock=1):
    return '\n'.join([
        '{"type":"DOCHEAD","id":"head","unknownHeader":"retained"}||'+json.dumps({
            'uuid':'sheet','docType':'SCH_PAGE','client':client,'updateTime':clock,'version':str(clock),
            'editVersion':7,'unknownDochead':{'keep':True}}),
        '{"type":"COMPONENT","id":"c1"}||{"designator":"R1","x":10,"client":"component-data"}',
        '{"type":"TEXT","id":"t"}||{"text":"retained"}',
        '{"type":"WIRE","id":"w"}||{"net":"N1","points":[[0,0],[10,0]]}'])


def assert_unknown(service,block,calls):
    assert service.store.host_blocks()[0]['request_id']==block['request_id']
    assert service.unsettled_writes['old']['request_id']==block['request_id']
    assert not service.store.db.execute("SELECT id FROM artifact_meta WHERE kind='check-recovery-evidence'").fetchall()
    assert not service.active_operations and not service._check_recovery_scopes
    assert all(p.get('path')!='sch_Drc.check' for _,p in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary',['export-bracket','cross-sample'])
async def test_metadata_only_changes_reconcile_and_keep_four_raw_sources(tmp_path,boundary,monkeypatch):
    service,block,calls=make_service(tmp_path);original=service._call_host
    reads=0;sample_index=1
    if boundary=='cross-sample':
        async def between_samples(seconds):
            nonlocal sample_index
            assert seconds==.2
            sample_index=2
        monkeypatch.setattr(recovery,'asyncio',SimpleNamespace(sleep=between_samples))
    async def host(session,action,parameters,**kwargs):
        nonlocal reads
        result=await original(session,action,parameters,**kwargs)
        if parameters.get('path')=='sys_FileManager.getDocumentSource':
            reads+=1;clock=reads if boundary=='export-bracket' else sample_index
            return native_source(str(clock),clock)
        return result
    service._call_host=host
    try:
        result=await recovery.reconcile(service,{'request_id':block['request_id'],'session':'new'})
        assert result['state']=='reconciled' and result['old_check_result']=='unknown'
        assert not service.store.host_blocks() and not service.unsettled_writes
        evidence=service.store.get(result['evidence_id']);samples=evidence['samples']
        raw=[sample[key] for sample in samples for key in ('source','source_after')]
        assert len(set(raw))==(4 if boundary=='export-bracket' else 2)
        for sample in samples:
            assert sample['source_sha256']==hashlib.sha256(sample['source'].encode()).hexdigest()
            assert sample['source_after_sha256']==hashlib.sha256(sample['source_after'].encode()).hexdigest()
            assert sample['source_stability_sha256']==hashlib.sha256(
                recovery._strict_source_comparison(sample['source'],'sheet').encode()).hexdigest()
        assert samples[0]['source_stability_sha256']==samples[1]['source_stability_sha256']
        assert evidence['source_comparison']=={'method':'native-records-dochead-metadata-v1',
            'ignored_dochead_properties':['client','updateTime','version'],'record_order_preserved':True}
        saved=json.loads(service.store.db.execute('SELECT value FROM host_blocks').fetchone()[0])
        assert saved['resolution']['source_stability_sha256']==samples[0]['source_stability_sha256']
        assert [p.get('path') for _,p in calls].count('sch_ManufactureData.getNetlistFile')==2
        assert list(tmp_path.glob('backups/*.native'))
        assert all(p.get('path')!='sch_Drc.check' for _,p in calls)
    finally:service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('defect',['unknown-dochead','editVersion','header','record-order','geometry',
    'source-net','other-client','native-net'])
async def test_non_metadata_change_keeps_original_unknown(tmp_path,defect):
    service,block,calls=make_service(tmp_path);original=service._call_host;reads=0;exports=0
    async def host(session,action,parameters,**kwargs):
        nonlocal reads,exports
        value=await original(session,action,parameters,**kwargs)
        if parameters.get('path')=='sys_FileManager.getDocumentSource':
            reads+=1;value=native_source()
            if reads>1:
                if defect=='unknown-dochead':value=value.replace('"keep": true','"keep": false')
                if defect=='editVersion':value=value.replace('"editVersion": 7','"editVersion": 8')
                if defect=='header':value=value.replace('"unknownHeader":"retained"','"unknownHeader":"changed"')
                if defect=='record-order':
                    lines=value.splitlines();lines[1],lines[2]=lines[2],lines[1];value='\n'.join(lines)
                if defect=='geometry':value=value.replace('"x":10','"x":11')
                if defect=='source-net':value=value.replace('"net":"N1"','"net":"N2"')
                if defect=='other-client':value=value.replace('"client":"component-data"','"client":"changed"')
        if defect=='native-net' and parameters.get('path')=='sch_ManufactureData.getNetlistFile':
            exports+=1
            if exports==2:
                data=json.loads(base64.b64decode(value['base64']))
                data['components']['uid1']['pinInfoMap']['1']['net']='CHANGED'
                raw=json.dumps(data).encode();value.update(base64=base64.b64encode(raw).decode(),size=len(raw))
        return value
    service._call_host=host
    try:
        with pytest.raises(ValueError):await recovery.reconcile(service,{'request_id':block['request_id'],'session':'new'})
        assert_unknown(service,block,calls)
    finally:service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('second_value',[True,1.0],ids=['int-to-bool','int-to-float'])
async def test_native_netlist_json_type_drift_keeps_original_unknown(tmp_path,second_value):
    service,block,calls=make_service(tmp_path);original=service._call_host;exports=0;netlists=[]
    async def host(session,action,parameters,**kwargs):
        nonlocal exports
        value=await original(session,action,parameters,**kwargs)
        if parameters.get('path')=='sch_ManufactureData.getNetlistFile':
            exports+=1
            data=json.loads(base64.b64decode(value['base64']))
            data['components']['uid1']['props']['UnknownTypedMetadata']=1 if exports==1 else second_value
            netlists.append(data)
            raw=json.dumps(data).encode();value.update(base64=base64.b64encode(raw).decode(),size=len(raw))
        return value
    service._call_host=host
    try:
        with pytest.raises(ValueError,match='unstable'):
            await recovery.reconcile(service,{'request_id':block['request_id'],'session':'new'})
        assert exports==2 and netlists[0]==netlists[1], 'Python object equality hides this JSON type drift'
        assert recovery.fingerprint(netlists[0])!=recovery.fingerprint(netlists[1])
        assert_unknown(service,block,calls)
    finally:service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('defect',['duplicate-property','duplicate-header','duplicate-nested','nan','infinity',
    'negative-infinity','overflow','underflow','lossy-number','ambiguous-dochead','two-docheads','missing-payload','wrong-doctype','legacy'])
async def test_ambiguous_or_nonfinite_source_refused_before_netlist_dispatch(tmp_path,defect):
    service,block,calls=make_service(tmp_path);original=service._call_host;source=native_source()
    if defect=='duplicate-property':source=source.replace('"client": "a"','"client": "a", "client": "b"')
    if defect=='duplicate-header':source=source.replace('"type":"DOCHEAD"','"type":"DOCHEAD","type":"DOCHEAD"')
    if defect=='duplicate-nested':source=source.replace('"keep": true','"keep": true, "keep": false')
    if defect in ('nan','infinity','negative-infinity','overflow'):
        token={'nan':'NaN','infinity':'Infinity','negative-infinity':'-Infinity','overflow':'1e999'}[defect]
        source=source.replace('"updateTime": 1','"updateTime": '+token)
    if defect=='underflow':source=source.replace('"x":10','"x":1e-999')
    if defect=='lossy-number':source=source.replace('"x":10','"x":1.0000000000000001')
    if defect=='ambiguous-dochead':
        source='{"type":"DOCHEAD","uuid":"sheet","docType":"SCH_PAGE","client":"a"}\n'+source.split('\n',1)[1]
    if defect=='two-docheads':source=source.splitlines()[0]+'\n'+source
    if defect=='missing-payload':source='{"type":"DOCHEAD"}||'
    if defect=='wrong-doctype':source=source.replace('"SCH_PAGE"','"PCB"')
    if defect=='legacy':source='["DOCHEAD", "sheet"]\n'+source
    async def host(session,action,parameters,**kwargs):
        result=await original(session,action,parameters,**kwargs)
        return source if parameters.get('path')=='sys_FileManager.getDocumentSource' else result
    service._call_host=host
    try:
        with pytest.raises(ValueError):await recovery.reconcile(service,{'request_id':block['request_id'],'session':'new'})
        assert_unknown(service,block,calls)
        assert not any(p.get('path')=='sch_ManufactureData.getNetlistFile' for _,p in calls)
    finally:service.store.db.close()

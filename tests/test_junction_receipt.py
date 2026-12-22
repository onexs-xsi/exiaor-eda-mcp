"""Four-way junction reloads are checked against the original single-line plan."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import marker_conversion as conv, marker_conversion_job as job
from exiaor_eda_mcp import marker_conversion_defaults as defaults, marker_port_repair as repair
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.schematic_project_evidence import projection
from exiaor_eda_mcp.text_patch import source_records
from test_marker_conversion import DOC, bounds
from test_merge_evidence import encode
from test_port_junction_repair import crossing


def parse(rows):
    page = parse_source(encode(rows), DOC, 'sch')
    page['fingerprint'] = content_fingerprint(page)
    return page


def example():
    measured, request = crossing()
    rows = source_records(measured[0]['source'])
    attrs = {r['key'][1]:r['properties'] for r in rows if r['key'][0]=='ATTR'}
    attrs['a-link'].update(x=None, y=None, rotation=None, keyVisible=None, valueVisible=None)
    attrs['a-net'].update(x=80, y=-200, zIndex=3)
    measured = parse(rows), *measured[1:]
    review = job._prepared(measured, request)
    data = dict(review=job._review(review), before=conv.model(*measured[:4], review_crossings=True))
    saved = json.loads(json.dumps(data))
    after = source_records(review['source'])
    by_id = {r['key'][1]:r['properties'] for r in after if r['key'][0]=='ATTR'}
    by_id['a-link']['zIndex'] = 5
    by_id['a-net']['zIndex'] = 6
    return measured, saved, after, by_id


@pytest.mark.parametrize('fault',[None,'no_change','partial','wrong_net','visible','reversed','layers',
                                  'position','wrong_link','changed_key','wrong_type','foreign','wrong_point',
                                  'missing_arm','different_header','missing_net','other_label','backup'])
def test_readback_requires_the_exact_hidden_layer_pair_and_review(fault):
    measured, saved, rows, attrs = example()
    backup = measured[0]
    link, net = attrs['a-link'], attrs['a-net']
    if fault == 'no_change': link['zIndex'],net['zIndex']=2,3
    if fault == 'partial': link['zIndex']=2
    if fault == 'wrong_net':net['value']='other'
    if fault == 'visible':net['valueVisible']=True
    if fault == 'reversed':link['zIndex'],net['zIndex']=6,5
    if fault == 'layers':link['zIndex'],net['zIndex']=4,5
    if fault == 'position':net['x']+=1
    if fault == 'wrong_link':link['value']='[1]'
    if fault == 'changed_key':link['keyVisible']=False
    if fault == 'wrong_type':net['zIndex']=6.0
    if fault == 'foreign':net['parentId']='dot'
    if fault == 'wrong_point':saved['review']['joins'][0]['point'][0]+=1
    if fault == 'missing_arm':rows.pop()
    if fault == 'different_header':rows[-1]['header']['unexpected']=1
    if fault == 'missing_net':rows[:]=[r for r in rows if r['key'][1]!='a-net']
    if fault == 'other_label':attrs['portName']['value']='changed'
    if fault == 'backup':backup['fingerprint']='0'*64
    page=parse(rows)
    if fault not in (None,'no_change'):
        with pytest.raises(ValueError):
            defaults.compare(saved,backup,page)
        return
    original=deepcopy((saved,backup,page))
    expected={'junction_attribute_layers':2} if not fault else {}
    assert defaults.compare(saved,backup,page)==expected
    assert (saved,backup,page)==original


@pytest.mark.parametrize('fault',[None,'other_client','wrong_page','incomplete','pre_save_source','contact'])
def test_verify_original_conversion_after_verified_save_uses_the_pre_save_proof(fault):
    measured,saved,rows,_=example()
    backup,parts,pins,wires,boxes=measured
    edited=parse(rows)
    data=repair.projected(saved['before'],edited,wires,saved['review']['joins'],saved['review']['tasks'])
    after_wires=[dict(w,Line=data['geometry']['lines'][w['PrimitiveId']]) for w in wires[:-1]]
    native=list(data['native'].values())
    boxes.update(port=bounds(-40.5,194.5,-9.5,205.5),portName=bounds(-70.5,195,-45.5,205))
    assert job._verify(saved,(edited,native,data['pins'],after_wires,boxes),backup)['state']=='verified'
    disk={}
    for row in rows:
        kind,key=row['key']
        if kind!='DOCHEAD':disk.setdefault(kind,{})[key]=row['properties']
    changed=deepcopy(rows)
    changed[0]['properties']['version']='2'
    reopened=parse(changed)
    assert projection(edited['source'],disk,native)==projection(reopened['source'],disk,native)
    p=dict(session='s',project_id='p',document_id='d')
    saved['identity']=dict(owner='caller',window='window')
    result=dict(state='verified',verification='project_export',current_state_verified=True,
                editor_roundtrip_verified=True,project_export_verified=True,reopened=True,
                fingerprint=reopened['fingerprint'],expected_fingerprint=edited['fingerprint'],backup_id='backup')
    receipt=dict(**p,state='finished',operation='schematic.save_reopen_verify',save_window_digest='window',
                 owner={'id':'caller'},result=result,backup_id='backup')
    w=SimpleNamespace(service=SimpleNamespace(jobs=SimpleNamespace(status=lambda _:receipt)),
                      store=SimpleNamespace(get=lambda key,kind:edited))
    if fault=='other_client':receipt['owner']['id']='other'
    if fault=='wrong_page':receipt['document_id']='other'
    if fault=='incomplete':result['reopened']=False
    if fault=='pre_save_source':result['expected_fingerprint']=backup['fingerprint']
    if fault=='contact':data['pins']['R1'][0]['NoConnected']=True

    def verify():
        prior=job._saved_input(w,p,saved,reopened,'save')
        return job._verify(saved,(reopened,native,data['pins'],after_wires,boxes),backup,pre_save=prior)
    if fault:
        with pytest.raises(ValueError):verify()
    else:
        response=verify()
        assert response['editor_roundtrip_verified'] and response['state']=='verified'
        assert response['serialization_defaults']=={'junction_attribute_layers':2}

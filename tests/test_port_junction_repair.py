"""V4 export evidence, same-net crossing and OUT direction repair."""
from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp import marker_conversion as conv, marker_conversion_job as job, marker_port_repair as repair
from exiaor_eda_mcp import schematic_export_reload as reload
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.text_patch import source_records
from test_marker_conversion import fixture, bounds, DOC
from test_merge_evidence import layer_example, encode
from test_schematic_pose import snapshot
from test_schematic_export_reload import source


def crossing():
    page,parts,pins,wires,boxes = fixture()
    remaining = {'port','R1','R2','ground','dot','a','c'}
    parts = [c for c in parts if c['PrimitiveId'] in remaining]
    pins = {k:v for k,v in pins.items() if k in remaining}
    ports = {c['PrimitiveId']:c for c in parts}
    port = ports['port']
    port['Component']['name'] = port['Symbol']['name'] = 'Netport-OUT'
    pins['port'][0].update(PinName='OUT',pinType='OUT',Rotation=180)
    pins['R2'].append(dict(pins['R2'][0],PrimitiveId='R2-out',PinNumber='2',X=100,Y=200))
    boxes = {k:v for k,v in boxes.items() if k in remaining}
    boxes.update(port=bounds(9.5,194.5,40.5,205.5),portName=bounds(50,195,75,205))
    rows = []
    for row in source_records(page['source']):
        kind,key = row['key']
        a = row['properties']
        if kind != 'DOCHEAD' and key not in remaining and a.get('parentId',a.get('lineGroup')) not in remaining:
            continue
        if key == 'portName':
            a.update(fontSize=10,rotation=0,x=50,y=-200)
        if key == 'a-net':
            a.update(valueVisible=False,keyVisible=False)
        if key == 'c-net':
            a.update(value='CLK',keyVisible=False)
        if key == 'c-line':
            a.update(startX=50,startY=-150,endX=50,endY=-250)
        if key in ('R1','R2'):
            y = 150 if key == 'R1' else 250
            a.update(x=50,y=-y)
            ports[key].update(X=50,Y=y)
            pins[key][0].update(X=50,Y=y)
            boxes[key]=bounds(45,y-5,55,y+5)
        rows.append(row)
    for key in ('a','c'):
        rows.append(dict(header=dict(type='ATTR',id=key+'-link'), properties=dict(
            key='Relevance',value='[]',parentId=key,zIndex=2)))
    page = parse_source(encode(rows),DOC,'sch')
    page['fingerprint']=content_fingerprint(page)
    wires = [w for w in wires if w['PrimitiveId'] in remaining]
    wires[-1].update(Line=[50,150,50,250],Net='CLK')
    return (page,parts,pins,wires,boxes),dict(join_wires=['c'],left_out={'port':[]})


@pytest.mark.parametrize('fault',[None,'unknown','duplicate','wrong_net','nc','stale_box','locked',
                                  'foreign','blocked','move_named','missing','unrequested','out_of_scope'])
def test_same_name_crossing_is_opt_in_and_requires_full_contact_evidence(fault):
    m,request = crossing()
    with pytest.raises(ValueError,match='Crossing'):
        conv.model(*m[:4])
    if fault=='unknown':request['extra']=True
    if fault=='out_of_scope':request['left_out']={'ground':[]}
    if fault=='duplicate':request['join_wires'] *= 2
    if fault=='unrequested':request['join_wires']=['a']
    if fault=='wrong_net':
        m[3][-1]['Net']='DATA'
        m[0]['source']=m[0]['source'].replace('"CLK"', '"DATA"')
    if fault=='nc':m[2]['R1'][0]['NoConnected']=True
    if fault=='stale_box':m[4]['port']['minX']+=1
    if fault=='locked':m[0]['source']=m[0]['source'].replace('"locked": false','"locked": true')
    if fault=='move_named':request['left_out']['port']=[-20,200]
    if fault=='foreign':m[2]['port'][0]['PinName']='IN'
    if fault=='missing':m[4].pop('ground')
    if fault=='blocked':
        m[4]['R1']=bounds(-70,195,-50,205)
        assert job._prepared(m,request)['state']=='blocked'
        return
    if fault:
        with pytest.raises(ValueError):
            job._prepared(m,request)
        return
    original=deepcopy(m)
    plan=job._prepared(m,request)
    assert m==original and plan['state']=='planned'
    assert plan['joins']==[dict(remove='c',retain='a',net='CLK',point=[50,200],marker='port')]
    assert plan['summary']['labels_removed']==1 and plan['summary']['ground_flags']==1
    target=parse_source(plan['source'],DOC,'sch')
    target['fingerprint']=content_fingerprint(target)
    before=conv.model(*m[:4],review_crossings=True)
    after=repair.projected(before,target,m[3],plan['joins'],plan['tasks'])
    assert len(after['geometry']['lines']['a'])==4 and after['contacts']['a']==['R1-pin','R2-out','R2-pin']
    assert after['native']['port']['Rotation']==180 and after['pins']['port'][0]['PinName']=='OUT'
    saved=json.loads(json.dumps(dict(review=job._review(plan),before=before)))
    boxes=dict(m[4],port=bounds(-40.5,194.5,-9.5,205.5),portName=bounds(-70.5,195,-45.5,205))
    wires=[dict(w,Line=after['geometry']['lines'][w['PrimitiveId']]) for w in m[3][:-1]]
    evidence=target,list(after['native'].values()),after['pins'],wires,boxes
    assert job._verify(saved,evidence,m[0])['state']=='verified'
    after['pins']['R1'][0]['X']+=1
    with pytest.raises(ValueError):
        job._verify(saved,evidence,m[0])


@pytest.mark.parametrize('fault',[None,'native','z','link','moved','key','other','nc','export','only_one'])
def test_new_named_visibility_is_reported_only_for_exact_paired_layers(fault):
    _,rows,parts,pins,wires,_=layer_example()
    original=snapshot(encode(rows))
    stored={}
    for r in source_records(original['source']):
        kind,key=r['key']
        if kind!='DOCHEAD':
            stored.setdefault(kind,{})[key]=deepcopy(r['properties'])
    net=next(r['properties'] for r in rows if r['header'].get('id')=='net')
    net.update(zIndex=1,valueVisible=True)
    rows[-1]['properties']['zIndex']=2
    for key in ('net','rel'):stored['ATTR'][key]['zIndex']=None
    if fault=='native':wires[0]['Net']='other'
    if fault=='z':net['zIndex']=4
    if fault=='link':rows[-1]['properties']['zIndex']=0
    if fault=='moved':net['x']+=1
    if fault=='key':net['keyVisible']=True
    if fault=='other':net['value']='other'
    if fault=='nc':pins['r'][0]['NoConnected']=True
    if fault=='export':stored['ATTR']['net']['zIndex']=1
    if fault=='only_one':pins['r'].pop()
    current=snapshot(encode(rows))
    args=original,current,stored,parts
    with pytest.raises(ValueError):reload.verify(*args)
    if fault:
        with pytest.raises(ValueError):reload.verify(*args,sample=(pins,wires))
    else:
        proof=reload.verify(*args,sample=(pins,wires))
        assert proof['display_review']['layout_review_required']
        assert proof['display_review']['visible_names']==[dict(net='SDA',wire_id='w',attribute_id='net')]


@pytest.mark.parametrize('fault',[None,'wrong_device','style','changed_net','wrong_cache','duplicate','order'])
def test_out_template_requires_exact_native_and_export_evidence(fault):
    ref=dict(uuid='a'*16,libraryUuid='lib',name='Netport-OUT')
    item=dict(PrimitiveId='p',ComponentType='netport',Name='CLK',Net='CLK',SubPartName='x',
              Component=ref,Symbol=dict(ref,uuid='b'*16))
    prior=dict(COMPONENT=dict(p=dict(partId='x',attrs=dict(DeviceName=None))),ATTR={})
    for name,z,value in [('Symbol',1,'b'*16),('Device',11,'a'*16),('Name',2,'CLK')]:
        prior['ATTR'][name]=dict(key=name,zIndex=z,value=value,parentId='p')
    after=deepcopy(prior)
    cache=dict(uuid=ref['uuid'],name=ref['name'],source='')
    if fault=='wrong_cache':cache['name']='wrong'
    after['COMPONENT']['p']['attrs']['DeviceName']=json.dumps(cache)
    for key,z in [('Symbol',2),('Name',3),('Device',5)]:after['ATTR'][key].update(zIndex=z,strikeout=False)
    if fault=='wrong_device':ref['uuid']='c'*16
    if fault=='style':after['ATTR']['Name']['strikeout']=True
    if fault=='changed_net':item['Net']='other'
    if fault=='duplicate':
        for s in (prior,after):s['ATTR']['extra']=deepcopy(s['ATTR']['Device'])
    if fault=='order':after['ATTR']['Symbol']['zIndex']=4
    args=source(prior),source(after),prior,[item]
    if fault:
        with pytest.raises(ValueError):reload.verify(*args)
    else:
        assert reload.verify(*args)['verified_marker_templates']==['p']

import json

import pytest

from exiaor_eda_mcp.schematic_reopen_defaults import attribute_owners, serialized_defaults
from test_schematic_pose import snapshot


def source(rows):
    return snapshot('|\n'.join(json.dumps(dict(type='ATTR', id=k)) + '||' + json.dumps(v)
                               for k, v in rows.items()))


@pytest.fixture
def stored():
    owner = dict(PrimitiveId='r1', ComponentType='part', Component=dict(libraryUuid='public'))
    original = dict(
        a=dict(parentId='r1', key='Designator', x=0, y=-15, zIndex=2, value='R1', valueVisible=True),
        b=dict(parentId='r1', key='Name', x=0, y=10, zIndex=30, value=None, valueVisible=True),
        c=dict(parentId='r1', key='Group ID', x=None, y=None, zIndex=33, value=None))
    disk = dict(ATTR={k: dict(v, yAxisDirection='up', y=-v['y'] if v.get('y') else None)
                      for k, v in original.items()})
    observed = dict(a=dict(original['a'], strikeout=False, zIndex=9),
                    b=dict(original['b'], strikeout=False, zIndex=28),
                    c=dict(original['c'], zIndex=32))
    return original, observed, disk, attribute_owners([owner])


def test_first_reload_full_disk_match_relative_order_and_original_hash(stored):
    original, observed, disk, owners = stored
    saved, reopened = source(original), source(observed)
    proof = serialized_defaults(saved, reopened, disk, owners)
    assert len(proof['attributes']) == 3 and proof['default_strikeout'] is False
    assert proof['saved_fingerprint'] == saved['fingerprint'] != reopened['fingerprint']
    assert reopened == source(observed)


@pytest.mark.parametrize('case', ['owner', 'label', 'position', 'sort', 'tie', 'disk', 'direction',
                                  'strikeout', 'only_order', 'before', 'extra', 'missing', 'link',
                                  'unknown', 'other', 'font', 'visibility', 'non_numeric'])
def test_refuse_unproven_changes(stored, case):
    original, observed, disk, owners = stored
    if case == 'owner': owners.clear()
    if case == 'label': observed['a']['value'] = 'R2'
    if case == 'position': observed['b']['y'] += 1
    if case == 'sort': observed['a']['zIndex'] = 29
    if case == 'tie': observed['a']['zIndex'] = 28
    if case == 'disk': disk['ATTR']['b']['value'] = 'lost'
    if case == 'direction': disk['ATTR']['a'].pop('yAxisDirection')
    if case == 'strikeout': observed['b']['strikeout'] = True
    if case == 'only_order': observed['a'].pop('strikeout')
    if case == 'before': original['a']['strikeout'] = disk['ATTR']['a']['strikeout'] = False
    if case == 'extra': observed['d'] = dict(original['c'])
    if case == 'missing': observed.pop('a')
    if case == 'link': observed['a']['parentId'] = 'new'
    if case == 'unknown': observed['a']['unknown'] = True
    if case == 'other': observed['a']['key'] = 'Device'
    if case == 'font': observed['a']['fontSize'] = 20
    if case == 'visibility': observed['a']['valueVisible'] = False
    if case == 'non_numeric': observed['a']['zIndex'] = True
    with pytest.raises(ValueError):
        serialized_defaults(source(original), source(observed), disk, owners)


@pytest.mark.parametrize('field', [None, 'value', 'x', 'keyVisible', 'key', 'zIndex'])
def test_only_unpositioned_generated_identity_may_serialize_its_placeholder_as_null(field):
    from exiaor_eda_mcp.schematic_reopen_defaults import _disk_match
    old = dict(key='Unique ID', value='exiaor_eda_mcp_'+'d'*32, zIndex=-5, x=None, y=None, keyVisible=None)
    if field:
        old[field] = dict(value='foreign', x=0, keyVisible=True, key='Name', zIndex=5)[field]
    stored = dict(old, zIndex=None, yAxisDirection='up')
    assert _disk_match(old, stored) is (field is None)
    stored.pop('zIndex')
    assert not _disk_match(old, stored)


@pytest.mark.parametrize('fault', ['none','reference','before','cache','after','disk','other','body','extra'])
def test_library_device_restored_from_exact_native_reference_and_two_caches(fault):
    ref = dict(uuid='6'*16, name='R0603', libraryUuid='public')
    attr = dict(parentId='p', key='Device', value='', x=None, y=None, zIndex=3)
    new = dict(attr, value=ref['uuid'], strikeout=False)
    old_cache = dict(uuid=ref['uuid'], name='R0603', source='')
    new_cache = dict(reversed(list(old_cache.items())))
    disk = dict(ATTR={'id':dict(attr, value=ref['uuid'], yAxisDirection='up')})
    records = dict(COMPONENT=dict(partId='unit', x=10))
    def capture(cache, field):
        props = dict(records['COMPONENT'], attrs=dict(DeviceName=json.dumps(cache)))
        return snapshot('|\n'.join([json.dumps(dict(type='COMPONENT', id='p')) + '||' + json.dumps(props),
                                     json.dumps(dict(type='ATTR', id='id')) + '||' + json.dumps(field)]))
    if fault == 'before': old_cache['source'] = 'wrong'
    if fault == 'cache': new_cache['name'] = 'other'
    if fault == 'extra': new_cache['not_understood'] = True
    if fault == 'reference': ref['uuid'] = '7'*16
    if fault == 'disk': disk['ATTR']['id']['value'] = 'wrong'
    if fault == 'other': new['x'] = 50
    if fault == 'after': new['value'] = '7'*16
    saved = capture(old_cache, attr)
    if fault == 'body': records['COMPONENT']['x'] = 12
    current = capture(new_cache, new)
    if fault == 'none':
        proof = serialized_defaults(saved, current, disk, {'p':{'Device'}}, {'p':ref})
        assert proof['materialized_device_ids'] == ['p']
        assert current['fingerprint'] != saved['fingerprint']
        with pytest.raises(ValueError, match='Device UUID'):
            serialized_defaults(saved, current, disk, {'p':{'Device'}})
    else:
        with pytest.raises(ValueError):
            serialized_defaults(saved, current, disk, {'p':{'Device'}}, {'p':ref})


@pytest.mark.parametrize('case', ['ok','no_receipt','unsupported_layer','disk_title','sort','disk_owner',
                                  'sink','missing_device','unknown_style','hidden','no_order'])
def test_replaced_device_template_layers_do_not_mask_other_changes(case):
    ref = dict(uuid='2'*16, name='R0603', libraryUuid='public')
    component = dict(partId='unit', attrs=dict(DeviceName=json.dumps(dict(uuid=ref['uuid'], name='R0603', source=''))))
    before = dict(dev=dict(key='Device', value='', zIndex=5), sym=dict(key='Symbol', value='6'*16, zIndex=8),
                  ref=dict(key='Designator', value='R1', x=20, y=-30, zIndex=9),
                  uid=dict(key='Unique ID', value='exiaor_eda_mcp_'+'0'*32, zIndex=11),
                  name=dict(key='Name', value=None, x=20, y=-10, zIndex=10, strikeout=False))
    before = {k:dict(v, parentId='r') for k,v in before.items()}
    after = {k:dict(v, strikeout=False) for k,v in before.items()}
    after['dev']['value'] = ref['uuid']
    after['uid']['zIndex'], after['name']['zIndex'] = 10,11
    disk = {k:dict(v, yAxisDirection='up',zIndex=z) for (k,v), z in zip(before.items(),[-2,1,2,-5,27])}
    for k in ('ref','name'):
        disk[k]['y'] *= -1
    for k in ('sym','ref'):
        disk[k]['strikeout'] = False
    disk['dev']['value'] = ref['uuid']
    if case == 'unsupported_layer': disk['sym']['zIndex'] = 0
    if case == 'disk_title': disk['ref']['value'] = 'other'
    if case == 'sort': after['name']['zIndex'] = 8
    if case == 'disk_owner': disk['dev']['parentId'] = 'other'
    if case == 'sink': after['uid']['value'] = 'other'
    if case == 'missing_device': before['dev']['value'] = ref['uuid']
    if case == 'unknown_style': after['name']['fontSize'] = 15
    if case == 'hidden': disk['name']['valueVisible'] = False
    if case == 'no_order': disk['name']['zIndex'] = 2

    def capture(fields):
        return snapshot('|\n'.join([json.dumps(dict(type='COMPONENT',id='r')) + '||' + json.dumps(component),
                                     source(fields)['source']]))
    args = (capture(before), capture(after), {'ATTR':disk}, {'r':{v['key'] for v in before.values()}},
            {'r':ref}, [] if case == 'no_receipt' else ['r'])
    if case == 'ok':
        assert serialized_defaults(*args)['replacement_layers'] == ['r']
    else:
        with pytest.raises(ValueError):
            serialized_defaults(*args)


@pytest.mark.parametrize('fault', ['moved', 'visible', 'linked', 'old_layer', 'saved_layer', 'missing', None])
def test_empty_flag_relevance_layer_requires_explicit_saved_null(fault):
    old = dict(parentId='f', key='Relevance', value='[]', zIndex=0,
               x=None, y=None, rotation=None, keyVisible=None, valueVisible=None)
    if fault == 'visible': old['keyVisible'] = True
    if fault == 'linked': old['value'] = '["foreign"]'
    if fault == 'moved': old['x'] = 0
    if fault == 'old_layer': old['zIndex'] = 5
    changed = dict(old, strikeout=False, zIndex=12)
    disk = dict(old, yAxisDirection='up', zIndex=2 if fault == 'saved_layer' else None)
    if fault == 'missing': disk.pop('zIndex')
    args = (source({'r': old}), source({'r': changed}), {'ATTR': {'r': disk}}, {'f': {'Relevance'}})
    if fault:
        with pytest.raises(ValueError):
            serialized_defaults(*args)
    else:
        assert serialized_defaults(*args)['attributes'][0]['new_z'] == 12


@pytest.mark.parametrize('fault', [None,'extra','key','value','missing','stored','new','wire','label','position'])
def test_new_wire_allows_only_one_empty_net_display_renumbered_on_reload(fault):
    old = dict(parentId='w', key='NET', value='', zIndex=3, x=300, y=-100, keyVisible=False, valueVisible=True)
    if fault == 'key': old['keyVisible'] = True
    if fault == 'label': old['value'] = 'DEMO'
    current = dict(old,zIndex=1)
    stored = dict(old,y=100,yAxisDirection='up',zIndex=None)
    if fault == 'value': current['value'] = 'unexpected'
    if fault == 'missing': stored.pop('zIndex')
    if fault == 'stored': stored['zIndex'] = 1
    if fault == 'new': current['zIndex'] = 2
    if fault == 'position': current['x'] = 305
    disk = {'ATTR':{'name':stored},'WIRE':{} if fault == 'wire' else {'w':{}}}
    def page(row):
        fields = dict(name=row)
        if fault == 'extra':
            fields['other'] = dict(old,value='name')
        return snapshot('{"type":"WIRE","id":"w"}||{}|\n' + source(fields)['source'])
    args = (page(old),page(current),disk,{'m':{'Relevance'}})
    if fault:
        with pytest.raises(ValueError):
            serialized_defaults(*args)
    else:
        assert serialized_defaults(*args)['attributes'][0]['key'] == 'NET'


@pytest.mark.parametrize('fault',[None,'saved','align','linked','rotation','visible','moved','identity'])
@pytest.mark.parametrize('alignment',['RIGHT_MIDDLE','LEFT_MIDDLE'])
@pytest.mark.parametrize('layer',[10,13])
def test_empty_port_template_linkage_has_a_fixed_position_and_independent_disk_match(fault, alignment, layer):
    owner = dict(PrimitiveId='m', ComponentType='netport', Component=dict(libraryUuid='public'))
    old = dict(parentId='m',key='Relevance',value='',zIndex=layer,align=alignment,x=200,y=-70,
               rotation=90,keyVisible=None,valueVisible=None)
    if fault == 'align': old['align'] = 'LEFT'
    if fault == 'linked': old['value'] = '[]'
    if fault == 'rotation': old['rotation'] = 20
    if fault == 'visible': old['valueVisible'] = True
    stored = dict(old,y=70,yAxisDirection='up')
    observed = dict(old,strikeout=False,zIndex=4)
    if fault == 'saved': stored['x'] = 201
    if fault == 'moved': observed['x'] = 201
    if fault == 'identity': owner['ComponentType'] = 'part'
    def sample(row):
        return snapshot('{"type":"COMPONENT","id":"m"}||{}|\n'+source({'r':row})['source'])
    args = (sample(old),sample(observed),{'ATTR':{'r':stored}},attribute_owners([owner]))
    if fault:
        with pytest.raises(ValueError):
            serialized_defaults(*args)
    else:
        assert serialized_defaults(*args)['attributes'][0]['new_z'] == 4



@pytest.mark.parametrize('fault',[None,'unplaced','unbound','layer','order','visibility','text','disk','motion',
                                  'parent','partial','hole','extra','missing','type'])
def test_placed_template_requires_complete_disk_verified_shift(stored, fault):
    original,observed,disk,owners=stored
    original.pop('c')
    observed.pop('c')
    disk['COMPONENT']={'r1':{}}
    for i,key in enumerate(('LCSC Part Name','Supplier Part','Name','Description'),12):
        aid = 'b' if key == 'Name' else str(i)
        row = dict(original['b'],zIndex=i) if aid == 'b' else dict(key=key,parentId='r1',zIndex=i,value='test')
        original[aid]=row
        observed[aid]=dict(row,zIndex=i-1)
        disk['ATTR'][aid]=dict(row,yAxisDirection='up')
        if aid=='b':
            disk['ATTR'][aid]['y']=-row['y']
    if fault=='layer':
        observed['b']['zIndex']=12
    if fault=='order':
        observed['a']['zIndex']=13
    if fault=='visibility':
        observed['b']['valueVisible']=False
    if fault=='text':
        observed['13']['value']='changed'
    if fault=='disk':
        disk['ATTR']['13']['value']='changed'
    if fault=='motion':
        observed['b']['x']+=1
    if fault=='parent':
        observed['13']['parentId']='other'
    if fault=='partial':
        observed['12']['zIndex']=12
    if fault=='hole':
        original['13']['zIndex']=11
    if fault=='extra':
        observed['13']['extra']=0
    if fault=='type':
        observed['13']['zIndex']=12.0
    if fault=='missing':
        disk['COMPONENT']={}
    kwargs=dict(references={} if fault=='unbound' else {'r1':dict(uuid='resistor')},
                placements=[] if fault=='unplaced' else ['r1'])
    def sample(rows):
        return snapshot('{"type":"COMPONENT","id":"r1"}||{}|\n'+source(rows)['source'])
    args=(sample(original),sample(observed),disk,owners)
    if fault:
        with pytest.raises(ValueError):
            serialized_defaults(*args,**kwargs)
    else:
        proof=serialized_defaults(*args,**kwargs)
        assert len(proof['attributes'])==5
        assert any(r['key']=='Name' and r['old_z']==14 and r['new_z']==13 for r in proof['attributes'])


@pytest.mark.parametrize('fault',[None,'device','model','net','link','layer','moved','missing','disk','part','visible'])
@pytest.mark.parametrize('power',[False,True])
@pytest.mark.parametrize('cached',[False,True])
def test_reused_flag_template_needs_matching_marker_and_all_hidden_fields(fault,power,cached):
    owner=dict(PrimitiveId='g',ComponentType='netflag',Component=dict(libraryUuid='lib'))
    if fault=='part':
        owner['ComponentType']='part'
    attrs=[('Name','GND',3,6),('Global Net Name','GND',17,7),('Relevance','[]',0,9),
           ('Device','',18,8),('Description',None,19,10),('3D Model',None,20,11),
           ('3D Model Title',None,21,12),('3D Model Transform',None,22,13)]
    if power:
        attrs=[('Name','VIN',9,4),('Global Net Name','VIN',11,5),('Relevance','[]',0,7),
               ('Device','',12,6),('Description',None,13,8),('3D Model',None,14,9),
               ('3D Model Title',None,15,10),('3D Model Transform',None,16,11)]
    old,observed,disk={},{},dict(COMPONENT={'g':{}},ATTR={})
    for i,(key,value,z,target) in enumerate(attrs):
        if cached and key=='Device':
            value='abcd1234abcd1234'
        if fault=='missing' and key=='3D Model':
            continue
        if fault=='model' and key=='3D Model':
            value='model'
        if fault=='device' and key=='Device':
            value='other'
        if fault=='net' and key=='Global Net Name':
            value='VCC'
        if fault=='link' and key=='Relevance':
            value='["not-empty"]'
        v=dict(parentId='g',key=key,value=value,zIndex=z,keyVisible=None,valueVisible=None,x=None,y=None,rotation=None)
        if fault=='visible' and key=='3D Model Title':
            v['valueVisible']=True
        old[str(i)]=v
        observed[str(i)]=dict(v,zIndex=target)
        if i<3:
            observed[str(i)]['strikeout']=False
        disk['ATTR'][str(i)]=dict(v,yAxisDirection='up')
    if fault=='layer':observed['7']['zIndex']=99
    if fault=='moved':observed['3']['x']=0
    if fault=='disk':disk['ATTR']['6']['value']='changed'
    def sample(rows):
        return snapshot('{"type":"COMPONENT","id":"g"}||{}|\n'+source(rows)['source'])
    refs = {'g':dict(uuid='abcd1234abcd1234',libraryUuid='lib')} if cached else {}
    args=(sample(old),sample(observed),disk,attribute_owners([owner]),refs)
    if fault:
        with pytest.raises(ValueError):
            serialized_defaults(*args)
    else:
        assert len(serialized_defaults(*args)['attributes'])==8
        if cached:
            with pytest.raises(ValueError):
                serialized_defaults(*args[:-1])


@pytest.mark.parametrize('cached', [True, False])
@pytest.mark.parametrize('fault', [None, 'missing', 'unmatched', 'motion', 'text', 'hidden', 'order', 'disk'])
def test_verified_port_device_layer_only(cached, fault):
    ref = dict(uuid='1234abcd1234abcd', libraryUuid='public')
    owner = dict(PrimitiveId='p', ComponentType='netport', Component=ref)
    rows = [('Symbol',1,2,'symbol'), ('Name',2,3,'SWIO'), ('Relevance',10,4,''),
            ('Device',11,5,ref['uuid'] if cached else ''), ('Description',12,6,'Netport-BI'),
            ('Add into BOM',13,7,'yes'), ('Convert to PCB',14,8,'yes'), ('Designator',15,9,None),
            ('Unique ID',16,10,None), ('Manufacturer',17,11,None), ('Manufacturer Part',18,12,None),
            ('Supplier',19,13,None), ('Supplier Part',20,14,None)]
    original, reopened, disk = {}, {}, dict(COMPONENT={'p':{}},ATTR={})
    for key,before,after,value in rows:
        if fault=='missing' and key=='Description':
            continue
        v=dict(parentId='p', key=key, value=value, zIndex=before,
               keyVisible=None, valueVisible=None, x=None, y=None, rotation=None)
        if key=='Device' and fault=='unmatched':
            v['value']='foreign'
        if key=='Device' and fault=='hidden':
            v['valueVisible']=True
        if key=='Relevance':
            v.update(x=60,y=-80,rotation=180,align='RIGHT_MIDDLE')
        original[key]=v
        reopened[key]=dict(v,zIndex=after)
        if key in ('Symbol','Name','Relevance'):
            reopened[key]['strikeout']=False
        disk['ATTR'][key]=dict(v,yAxisDirection='up', y=80 if key=='Relevance' else None)
    if fault=='motion': reopened['Device']['x']=170
    if fault=='text': reopened['Name']['value']='CHANGED'
    if fault=='order': reopened['Device']['zIndex']=4
    if fault=='disk': disk['ATTR']['Device']['value']='wrong'
    def page(data):
        return snapshot('{"type":"COMPONENT","id":"p"}||{}|\n'+source(data)['source'])
    args=(page(original),page(reopened),disk,attribute_owners([owner]),{'p':ref})
    if fault:
        with pytest.raises(ValueError):
            serialized_defaults(*args)
    else:
        assert len(serialized_defaults(*args)['attributes'])==len(rows)


@pytest.mark.parametrize('fault',[None,'part','reference','layer','disk','changed','no_owner'])
def test_compact_reused_port_needs_native_ownership_and_exact_disk(fault):
    owner=dict(PrimitiveId='v', ComponentType='netport', Component=dict(libraryUuid='lib'))
    ref=dict(uuid='abcd1234abcd1234', libraryUuid='lib',marker_kind='netport')
    attrs=[('Symbol',1,2,'sym'), ('Name',2,3,'LIGHT'), ('Device',11,5,''), ('Description',12,6,None)]
    old,new,disk={},{},dict(COMPONENT={'v':{}},ATTR={})
    for key, layer, observed, value in attrs:
        v=dict(parentId='v',key=key,x=None,y=None,rotation=None,value=value,
               keyVisible=None,valueVisible=None,zIndex=layer)
        old[key]=v
        new[key]=dict(v,zIndex=observed)
        if key in ('Name','Symbol'):
            new[key]['strikeout']=False
        disk['ATTR'][key]=dict(v,yAxisDirection='up')
    if fault=='part': ref['marker_kind']='part'
    if fault=='reference': old['Device']['value']='wrong'
    if fault=='layer': new['Description']['zIndex']=13
    if fault=='disk': disk['ATTR']['Device']['zIndex']=21
    if fault=='changed': new['Device']['x']=30
    if fault=='no_owner': disk['COMPONENT'].clear()
    def page(data):
        return snapshot('{"type":"COMPONENT","id":"v"}||{}|\n'+source(data)['source'])
    args=page(old),page(new),disk,attribute_owners([owner]),{'v':ref}
    if fault:
        with pytest.raises(ValueError):
            serialized_defaults(*args)
    else:
        assert len(serialized_defaults(*args)['attributes'])==4

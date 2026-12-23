"""Explicit four-pin switching, including a staged failure before original removal."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import document_persistence, marker_conversion, schematic_replacement_receipt as receipt, switch_replacement as sw
from test_schematic_replacement import PARAMS, ReplacementFixture, ref, replacement_plan, replacement_apply

P = dict(PARAMS, _client={'id':'client'}, _job_id='a'*32, exclusive_editor_control=True)
OLD = {'1':(-20,-10), '2':(20,-10), '3':(20,10), '4':(-20,10)}
NEW = {'1':(20,10), '2':(-20,10), '3':(20,-10), '4':(-20,-10)}


class Buttons(ReplacementFixture):
    def __init__(self, path):
        super().__init__(path)
        self.parts.clear()
        self.records.clear()
        self.items = []
        self.info = dict(PARAMS, owner=P['_client'], operation='schematic.component_replace.apply')
        lease = dict(PARAMS, owner=P['_client'], lease_id='lease', expires_in_seconds=100)
        self.service.store = self.store
        self.service.extensions = {P['session']:dict(transport='official-cli',instance_id='window')}
        self.service.coordinator = SimpleNamespace(current=lambda:None, snapshot=lambda:{'leases':[lease]})
        self.service.jobs = SimpleNamespace(update=lambda key,**kw:self.info.update(kw), status=lambda key:self.info)
        self.bad_pose = False
        for key, d, x in [('one','K1',120),('two','K2',400)]:
            self.add_part(key, d, x, True, True)
            cache = dict(name='B3F-4000', uuid='a'*16, source='')
            self.parts[key].update(Component=ref('a'*16, 'B3F-4000'), ManufacturerId='B3F-4000',
                                   SupplierId='C87494', partId='Old.1', attrs={'DeviceName':json.dumps(cache)})
            for n, y, net in [('1',-200,'GND'),('2',-220,'SIG'+d)]:
                self.records['LINE',d+'-'+n+'-line'].update(startY=y, endY=y)
                self.records['ATTR',d+'-'+n+'-net']['value'] = net
            self.set_nc(key, '2')
            self.set_nc(key, '4')
            self.items.append(dict(primitive_id=key, library_uuid='system', device_uuid='b'*16,
                switch_contacts=dict(designator=d, signal_net='SIG'+d, source_supplier_id='C87494',
                                     target_supplier_id='C2826937', equivalent_pairs=deepcopy(sw.PAIRS),
                                     pin_map=dict(sw.PIN_MAP))))

    async def capture(self, p):
        for key in ('one', 'two'):
            for name in ('Designator','Unique ID','Device','Symbol'):
                self.records.pop(('ATTR', key+'-'+name), None)
            if key in self.parts:
                c = self.parts[key]
                for name, value in [('Designator',c['Designator']), ('Unique ID',c['UniqueId']),
                                    ('Device',''), ('Symbol','source-symbol')]:
                    self.records['ATTR', key+'-'+name] = dict(parentId=key,key=name,value=value)
        return await super().capture(p)

    def pins(self, primitive):
        c = self.parts[primitive]
        offsets = OLD if c['SupplierId'] == 'C87494' else NEW
        sign = -1 if c['Rotation'] == 180 else 1
        return [dict(PrimitiveId=primitive+'-'+n, PinNumber=n, X=c['X']+sign*x, Y=c['Y']+sign*y,
                     NoConnected=self.nc.get(primitive, {}).get(n, False)) for n,(x,y) in offsets.items()]

    async def native_measurements(self, *args, **kw):
        result = await super().native_measurements(*args, **kw)
        return dict(result, _independent_native_components=deepcopy(self.parts))

    def model(self, page, parts, pins, wires):
        contacts = {}
        for c in parts:
            key, d = c['PrimitiveId'], c['Designator']
            contacts[d+'-1'] = [key+'-1']
            contacts[d+'-2'] = [key+('-3' if c['SupplierId'] == 'C87494' else '-4')]
        return dict(pins=pins, contacts=contacts,
                    effective={k:self.records['ATTR',k+'-net']['value'] for k in contacts})

    async def api(self, p, path, args=()):
        if path == 'dmt_Schematic.getCurrentSchematicInfo':
            return dict(parentProjectUuid=P['project_id'], uuid='sch', page=[dict(uuid=P['document_id'])])
        if path == 'sch_PrimitiveWire.getAll':
            return []
        if path == 'sch_PrimitiveComponent.getAll':
            return deepcopy(list(self.parts.values()))
        if path == 'lib_Device.get':
            return {**ref(args[0],sw.TARGET), 'subPartNames':[sw.TARGET+'.1'],
                    'association':dict(symbol=ref('new-symbol'),footprint=ref('new-pad')),
                    'property':dict(manufacturerId=sw.TARGET, supplierId='C2826937', designator='K?')}
        if path == 'lib_Symbol.getGeometry':
            offsets = OLD if args[0] == 'source-symbol' else NEW
            return dict(uuid=args[0], bodyBBox=dict(minX=-10,maxX=10,minY=-10,maxY=10),
                        pins=[dict(pinNumber=n,x=x,y=y,rotation=180 if x<0 else 0,length=10)
                              for n,(x,y) in offsets.items()])
        if path == 'lib_Footprint.getGeometry':
            return dict(uuid=args[0], pads=[dict(padNumber=n,x=x,y=y,width=5) for n,(x,y) in NEW.items()])
        return await super().api(p, path, args)

    def transfer_device(self, incoming, old):
        return dict(old, PrimitiveId=incoming, Component=ref('b'*16,sw.TARGET), Symbol=ref('new-symbol'),
                    Footprint=ref('new-pad','target-pad'), SubPartName=sw.TARGET+'.1',
                    ManufacturerId=sw.TARGET, SupplierId='C2826937', Rotation=0 if self.bad_pose else 180)

    async def call(self, session, action, parameters):
        if parameters.get('phase') == 'add':
            assert parameters.get('switch_half_turn') is True
        value = await super().call(session, action, parameters)
        if action == 'api.capabilities':
            value['scoped_switch_half_turn'] = True
        return value


@pytest.fixture
def host(tmp_path, monkeypatch):
    fixture = Buttons(tmp_path)
    fixture.tabs = [dict(tabId=P['document_id']+'@'+P['project_id'],
                         data={'doctype':1, 'pid':P['project_id'], 'data-schematic-uuid':'sch',
                               'data-model-sheet-uuid':P['document_id']})]
    async def tabs(w, p):
        return dict(tabs=fixture.tabs)
    monkeypatch.setattr(document_persistence, 'native_editor_tabs', tabs)
    monkeypatch.setattr(marker_conversion, 'model', fixture.model)
    yield fixture
    fixture.store.db.close()


async def test_switch_does_not_start_when_pcb_would_block_save(host):
    host.tabs.append(dict(tabId='board', data={'doctype':3}, isUnSaved=True))
    plan = await replacement_plan(host, dict(P, items=host.items))
    result = await replacement_apply(host, dict(P, plan_id=plan['plan_id']))
    assert 'Save All' in result['items'][0]['error']
    assert not host.backups and not host.calls


async def test_two_buttons_require_exclusive_control(host):
    plan = await replacement_plan(host, dict(P, items=host.items))
    assert plan['state'] == 'planned', plan
    assert all(i['line_edits'] == [] and i['nc_pins'] == ['2','3'] for i in plan['items'])
    p = dict(P, plan_id=plan['plan_id'])
    with pytest.raises(ValueError):
        await replacement_apply(host, dict(p, exclusive_editor_control=False))
    assert not host.calls


@pytest.mark.parametrize('fault', [None, 'owner', 'receipt', 'wrong_target', 'fingerprint', 'nc_ack'])
async def test_verify_first_switch_then_write_only_remaining_and_bind_both(host, monkeypatch, fault):
    batch = await replacement_plan(host, dict(P, items=host.items))
    original = sw.check_networks

    async def fail_readback(*args, **kwargs):
        if kwargs.get('replaced'):
            raise ValueError('An ordinary component differs from the current schematic source')
        return await original(*args, **kwargs)

    monkeypatch.setattr(sw, 'check_networks', fail_readback)
    result = await replacement_apply(host, dict(P, plan_id=batch['plan_id']))
    assert result['state'] == 'needs_review' and len(host.calls) == 5
    monkeypatch.setattr(sw, 'check_networks', original)
    previous = deepcopy(dict(host.info, state='finished',result=result))
    host.info = dict(PARAMS, owner=P['_client'], operation='schematic.component_replace.apply')
    host.service.jobs.status = lambda key: previous if key == P['_job_id'] else host.info
    page = await host.capture(P)
    p = dict(P, _job_id='b'*32, items=host.items[1:], previous_switch_job_id=P['_job_id'],
             expected_fingerprint=page['fingerprint'])
    if fault == 'owner':
        previous['owner']['id'] = 'other'
    if fault == 'receipt':
        previous['result']['items'][0]['steps'].pop()
    if fault == 'wrong_target':
        p['items'] = host.items[:1]
    if fault == 'fingerprint':
        p['expected_fingerprint'] = 'stale'
    if fault == 'nc_ack':
        previous['result']['items'][0]['steps'][-1]['response']['NoConnected'] = False
        host.store.operation_receipt('schematic-component-replacement:'+batch['plan_id'], previous['result'])
    if fault:
        with pytest.raises(ValueError):
            await replacement_plan(host, p)
        assert len(host.calls) == 5
        return
    fresh = await replacement_plan(host, p)
    assert fresh['verified_previous']['item']['state'] == 'verified_read_only'
    assert fresh['designator'] == 'K2' and len(host.calls) == 5
    current = dict(P, _job_id='c'*32, plan_id=fresh['plan_id'])
    result = await replacement_apply(host, current)
    assert result['state'] == 'replaced' and result['completed_count'] == 1
    assert len(host.calls) == 10
    assert all(call.get('primitive_id') == 'two' or call.get('component_id') == 'two-draft'
               for _,call in host.calls[5:])
    host.info.update(state='finished', result=result)
    page = await host.capture(current)
    args = host.service, dict(P, replacement_job_id=current['_job_id']), page, list(host.parts.values())
    evidence, pairs = receipt.validate(*args)
    assert evidence['previous_switch_verified'] and evidence['verified_switch_ids'] == ['one-draft','two-draft']
    await receipt.check_switches(host, current, page, pairs)
    assert previous['result']['state'] == 'needs_review'
    previous['result']['items'][0]['steps'].clear()
    with pytest.raises(ValueError):
        receipt.validate(*args)


async def test_two_buttons_and_save_receipt(host):
    plan = await replacement_plan(host, dict(P, items=host.items))
    p = dict(P, plan_id=plan['plan_id'])
    result = await replacement_apply(host, p)
    assert result['state'] == 'replaced', result['items']
    assert result['completed_count'] == 2
    assert all(i['effective_names_verified'] and i['restored_nc_pins'] == ['2','3'] for i in result['items'])
    assert len(host.calls) == 10
    host.info.update(state='finished', result=result)
    page = await host.capture(p)
    evidence, pairs = receipt.validate(host.service, dict(P,replacement_job_id=P['_job_id']),
                                       page, list(host.parts.values()))
    assert evidence['verified_switch_ids'] == ['one-draft','two-draft']
    await receipt.check_switches(host, p, page, pairs)
    await replacement_apply(host, p)
    assert len(host.calls) == 10
    host.remove_nc('two-draft')
    with pytest.raises(ValueError):
        await receipt.check_switches(host, p, await host.capture(p), pairs)


@pytest.mark.parametrize('fault', ['ordinary','cross_pair','net','nc','cache','stale','pose'])
async def test_switch_guard(host, fault):
    request = host.items[0]['switch_contacts']
    if fault == 'ordinary':
        for item in host.items:
            item.pop('switch_contacts')
    if fault == 'cross_pair':
        request['pin_map'].update({'1':'4','3':'1'})
    if fault == 'net':
        request['signal_net'] = 'OTHER'
    if fault == 'nc':
        host.remove_nc('two')
    if fault == 'cache':
        host.parts['one']['attrs']['DeviceName'] = '{}'
    if fault in ('cross_pair','cache','net'):
        with pytest.raises(ValueError):
            await replacement_plan(host, dict(P,items=host.items))
    else:
        plan = await replacement_plan(host, dict(P,items=host.items))
        if fault in ('stale','pose'):
            p = dict(P, plan_id=plan['plan_id'])
            if fault == 'stale':
                host.service.extensions[P['session']]['instance_id'] = 'different'
                with pytest.raises(ValueError):
                    await replacement_apply(host, p)
            else:
                host.bad_pose = True
                result = await replacement_apply(host, p)
                assert result['state'] == 'needs_review'
                assert 'one' in host.parts and len(host.calls) == 1
                return
        else:
            assert plan['state'] == 'blocked'
    assert not host.calls

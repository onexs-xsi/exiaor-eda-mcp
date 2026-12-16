from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.workflows import Workflows


def native_source(*extra, document_id='sheet', doc_type='SCH_PAGE', components=()):
    rows = [({'type': 'DOCHEAD', 'id': 'head'}, {'uuid': document_id, 'docType': doc_type}),
            *(({'type': 'COMPONENT', 'id': identity}, {}) for identity in components), *extra]
    return ''.join(json.dumps(header) + '||' + json.dumps(props) + '|\n' for header, props in rows)


def wire_source(value='OLD', **visibility):
    return native_source(
        ({'type': 'WIRE', 'id': 'wire'}, {}),
        ({'type': 'LINE', 'id': 'line'}, {'lineGroup': 'wire', 'startX':20, 'startY':0, 'endX':30, 'endY':0}),
        ({'type': 'ATTR', 'id': 'net'}, {'parentId': 'wire', 'key': 'NET', 'value': value, **visibility}),
        components=('marker',),
    )


class NetworkHost:
    def __init__(self, *, create_type=None, readback=None, existing=(), after=None):
        self.calls = []
        self.components = deepcopy(list(existing))
        self.create_type = create_type
        self.readback = readback
        self.check_target = AsyncMock()
        self.prior = dict(fingerprint='before', source=native_source(components=[x['PrimitiveId'] for x in self.components]))
        self.store = SimpleNamespace(get=lambda key: self.prior)
        self.backup = AsyncMock(return_value={'backup_id': 'backup', 'fingerprint': 'before'})
        self.schematic_component_fonts = AsyncMock()
        self.finish_network_write = AsyncMock(return_value={'state': 'clear'})
        def current(params):
            if not any(x['PrimitiveId'] == 'marker' for x in self.components):
                return self.prior
            return after if after is not None else dict(fingerprint='after', source=native_source(
                components=[row['PrimitiveId'] for row in self.components]))
        self.capture = AsyncMock(side_effect=current, return_value=after)

    async def api_reads(self, params, queries):
        return [[dict(PrimitiveId=keys[0]+'-1',PinNumber='1',NoConnected=False,X=0 if keys[0]=='marker' else 40,Y=0)]
                for _, keys in queries]

    async def api(self, params, path, args=None):
        if path == 'sch_PrimitiveWire.getAll':
            return [dict(PrimitiveId='wire', Net='OLD', Line=[20,0,30,0])]
        self.calls.append((path, args))
        if path in ('sch_PrimitiveComponent.createNetPort', 'sch_PrimitiveComponent.createNetFlag'):
            component_type = self.create_type or ('netport' if path.endswith('createNetPort') else 'netflag')
            obj = {'PrimitiveId': 'marker', 'Net': args[1], 'ComponentType': component_type}
            self.components.append(deepcopy(obj))
            return obj
        if path == 'sch_PrimitiveComponent.getAll':
            rows = deepcopy(self.components)
            placed = any(x['PrimitiveId'] == 'marker' for x in rows)
            assert self.check_target.await_count >= (2 if placed else 1)
            return self.readback(rows) if self.readback and placed else rows
        raise AssertionError(f'Unexpected native call {path}')


def request(**placement):
    return {'session': 'session', 'project_id': 'project', 'document_id': 'sheet', 'placements': [
        {'net': 'GND', 'kind': 'ground', 'x': 0, 'y': 0, **placement},
    ]}


class RotatingNetworkHost(NetworkHost):
    def __init__(self, defect=None):
        super().__init__();self.defect=defect
        self.service=SimpleNamespace(call=self.marker_call)

    async def marker_call(self, session, action, params):
        assert action=='network_marker.rotation'
        assert params['component_type']==self.components[-1]['ComponentType']
        self.calls.append((action,params))
        if self.defect!='ignored':self.components[-1]['Rotation']=params['rotation']
        if self.defect=='identity':self.components[-1]['Net']='unexpected'
        return deepcopy(self.components[-1])

    async def api(self, params, path, args=None):
        if path in ('sch_PrimitiveComponent.createNetPort','sch_PrimitiveComponent.createNetFlag'):
            returned=await super().api(params,path,args)
            self.components[-1].update(X=args[2],Y=args[3],Rotation=(-args[4])%360)
            # Current constructor acknowledgement can echo the requested angle.
            return {**self.components[-1],'Rotation':args[4]}
        if path=='sch_PrimitiveComponent.modify':
            raise AssertionError('Native ordinary-part guard rejects network markers')
        if path=='sch_PrimitiveComponent.get':
            self.calls.append((path,args));return deepcopy(self.components[-1])
        return await super().api(params,path,args)


@pytest.mark.asyncio
@pytest.mark.parametrize('style',['port','flag'])
@pytest.mark.parametrize('angle',[90,270])
async def test_network_factory_uses_zero_then_one_setter_and_independent_read(style,angle):
    host=RotatingNetworkHost();result=await Workflows.netlabel_place(host,request(style=style,rotation=angle))
    assert result['state']=='completed' and result['created'][0]['Rotation']==angle
    assert host.calls[0][1][-1]==0
    assert len([c for c in host.calls if c[0]=='network_marker.rotation'])==1
    assert len([c for c in host.calls if c[0]=='sch_PrimitiveComponent.get'])==1


@pytest.mark.asyncio
@pytest.mark.parametrize('defect',['ignored','identity'])
async def test_network_rotation_failure_retains_created_identity_and_never_replays(defect):
    host=RotatingNetworkHost(defect);result=await Workflows.netlabel_place(host,request(rotation=270))
    assert result['state']=='partial' and result['created'][0]['PrimitiveId']=='marker'
    assert 'did not verify' in result['error']
    host.finish_network_write.assert_not_awaited()
    assert len([c for c in host.calls if c[0]=='sch_PrimitiveComponent.createNetPort'])==1
    assert len([c for c in host.calls if c[0]=='network_marker.rotation'])==1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,net,direction', [('ground', 'GND', 'BI'), ('power', '3V3', 'IN'), ('signal', 'WAKE_INT_N', 'OUT')])
async def test_network_markers_default_to_real_ports_for_every_kind(kind, net, direction):
    host = NetworkHost()
    result = await Workflows.netlabel_place(host, request(
        kind=kind, net=net, direction=direction, scope='boundary' if kind == 'signal' else 'local'))
    assert result['state'] == 'completed'
    assert host.calls[0] == ('sch_PrimitiveComponent.createNetPort', [direction, net, 0.0, 0.0, 0.0])
    assert result['network_expression'] == 'ports_only'
    assert result['network_expression_audit']['passed'] is True
    assert result['network_expression_audit']['native_port_ids'] == ['marker']
    assert result['network_expression_audit']['native_flag_ids'] == []
    assert result['network_expression_audit']['native_coverage_verified'] is True
    assert result['network_expression_audit']['source_component_ids'] == ['marker']
    assert result['persistence_verified'] is False


@pytest.mark.asyncio
async def test_flag_creation_requires_explicit_style_and_actual_readback():
    host = NetworkHost()
    result = await Workflows.netlabel_place(host, request(style='flag'))
    assert result['state'] == 'completed'
    assert [path for path, _ in host.calls] == [
        'sch_PrimitiveComponent.createNetFlag', 'sch_PrimitiveComponent.getAll',
    ]
    assert result['network_expression'] == 'explicit_flags'
    assert result['network_expression_audit']['native_flag_ids'] == ['marker']


@pytest.mark.asyncio
async def test_create_port_returning_native_flag_keeps_partial_identity_without_retry():
    host = NetworkHost(create_type='netflag')
    result = await Workflows.netlabel_place(host, request())
    assert result['state'] == 'partial'
    assert result['backup_id'] == 'backup'
    assert result['created'] == [{'PrimitiveId': 'marker', 'Net': 'GND', 'ComponentType': 'netflag'}]
    assert 'type' in result['error'].lower()
    assert [path for path, _ in host.calls].count('sch_PrimitiveComponent.createNetPort') == 1
    host.finish_network_write.assert_not_awaited()
    assert result.get('network_expression') != 'ports_only'


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [
    lambda rows: [dict(rows[0], ComponentType='netflag')],
    lambda rows: [dict(rows[0], Net='OTHER')],
    lambda rows: [],
    lambda rows: rows + rows,
])
async def test_created_marker_must_match_unique_native_type_and_net_after_layout(change):
    host = NetworkHost(readback=change)
    result = await Workflows.netlabel_place(host, request())
    assert result['state'] == 'partial'
    assert result['created'][0]['PrimitiveId'] == 'marker'
    assert result.get('network_expression') != 'ports_only'
    assert [path for path, _ in host.calls].count('sch_PrimitiveComponent.createNetPort') == 1


@pytest.mark.asyncio
async def test_default_port_cannot_claim_page_with_existing_native_flags_is_ports_only():
    host = NetworkHost(existing=[{'PrimitiveId': 'old-flag', 'Net': 'GND', 'ComponentType': 'netflag'}])
    with pytest.raises(ValueError, match='Existing flags'):
        await Workflows.netlabel_place(host, request())
    assert host.calls == [('sch_PrimitiveComponent.getAll', None)]


@pytest.mark.asyncio
async def test_native_readback_cannot_omit_source_component_that_is_an_existing_flag():
    host = NetworkHost(existing=[{'PrimitiveId': 'old-flag', 'Net': 'GND', 'ComponentType': 'netflag'}],
                       readback=lambda rows: [row for row in rows if row['PrimitiveId'] != 'old-flag'])
    result = await Workflows.netlabel_place(host, dict(request(), network_expression='preserve', expected_fingerprint='before'))
    assert result['state'] == 'partial'
    assert 'coverage' in result['error'].lower()
    assert result['network_expression_audit']['source_component_ids'] == ['marker', 'old-flag']
    assert result['network_expression_audit']['native_component_ids'] == ['marker']
    assert result['network_expression_audit']['native_coverage_verified'] is False
    assert result.get('network_expression') != 'ports_only'
    assert [path for path, _ in host.calls].count('sch_PrimitiveComponent.createNetPort') == 1


@pytest.mark.asyncio
async def test_native_readback_cannot_add_component_absent_from_source():
    host = NetworkHost(readback=lambda rows: rows + [
        {'PrimitiveId': 'phantom', 'Net': 'OTHER', 'ComponentType': 'netport'},
    ])
    result = await Workflows.netlabel_place(host, request())
    assert result['state'] == 'partial'
    assert 'coverage' in result['error'].lower()
    assert result['network_expression_audit']['native_coverage_verified'] is False
    assert result.get('network_expression') != 'ports_only'


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [
    wire_source(valueVisible=True, keyVisible=False),
    wire_source(keyVisible=False),
    wire_source(value='', valueVisible=False, keyVisible=True),
])
@pytest.mark.parametrize('style', ['port', 'flag'])
async def test_visible_wire_net_readback_is_partial_and_preserves_electrical_value(source, style):
    host = NetworkHost(after={'fingerprint': 'after', 'source': source})
    result = await Workflows.netlabel_place(host, request(style=style))
    assert result['state'] == 'partial'
    assert result['after_fingerprint'] == 'after'
    audit = result['network_expression_audit']
    assert audit['passed'] is False
    assert audit['violations'][0]['attribute_id'] == 'net'
    assert audit['violations'][0]['record']['properties']['value'] == ('' if '"value": ""' in source else 'OLD')
    assert host.capture.return_value['source'] == source
    assert all(path in ('sch_PrimitiveComponent.createNetPort', 'sch_PrimitiveComponent.createNetFlag',
                        'sch_PrimitiveComponent.getAll') for path, _ in host.calls)
    assert result.get('network_expression') != 'ports_only'


@pytest.mark.asyncio
async def test_hidden_nonempty_wire_net_is_accepted_without_clearing_value():
    source = wire_source(valueVisible=False, keyVisible=False)
    host = NetworkHost(after={'fingerprint': 'after', 'source': source})
    host.prior['source'] = ''.join(row for row in source.splitlines(keepends=True) if 'COMPONENT' not in row)
    result = await Workflows.netlabel_place(host, request())
    assert result['state'] == 'completed'
    assert result['network_expression'] == 'ports_only'
    assert host.capture.return_value['source'] == source


@pytest.mark.asyncio
@pytest.mark.parametrize('after', [
    {'fingerprint': 'after'},
    {'fingerprint': 'after', 'source': ''},
    {'fingerprint': 'after', 'source': 'not-native-source'},
    {'fingerprint': 'after', 'source': native_source(document_id='other-sheet')},
    {'fingerprint': 'after', 'source': native_source(doc_type='SCH', components=('marker',))},
    {'fingerprint': 'after', 'source': json.dumps({'type': 'WIRE', 'id': 'wire'}) + '||{}|\n'},
])
async def test_success_requires_complete_native_source_for_requested_page(after):
    host = NetworkHost(after=after)
    result = await Workflows.netlabel_place(host, request())
    assert result['state'] == 'partial'
    assert result.get('network_expression') != 'ports_only'


@pytest.mark.asyncio
@pytest.mark.parametrize('patch', [{'style': 'typo'}, {'direction': 'BAD'}, {'style': 'flag', 'kind': 'signal'}])
async def test_invalid_expression_is_rejected_before_backup_or_write(patch):
    host = SimpleNamespace(backup=AsyncMock(return_value={}), api=AsyncMock(), check_target=AsyncMock())
    with pytest.raises(ValueError):
        await Workflows.netlabel_place(host, request(scope='boundary', **patch))
    host.backup.assert_not_awaited()
    host.api.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('policy,expected,match', [
    ('strict', None, 'visible wire'), ('preserve', None, 'reviewed'), ('preserve','stale','changed before'),
    ('other','before','Choose strict')])
async def test_existing_visible_labels_are_checked_before_any_write(policy, expected, match):
    host = NetworkHost()
    host.prior['source'] = wire_source(valueVisible=True)
    params = dict(request(), network_expression=policy)
    if expected is not None:
        params.update(expected_fingerprint=expected)
    with pytest.raises(ValueError, match=match):
        await Workflows.netlabel_place(host, params)
    assert not host.calls


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [None, 'flag', 'hidden', 'value', 'extra', 'position'])
async def test_preserve_keeps_prior_flags_and_visible_wire_properties(fault):
    row = dict(PrimitiveId='existing', ComponentType='netflag', Net='GND')
    original = wire_source(valueVisible=True, keyVisible=False).replace('"marker"', '"existing"')
    extra = native_source(components=['marker']).splitlines(keepends=True)[1]
    after = original + extra
    if fault == 'hidden':
        after = after.replace('true', 'false')
    if fault == 'value':
        after = after.replace('OLD', 'new')
    if fault == 'extra':
        after += original.splitlines(keepends=True)[-1].replace('"net"', '"new"')
    if fault == 'position':
        after = after.replace('"value":', '"x":100,"value":')
    def readback(rows):
        if fault == 'flag':
            rows[0]['Net'] = 'bad'
        return rows
    host = NetworkHost(existing=[row], readback=readback, after=dict(source=after, fingerprint='after'))
    host.prior['source'] = original
    result = await Workflows.netlabel_place(host, dict(request(), network_expression='preserve',
                                                       expected_fingerprint='before'))
    audit = result['network_expression_audit']
    if fault:
        assert result['state'] == 'partial' and not audit['passed']
    else:
        assert result['state'] == 'completed' and result['network_expression'] == 'preserve'
        assert audit['passed'] and audit['preserved_visible_ids'] == ['net']
        assert audit['preserved_flag_ids'] == ['existing']


@pytest.mark.asyncio
async def test_arrange_false_preserves_pose_and_runs_independent_review():
    host = NetworkHost()
    host.visual_review = AsyncMock(return_value={'state':'clear'})
    result = await Workflows.netlabel_place(host, dict(request(), arrange=False))
    assert result['state'] == 'completed' and not result['automatic_layout']
    host.finish_network_write.assert_not_awaited()
    host.visual_review.assert_awaited_once()
    assert result['network_expression_audit']['contacts'][0]['pin_id'] == 'marker-1'


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['createNetPort', 'createNetFlag'])
async def test_persistent_marker_creation_waits_for_one_receipt(name):
    from unittest.mock import Mock
    call = AsyncMock(return_value={'PrimitiveId':'m'})
    host = SimpleNamespace(service=SimpleNamespace(call=call, jobs=SimpleNamespace(checkpoint=Mock())))
    method = 'sch_PrimitiveComponent.' + name
    await Workflows.api(host, dict(session='s', _job_id='j'), method, [])
    call.assert_awaited_once()
    assert call.await_args.kwargs == dict(timeout=120)
    call.reset_mock()
    await Workflows.api(host, dict(session='s'), method, [])
    call.assert_awaited_once()
    assert not call.await_args.kwargs

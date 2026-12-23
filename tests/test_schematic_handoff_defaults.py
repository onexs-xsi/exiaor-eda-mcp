"""Source handoff exceptions require native identity, contacts and exact field deltas."""
from copy import deepcopy
import json
import pytest

from exiaor_eda_mcp import schematic_handoff_defaults as defaults
from exiaor_eda_mcp import schematic_reload_templates as templates
from exiaor_eda_mcp import schematic_transform_review as recovery
from test_schematic_pose import snapshot


def marker(ground):
    name = 'Ground-GND' if ground else 'Netport-OUT'
    net = 'GND' if ground else 'SIG'
    ref = dict(uuid='a'*16, name=name, libraryUuid='lib')
    sym = dict(ref, uuid='b'*16)
    part = dict(PrimitiveId='m', ComponentType='netflag' if ground else 'netport',
                Component=ref, Symbol=sym, Mirror=False, X=0, Y=0, Rotation=0, SubPartName='sub', Net=net, Name=net)
    cache = json.dumps(dict(uuid=ref['uuid'], name=name, source=''))
    body = dict(x=0, y=0, rotation=0, isMirror=False, partId='sub', attrs=dict(DeviceName=cache))
    pins = {'m':[dict(PrimitiveId='m-pin', PinNumber='1', PinName='OUT', pinType='OUT', NoConnected=False,
                      X=0, Y=0, Rotation=180)]}
    return part, body, pins


def fixture(ground):
    part, body, pins = marker(ground)
    net = part['Net']
    rows = [('DOCHEAD',None,dict(docType='SCH_PAGE',uuid='page')), ('COMPONENT','m',body),
            ('WIRE','w',{}), ('LINE','edge',dict(lineGroup='w',startX=0,startY=0,endX=10,endY=0))]
    for key, val in [('Device',''), ('Symbol',part['Symbol']['uuid']), ('Name',net)]:
        rows.append(('ATTR',key,dict(key=key, value=val, parentId='m')))
    if ground:
        rows.append(('ATTR','global',dict(key='Global Net Name', value=net, parentId='m')))
        rows.append(('ATTR','link',dict(key='Relevance', value='[]', parentId='m', x=None, y=None, rotation=None,
                                        keyVisible=None, valueVisible=None, zIndex=None)))
    else:
        for key,val in [('main',net),('blank','')]:
            rows.append(('ATTR',key,dict(key='NET', value=val, parentId='w', x=5, y=0, keyVisible=False,
                                         valueVisible=False, zIndex=2)))
    wires = [dict(PrimitiveId='w', Net=net if ground else '', Line=[0,0,10,0])]
    return rows, [part], pins, wires


def text(rows):
    return '|\n'.join(json.dumps(dict(id=i, type=t))+'||'+json.dumps(v) for t,i,v in rows)


@pytest.mark.parametrize('ground', [True, False])
@pytest.mark.parametrize('fault', [None, 'wrong_value', 'body', 'pose', 'wire', 'net', 'pin', 'other_field', 'extra'])
def test_only_proven_defaults_are_allowed(ground, fault):
    rows, parts, pins, wires = fixture(ground)
    source = text(rows)
    field = rows[-1][2]
    field.update({'zIndex':0} if ground else {'valueVisible':True})
    if fault == 'wrong_value': field['value'] = 'OTHER'
    if fault == 'body': rows[1][2]['attrs']['DeviceName'] = None
    if fault == 'pose': parts[0]['Y'] = 1
    if fault == 'wire': wires[0]['Line'][2] = 11
    if fault == 'net': wires[0]['Net'] = 'OTHER'
    if fault == 'pin': pins['m'][0]['NoConnected'] = True
    if fault == 'other_field': field['x'] = 11
    if fault == 'extra': rows[3][2]['strokeColor'] = 'red'
    page = snapshot(text(rows))
    if fault:
        with pytest.raises(ValueError):
            defaults.authenticate(source, page, parts, pins, wires)
    else:
        before = deepcopy(page)
        assert defaults.candidates(source, page['source']) == ['link' if ground else 'blank']
        result = defaults.authenticate(source, page, parts, pins, wires)
        assert result == dict(ground_link_ids=['link'] if ground else [], empty_secondary_ids=[] if ground else ['blank'])
        assert before == page


@pytest.mark.parametrize('fault', [None, 'missing', 'layer', 'stored', 'device', 'identity'])
def test_cached_template_needs_complete_proof(fault):
    part, body, _ = marker(False)
    prior, current = {('COMPONENT','m'):body}, {('COMPONENT','m'):deepcopy(body)}
    stored = {'COMPONENT':{'m':deepcopy(body)}}
    fields = {k:(dict(zIndex=old, value=value), dict(zIndex=new, value=value))
              for k, value, old, new in [('Symbol','b'*16,1,2),('Name','SIG',2,3),('Device','',11,5)]}
    if fault == 'missing': del fields['Symbol']
    if fault == 'layer': fields['Device'][1]['zIndex'] = 4
    if fault == 'stored': stored['COMPONENT']['m']['x'] = 1
    if fault == 'device': fields['Device'][0]['value'] = 'wrong'
    if fault == 'identity': part['Component']['uuid'] = 'c'*16
    if fault:
        with pytest.raises(ValueError):
            templates.marker('m', fields, prior, current, stored, part)
    else:
        templates.marker('m', fields, prior, current, stored, part)


def test_transform_review_stops_at_unsaved_boundary():
    params = dict(session='s',project_id='p',document_id='d',plan_id='plan',expected_fingerprint='hash',
                  verification='project_export',exclusive_editor_control=True)
    job = dict(operation='component.transform_apply',state='failed',plan_id='plan',edit_backup_id='backup',
               progress=dict(stage='checked_marker_caches',plan_id='plan',source_acknowledged=True,
                             verified_marker_caches=['m'],edit_backup_id='backup',readback_artifact_id='readback'))
    assert recovery.eligible(job, params)
    for extra in [dict(source_acknowledged=False), dict(stage='saving'), dict(save_acknowledged=True),
                  dict(plan_id='other'),dict(edit_backup_id='other')]:
        assert not recovery.eligible(dict(job, progress={**job['progress'], **extra}), params)
    assert not recovery.eligible(job, dict(params, verification='folder'))
    assert not recovery.eligible(job, dict(params, allow_schematic_save_all=True))

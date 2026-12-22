"""Guarded readback checks for an already dispatched conversion."""
from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp import marker_conversion_defaults as defaults, schematic_export_reload as reload
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.source_handoff import _replace, _text
from exiaor_eda_mcp.text_patch import source_records
from test_marker_conversion import DOC, SCOPE, Workflow, conv, fixture, job


def page(rows):
    for row in rows:
        _replace(row)
    value = parse_source(_text(rows), DOC, 'sch')
    value['fingerprint'] = content_fingerprint(value)
    return value


@pytest.mark.parametrize('fault', [None, 'strikeout', 'other', 'link', 'layer', 'move', 'line', 'boolean',
                                   'visible', 'style', 'guard', 'backup', 'head', 'extra', 'removed'])
def test_serialization_is_bound_to_specific_changes(fault):
    original, *rest = fixture()
    rows = source_records(original['source'])
    data = {r['key'][1]:r['properties'] for r in rows}
    data['portName']['strikeout'] = False
    data['c-net']['zIndex'] = 6
    header = dict(type='ATTR', id='c-link', ticket=300)
    props = dict(parentId='c', key='Relevance', value='[]', x=None, y=None, rotation=None,
                 keyVisible=None, valueVisible=None, zIndex=5)
    rows.append(dict(header_text=json.dumps(header), properties=props))
    old = page(rows)
    result = job._prepared((old, *rest))
    saved = dict(review=job._review(result), before=conv.model(old, *rest[:3]))
    task = next(t for t in result['tasks'] if t['net'] == 'DATA')
    edited = source_records(result['source'])
    current = {r['key'][1]:r['properties'] for r in edited}
    label = current[task['name_id']]
    del label['strikeout']
    marker = current[task['marker_id']]
    assert type(marker['x']) is float
    marker['x'] = int(marker['x'])
    current['c-link']['zIndex'] = 4
    if fault == 'strikeout': label['strikeout'] = True
    if fault == 'other': del current['portName']['strikeout']
    if fault == 'link': current['c-link']['value'] = '[1]'
    if fault == 'layer': current['c-link']['zIndex'] = 3
    if fault == 'move': marker['x'] += 0.001
    if fault == 'line': current[task['split'][1]]['startX'] += 1
    if fault == 'boolean': marker['x'] = True
    if fault == 'visible': label['valueVisible'] = False
    if fault == 'style': label['fontSize'] += 1
    if fault == 'guard': saved['review']['target_guard'] = {}
    if fault == 'backup': old['source'] += '\n'
    if fault == 'head': current[None]['uuid'] = 'other'
    if fault == 'extra': marker['new'] = 1
    if fault == 'removed': edited.pop()
    readback = page(edited)
    if fault:
        with pytest.raises(ValueError):
            defaults.compare(saved, old, readback)
    else:
        original = deepcopy((saved, old, readback))
        assert defaults.compare(saved, old, readback) == dict(
            integral_coordinates=1, hidden_wire_layers=1, omitted_false_strikeout=1)
        assert (saved, old, readback) == original


@pytest.mark.parametrize('fault', [None, 'owner', 'window', 'failed', 'export', 'output', 'input', 'scope', 'ack'])
async def test_proof_from_prior_job_requires_exact_verified_pair(tmp_path, fault):
    w = Workflow(tmp_path, fixture())
    try:
        fp = w.measured[0]['fingerprint']
        plan = await job.preview(w, dict(SCOPE, spec=dict(mode=conv.MODE, project_id='p', expected_fingerprint=fp)))
        key = plan['plan_id']
        result = await job.apply(w, dict(SCOPE, phase=conv.MODE, _job_id='one', expected_fingerprint=fp,
                                          plan_id=key, exclusive_editor_control=True))
        assert result['state'] == 'converted'
        result.update(state='needs_review', source_acknowledged=fault != 'ack')
        w.store.operation_receipt(conv.WORKFLOW+':'+key, result)
        initial = w.measured[0]
        bid = w.store.save('document-backup', initial)
        saved = w.store.get(key)
        proof = dict(state='verified', current_state_verified=True, verification='project_export', reopened=True,
                     editor_roundtrip_verified=True, project_export_verified=True, backup_id=bid,
                     expected_fingerprint=initial['fingerprint'], fingerprint=initial['fingerprint'])
        status = dict(SCOPE, operation='schematic.save_reopen_verify', owner=dict(id='owner'), state='finished',
                      backup_id=bid, save_window_digest=saved['identity']['window'], result=proof)
        if fault == 'owner': status['owner']['id'] = 'other'
        if fault == 'window': status['save_window_digest'] = 'other'
        if fault == 'failed': status['state'] = 'failed'
        if fault == 'export': proof['project_export_verified'] = False
        if fault == 'output': proof['fingerprint'] = 'other'
        if fault == 'input': proof['expected_fingerprint'] = 'other'
        if fault == 'scope': proof['scope_id'] = 'many'
        w.service.jobs.status = lambda key: status
        spec = dict(mode='verify_named_wires', project_id='p', plan_id=key, save_job_id='two')
        read = await job.preview(w, dict(SCOPE, spec=spec))
        assert read['state'] == ('needs_review' if fault else 'verified'), read
        assert not read['write_attempted'] and not read['persistence_verified']
        if not fault:
            assert read['editor_roundtrip_verified'] and read['conversion_job_id'] == 'one'
        assert len(w.calls) == 1
        assert w.store.operation_receipt(conv.WORKFLOW+':'+key) == result
    finally:
        w.store.db.close()


@pytest.mark.parametrize('fault', [None, 'visibility', 'cache', 'layer', 'reference', 'strikeout', 'export', 'kind'])
def test_reopened_marker_false_style_requires_native_and_export(fault):
    ref = dict(uuid='a'*16, libraryUuid='lib', name='Netport-IN')
    cache = json.dumps(dict(uuid=ref['uuid'], name=ref['name'], source=''))
    part = dict(PrimitiveId='m', ComponentType='netport', Component=ref, SubPartName='p', Net='DATA')
    src = dict(COMPONENT={'m':dict(partId='p', attrs={'DeviceName':cache})},
               ATTR={'a':dict(key='Name', value='DATA', parentId='m', zIndex=3, valueVisible=True)})
    stored, fresh = deepcopy(src), deepcopy(src)
    fresh['ATTR']['a']['strikeout'] = False
    if fault == 'visibility': fresh['ATTR']['a']['valueVisible'] = False
    if fault == 'cache': stored['COMPONENT']['m']['attrs'] = {}
    if fault == 'layer': fresh['ATTR']['a']['zIndex'] = 4
    if fault == 'reference': ref['uuid'] = 'b'*16
    if fault == 'strikeout': fresh['ATTR']['a']['strikeout'] = True
    if fault == 'export': stored['ATTR']['a']['zIndex'] = 4
    if fault == 'kind': part['ComponentType'] = 'netflag'
    def records(data):
        return page([dict(header_text=json.dumps(dict(type=k, id=i)), properties=v)
                     for k, rows in data.items() for i,v in rows.items()])
    if fault:
        with pytest.raises(ValueError):
            reload.verify(records(src), records(fresh), stored, [part])
    else:
        assert len(reload.verify(records(src), records(fresh), stored, [part])['attributes']) == 1

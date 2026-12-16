from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from exiaor_eda_mcp import schematic_annotations as annotations
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.source_handoff import _replace, _text
from exiaor_eda_mcp.text_patch import source_records


SOURCE = '''{"type":"DOCHEAD"}||{"docType":"SCH_PAGE","uuid":"a"}|
{"type":"COMPONENT","id":"c"}||{"x":0,"y":0}|
{"type":"ATTR","id":"ref"}||{"parentId":"c","key":"Designator","value":"R1","valueVisible":true}|
{"type":"WIRE","id":"w"}||{"points":[0,0,100,0]}|
{"type":"ATTR","id":"net"}||{"parentId":"w","key":"NET","value":"BUS","valueVisible":true,"x":5,"y":-10}|'''
PARTS = [dict(PrimitiveId='c', ComponentType='part', Designator='R1')]
REF = dict(primitive_id='ref', parent_id='c', key='Designator', value='R3')
NET = dict(primitive_id='net', parent_id='w', key='NET', x=0, y=20.0)


def snapshot(source=SOURCE):
    snap = parse_source(source, {'id': 'a'}, 'sch')
    snap['fingerprint'] = content_fingerprint(snap)
    return snap


@pytest.mark.parametrize('changes', [
    [], [REF, REF], [NET] * 33, [None], [{**NET, 'value': 'OTHER'}],
    [{**NET, 'parent_id': 'c'}], [{**NET, 'key': 'Name'}], [{**REF, 'key': 'Device'}],
    [{**REF, 'value': 'R?'}], [{**REF, 'value': 'R1'}], [{**REF, 'value': 'R3\n'}],
    [{**NET, 'x': True}], [{**NET, 'y': float('nan')}], [{**REF, 'rotation': 90}],
    [{**NET, 'valueVisible': False}], [{**REF, 'valueVisible': 0}], [{**REF, 'parent_id': 'w'}],
])
def test_refuse_ambiguous_owners_unsafe_values_or_unrelated_writes(changes):
    with pytest.raises(ValueError):
        annotations.plan(snapshot(), PARTS, changes)


def test_plan_tracks_each_whole_page_and_native_part_change():
    original = snapshot()
    steps, refs, digest = annotations.plan(original, PARTS, [REF, NET])
    assert original == snapshot() and PARTS[0]['Designator'] == 'R1'
    assert refs == {'c': ('R1', 'R3')}
    assert steps[0]['fingerprint'] == snapshot(SOURCE.replace('R1', 'R3'))['fingerprint']
    assert steps[1]['after']['y'] == -20 and type(steps[1]['after']['y']) is int
    assert steps[1]['after']['x'] == 0 and steps[1]['after']['valueVisible'] is True
    assert digest == annotations.component_digest([{**PARTS[0], 'Designator': 'R3'}])


@pytest.mark.parametrize('other', ['r3', 'R1'])
def test_shared_or_colliding_designator_across_pages(monkeypatch, other):
    monkeypatch.setattr(annotations.eprj3, 'inspect_eprj3', lambda path, **kw: dict(state='complete', pages=[
        dict(schematic='s', id='a', components=[dict(id='c', ref='R1')]),
        dict(schematic='s', id='b', components=[dict(id='c', ref=other)]),
    ]))
    with pytest.raises(ValueError, match='Conflicting'):
        annotations._check_refs(None, 's', 'a', PARTS, {'c': ('R1', 'R3')})


@pytest.mark.parametrize('fault', ['parent', 'backup', 'scope', 'source', 'unknown', 'native', 'other', None])
async def test_stop_at_the_first_uncertain_boundary_and_preserve_backup(fault):
    p = dict(_job_id='job', project_id='p', document_id='a', changes=[NET])
    writes, progress, stages = [], {}, []
    rows = source_records(SOURCE)
    async def api(p, path, args=None):
        if path == 'sch_PrimitiveComponent.getAll':
            return [{**PARTS[0], 'X': 123}] if fault == 'native' else PARTS
        assert path.startswith('sch_PrimitiveAttribute.') and args[0] == 'net'
        row = rows[-1]['properties']
        if path.endswith('modify'):
            assert progress['edit_backup_id'] == 'backup' and stages[-1] == 'updating_annotation'
            writes.append(args)
            if fault == 'unknown':
                raise TimeoutError()
            row.update(x=args[1]['x'], y=-args[1]['y'])
            _replace(rows[-1])
            if fault == 'other':
                rows[1]['properties']['y'] = 2
                _replace(rows[1])
        return dict(PrimitiveType='Attribute', PrimitiveId='net', Key='Name', Value='BUS',
                    ParentPrimitiveId='c' if fault == 'parent' else 'w', ValueVisible=row['valueVisible'],
                    X=row['x'], Y=-row['y'])

    async def capture(p):
        return snapshot(_text(rows).replace('R1', 'R9') if fault == 'source' else _text(rows))

    w = SimpleNamespace(api=api, capture=capture, check_target=AsyncMock(), service=SimpleNamespace(
        cli_host=SimpleNamespace(active_index=AsyncMock(return_value='index')), jobs=Mock()),
        backup=AsyncMock(return_value=dict(backup_id='backup', fingerprint=(
            'stale' if fault == 'backup' else snapshot()['fingerprint']))))
    task = annotations.apply(w, p, snapshot(), deepcopy(PARTS), 's', stages.append,
                             AsyncMock(return_value=None if fault == 'scope' else ('s', [('a', 'a@p')])), progress)
    if fault:
        with pytest.raises((ValueError, TimeoutError)):
            await task
    else:
        current, parts, _, steps = await task
        assert current['fingerprint'] == steps[0]['fingerprint'] and parts == PARTS
        await annotations.readback(w, p, steps)
    assert len(writes) == (0 if fault in ('parent', 'backup', 'scope', 'source') else 1)
    if writes:
        w.service.jobs.update.assert_called_once_with('job', edit_backup_id='backup')


@pytest.mark.parametrize('fault', [None, 'native', 'changed'])
async def test_preview_shares_native_fields_and_cannot_write(monkeypatch, fault):
    from exiaor_eda_mcp import schematic_source_job as common
    page = snapshot()
    params = dict(document_id='a', changes=[NET],verification='folder',_net_display=[])
    live = dict(PrimitiveId='net', ParentPrimitiveId='w', PrimitiveType='Attribute',
                Key='Name', Value='BUS', ValueVisible=True, X=5, Y=10 if fault!='native' else -10)
    w = SimpleNamespace(api=AsyncMock(return_value=live))
    verified=AsyncMock(side_effect=ValueError('stale') if fault=='changed' else None)
    proof=dict(pin_count=2,wire_count=1)
    monkeypatch.setattr(common,'inspect',AsyncMock(return_value=(params,{},'g',[('a','tab')],page,PARTS,proof,{},[])))
    monkeypatch.setattr(common,'check_preview',verified)
    if fault:
        with pytest.raises(ValueError):
            await annotations.preview(SimpleNamespace(workflows=w),params)
    else:
        result = await annotations.preview(SimpleNamespace(workflows=w),params)
        assert result['state']=='planned' and result['fingerprint']==page['fingerprint']
        assert result['target_fingerprint']==annotations.plan(page,PARTS,[NET])[0][0]['fingerprint']
        assert result['changes'][0]['before']['y']==10 and result['changes'][0]['after']['y']==20
        verified.assert_awaited_once()
    w.api.assert_awaited_once_with(params,'sch_PrimitiveAttribute.get',['net'])

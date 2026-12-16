import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import marker_rename
from exiaor_eda_mcp.text_patch import source_records
from test_schematic_markers import marker_page
from test_schematic_pose import snapshot


def simulate(kind, fault):
    page, parts, pins, wires = marker_page(kind)
    link = fault == 'wired'
    old = 'one' if link else 'FREE'
    if not link:
        parts[-1].update(X=550, Net=old, Name=old)
        pins['m'][0].update(X=550)
    if kind == 'netflag':
        parts[-1]['OtherProperty'] = {'Global Net Name': old}
    rows = source_records(page['source'])
    def capture(p):
        lines = []
        for r in rows:
            props = r['properties']
            if r['key'] == ('COMPONENT','m'):
                props['x'] = parts[-1]['X']
            if props.get('parentId') == 'm' and props.get('key') in ('Name','Global Net Name'):
                props['value'] = parts[-1]['Net']
            lines.append(r['header_text']+'||'+json.dumps(props))
        return snapshot('|\n'.join(lines))
    original = capture({})
    writes = []
    async def api(p, name, args=None):
        if name == 'sch_PrimitiveComponent.getAll':
            return deepcopy(parts)
        if name == 'sch_PrimitiveWire.getAll':
            return deepcopy(wires)
        assert name == 'sch_PrimitiveAttribute.modify'
        writes.append(args)
        assert args == ['field-Name', {'value':'NEW'}]
        parts[-1].update(Name='NEW', Net='NEW')
        if kind == 'netflag' and fault != 'global':
            parts[-1]['OtherProperty']['Global Net Name'] = 'NEW'
        if fault == 'other':
            parts[0]['X'] += 1
        if fault == 'anchor':
            pins['m'][0]['Y'] += 1
        if fault == 'uncertain':
            raise TimeoutError('No response')
        return True
    async def reads(p, calls):
        return [deepcopy(pins[ids[0]]) for _,ids in calls]
    host = SimpleNamespace(store=SimpleNamespace(get=lambda key:original),api=api,api_reads=reads,
                           backup=AsyncMock(return_value=dict(backup_id='b',fingerprint=original['fingerprint'])),
                           capture=AsyncMock(side_effect=capture),check_target=AsyncMock(),
                           visual_review=AsyncMock(return_value={'state':'clear'}))
    p = dict(primitive_id='m',document_id='page',expected_fingerprint=original['fingerprint'],
             expected_net=old,new_net='NEW')
    return host, p, writes


@pytest.mark.parametrize('fault', ['wired','stale','name','duplicate','same','empty'])
async def test_preflight_excludes_connected_or_ambiguous_changes(fault):
    host, p, writes = simulate('netflag',fault)
    if fault == 'stale':
        p['expected_fingerprint'] = 'other'
    if fault == 'name':
        p['expected_net'] = 'other'
    p['new_net'] = {'duplicate':'TWO','same':'free','empty':' '}.get(fault, 'NEW')
    with pytest.raises(ValueError):
        await marker_rename.modify(host,p)
    assert not writes


@pytest.mark.parametrize('kind,fault', [('netport', None), ('netflag',None), ('netflag','global'),
                                         ('netflag','other'), ('netport','anchor'), ('netport','uncertain')])
async def test_rename_once_and_check_native_source_global_and_contacts(kind,fault):
    host, p, writes = simulate(kind, fault)
    result = await marker_rename.modify(host,p)
    assert len(writes) == 1 and result['backup_id'] == 'b' and not result['persistence_verified']
    if fault:
        assert result['state'] == 'partial'
    else:
        assert result['state'] == 'completed' and result['contacts_verified'] and result['network_names_verified']

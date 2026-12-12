from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from exiaor_eda_mcp.project_connectivity import build_project_index, expand_bus, query_index, capture_index
from exiaor_eda_mcp.store import Store


def pages():
    netlist = {'components': {'u': {'props': {'Designator': 'U1'}, 'pinInfoMap': {
        '1': {'name': 'A', 'net': 'DATA0'}, '2': {'name': 'B', 'net': 'DATA1'}}},
        'r': {'props': {'Designator': 'R1'}, 'pinInfoMap': {'1': {'net': 'DATA0'}}}}}
    return [
        {'document': {'id': 'p1', 'project_id': 'project'}, 'fingerprint': 'f1', 'devices': [
            {'UniqueId': 'u', 'Designator': 'U1', 'PrimitiveId': 'ua', 'SubPartName': 'A', 'pins': [{'PinNumber': '1'}]}],
         'records': [{'type': 'COMPONENT', 'id': 'ua'}],
         'buses': [{'PrimitiveId': 'bus', 'BusName': 'DATA[0:1]'}], 'project_netlist': netlist, 'warnings': []},
        {'document': {'id': 'p2', 'project_id': 'project'}, 'fingerprint': 'f2', 'devices': [
            {'UniqueId': 'u', 'Designator': 'U1', 'PrimitiveId': 'ub', 'SubPartName': 'B', 'pins': [{'PinNumber': '2'}]},
            {'UniqueId': 'r', 'Designator': 'R1', 'PrimitiveId': 'r', 'pins': [{'PinNumber': '1'}]}],
         'records': [{'type': 'COMPONENT', 'id': 'ub'}, {'type': 'COMPONENT', 'id': 'r'}],
         'buses': [], 'project_netlist': netlist, 'warnings': []}]


def test_multisection_parts_preserve_instances_and_crosspage_pin_locations():
    index = build_project_index(pages(), 'project', 'sch')
    assert len(index['parts']['u']['instances']) == 2
    assert {i['document_id'] for i in index['parts']['u']['instances']} == {'p1', 'p2'}
    peers = index['nets']['DATA0']
    assert {p['ref'] for p in peers} == {'U1', 'R1'}
    assert index['buses'][0]['members'] == ['DATA0', 'DATA1']
    assert index['buses'][0]['unresolved_members'] == []
    assert query_index(index, nets=['DATA0'])['total'] == 2


def test_no_guessing_of_bus_hierarchy_or_unmapped_identity():
    assert expand_bus('A[3:1]') == ['A3', 'A2', 'A1']
    assert expand_bus('A[0:2000]') is None
    assert expand_bus('A,B,C') is None
    data = pages(); data[0]['devices'][0]['UniqueId'] = 'missing'
    data[0]['buses'][0]['BusName'] = 'X[0:1]'
    index = build_project_index(data, 'project', 'sch')
    assert index['state'] == 'incomplete'
    assert index['buses'][0]['unresolved_members'] == ['X0', 'X1']
    assert all(p['id'] != 'missing' for peers in index['nets'].values() for p in peers)


def test_snapshot_netlists_and_projects_must_agree():
    data = deepcopy(pages()); data[1]['project_netlist'] = deepcopy(data[1]['project_netlist'])
    data[1]['project_netlist']['components']['u']['pinInfoMap']['1']['net'] = 'CHANGED'
    with pytest.raises(ValueError, match='netlist'):
        build_project_index(data, 'project', 'sch')
    data = pages(); data[1]['document']['project_id'] = 'other'
    with pytest.raises(ValueError, match='project'):
        build_project_index(data, 'project', 'sch')


def test_index_queries_bound_context_and_never_claim_live_freshness():
    index = build_project_index(pages(), 'project', 'sch')
    result = query_index(index, refs=['U1'], limit=1)
    assert result['total'] == 1 and len(result['items']) == 1
    assert result['freshness'] == 'stored_snapshot'
    with pytest.raises(ValueError): query_index(index, limit=11)


def test_missing_or_stale_runtime_identity_never_reports_complete():
    data = pages()
    for page in data: page['devices'] = []
    result = build_project_index(data, 'project', 'sch')
    assert result['state'] == 'incomplete' and set(result['unmapped_component_ids']) == {'u', 'r'}
    data = pages(); data[0]['records'] = []
    result = build_project_index(data, 'project', 'sch')
    assert result['state'] == 'incomplete'
    assert len(result['parts']['u']['instances']) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', [False, True])
async def test_capture_all_pages_rechecks_sources_and_restores_start(tmp_path, changed):
    data = pages(); store = Store(tmp_path)
    byid = {s['document']['id']: s for s in data}
    boards = [{'schematic': {'uuid': 'sch', 'parentProjectUuid': 'project',
                             'page': [{'uuid': 'p1'}, {'uuid': 'p2'}]}}]
    active = []
    async def activate(session, project, page): active.append(page)
    async def semantic(p): return deepcopy(byid[p['document_id']])
    async def capture(p):
        result = deepcopy(byid[p['document_id']])
        if changed and p['document_id'] == 'p2': result['fingerprint'] = 'changed'
        return result
    async def api(p, path):
        if path == 'dmt_Board.getAllBoardsInfo': return boards
        if path == 'sch_PrimitiveBus.getAll': return byid[p['document_id']]['buses']
        raise AssertionError(path)
    w = SimpleNamespace(store=store, check_target=AsyncMock(), semantic_snapshot=semantic, capture=capture,
                        api=api, netlist=AsyncMock(return_value=data[0]['project_netlist']),
                        service=SimpleNamespace(activate_target=activate, jobs=SimpleNamespace(checkpoint=lambda *a, **k: None)))
    p = {'session': 'host', 'project_id': 'project', 'document_id': 'p1', 'schematic_id': 'sch'}
    if changed:
        with pytest.raises(ValueError, match='changed'): await capture_index(w, p)
    else:
        result = await capture_index(w, p)
        assert result['page_count'] == 2 and result['index_id']
    assert active[-1] == 'p1'
    store.db.close()

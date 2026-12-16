import pytest
from exiaor_eda_mcp import schematic_wires, schematic_wire_job
from test_schematic_pose import sheet, snapshot, PROOF

ROUTE = dict(action='reroute', primitive_id='one', points=[[200,100],[200,120],[360,120],[360,100]])
DELETE = dict(action='delete', primitive_id='one', net='one', terminal_ids=['a1', 'b1'])
CONNECT = dict(action='connect', terminal_ids=['a1', 'b1'], net='new_sig', points=[[200,100],[360,100]])


def build(page, changes):
    return schematic_wires.build(*page, PROOF, changes)


def test_reroute_preserves_identity_and_terminals():
    page = sheet()
    source, edits, proof, target = build(page, [ROUTE])
    assert target != page[0]['fingerprint']
    assert edits[0]['label'] == [280,120] and edits[0]['terminal_ids'] == ['a1', 'b1']
    assert not proof['connectivity_changed']
    routes = schematic_wires.contacts(snapshot(source), schematic_wires.terminals(page[1], page[2]))
    assert routes['pins'] == {'one':['a1','b1'], 'two':['a2','b2']}
    assert len(routes['lines']['one']) == 3
    assert page[0]['text'] == snapshot(source)['text']


def disconnected():
    page = sheet()
    source, _, proof, _ = build(page, [DELETE])
    assert proof['connectivity_changed']
    for pins in page[2].values():
        for pin in pins:
            pin['NoConnected'] = False
    return snapshot(source), page[1], page[2], page[3][1:]


def test_connect_explicit_pins_only():
    page = disconnected()
    source, edits, proof, _ = build(page, [CONNECT])
    assert proof['connectivity_changed'] and edits[0]['net'] == 'NEW_SIG'
    assert len(snapshot(source)['wire']) == 2
    page[2]['a'][0]['NoConnected'] = True
    with pytest.raises(ValueError, match='NC'):
        build(page, [CONNECT])


@pytest.mark.parametrize('change', [
    {**ROUTE, 'points': [[200,100],[200,25],[360,25],[360,100]]},
    {**ROUTE, 'points': [[200,100],[360,101]]},
    {**ROUTE, 'points': [[200,100],[370,100]]},
    {**ROUTE, 'points': [[200,100],[210,100],[200,100],[360,100]]},
    {**ROUTE, 'label':[205,111]},
    {**DELETE, 'terminal_ids':['a1']},
    {**DELETE, 'net':'wrong'},
    {**CONNECT, 'terminal_ids':['a1','b2']},
    CONNECT,
])
def test_crossing_unknown_contact_and_ambiguous_edits_rejected(change):
    with pytest.raises(ValueError):
        build(sheet(), [change])


def test_connect_or_remove_requires_explicit_authorization(monkeypatch):
    monkeypatch.setattr(schematic_wire_job.common, 'load',
                        lambda *a: {'wanted': {'connectivity_changed': True}})
    for raw in (False, 'true', 1, None):
        with pytest.raises(ValueError, match='allow_connectivity_change'):
            schematic_wire_job.prepare(None, {'allow_connectivity_change':raw})

import json

import pytest
from pydantic import TypeAdapter

from exiaor_eda_mcp import schematic_design as design, schematic_rules as rules, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.project_commands import project_command


def resistor():
    return dict(supplierId='C123', uuid='dev', libraryUuid='lib', source_sha256='0'*64,
                symbol=dict(uuid='s'), footprint=dict(uuid='f'),
                property=dict(supplierId='C123', manufacturerId='Test',
                              otherProperty={'Supplier Part':'C123', 'Symbol':'s', 'Footprint':'f', 'Value':'10kΩ'}),
                subparts=[dict(bbox=[-10,-5,10,5],pins=[
                    dict(name='1',number='1',x=-20,y=0,rotation=0),
                    dict(name='2',number='2',x=20,y=0,rotation=180)])])


@pytest.fixture
def circuit():
    return dict(schematic_id='group', pages=[dict(document_id='a', parts=[
        dict(ref='R1',supplier='C123'),dict(ref='R2',supplier='C123')])],
        catalog={'C123':resistor()}, nets=[dict(name='MID',kind='wire',ends=['R1.2','R2.1'])])


async def test_cli_and_mcp_drafts_are_equivalent(circuit,tmp_path,capsys):
    usage_reporting.consent(tmp_path, True)
    path=tmp_path/'draft.json'
    path.write_text(json.dumps(circuit))
    assert project_command(['eprj3-design','--input',str(path)],tmp_path)==0
    cli=json.loads(capsys.readouterr().out)
    server=create_server(Settings(tmp_path,18767,'local'))
    server.bind_authorization()
    reply=(await server.call_tool('eprj3_design',dict(circuit=circuit))).structured_content
    assert reply==cli
    assert reply['state']=='draft' and reply['unassigned']==['R1.1','R2.2']
    changes=reply['changes']
    assert changes['checks']['exact'] and changes['checks']['devices']['R1']['value']=='10kΩ'
    a,b=changes['edits'][0]['steps']
    assert a['components'][0]['x'] < a['components'][1]['x']
    assert b['connections'][0]['net']=='MID'


@pytest.mark.parametrize('what', ['ambiguous','wrong_symbol','duplicated','unknown','duplicate_endpoint',
                                   'nc_wired','nonadjacent','duplicate_pin','footprint','malformed'])
def test_invalid_drafts(what,circuit):
    item=circuit['catalog']['C123']
    parts=circuit['pages'][0]['parts']
    if what=='ambiguous':
        item['subparts']*=2
    if what=='wrong_symbol':
        item['symbol']['uuid']='foreign'
    if what=='footprint':
        item['footprint']['uuid']='other'
    if what=='duplicated':
        parts[1]['ref']='R1'
    if what=='unknown':
        parts[1]['supplier']='C404'
    if what=='duplicate_endpoint':
        circuit['nets'][0]['ends']=['R1.1']*2
    if what=='nc_wired':
        circuit['no_connect']=['R1.2']
    if what=='nonadjacent':
        parts.insert(1,dict(ref='R3',supplier='C123'))
    if what=='duplicate_pin':
        item['subparts'][0]['pins'][1]['number']='1'
    if what=='malformed':
        item['subparts'][0]['bbox']=[None,0,0,0]
    with pytest.raises(ValueError):
        design.compile_design(circuit)


def test_signals_and_nc(circuit):
    circuit['pages'].append(dict(document_id='b',parts=[dict(ref='R3',supplier='C123')]))
    circuit['nets'].append(dict(name='SIG',kind='signal',ends=['R1.1','R3.2'],directions={'R1.1':'OUT'}))
    circuit['no_connect']=['R2.2']
    draft=design.compile_design(circuit)
    assert draft['unassigned']==['R3.1']
    assert draft['changes']['edits'][0]['steps'][-2]['placements'][0]['direction']=='OUT'
    assert draft['changes']['edits'][0]['steps'][-1]['operation']=='no_connect'


def test_loaded_divider_and_unknown_load():
    devices={k:dict(value='100Ω') for k in ['R1','R2','R3']}
    pins={'R1.1':'VIN','R1.2':'OUT','R2.1':'OUT','R2.2':'GND','R3.1':'OUT','R3.2':'GND'}
    values=dict(kind='divider',high='VIN',ground='GND',output='OUT',upper='R1',lower='R2',
                input_v=3,minimum=1.45,maximum=1.55)
    with pytest.raises(ValueError,match='load'):
        rules.assess([rules.Divider(**values)],devices,pins)
    result=rules.assess([rules.Divider(**values,load='R3')],devices,pins)[0]
    assert result['value']==1 and not result['within_limits']


def test_checks_are_bound_to_declared_circuit():
    devices={'C1':dict(value='100nF'),'R1':dict(value='1kΩ'),'D1':dict(pin_names={'1':'A','2':'K'})}
    pins={'C1.1':'V','C1.2':'G','U1.1':'V','U1.2':'G','U1.3':'VIN','D1.1':'A','D1.2':'G','R1.1':'V','R1.2':'A'}
    values=[
        dict(kind='led',anode='D1.1',cathode='D1.2',drive='V',ground='G',resistor='R1',input_v=3,forward_v=2,minimum=.0009,maximum=.0011),
        dict(kind='bypass',capacitor='C1',supply_pin='U1.1',return_pin='U1.2',minimum=9e-8,maximum=1.1e-7),
        dict(kind='pullup',pin='D1.1',rail='V',resistor='R1',minimum=900,maximum=1100),
        dict(kind='regulator',vin='U1.3',vout='U1.1',ground='U1.2',input_v=4,output_v=3,dropout_v=1.1,load_a=.1,minimum=0,maximum=.2)]
    checks=TypeAdapter(list[rules.Rule]).validate_python(values)
    assert [x['within_limits'] for x in rules.assess(checks,devices,pins)]==[True,True,True,False]
    pins['D1.2']='V'
    with pytest.raises(ValueError,match='LED'):
        rules.assess(checks,devices,pins)


@pytest.mark.parametrize('text',['1k', '2Ω / 3Ω','-1Ω','12V','infΩ','0Ω','1.2mF'])
def test_ambiguous_units(text):
    with pytest.raises(ValueError):
        rules.scalar(text,'Ω')

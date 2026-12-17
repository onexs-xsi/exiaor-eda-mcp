"""Explicit design intent for one verified, flat schematic. No inference across hierarchy."""
from collections import defaultdict
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import drc, jlc_hidden, jlc_review, schematic_documents
from .copy_steps import Ref
from .mcp_models import Contract, Identifier
from .project_edit_session import CopyError

Endpoint = Annotated[str, Field(pattern=r'^[A-Za-z]{1,12}[1-9][0-9]{0,8}\.[^.\s]{1,64}$')]
Text = Annotated[str, Field(min_length=1, max_length=256)]


class Device(Contract):
    supplier: Text
    footprint: Text | None = None
    manufacturer_part: Text | None = None
    value: Text | None = None
    bom: bool | None = None
    pin_names: dict[Text, str] = Field(default_factory=dict, max_length=512)


class Intent(Contract):
    schematic_id: Identifier
    pins: dict[Endpoint, Annotated[str, Field(max_length=128)]] = Field(default_factory=dict, max_length=8192)
    devices: dict[Ref, Device] = Field(default_factory=dict, max_length=512)
    exact: bool = False
    native_drc: Literal['off', 'report', 'clean'] = 'off'

    @model_validator(mode='after')
    def meaningful(self):
        if not (self.pins or self.devices or self.native_drc != 'off'):
            raise ValueError('Declare a pin, a part or a native schematic check')
        if self.exact and not self.pins:
            raise ValueError('Exact coverage requires the full pin map')
        return self


_DRC = jlc_hidden._TARGET + r"""
await check();
const result = await eda.sch_Drc.check(false, false, true);
await check();
return {project, page, group, files, result};
"""


def native(invoke, report, intent):
    """One non-replayed request inside the same owned, disposable validation window."""
    page = next((p for p in report['pages'] if p['schematic'] == intent['schematic_id']), None)
    if page is None:
        raise CopyError('Unknown schematic for electrical checks')
    project = jlc_review._tree(invoke(jlc_hidden._TREE), report)
    data = jlc_review._read(invoke, _DRC, project, page, [])
    summary = drc.normalize_drc(data.get('result'))
    # Never put arbitrary native messages or transient object IDs into review tokens.
    return {key: summary[key] for key in ('state', 'complete', 'errors', 'warnings', 'infos',
                                         'total_count', 'requires_attention')}


def devices(report, files, group):
    rows = [r for r in report['exports'] if r['kind'] == 'netlist' and r['schematic'] == group]
    if len(rows) != 1:
        raise CopyError('Missing unique netlist for the requested schematic')
    result = {}
    for part in schematic_documents._netlist_json(files[rows[0]['file']])['components'].values():
        props = part['props']
        ref = props['Designator']
        if ref in result:
            raise CopyError('Ambiguous device in manufacturing evidence')
        result[ref] = dict(supplier=props.get('Supplier Part'), footprint=props.get('FootprintName'),
                           manufacturer_part=props.get('Manufacturer Part'), value=props.get('Value'),
                           bom={'yes': True, 'no': False}.get(props.get('Add into BOM')),
                           pin_names={pin: v.get('name') for pin, v in part['pinInfoMap'].items()})
    return result


def evaluate(intent, groups, catalog, native_result):
    group = groups.get(intent['schematic_id'])
    if group is None:
        raise CopyError('No manufacturing evidence for requested schematic')
    issues = []

    def compare(field, target, expected, observed):
        if expected != observed:
            issues.append(dict(field=field, target=target, expected=expected, observed=observed))

    pins = group['pins']
    expected = intent.get('pins', {})
    for key, net in expected.items():
        compare('net', key, net, pins.get(key))
    if intent.get('exact'):
        for key in sorted(pins.keys() - expected.keys()):
            issues.append(dict(field='extra_pin', target=key, observed=pins[key]))
        for ref in sorted(group['excluded']):
            issues.append(dict(field='excluded_device', target=ref))
    for ref, attributes in intent.get('devices', {}).items():
        actual = catalog.get(ref, {})
        for field, value in attributes.items():
            if field == 'pin_names':
                for pin, name in value.items():
                    compare('pin_name', f'{ref}.{pin}', name, actual.get('pin_names', {}).get(pin))
            else:
                compare(field, ref, value, actual.get(field))
    mode = intent.get('native_drc', 'off')
    if mode != 'off' and not native_result:
        raise CopyError('Missing native DRC result')
    if mode == 'clean' and (not native_result['complete'] or native_result['state'] != 'no_violations'):
        issues.append(dict(field='native_drc', target=intent['schematic_id'], observed=native_result['state']))
    return dict(schematic_id=intent['schematic_id'], matched=not issues, mismatches=len(issues),
                issues=issues[:100], pins_checked=len(expected), devices_checked=len(intent.get('devices', {})),
                native_drc=native_result, native_policy=mode, exact=intent.get('exact', False),
                scope='Manufacturing pins and specified properties. An empty net does not prove an NC marker.')


def signals(pages):
    """Distinguish measured shared nets from declared sheet ports and anonymous wires."""
    groups = defaultdict(lambda: defaultdict(list))
    for page in pages:
        for marker in page['markers']:
            if marker['name']:
                groups[page['schematic_id'], marker['name']][page['document_id']].append(
                    marker.get('direction') or marker['kind'])
    result = []
    for (group, name), markers in sorted(groups.items()):
        directions = [x for row in markers.values() for x in row]
        pins = {p['document_id']: sorted(k for k, net in p['pins'].items() if net == name)
                for p in pages if p['schematic_id'] == group and name in p['pins'].values()}
        flags = []
        if directions.count('OUT') > 1:
            flags.append('multiple_output_ports')
        if 'IN' in directions and not {'OUT', 'BI', 'flag'}.intersection(directions):
            flags.append('input_without_observed_source')
        if any(x in directions for x in ('IN', 'OUT', 'BI', 'port')) and len(pins) < 2:
            flags.append('no_cross_page_pin_evidence')
        if set(markers) - set(pins):
            flags.append('marker_without_local_manufacturing_pin')
        result.append(dict(schematic_id=group, net=name, markers=dict(markers),
                           manufacturing_pages=sorted(pins), review=flags))
    return result

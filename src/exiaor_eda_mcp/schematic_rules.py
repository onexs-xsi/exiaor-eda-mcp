"""Topology-backed nominal checks for simple, explicitly declared circuits."""
import math
import re
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .copy_steps import Net, Ref
from .mcp_models import Contract, Finite
from .project_checks import Endpoint
from .project_edit_session import CopyError

Positive = Annotated[Finite, Field(gt=0, le=1e12)]
Nonnegative = Annotated[Finite, Field(ge=0, le=1e12)]


class Limits(Contract):
    minimum: Nonnegative
    maximum: Positive

    @model_validator(mode='after')
    def ordered(self):
        if self.minimum > self.maximum:
            raise ValueError('Expected ascending bounds')
        return self


class Divider(Limits):
    kind: Literal['divider']
    high: Net
    output: Net
    ground: Net
    upper: Ref
    lower: Ref
    load: Ref | None = None
    input_v: Positive


class Led(Limits):
    kind: Literal['led']
    drive: Net
    ground: Net
    anode: Endpoint
    cathode: Endpoint
    resistor: Ref
    input_v: Positive
    forward_v: Positive


class Bypass(Limits):
    kind: Literal['bypass']
    supply_pin: Endpoint
    return_pin: Endpoint
    capacitor: Ref


class Pullup(Limits):
    kind: Literal['pullup']
    pin: Endpoint
    rail: Net
    resistor: Ref


class Regulator(Limits):
    kind: Literal['regulator']
    vin: Endpoint
    vout: Endpoint
    ground: Endpoint
    input_v: Positive
    output_v: Positive
    dropout_v: Nonnegative
    load_a: Positive


Rule = Annotated[Divider | Led | Bypass | Pullup | Regulator, Field(discriminator='kind')]


def scalar(text, unit):
    if not isinstance(text, str):
        raise CopyError('Missing nominal value in inspection')
    match = re.fullmatch(r'(\d+(?:\.\d+)?)\s*([pnuµμmkKM]?)' + unit, text.strip())
    if not match:
        raise CopyError('Use an unambiguous inspected resistance or capacitance, with units')
    n, prefix = match.groups()
    v = float(n) * {'p':1e-12, 'n':1e-9, 'u':1e-6, 'µ':1e-6, 'μ':1e-6, 'm':1e-3,
                    '':1, 'K':1e3, 'k':1e3, 'M':1e6}[prefix]
    if not 1e-18 <= v <= 1e15:
        raise CopyError('Nominal value outside supported range')
    return v


def assess(rules, devices, pins):
    def net(pin):
        if not pins.get(pin):
            raise CopyError('A circuit rule references an absent or unconnected pin')
        return pins[pin]

    def distinct(*items):
        if len(set(items)) != len(items):
            raise CopyError('Circuit rule requires distinct nets or references')

    def link(part, a, b, unit='Ω'):
        distinct(a, b)
        terminals = [key for key in pins if key.startswith(part+'.')]
        if len(terminals) != 2 or {pins[k] for k in terminals} != {a,b}:
            raise CopyError(f'{part}: expected a two-terminal part between the declared nets')
        return scalar(devices[part].get('value'), unit)

    def exclusive(name, refs):
        if {k.split('.')[0] for k,v in pins.items() if v == name} != refs:
            raise CopyError('Undeclared load on a calculated node')

    result = []
    for rule in rules:
        extra = {}
        if isinstance(rule, Divider):
            distinct(rule.high, rule.ground, rule.output)
            distinct(rule.upper, rule.lower, rule.load)
            upper = link(rule.upper, rule.high, rule.output)
            lower = link(rule.lower, rule.output, rule.ground)
            expected = {rule.upper, rule.lower}
            if rule.load:
                load = link(rule.load, rule.output, rule.ground)
                lower = 1/(1/lower + 1/load)
                expected.add(rule.load)
            exclusive(rule.output, expected)
            value, units = rule.input_v * lower / (upper+lower), 'V'
        elif isinstance(rule, Led):
            a, k = rule.anode.split('.'), rule.cathode.split('.')
            entry = devices.get(a[0], {}).get('pin_names', {})
            junction = net(rule.anode)
            if (a[0] != k[0] or entry.get(a[1],'').upper() not in ('A','ANODE')
                    or entry.get(k[1],'').upper() not in ('K','C','CATHODE') or net(rule.cathode) != rule.ground):
                raise CopyError('Expected verified LED anode and cathode, with cathode at return')
            distinct(rule.drive, junction, rule.ground)
            exclusive(junction, {a[0],rule.resistor})
            ohms = link(rule.resistor, rule.drive, junction)
            value, units = max(0, (rule.input_v-rule.forward_v)/ohms), 'A'
            extra['resistor_w'] = value*value*ohms
        elif isinstance(rule, Pullup):
            value, units = link(rule.resistor, rule.rail, net(rule.pin)), 'Ω'
        elif isinstance(rule, Bypass):
            if rule.supply_pin.split('.')[0] != rule.return_pin.split('.')[0]:
                raise CopyError('Specify supply and return on the same IC')
            value, units = link(rule.capacitor, net(rule.supply_pin), net(rule.return_pin), 'F'), 'F'
        else:
            if len({x.split('.')[0] for x in (rule.vin, rule.vout, rule.ground)}) != 1:
                raise CopyError('Regulator pins must belong to the same IC')
            distinct(net(rule.vin),net(rule.vout),net(rule.ground))
            headroom = rule.input_v - rule.output_v
            extra['dropout_margin_v'] = headroom - rule.dropout_v
            value, units = headroom * rule.load_a, 'W'
        if not math.isfinite(value):
            raise CopyError('Invalid rule result')
        result.append(dict(kind=rule.kind, value=value, units=units, **extra, assumptions=rule.model_dump(),
                           within_limits=(rule.minimum <= value <= rule.maximum
                                          and extra.get('dropout_margin_v', 0) >= 0)))
    return result

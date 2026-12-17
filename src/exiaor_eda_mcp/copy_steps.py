"""Explicit, page-local inputs for a reviewed edit of a private schematic copy."""
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .mcp_models import (ComponentPlacement, ComponentTransform, Contract, Finite, GraphicEdit,
                         Identifier, WireEdit)

Ref = Annotated[str, Field(pattern=r'^[A-Za-z]{1,12}[1-9][0-9]{0,8}$')]
Point = Annotated[list[Finite], Field(min_length=2, max_length=2)]
Net = Annotated[str, Field(min_length=1, max_length=128)]


class Part(ComponentPlacement):
    designator: Ref
    x: Finite
    y: Finite


class Place(Contract):
    operation: Literal['place']
    components: list[Part] = Field(min_length=1, max_length=32)


class Replace(Contract):
    operation: Literal['replace']
    ref: Ref
    library_uuid: Identifier
    device_uuid: Identifier
    allow_staged_same_anchor: bool = False


class Terminal(Contract):
    ref: Ref
    pin: Identifier


class Connection(Contract):
    ends: list[Terminal] = Field(min_length=2, max_length=2)
    net: Net
    via: list[Point] = Field(default_factory=list, max_length=126)
    label: Point | None = None


class Connect(Contract):
    operation: Literal['connect']
    connections: list[Connection] = Field(min_length=1, max_length=32)


class Marker(Contract):
    net: Net
    kind: Literal['signal', 'power', 'ground']
    style: Literal['port', 'flag']
    direction: Literal['IN', 'OUT', 'BI'] | None = None
    scope: Literal['local', 'boundary'] = 'local'
    terminal: Terminal | None = None
    point: Point | None = None
    lead_length: Finite | None = Field(default=None, gt=0, le=10000)
    rotation: Finite | None = None

    @model_validator(mode='after')
    def anchor(self):
        if (self.terminal is None) == (self.point is None) or (self.point and self.lead_length is not None):
            raise ValueError('Choose a free terminal with optional lead length or a point on a named wire')
        if self.kind == 'signal' and (self.style != 'port' or self.scope != 'boundary'):
            raise ValueError('A signal requires an explicit boundary port')
        return self


class Markers(Contract):
    operation: Literal['markers']
    placements: list[Marker] = Field(min_length=1, max_length=32)


class NoConnect(Contract):
    operation: Literal['no_connect']
    terminal: Terminal
    enabled: bool


class Graphics(Contract):
    operation: Literal['graphics']
    changes: list[GraphicEdit] = Field(min_length=1, max_length=100)


class Wires(Contract):
    operation: Literal['wire']
    changes: list[WireEdit] = Field(min_length=1, max_length=32)


class Transform(Contract):
    operation: Literal['transform']
    routing: Literal['chains','tails'] = 'chains'
    changes: list[ComponentTransform] = Field(min_length=1, max_length=100)


class Remove(Contract):
    operation: Literal['remove']
    primitive_ids: list[Identifier] = Field(min_length=1, max_length=32)


class AnnotationChange(Contract):
    primitive_id: str = Field(min_length=1, max_length=128)
    parent_id: str = Field(min_length=1, max_length=128)
    key: Literal['Designator', 'Name', 'NET']
    value: str | None = Field(default=None, min_length=1, max_length=128)
    x: int | float | None = None
    y: int | float | None = None
    keyVisible: bool | None = None
    valueVisible: bool | None = None


class Annotations(Contract):
    operation: Literal['annotation']
    changes: list[AnnotationChange] = Field(min_length=1, max_length=32)


Step = Annotated[Place | Replace | Connect | Markers | NoConnect | Graphics | Wires | Transform | Remove
                 | Annotations, Field(discriminator='operation')]


class Module(Contract):
    operation: Literal['module']
    steps: list[Step] = Field(min_length=1, max_length=12)


OPERATIONS = frozenset({'module', 'place', 'replace', 'connect', 'markers', 'no_connect'})


def steps(request):
    return request['steps'] if request['operation'] == 'module' else [request]


def changes_connections(request):
    return any(s['operation'] in ('connect', 'markers', 'no_connect')
               or s['operation'] == 'wire' and any(c['action'] != 'reroute' for c in s['changes'])
               for s in steps(request))


def removes(request):
    return any(s['operation'] == 'remove' for s in steps(request))

"""Typed MCP inputs; preserve native field names and omission semantics."""
from typing import Annotated, Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator
from .jobs import Jobs
from .sequences import TARGET_KEYS

Identifier = Annotated[str, Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')]
Finite = Annotated[float, Field(strict=True, allow_inf_nan=False)]
SmallLimit = Annotated[int, Field(strict=True, ge=1, le=10)]
FirstPage = Annotated[int, Field(strict=True, ge=1, le=1)]
Offset = Annotated[int, Field(strict=True, ge=0)]
JobOperation = Literal[tuple(sorted(Jobs.ALLOWED))]

class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)

    @model_validator(mode='after')
    def no_explicit_nulls(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError('Omit optional fields instead of passing null')
        return self

class LibraryReference(Contract):
    uuid: Identifier
    libraryUuid: Identifier = Field(description='Actual library UUID paired with this asset; not a project/original mixed pair.')


class LocalFootprintHole(Contract):
    x_mm: Finite
    y_mm: Finite
    diameter_mm: Finite = Field(gt=0)


class LayoutBounds(Contract):
    minX: Finite
    maxX: Finite
    minY: Finite
    maxY: Finite

    @model_validator(mode='after')
    def nonempty(self):
        if self.minX >= self.maxX or self.minY >= self.maxY:
            raise ValueError('Layout region must be nonempty')
        return self


class ViewportRegion(Contract):
    left: Finite
    right: Finite
    top: Finite
    bottom: Finite

    @model_validator(mode='after')
    def nonempty(self):
        if self.left >= self.right or self.top <= self.bottom:
            raise ValueError('Viewport requires left < right and top > bottom')
        return self

class ComponentPlacement(LibraryReference):
    x: Finite | None = Field(default=None, description='Native schematic 10mil units; required for fixed placement.')
    y: Finite | None = Field(default=None, description='Native schematic 10mil units; required for fixed placement.')
    rotation: Finite | None = Field(default=None, description='Degrees.')
    designator: str | None = Field(default=None, pattern=r'^[A-Za-z][A-Za-z0-9_]*$')
    sub_part: str | None = Field(default=None, max_length=128)
    supplierId: str | None = Field(default=None, max_length=128)
    addIntoBom: bool | None = None
    addIntoPcb: bool | None = None

class WireEdit(Contract):
    action: Literal['reroute', 'connect', 'delete', 'rename']
    primitive_id: Identifier | None = Field(default=None, description='Existing wire group ID for reroute, rename or delete.')
    terminal_ids: list[Identifier] | None = Field(default=None, max_length=128, description='Two pin IDs for connect. All contacted pin IDs for delete or rename.')
    net: str | None = Field(default=None, max_length=128, description='Explicit new net for connect, or exact existing name for delete or rename.')
    new_net: str | None = Field(default=None, max_length=128, description='Fresh target name for a single-net rename.')
    points: list[Annotated[list[Finite], Field(min_length=2, max_length=2)]] | None = Field(
        default=None, min_length=2, max_length=128, description='Orthogonal path in native API 10mil units.')
    label: list[Finite] | None = Field(default=None, min_length=2, max_length=2, description='NET label point on the path.')


class GraphicEdit(Contract):
    action: Literal['create', 'update', 'delete']
    kind: Literal['rectangle', 'circle', 'arc', 'polyline', 'text']
    primitive_id: Identifier | None = None
    x: Finite | None = Field(default=None, description='10mil. Rectangle top left, circle center or text anchor.')
    y: Finite | None = None
    width: Finite | None = None
    height: Finite | None = None
    radius: Finite | None = Field(default=None, description='Circle radius or rectangle corner radius.')
    points: list[Annotated[list[Finite], Field(min_length=2, max_length=2)]] | None = Field(
        default=None, min_length=2, max_length=512, description='Polyline vertices or arc start, reference and end.')
    color: str | None = Field(default=None, pattern=r'^#[0-9a-fA-F]{6}$')
    fill: str | None = Field(default=None, pattern=r'^(#[0-9a-fA-F]{6}|none)$')
    line_width: Finite | None = None
    text: str | None = Field(default=None, min_length=1, max_length=4096)
    font_size: Finite | None = None
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    rotation: Finite | None = None


class ComponentTransform(Contract):
    primitive_id: Identifier
    x: Finite | None = Field(default=None, description='Native schematic 10mil units.')
    y: Finite | None = Field(default=None, description='Native schematic 10mil units.')
    rotation: Finite | None = Field(default=None, description='Degrees.')
    mirror: bool | None = None

    @model_validator(mode='after')
    def has_change(self):
        if self.model_fields_set == {'primitive_id'}:
            raise ValueError('At least one geometry change is required')
        return self

class ProcurementProperties(Contract):
    manufacturer: str | None = None
    manufacturerId: str | None = None
    supplier: str | None = None
    supplierId: str | None = None
    Datasheet: str | None = None

    @field_validator('*')
    @classmethod
    def printable(cls, value):
        if value is not None and (len(value.encode('utf-16-le')) > 510 or any(ord(c) < 32 for c in value)):
            raise ValueError('Use printable strings of at most 255 UTF-16 units')
        return value

class WorkflowStep(Contract):
    id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,39}$')
    operation: Literal['snapshot', 'document.backup', 'component.place', 'circuit.plan',
                       'circuit.apply', 'circuit.finalize', 'circuit.verify', 'visual.review', 'document.text_patch', 'netlabel.place']
    parameters: dict[str, Any] = Field(default_factory=dict, description='Operation inputs; may reference earlier scalar results via {$step,field}; cannot override workflow target/identity.')

    @model_validator(mode='after')
    def no_target_override(self):
        if TARGET_KEYS.intersection(self.parameters):
            raise ValueError('Step cannot override workflow target or identity')
        return self

def payload(model: Contract):
    return model.model_dump(exclude_unset=True, exclude_none=True)

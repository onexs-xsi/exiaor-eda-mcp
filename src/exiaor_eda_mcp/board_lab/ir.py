"""Canonical Board IR. Coordinates are millimetres, X right and Y up."""
from dataclasses import asdict, dataclass, field
from typing import Literal

Point = tuple[float, float]
Bounds = tuple[float, float, float, float]  # min X, min Y, max X, max Y
# Endpoint, endpoint + signed CCW sweep, or two cubic controls + endpoint.
Segment = Point | tuple[float, float, float] | tuple[float, float, float, float, float, float]
Category = Literal["outline", "components", "pads", "tracks", "vias", "copper", "keepouts", "holes", "rules", "connectivity"]


@dataclass(frozen=True, slots=True)
class Contour:
    start: Point
    segments: tuple[Segment, ...]
    closed: bool = False


@dataclass(frozen=True, slots=True)
class Oval:
    center: Point
    width_mm: float
    height_mm: float
    rotation_deg: float = 0
    kind: Literal["ellipse", "slot"] = "ellipse"


@dataclass(frozen=True, slots=True)
class Geometry:
    contours: tuple[Contour, ...] = ()
    oval: Oval | None = None
    width_mm: float = 0
    filled: bool = False


@dataclass(frozen=True, slots=True)
class Layer:
    id: str
    name: str
    role: str
    visible: bool = True
    copper_index: int | None = None


@dataclass(frozen=True, slots=True)
class StackEntry:
    layer_id: str
    material: str
    thickness_mm: float


@dataclass(frozen=True, slots=True)
class Feature:
    id: str
    kind: str
    layers: tuple[str, ...]
    geometry: tuple[Geometry, ...]
    net: str = ""
    ref: str = ""
    number: str = ""
    owner_id: str | None = None
    anchor_mm: Point | None = None
    rotation_deg: float = 0
    locked: bool = False
    hole: Geometry | None = None
    plated: bool | None = None
    label: str = ""
    constraints: tuple[str, ...] = ()
    device_ref: str = ""
    footprint_ref: str = ""
    component_uid: str = ""
    device_library_ref: str = ""
    footprint_library_ref: str = ""
    provenance: str = ""
    native_keepout_rules: tuple[str, ...] = ()
    slot_region: bool = False


@dataclass(frozen=True, slots=True)
class Network:
    name: str
    pad_ids: tuple[str, ...]
    net_classes: tuple[str, ...] = ()
    differential_pair: str | None = None
    length_group: str | None = None


@dataclass(frozen=True, slots=True)
class CoverageWarning:
    category: Category
    code: str
    message: str
    source_ref: str = ""
    feature_id: str | None = None


@dataclass(frozen=True, slots=True)
class CopperPour:
    boundary_id: str
    filled_ids: tuple[str, ...]
    style: str = ""
    priority: int | None = None
    keep_islands: bool | None = None
    rebuilt: bool = False


@dataclass(frozen=True, slots=True)
class SourceBinding:
    adapter: str
    project_id: str
    document_id: str
    tab_id: str
    name: str
    source_fingerprint: str
    source_sha256: str
    captured_at: str
    raw_sha256_after: str
    layer_ids: dict[str, str]
    object_ids: dict[str, str]


@dataclass(frozen=True, slots=True)
class BoardSnapshot:
    source: SourceBinding
    layers: tuple[Layer, ...]
    stackup: tuple[StackEntry, ...]
    features: tuple[Feature, ...]
    nets: tuple[Network, ...]
    outline_bounds_mm: Bounds | None
    coverage_audit: dict[str, dict[str, int]]
    coverage_warnings: tuple[CoverageWarning, ...]
    rules: dict = field(default_factory=dict)
    schema_version: int = 1
    units: str = "mm"
    copper_pours: tuple[CopperPour, ...] = ()
    plated_spans: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        data = asdict(self)
        for pour in data['copper_pours']:
            if not pour['rebuilt']:
                del pour['rebuilt']
        return data

    @classmethod
    def from_dict(cls, data: dict) -> 'BoardSnapshot':
        if data['schema_version'] != 1 or data['units'] != 'mm':
            raise ValueError('Unsupported Board IR schema or units')
        return cls(
            source=SourceBinding(**data['source']),
            layers=tuple(Layer(**row) for row in data['layers']),
            stackup=tuple(StackEntry(**row) for row in data['stackup']),
            features=tuple(_feature(row) for row in data['features']),
            nets=tuple(Network(**{**row, 'pad_ids': tuple(row['pad_ids']),
                                  'net_classes': tuple(row.get('net_classes', ()))}) for row in data['nets']),
            outline_bounds_mm=tuple(data['outline_bounds_mm']) if data['outline_bounds_mm'] else None,
            coverage_audit=data['coverage_audit'],
            coverage_warnings=tuple(CoverageWarning(**row) for row in data['coverage_warnings']),
            rules=data['rules'],
            copper_pours=tuple(CopperPour(**{**row, 'filled_ids': tuple(row['filled_ids'])})
                               for row in data.get('copper_pours', ())),
            plated_spans=data.get('plated_spans', {}),
        )


def _shape(row):
    oval = row['oval']
    if oval:
        oval = Oval(**{**oval, 'center': tuple(oval['center'])})
    contours = tuple(Contour(tuple(path['start']), tuple(map(tuple, path['segments'])), path['closed'])
                     for path in row['contours'])
    return Geometry(contours, oval, row['width_mm'], row['filled'])


def _feature(row):
    return Feature(**{**row, 'layers': tuple(row['layers']), 'constraints': tuple(row.get('constraints', ())),
                      'native_keepout_rules': tuple(row.get('native_keepout_rules', ())),
                      'anchor_mm': tuple(row['anchor_mm']) if row['anchor_mm'] else None,
                      'geometry': tuple(map(_shape, row['geometry'])),
                      'hole': _shape(row['hole']) if row['hole'] else None})

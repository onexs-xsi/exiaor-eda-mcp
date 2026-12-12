"""JLCEDA PCB path, unit and aperture normalization at the adapter boundary."""
from math import isfinite

from ..geometry import arc_parameters, ends_at, polyline, rectangle, rotate
from ..ir import Contour, Geometry, Oval

MIL = 0.0254
POURED_UNIT_MM = 10 * MIL


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError("Expected a finite native dimension")
    return float(value)


def point(x, y, scale=MIL):
    return number(x) * scale, number(y) * scale


def positive(value, scale=MIL):
    value = number(value) * scale
    if value <= 0:
        raise ValueError("A physical size must be positive")
    return value


def width(value, scale=MIL):
    value = number(value) * scale
    if value < 0:
        raise ValueError("A line width cannot be negative")
    return value


def native_bounds(value):
    if not isinstance(value, dict):
        return None
    try:
        x1, y1 = point(value["minX"], value["minY"])
        x2, y2 = point(value["maxX"], value["maxY"])
    except (KeyError, ValueError):
        return None
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def transform_contour(contour, origin, angle, *, flip_y=False):
    def transform(x, y):
        x, y = rotate((x, -y if flip_y else y), angle)
        return origin[0] + x, origin[1] + y

    segments = []
    for segment in contour.segments:
        if len(segment) == 3:
            x, y, sweep = segment
            segments.append((*transform(x, y), -sweep if flip_y else sweep))
        else:
            segments.append(tuple(v for pair in zip(segment[::2], segment[1::2], strict=True) for v in transform(*pair)))
    return Contour(transform(*contour.start), tuple(segments), contour.closed)


def rounded_rectangle(w, h, radius):
    if radius < 0 or radius > min(w, h) / 2:
        raise ValueError("Invalid rectangle corner radius")
    x, y = w / 2, h / 2
    if not radius:
        return rectangle((-x, -y, x, y))
    return Contour((-x + radius, -y), (
        (x - radius, -y), (x, -y + radius, 90), (x, y - radius),
        (x - radius, y, 90), (-x + radius, y), (-x, y - radius, 90),
        (-x, -y + radius), (-x + radius, -y, 90),
    ), True)


def _rectangle_path(raw, scale):
    if len(raw) not in (6, 7, 8):
        raise ValueError("Invalid native rectangle")
    x, y = point(raw[1], raw[2], scale)
    w, h = positive(raw[3], scale), positive(raw[4], scale)
    angle = number(raw[5])
    radius = width(raw[-1], scale) if len(raw) == 8 or len(raw) == 7 and not isinstance(raw[-1], bool) else 0
    offset = rotate((w / 2, -h / 2), angle)
    return transform_contour(rounded_rectangle(w, h, radius), (x + offset[0], y + offset[1]), angle)


def _circle_path(raw, scale):
    if len(raw) not in (4, 5):
        raise ValueError("Invalid native circle")
    x, y = point(raw[1], raw[2], scale)
    r = positive(raw[3], scale)
    return Contour((x + r, y), ((x - r, y, 180), (x + r, y, 180)), True)


def path_contour(raw, *, scale=MIL, closed=False, arc_direction=1):
    if not isinstance(raw, (tuple, list)) or len(raw) < 3:
        raise ValueError("Native contour has no usable points")
    if raw[0] == "R":
        return _rectangle_path(raw, scale)
    if raw[0] == "CIRCLE":
        return _circle_path(raw, scale)
    start = point(raw[0], raw[1], scale)
    at = 2
    mode = "L"
    end = start
    segments = []
    while at < len(raw):
        if isinstance(raw[at], str):
            mode = raw[at]
            at += 1
        size = {"L": 2, "ARC": 3, "C": 6}.get(mode)
        if size is None or at + size > len(raw):
            raise ValueError(f"Unsupported or incomplete contour command: {mode}")
        values = raw[at:at + size]
        at += size
        if mode == "ARC":
            xy = point(values[1], values[2], scale)
            sweep = number(values[0]) * arc_direction
            if sweep:
                arc_parameters(end, xy, sweep)
            segment = (*xy, sweep) if sweep else xy
            mode = "L"
        else:
            segment = tuple(number(v) * scale for v in values)
            xy = segment[-2], segment[-1]
        if mode == "C" or len(segment) == 3 or not ends_at(end, xy):
            segments.append(segment)
        end = xy
    if not segments:
        raise ValueError("Native contour is degenerate")
    return Contour(start, tuple(segments), closed or ends_at(start, end))


def native_paths(raw, *, scale=MIL, closed=False, arc_direction=1):
    if not isinstance(raw, (tuple, list)) or not raw:
        raise ValueError("Missing native contours")
    contours = raw if isinstance(raw[0], (tuple, list)) else (raw,)
    return tuple(path_contour(p, scale=scale, closed=closed, arc_direction=arc_direction) for p in contours)


def export_path(rows):
    if not isinstance(rows, list) or len(rows) < 3:
        raise ValueError("Official export polygon is incomplete")
    start = point(*rows[0], scale=1)
    segments = []
    end = start
    for row in rows[1:]:
        if len(row) not in (2, 3):
            raise ValueError("Invalid official export segment")
        xy = point(row[0], row[1], scale=1)
        if len(row) == 3 and row[2]:
            sweep = number(row[2])
            arc_parameters(end, xy, sweep)
            segments.append((*xy, sweep))
        elif not ends_at(end, xy):
            segments.append(xy)
        end = xy
    if not segments:
        raise ValueError("Official export polygon is degenerate")
    return Contour(start, tuple(segments), True)


def pad_land(raw, center, rotation):
    if not isinstance(raw, (tuple, list)) or len(raw) < 2:
        raise ValueError("Missing native pad shape")
    if raw[0] in ("POLY", "POLYGON"):
        # The board pad getter projects its polygon into the PCB's data axes.
        return Geometry(native_paths(raw[1], closed=True), filled=True)
    if raw[0] not in ("RECT", "ELLIPSE", "OVAL") or len(raw) not in (3, 4):
        raise ValueError("Unsupported native pad shape")
    w, h = positive(raw[1]), positive(raw[2])
    if raw[0] == "RECT":
        radius = width(raw[3]) if len(raw) == 4 else 0
        return Geometry((transform_contour(rounded_rectangle(w, h, radius), center, rotation),), filled=True)
    return Geometry(oval=Oval(center, w, h, rotation, "slot" if raw[0] == "OVAL" else "ellipse"), filled=True)


def drill(hole, center, offsets, rotation, *, child_units=False):
    if hole is None:
        return None
    if not isinstance(hole, (list, tuple)) or len(hole) not in (2, 3):
        raise ValueError("Invalid native drill shape")
    scale = 10 * MIL if child_units else MIL
    delta = point(*offsets, scale=scale)
    p = center[0] + delta[0], center[1] + delta[1]
    w = positive(hole[1], scale=scale)
    if hole[0] == "ROUND":
        return Geometry(oval=Oval(p, w, w), filled=True)
    if hole[0] == "SLOT" and len(hole) == 3:
        return Geometry(oval=Oval(p, w, positive(hole[2], scale), rotation, "slot"), filled=True)
    raise ValueError("Unsupported native drill shape")


def line_path(start, end, sweep=0):
    if sweep:
        arc_parameters(start, end, sweep)
        return Contour(start, ((*end, sweep),))
    return polyline((start, end))

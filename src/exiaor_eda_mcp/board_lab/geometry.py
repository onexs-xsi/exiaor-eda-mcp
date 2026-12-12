"""Basic Cartesian geometry shared by board adapters and the canvas."""
from math import atan2, cos, degrees, hypot, isclose, radians, sin, tan

from .ir import Bounds, Contour, Geometry, Point


def rotate(point: Point, degrees_ccw: float) -> Point:
    if not degrees_ccw:
        return point
    x, y = point
    angle = radians(degrees_ccw)
    return x * cos(angle) - y * sin(angle), x * sin(angle) + y * cos(angle)


def arc_parameters(start: Point, end: Point, sweep: float) -> tuple[Point, float, float]:
    """Return the circle centre, radius and start angle for a signed chord arc."""
    x, y = start
    dx, dy = end[0] - x, end[1] - y
    if not 0 < abs(sweep) < 360 or hypot(dx, dy) < 1e-10:
        raise ValueError("Degenerate circular arc")
    offset = 0.5 / tan(radians(sweep) / 2)
    center = x + dx / 2 - dy * offset, y + dy / 2 + dx * offset
    return center, hypot(x - center[0], y - center[1]), degrees(atan2(y - center[1], x - center[0]))


def polyline(points, *, closed=False) -> Contour:
    points = tuple(points)
    if len(points) < 2:
        raise ValueError("A contour requires at least two points")
    return Contour(points[0], points[1:], closed)


def rectangle(bounds: Bounds) -> Contour:
    x1, y1, x2, y2 = bounds
    if x2 <= x1 or y2 <= y1:
        raise ValueError("Degenerate rectangle")
    return polyline(((x1, y1), (x2, y1), (x2, y2), (x1, y2)), closed=True)


def point_bounds(points) -> Bounds:
    points = tuple(points)
    if not points:
        raise ValueError("An empty contour has no bounds")
    x, y = zip(*points, strict=True)
    return min(x), min(y), max(x), max(y)


def merge_bounds(bounds) -> Bounds | None:
    bounds = tuple(bounds)
    if not bounds:
        return None
    return min(b[0] for b in bounds), min(b[1] for b in bounds), max(b[2] for b in bounds), max(b[3] for b in bounds)


def contour_points(contour: Contour):
    """Endpoints and conservative support points for bounds."""
    previous = contour.start
    yield previous
    for segment in contour.segments:
        if len(segment) == 3:
            x, y, sweep = segment
            yield x, y
            center, radius, start = arc_parameters(previous, (x, y), sweep)
            for angle in (0, 90, 180, 270):
                delta = (angle - start) % 360 if sweep > 0 else (start - angle) % 360
                if delta <= abs(sweep):
                    yield center[0] + radius * cos(radians(angle)), center[1] + radius * sin(radians(angle))
            previous = x, y
        else:
            for x, y in zip(segment[::2], segment[1::2], strict=True):
                yield x, y
            previous = segment[-2], segment[-1]


def geometry_bounds(geometry: Geometry) -> Bounds | None:
    if geometry.oval:
        oval = geometry.oval
        x, y = oval.center
        width, height = oval.width_mm / 2, oval.height_mm / 2
        dx, dy = rotate((1, 0), oval.rotation_deg)
        if oval.kind == "slot":
            length = abs(width - height)
            radius = min(width, height)
            if height > width:
                dx, dy = -dy, dx
            half_w, half_h = radius + length * abs(dx), radius + length * abs(dy)
        else:
            half_w, half_h = hypot(width * dx, height * dy), hypot(width * dy, height * dx)
        return x - half_w, y - half_h, x + half_w, y + half_h
    return merge_bounds(point_bounds(contour_points(path)) for path in geometry.contours)


def ends_at(start: Point, end: Point) -> bool:
    return all(isclose(a, b, rel_tol=0, abs_tol=1e-7) for a, b in zip(start, end, strict=True))

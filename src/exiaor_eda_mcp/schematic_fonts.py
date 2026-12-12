"""Physical font policy for schematic attributes and free text only.

Current EDA 4.1.99 Attribute.modify, its getters, drawing/source and Text.create
all use 0.01 inch units. Native readback must confirm the requested size.
"""
import math

DEFAULT_FONT_INCHES = 0.1
MIN_FONT_INCHES = 0.1
DRAWING_UNITS_PER_INCH = 100


def font_units(value=None):
    """Default or clamp a positive size in schematic drawing units."""
    if value is None:
        return DEFAULT_FONT_INCHES * DRAWING_UNITS_PER_INCH
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError('fontSize must be a finite positive number in 0.01 inch units')
    return max(float(value), MIN_FONT_INCHES * DRAWING_UNITS_PER_INCH)


def check_font_readback(actual, expected, identity):
    """Compare independent native/source sizes in the caller's known unit."""
    if isinstance(actual, bool) or not isinstance(actual, (int, float)) or not math.isclose(actual, expected, rel_tol=0, abs_tol=1e-9):
        raise RuntimeError(f'Schematic font readback failed for {identity}; no automatic replay')

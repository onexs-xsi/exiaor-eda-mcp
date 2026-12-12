"""Rectangular pad corners: recipe lengths, native percentage of the short half-side.

The installed pad parser stores RECT[3]/100 as a ratio; its Gerber writer
uses min(width,height)/2*ratio. This exception does not apply to polygon R
paths or hole corner radii, which retain their own native length contracts.
"""
import math

PAD_SHAPE_CONTRACT = 'rect-corner-percent-v1'
PERCENT_TOLERANCE = .0002


def corner_percent(pad):
    """Encode a validated recipe's mm radius without converting it to mil."""
    # Divide by the exact limiting radius first so a valid maximum stays 100%.
    return 100 * (pad.get('corner_radius', 0) / (min(pad['width'], pad['height']) / 2))


def native_corner_radius(shape):
    """Decode RECT[3] to the same length unit as native width/height (mil)."""
    if (not isinstance(shape,list) or len(shape) not in (3,4) or shape[0]!='RECT'
            or any(not isinstance(v,(int,float)) or isinstance(v,bool) or not math.isfinite(v) for v in shape[1:])
            or min(shape[1:3])<=0):
        raise ValueError('Invalid native footprint corner radius dimensions')
    percentage=shape[3] if len(shape)==4 else 0
    if not 0<=percentage<=100:
        raise ValueError('Invalid native footprint corner radius percentage')
    return min(shape[1:3])/2 * percentage/100


def require_current_pad_contract(plan):
    """Old rounded plans cannot change meaning or resume after the unit correction."""
    if (any(pad.get('corner_radius',0)>0 for pad in plan.get('spec',{}).get('footprint',{}).get('pads',[]))
            and plan.get('pad_shape_contract')!=PAD_SHAPE_CONTRACT):
        raise ValueError('Rounded pad plan uses a stale native corner contract; replan before apply or resume')

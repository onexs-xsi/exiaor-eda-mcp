"""Fit source model anchors to saved pads using the official Z/X/Y contract.

Bounds and source anchors are supplied dimensional evidence, never native mesh
verification. Sizes/offsets are mil; rotations are degrees in Z, X, Y order.
"""
from itertools import product
import math

import numpy as np


def _array(value, shape, label):
    def finite(item):
        if isinstance(item, list):
            return all(finite(v) for v in item)
        return type(item) in (int, float) and math.isfinite(item) and abs(item) <= 1e6
    if not finite(value):
        raise ValueError(f'{label} requires finite numeric coordinates')
    result = np.asarray(value, dtype=float)
    if result.shape != shape:
        raise ValueError(f'{label} has an invalid coordinate shape')
    return result


def fit_transform(bounds, source_anchors, target_anchors, *, rotation_zxy_deg=None, scale=1.0, tolerance_mm=.01):
    if not isinstance(bounds, dict) or set(bounds) != {'min', 'max'}:
        raise ValueError('model bounds require min/max XYZ in mm')
    lo = _array(bounds['min'], (3,), 'minimum bound')
    hi = _array(bounds['max'], (3,), 'maximum bound')
    size = hi - lo
    if np.any(size <= 0):
        raise ValueError('model bounds require positive X/Y/Z extents')
    if not isinstance(source_anchors, list) or not 2 <= len(source_anchors) <= 256:
        raise ValueError('At least two model anchors are required')
    src = _array(source_anchors, (len(source_anchors), 3), 'model anchors')
    dst = _array(target_anchors, src.shape, 'target anchors')
    if np.any(src < lo - 1e-8) or np.any(src > hi + 1e-8):
        raise ValueError('Model anchors are outside the supplied model bounds')
    if type(scale) not in (int, float) or not math.isfinite(scale) or not .001 <= scale <= 1000:
        raise ValueError('Uniform model scale must be between .001 and 1000')
    if type(tolerance_mm) not in (int, float) or not math.isfinite(tolerance_mm) or not .0001 <= tolerance_mm <= 1:
        raise ValueError('Anchor tolerance must be .0001..1 mm')
    center = np.array([(lo[0]+hi[0])/2, (lo[1]+hi[1])/2, lo[2]])
    normalized = (src - center) * scale
    if rotation_zxy_deg is None:
        # Horizontal pad anchors determine a yaw while retaining the source Z
        # direction. Other mounting orientations require an explicit rotation.
        candidates = [i for i in range(1, len(src)) if np.linalg.norm(src[i,:2]-src[0,:2]) > 1e-8]
        if not candidates:
            raise ValueError('Model anchors do not determine a unique horizontal alignment')
        i = candidates[0]
        a, b = src[i]-src[0], dst[i]-dst[0]
        if abs(a[2]) > tolerance_mm or abs(b[2]) > tolerance_mm or np.linalg.norm(b[:2]) < 1e-8:
            raise ValueError('Nonhorizontal anchors require explicit Z/X/Y rotation')
        yaw = math.degrees(math.atan2(b[1],b[0])-math.atan2(a[1],a[0]))
        rotation_zxy_deg = [((yaw+180)%360)-180, 0., 0.]
    angles = _array(rotation_zxy_deg, (3,), 'Z/X/Y rotation')
    if np.any(np.abs(angles) > 360):
        raise ValueError('Rotation angles must be between -360 and 360 degrees')
    if np.count_nonzero(np.abs(angles) > 1e-10) > 1:
        raise ValueError('Mixed-axis rotation is unsupported until the native composition convention is verified')
    z, x, y = np.radians(angles)
    rz = np.array([[math.cos(z),-math.sin(z),0],[math.sin(z),math.cos(z),0],[0,0,1]])
    rx = np.array([[1,0,0],[0,math.cos(x),-math.sin(x)],[0,math.sin(x),math.cos(x)]])
    ry = np.array([[math.cos(y),0,math.sin(y)],[0,1,0],[-math.sin(y),0,math.cos(y)]])
    rotation = rz @ rx @ ry
    rotated = normalized @ rotation.T
    offset = np.mean(dst-rotated, axis=0)
    predicted = rotated+offset
    errors = np.linalg.norm(predicted-dst, axis=1)
    if float(errors.max()) > tolerance_mm:
        raise ValueError(f'Model anchor/pad pitch mismatch: {float(errors.max()):.6g} mm exceeds tolerance; no anisotropic stretching was used')
    corners = np.array(list(product(*zip(lo,hi))))
    fitted = ((corners-center)*scale) @ rotation.T + offset
    transform = [*(size*scale/.0254), *angles, *(offset/.0254)]
    return {
        'transform': [float(v) for v in transform], 'rotation_order': 'Z,X,Y',
        'size_mm': (size*scale).tolist(), 'uniform_scale': scale,
        'source_normalization_mm': center.tolist(),
        'fitted_anchors_mm': predicted.tolist(), 'anchor_errors_mm': errors.tolist(),
        'max_anchor_error_mm': float(errors.max()),
        'fitted_bounds_mm': {'min': fitted.min(axis=0).tolist(), 'max': fitted.max(axis=0).tolist()},
        'mesh_verified': False, 'source_geometry': 'Supplied bounds/anchor evidence; file hash establishes identity, not geometry',
    }


def anchor_pads(pads, anchors):
    selected=[]
    for anchor in anchors:
        hits=[pad for pad in pads if pad.get('number')==anchor['pad_number']
              and ('pad_id' not in anchor or pad.get('id')==anchor['pad_id'])]
        if not hits:raise ValueError('Model anchor refers to an absent saved pad')
        if len(hits)!=1:raise ValueError('Repeated pad number requires an exact exported pad_id for model fitting')
        selected.append(hits[0])
    return selected


async def plan(w, p):
    from . import library_models
    from .library_export import inspect_library_export
    from .library_import import _file
    from .store import fingerprint
    _file(p['path'], p['sha256'])
    anchors = p.get('anchors')
    if not isinstance(anchors, list) or not 2 <= len(anchors) <= 256:
        raise ValueError('Provide at least two model-point to pad-number anchors')
    if any(not isinstance(a,dict) or not {'pad_number','model_mm'}<=set(a) or set(a)-{'pad_number','model_mm','pad_id'}
           or not isinstance(a['pad_number'],str) or ('pad_id' in a and (not isinstance(a['pad_id'],str) or not a['pad_id'])) for a in anchors):
        raise ValueError('Each anchor requires pad_number, model_mm XYZ and optional exact exported pad_id')
    if len({a['pad_number'] for a in anchors}) != len(anchors):
        raise ValueError('Pad anchor numbers repeat')
    await library_models.ready(w,p)
    meta, export, state = await library_models.capture(w,p)
    inspected = inspect_library_export(export, 'device', p['uuid'], p['library_uuid'])
    footprint = inspected.get('associations',{}).get('footprint')
    if not footprint:
        raise ValueError('A saved device footprint is required')
    pads = anchor_pads(footprint['pads'],anchors)
    mount_z = p.get('mount_z_mm',0.)
    if type(mount_z) not in (int,float) or not math.isfinite(mount_z) or abs(mount_z)>1000:
        raise ValueError('Mount-plane Z must be finite mm')
    target = [[pad['x']*.0254,pad['y']*.0254,mount_z] for pad in pads]
    fit = fit_transform(p['model_bounds_mm'], [a['model_mm'] for a in anchors], target,
                        rotation_zxy_deg=p.get('rotation_zxy_deg'), scale=p.get('scale',1.),
                        tolerance_mm=p.get('tolerance_mm',.01))
    values = {k:p[k] for k in ('session','library_uuid','uuid','source','model_ref')}
    values.update(copy_model=False,transform=fit['transform'])
    result = await library_models.plan(w, values)
    # Verify that the independently recaptured update plan uses the same target.
    saved = library_models.saved(w,result['plan_id'])
    if saved['fingerprint'] != library_models.snapshot_hash(meta,state):
        raise ValueError('Device changed during fit; discard this preview and replan')
    evidence = {'path':p['path'],'sha256':p['sha256'],'bounds_mm':p['model_bounds_mm'],
                'anchors':anchors,'target_anchors_mm':target,'fit':fit,'source':p['source'],
                'device_fingerprint':library_models.snapshot_hash(meta,state),'plan_id':result['plan_id']}
    evidence['fingerprint'] = fingerprint(evidence)
    return {**result,'fit':fit,'fit_artifact_id':w.store.save('library-model-fit',evidence),
            'next_tool':'library_device_update_apply',
            'limitations': ['Native model mesh is not certified by a fitted transform; verify a native 3D export separately']}

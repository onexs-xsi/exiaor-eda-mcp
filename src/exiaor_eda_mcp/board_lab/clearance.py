"""Layer-local sampled Euclidean clearance, with a separate unknown-fill mask."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import ceil, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import json
import os
import subprocess

import numpy as np
from shapely import intersects_xy, prepare

from .layout import finite_number
from .runtime import active_runtime, interpreter, runtime_root

# Measured wall-clock costs include transfers and starting the isolated worker.
_BACKENDS = {}


@dataclass(frozen=True, slots=True)
class ClearanceGrid:
    origin: tuple[float, float]
    step: float
    layers: tuple[str, ...]
    occupied: np.ndarray
    unavailable: np.ndarray


def _paint(mask, geometry, x, y):
    if geometry.is_empty:
        return
    left, bottom, right, top = geometry.bounds
    xs = slice(x.searchsorted(left), x.searchsorted(right, side='right'))
    ys = slice(y.searchsorted(bottom), y.searchsorted(top, side='right'))
    prepare(geometry)
    mask[ys, xs] |= intersects_xy(geometry, x[None, xs], y[ys, None])


def sample_grid(spatial, step_mm=.05, layers=None):
    step = finite_number(step_mm, '净空网格尺寸')
    if step <= 0 or spatial.outline.is_empty:
        raise ValueError('净空网格需要物理板框和正的毫米步长')
    available = spatial.layers
    layers = tuple(dict.fromkeys(layers if layers is not None else available))
    if not layers or any(layer not in available for layer in layers):
        raise ValueError('净空网格包含无效铜层')
    left, bottom, right, top = spatial.outline.bounds
    nx, ny = ceil((right-left)/step)+2, ceil((top-bottom)/step)+2
    if nx * ny * len(layers) > np.iinfo(np.intp).max // np.dtype(np.float32).itemsize:
        raise ValueError('当前系统无法寻址该尺寸的净空距离场')
    origin = left-step/2, bottom-step/2
    x, y = origin[0]+step*np.arange(nx), origin[1]+step*np.arange(ny)
    inside = np.zeros((ny, nx), dtype=bool)
    _paint(inside, spatial.outline, x, y)
    occupied = np.broadcast_to(~inside, (len(layers), ny, nx)).copy()
    unavailable = np.zeros_like(occupied)
    for index, layer in enumerate(layers):
        for item in spatial.by_layer[layer]:
            _paint(occupied[index], spatial.copper[item].shape, x, y)
        for feature_id in spatial.unavailable_pour_ids:
            if layer in spatial.features[feature_id].layers and feature_id in spatial.regions:
                _paint(unavailable[index], spatial.regions[feature_id], x, y)
        unavailable[index] &= inside
    return ClearanceGrid(origin, step, layers, occupied, unavailable)


def _closest_squared(mask):
    """Separable exact Euclidean distance to a set of grid samples."""
    if not mask.any():
        return np.full(mask.shape, np.inf, dtype=np.float32)
    height, width = mask.shape
    columns = np.arange(width, dtype=np.intp)
    far = height + width + 1
    previous = np.maximum.accumulate(np.where(mask, columns, -far), axis=1)
    next_ = np.minimum.accumulate(np.where(mask, columns, far+width)[:, ::-1], axis=1)[:, ::-1]
    squared = np.minimum(columns-previous, next_-columns).astype(np.float64).T ** 2

    # Each column is a lower envelope of one parabola per row. Build the envelopes in parallel.
    batch = columns
    top = np.zeros(width, dtype=np.intp)
    sites = np.empty((width, height), dtype=np.intp)
    edges = np.empty((width, height+1))
    sites[:, 0], edges[:, 0] = 0, -np.inf
    for row in range(1, height):
        while True:
            prev = sites[batch, top]
            split = (squared[:, row]+row*row-squared[batch, prev]-prev*prev)/(2*(row-prev))
            remove = split <= edges[batch, top]
            if not remove.any():
                break
            top[remove] -= 1
        top += 1
        sites[batch, top], edges[batch, top] = row, split
    edges[batch, top+1] = np.inf

    result = np.empty(mask.shape, dtype=np.float32)
    entry = np.zeros_like(top)
    for row in range(height):
        while True:
            advance = edges[batch, entry+1] < row
            if not advance.any():
                break
            entry[advance] += 1
        closest = sites[batch, entry]
        result[row] = squared[batch, closest]+(row-closest)**2
    return result


def _cpu_field(grid):
    try:
        from scipy.ndimage import distance_transform_edt
    except ImportError:
        distance_transform_edt = None
    values = np.empty(grid.occupied.shape, np.float32)
    def layer_field(index):
        mask = grid.occupied[index]
        if not mask.any() or mask.all():
            values[index].fill(-np.inf if mask.all() else np.inf)
            return
        for inside in (False, True):
            region = mask if inside else ~mask
            if distance_transform_edt is None:
                distances = np.sqrt(_closest_squared(~region)) * grid.step
            else:
                distances = distance_transform_edt(region, sampling=grid.step)
            if inside:
                values[index][mask] = -distances[mask]
            else:
                values[index] = distances
            del distances
    count = len(grid.occupied)
    available = getattr(os,'process_cpu_count',os.cpu_count)() or 1
    workers = min(count,available)
    if workers > 1:
        try:
            with ThreadPoolExecutor(max_workers=workers,thread_name_prefix='clearance') as pool:
                for _ in pool.map(layer_field,range(count)):
                    pass
            return values
        except (MemoryError, RuntimeError):
            # Recompute sequentially at the same sampling step after releasing worker scratch.
            pass
    for index in range(count):
        layer_field(index)
    return values


def _runtime_dir():
    return active_runtime(runtime_root())


def _cuda_field(grid, root=None):
    root = _runtime_dir() if root is None else root
    python = interpreter(root)
    worker = root / 'clearance_worker.py'
    if not (python.is_file() and worker.is_file()):
        raise RuntimeError('isolated CUDA sidecar unavailable')
    (root / 'cache').mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='clearance-', dir=root / 'cache') as folder:
        source, target = Path(folder)/'input.npy', Path(folder)/'field.npy'
        np.save(source, grid.occupied, allow_pickle=False)
        run = subprocess.run([str(python), '-I', str(worker), str(source), str(target), str(grid.step)],
                             cwd=root, capture_output=True, text=True, check=False, timeout=120,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                             env={**os.environ, 'CUPY_CACHE_DIR': str(root.resolve()/'cache'/'cupy')})
        if run.returncode:
            detail = (run.stderr.strip().splitlines() or ['unknown device error'])[-1]
            raise RuntimeError(f'CUDA sidecar failed: {detail}')
        values = np.load(target, allow_pickle=False)
        device = json.loads(run.stdout)
        if values.shape != grid.occupied.shape or values.dtype != np.float32 or np.isnan(values).any():
            raise ValueError('invalid clearance sidecar result')
        return values, device


def distance_field(grid, engine='auto'):
    """Return signed sample distances in mm. Geometry checks remain in the vector DRC."""
    if engine not in ('auto', 'cpu', 'cuda'):
        raise ValueError('未知净空计算引擎')
    started = perf_counter()
    shape_key = tuple((int(value)-1).bit_length() for value in grid.occupied.shape)
    key = (str(_runtime_dir()),os.environ.get('CUDA_VISIBLE_DEVICES'),shape_key)
    previous = _BACKENDS.get(key) if engine == 'auto' else None
    if previous and started-previous['measured_at'] > 300:
        previous=None
    if engine == 'cpu' or previous and previous['preferred'] == 'cpu':
        try:
            values = _cpu_field(grid)
            return values, {'engine': 'cpu', 'seconds': perf_counter()-started, 'comparison': previous}
        except MemoryError:
            if engine == 'cpu':
                raise
            previous = None
    try:
        gpu, device = _cuda_field(grid)
    except (MemoryError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        if engine == 'cuda':
            raise RuntimeError(f'CUDA 净空计算不可用 · {error}') from error
        _BACKENDS.pop(key, None)
        values = _cpu_field(grid)
        return values, {'engine': 'cpu', 'seconds': perf_counter()-started, 'fallback': str(error)}
    gpu_seconds = perf_counter()-started
    if engine == 'cuda' or previous:
        return gpu, {'engine':'cuda', **device, 'seconds':gpu_seconds, 'comparison':previous}
    cpu_started = perf_counter()
    try:
        cpu = _cpu_field(grid)
    except MemoryError:
        return gpu, {'engine':'cuda', **device, 'seconds':perf_counter()-started,
                     'comparison':None, 'fallback':'CPU allocation unavailable'}
    cpu_seconds = perf_counter()-cpu_started
    equivalent = all(np.allclose(a, b, rtol=2e-5, atol=grid.step*1e-5) for a,b in zip(cpu, gpu, strict=True))
    preferred = 'cuda' if equivalent and gpu_seconds < cpu_seconds else 'cpu'
    comparison = {'preferred':preferred, 'cpu_seconds':cpu_seconds, 'cuda_seconds':gpu_seconds,
                  'same_grid':True, 'equivalent':equivalent, 'measured_at':cpu_started+cpu_seconds, 'sample_shape':list(grid.occupied.shape)}
    _BACKENDS[key] = comparison
    return (gpu if preferred == 'cuda' else cpu), {'engine':preferred, 'seconds':perf_counter()-started,
            'comparison':comparison, **(device if preferred == 'cuda' else {})}


def clearance_report(spatial, step_mm, layers, at_mm, engine):
    if not isinstance(at_mm, (list, tuple)) or any(
        not isinstance(point, (list, tuple)) or len(point) != 2 for point in at_mm
    ):
        raise ValueError('净空查询需要二维毫米坐标列表')
    positions = [(finite_number(x, 'X'), finite_number(y, 'Y')) for x, y in at_mm]
    sample = sample_grid(spatial, step_mm, layers)
    field, details = distance_field(sample, engine)
    _, height, width = field.shape
    summary = []
    for index, layer in enumerate(sample.layers):
        occupied, missing = sample.occupied[index], sample.unavailable[index]
        samples = []
        for x, y in positions:
            x_index, y_index = ((value-origin)/sample.step for value, origin in zip((x, y), sample.origin, strict=True))
            if not (-.5 < x_index < width-.5 and -.5 < y_index < height-.5):
                samples.append({'at_mm': (x, y), 'state': 'outside_grid'})
                continue
            col, row = round(x_index), round(y_index)
            distance = float(field[index, row, col])
            samples.append({'at_mm': (x, y), 'sample_mm': (sample.origin[0]+col*sample.step, sample.origin[1]+row*sample.step),
                            'state': 'fill_unavailable' if missing[row, col] else 'known',
                            'occupied': bool(occupied[row, col]), 'known_geometry_distance_mm': distance if isfinite(distance) else None})
        summary.append({'layer': layer, 'blocked_cells': int(occupied.sum()), 'unavailable_fill_cells': int(missing.sum()),
                        'samples': samples})
    return {'step_mm': sample.step, 'origin_mm': sample.origin, 'size_xy': (width, height), 'layers': summary,
            'method': 'sampled_euclidean_distance_to_known_geometry', 'exact_drc': False, **details}

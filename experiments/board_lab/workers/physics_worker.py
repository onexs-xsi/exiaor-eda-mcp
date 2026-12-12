"""Development-only finite-volume heat and sheet-voltage models over sampled copper."""
import argparse
import json
from pathlib import Path
from runpy import run_path
from time import perf_counter

import numpy as np


def _neighbors(active, sheet, axes):
    edges = []
    for axis, allowed in axes:
        first = tuple(slice(None, -1) if i == axis else slice(None) for i in range(3))
        last = tuple(slice(1, None) if i == axis else slice(None) for i in range(3))
        left, right = sheet[first], sheet[last]
        conductance = 2*left*right/(left+right)
        if axis == 0:
            conductance = allowed
            allowed = True
        conductance = conductance*active[first]*active[last]*allowed
        edges.append((first, last, conductance))
    return edges


def _solve(xp, active, fixed, drive, leakage, edges):
    free = active & ~fixed
    diagonal = leakage.copy()
    for a, b, edge in edges:
        diagonal[a] += edge
        diagonal[b] += edge
    if not bool(free.any()) or bool(((diagonal <= 0) & free).any()) or bool((drive[~free] != 0).any()):
        raise ValueError('model contains unanchored or invalid drive cells')
    diagonal = xp.where(free, diagonal, 1)

    def apply(field):
        response = leakage*field
        for a, b, edge in edges:
            transfer = edge*(field[a]-field[b])
            response[a] += transfer
            response[b] -= transfer
        return response*free

    solution = xp.zeros_like(drive)
    residual = drive.copy()
    preconditioned = residual/diagonal
    direction = preconditioned.copy()
    weighted = float(xp.sum(residual*preconditioned))
    threshold = max(float(xp.linalg.norm(drive.ravel()))*1e-8, 1e-13)
    for iteration in range(1, max(2400, int(free.sum())) + 2):
        if float(xp.linalg.norm(residual.ravel())) <= threshold:
            break
        response = apply(direction)
        denominator = float(xp.sum(direction*response))
        if denominator <= 0:
            raise RuntimeError('model lost a positive path to the boundary')
        alpha = weighted/denominator
        solution += alpha*direction
        residual -= alpha*response
        preconditioned = residual/diagonal
        new_weighted = float(xp.sum(residual*preconditioned))
        direction = preconditioned+(new_weighted/weighted)*direction
        weighted = new_weighted
    error = float(xp.linalg.norm((drive-apply(solution)).ravel()))
    if error > threshold*2:
        raise RuntimeError('physical field did not converge')
    return solution, iteration-1, error


def calculate(xp, data, mode):
    active = xp.asarray(data['active'], dtype=bool)
    drive = xp.asarray(data['drive'], dtype=xp.float64)
    if (active.ndim != 3 or active.shape != drive.shape
            or not active.size or not bool(xp.isfinite(drive).all()) or bool((drive < 0).any())):
        raise ValueError('invalid physics grid')
    leakage = xp.zeros_like(drive)
    if mode == 'thermal':
        # Lateral sheet conductance k*t, and through-board conductance k*A/d.
        slab_m = xp.asarray(data['slab_m'])[:, None, None]
        copper = xp.asarray(data['copper'], dtype=bool)
        k_cu, k_board, h, step, copper_m = map(float, data['thermal_parameters'])
        if (min(k_cu, k_board, h, step, copper_m) <= 0 or copper.shape != active.shape
                or len(slab_m) != len(active) or not bool((slab_m > 0).all())):
            raise ValueError('invalid thermal assumptions')
        sheet = k_board*slab_m+k_cu*copper_m*copper
        transverse = k_board*step**2/((slab_m[:-1]+slab_m[1:])/2)
        leakage[0] += h*step**2*active[0]
        leakage[-1] += h*step**2*active[-1]
        fixed = xp.zeros_like(active)
        axes = ((0, transverse), (1, True), (2, True))
    else:
        thickness, resistivity = map(float, data['sheet_parameters'])
        fixed = xp.asarray(data['fixed'], dtype=bool)
        if (len(active) != 1 or fixed.shape != active.shape or not bool(fixed.any())
                or bool((fixed & ~active).any()) or min(thickness, resistivity) <= 0):
            raise ValueError('invalid sheet voltage assumptions')
        sheet = xp.full(drive.shape, thickness/resistivity)
        axes = ((1, xp.asarray(data['edges_y'], dtype=bool)), (2, xp.asarray(data['edges_x'], dtype=bool)))
    return _solve(xp, active, fixed, drive, leakage, _neighbors(active, sheet, axes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['thermal', 'sheet-ir'])
    parser.add_argument('engine', choices=['cpu', 'cuda'])
    parser.add_argument('source')
    parser.add_argument('target')
    args = parser.parse_args()
    xp = np
    device = {}
    if args.engine == 'cuda':
        import cupy as xp

        device = run_path(str(Path(__file__).with_name('cuda_device.py')))['select_device'](xp)
    with np.load(args.source, allow_pickle=False) as data:
        started = perf_counter()
        field, iterations, residual = calculate(xp, data, args.mode)
        values = xp.asnumpy(field) if xp is not np else field
    np.save(args.target, values, allow_pickle=False)
    print(json.dumps({'engine': args.engine, 'model': args.mode, 'iterations': iterations, 'residual': residual,
                      **device, 'seconds': perf_counter()-started}))


if __name__ == '__main__':
    main()

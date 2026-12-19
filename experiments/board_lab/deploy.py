"""Deploy optional Board Lab workers and prove the selected engine on synthetic inputs."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from uuid import uuid4

import numpy as np

from exiaor_eda_mcp.board_lab.clearance import ClearanceGrid, _cpu_field, _cuda_field
from exiaor_eda_mcp.board_lab.runtime import active_runtime, interpreter, runtime_root
from exiaor_eda_mcp.config import default_directory
from exiaor_eda_mcp.features import load_flags, save_flags

PROJECT = Path(__file__).resolve().parent
WORKERS = ('clearance_worker.py', 'cuda_device.py', 'physics_worker.py')


def release_id() -> str:
    digest = sha256()
    for file in [PROJECT / 'pyproject.toml', PROJECT / 'uv.lock',
                 *(PROJECT / 'workers' / name for name in WORKERS)]:
        digest.update(file.name.encode() + b'\0' + file.read_bytes())
    return digest.hexdigest()


def prepare(root: Path, offline: bool) -> Path:
    if sys.platform != 'win32' or platform.machine().upper() != 'AMD64' or sys.version_info[:2] != (3, 13):
        raise RuntimeError('The locked CUDA environment requires Windows x64 and Python 3.13')
    uv = shutil.which('uv')
    if not uv:
        raise RuntimeError('uv is required for isolated installation')
    folder = root / 'releases' / release_id()
    if folder.resolve() != folder or (folder / 'venv').resolve() != folder / 'venv':
        raise ValueError('Refusing a redirected environment directory')
    folder.mkdir(parents=True, exist_ok=True)
    for name in WORKERS:
        source, target = PROJECT / 'workers' / name, folder / name
        if not target.exists():
            with target.open('xb') as stream:
                stream.write(source.read_bytes())
        if target.resolve() != target or source.read_bytes() != target.read_bytes():
            raise ValueError(f'Worker was modified locally: {name}')
    # Repeated installs reuse this exact version. Different locks get new environments.
    args = [uv, 'sync', '--project', str(PROJECT), '--python', sys.executable,
            '--frozen', '--no-install-project', '--no-build', '--inexact']
    if offline:
        args.append('--offline')
    env = {**os.environ, 'UV_PROJECT_ENVIRONMENT': str(folder / 'venv')}
    env.pop('VIRTUAL_ENV', None)
    subprocess.run(args, check=True, env=env, timeout=900)
    return folder


def verify(folder: Path | None) -> dict:
    """Check distances, a single convection cell and a two-cell sheet resistor."""
    masks = np.zeros((2, 32, 32), dtype=bool)
    masks[0, 12:18, 16:20] = True
    masks[1, 8:24, 8:24] = True
    grid = ClearanceGrid((0, 0), .25, ('top', 'bottom'), masks, np.zeros_like(masks))
    cpu = _cpu_field(grid)
    np.testing.assert_allclose([cpu[0, 12, 15], cpu[0, 12, 16]], [.25, -.25])
    engine, python, worker = 'cpu', sys.executable, PROJECT / 'workers/physics_worker.py'
    report = {'clearance': 'passed'}
    if folder is not None:
        engine, python, worker = 'cuda', str(interpreter(folder)), folder / 'physics_worker.py'
        gpu, device = _cuda_field(grid, folder)
        np.testing.assert_allclose(cpu, gpu, atol=1e-5, rtol=2e-5)
        report.update(device=device['device'], cupy=device['cupy_version'],
                      max_distance_delta_mm=float(np.abs(cpu-gpu).max()))
    heat = dict(active=np.ones((1,1,1), bool), drive=np.full((1,1,1), .001),
                copper=np.zeros((1,1,1), bool), slab_m=[.0016],
                thermal_parameters=[400., .3, 1000., .001, 35e-6])
    sheet = dict(active=np.ones((1,1,2), bool), drive=[[[0., .1]]], fixed=[[[True, False]]],
                 edges_y=np.zeros((1,0,2), bool), edges_x=np.ones((1,1,1), bool),
                 sheet_parameters=[35e-6, 1.724e-8])
    with tempfile.TemporaryDirectory(prefix='board-check-') as tmp:
        inputs = Path(tmp) / 'input.npz'
        for model, params, expected in [('thermal', heat, [.5]), ('sheet-ir', sheet, [0., .1*1.724e-8/35e-6])]:
            output = Path(tmp) / (model + '.npy')
            np.savez(inputs, **params)
            env = os.environ.copy()
            if folder:
                env['CUPY_CACHE_DIR'] = str(folder / 'cache/cupy')
            subprocess.run([python, '-I', str(worker), model, engine, str(inputs), str(output)],
                           stdout=subprocess.PIPE, check=True, timeout=120, env=env)
            np.testing.assert_allclose(np.load(output, allow_pickle=False).ravel(), expected, rtol=1e-7)
            report[model] = 'passed'
    return {'engine': engine, **report}


def install(root: Path, offline: bool) -> dict:
    candidate = prepare(root, offline)
    report = verify(candidate)
    marker = root / f'.selection-{uuid4().hex}.tmp'
    try:
        marker.write_text(json.dumps({'release': candidate.name}), encoding='utf-8')
        marker.replace(root / 'current.json')
    finally:
        marker.unlink(missing_ok=True)
    return {**report, 'release': candidate.name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'install-cuda', 'check-cuda', 'enable', 'disable'))
    parser.add_argument('--offline', action='store_true', help='Install from a populated uv cache only')
    args = parser.parse_args()
    root = runtime_root()
    profile = Path(os.environ.get('EXIAOR_EDA_MCP_DATA_DIR', default_directory()))
    if args.action == 'install-cuda':
        result = install(root, args.offline)
    elif args.action == 'check-cuda':
        result = verify(active_runtime(root))
    else:
        result = {} if args.action == 'disable' else verify(None)
        if args.action in {'enable', 'disable'}:
            save_flags(profile, {'board_lab': args.action == 'enable'})
    print(json.dumps({**result, 'board_lab': load_flags(profile)['board_lab']}))


if __name__ == '__main__':
    main()

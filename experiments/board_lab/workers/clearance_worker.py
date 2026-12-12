"""Development-only CuPy worker. Input and output are non-pickled NumPy arrays."""
import json
import sys
from pathlib import Path
from runpy import run_path
from time import perf_counter

import cupy as cp
import numpy as np
from cupyx.scipy.ndimage import distance_transform_edt


def main(source, target, step):
    masks = np.load(source, mmap_mode='r', allow_pickle=False)
    if masks.dtype != np.bool_ or masks.ndim != 3 or not masks.size or not np.isfinite(step) or step <= 0:
        raise ValueError('invalid clearance grid')
    info = run_path(str(Path(__file__).with_name('cuda_device.py')))['select_device'](cp)
    pool = cp.get_default_memory_pool()
    started = perf_counter()
    result = np.lib.format.open_memmap(target, mode='w+', dtype=np.float32, shape=masks.shape)
    for index, mask in enumerate(masks):
        if not mask.any() or mask.all():
            result[index].fill(-np.inf if mask.all() else np.inf)
            continue
        on_device = cp.asarray(mask)
        for positive in (True, False):
            region = ~on_device if positive else on_device
            distances = distance_transform_edt(region, sampling=step, float64_distances=False)
            if positive:
                distances.get(out=result[index])
            else:
                inside = cp.asnumpy(distances)[mask]
                result[index][mask] = -inside
            del region, distances
        del on_device
    result.flush()
    print(json.dumps({**info, 'pool_bytes': pool.total_bytes(),
                      'worker_seconds': perf_counter()-started, 'cupy_version': cp.__version__}))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2], float(sys.argv[3]))

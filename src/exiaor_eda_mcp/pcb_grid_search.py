"""Optional CPU A* for PCB clearance grids. The vector geometry gate stays in Python."""
import ctypes
from functools import lru_cache
from pathlib import Path
import sys

import numpy as np


@lru_cache(maxsize=1)
def _load():
    if sys.platform != 'win32':
        return None
    module = Path(__file__).resolve().parent
    path = (module / 'data' if getattr(sys, 'frozen', False)
            else module.parents[1] / 'lab_runtime' / 'benchmarks' / 'cpu') / 'pcb-grid-search.dll'
    try:
        engine = ctypes.CDLL(str(path)).exiaor_eda_mcp_pcb_grid_search
    except (OSError, AttributeError):
        return None
    number, pointer, real = ctypes.c_int, ctypes.c_void_p, ctypes.c_float
    engine.argtypes = [number, number, number, pointer, pointer, pointer, pointer, pointer, number, pointer,
                       number, number, real, pointer, real, pointer, pointer]
    engine.restype = number
    return engine


def search(mask, via_mask, preferred, starts, goals, corners, via_cost, layer_costs, timeout):
    if _load() is None or mask.size > np.iinfo(np.int32).max:
        return None
    starts_i = np.array([np.ravel_multi_index(point, mask.shape) for point in starts], dtype=np.int32)
    goals_i = np.array([np.ravel_multi_index(point, mask.shape) for point in goals], dtype=np.int32)
    start_costs = np.array([item[1] for item in starts.values()], dtype=np.float32)
    return search_indices(mask, via_mask, preferred, starts_i, start_costs, goals_i, corners, via_cost,
                          layer_costs, timeout)


def native_available():
    return _load() is not None


def search_indices(mask, via_mask, preferred, starts_i, start_costs, goals_i, corners, via_cost, layer_costs, timeout):
    engine = _load()
    if engine is None or mask.size > np.iinfo(np.int32).max:
        return None
    layers, height, width = mask.shape
    costs = np.array(layer_costs, dtype=np.float32)
    path = np.empty(mask.size, dtype=np.int32)
    count = ctypes.c_int32()
    size = engine(width, height, layers, mask.ctypes.data, via_mask.ctypes.data,
                  preferred.ctypes.data if preferred is not None else None, starts_i.ctypes.data,
                  start_costs.ctypes.data, starts_i.size, goals_i.ctypes.data, goals_i.size, corners == 45,
                  via_cost, costs.ctypes.data, timeout, path.ctypes.data, ctypes.byref(count))
    if size < -1 or size > mask.size:
        return None
    if size < 1:
        return (), count.value, 'bounded search timeout' if size < 0 else 'no legal grid path'
    coordinates = np.unravel_index(path[:size], mask.shape)
    return list(zip(*(axis.tolist() for axis in coordinates), strict=True)), count.value, 'routed'

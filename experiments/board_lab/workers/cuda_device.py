"""Select a visible CUDA device and report memory actually used by the worker."""
def select_device(cp):
    devices = []
    for index in range(cp.cuda.runtime.getDeviceCount()):
        candidate = cp.cuda.Device(index)
        with candidate:
            free, total = candidate.mem_info
        devices.append((free, -index, total))
    if not devices:
        raise RuntimeError('no visible CUDA device')
    free, negative_index, total = max(devices)
    index = -negative_index
    device = cp.cuda.Device(index)
    device.use()
    name = cp.cuda.runtime.getDeviceProperties(index)['name']
    return {'device': name.decode() if isinstance(name, bytes) else str(name), 'device_index': index,
            'compute_capability': str(device.compute_capability), 'free_before_bytes': free,
            'device_memory_bytes': total, 'allocation_policy': 'on_demand'}

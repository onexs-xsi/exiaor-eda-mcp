"""Local hardware observations. All counters are read-only and optional."""
import asyncio
from collections import deque
import ctypes as ct
from ctypes import wintypes as wt
import math
import os
from pathlib import Path
import shutil
import threading
import time


class MemoryStatus(ct.Structure):
    _fields_ = [('length',wt.DWORD),('load',wt.DWORD)]+[(name,ct.c_ulonglong) for name in
        ('total','available','page_total','page_available','virtual','virtual_available','extended')]


class ProcessMemory(ct.Structure):
    _fields_ = [('size',wt.DWORD),('faults',wt.DWORD)]+[(name,ct.c_size_t) for name in
        ('peak','working','peak_paged','paged','peak_nonpaged','nonpaged','pagefile','peak_pagefile','private')]


class GpuMemory(ct.Structure):
    _fields_ = [(s,ct.c_ulonglong) for s in ('total','free','used')]


class GpuUtil(ct.Structure):
    _fields_ = [('gpu',ct.c_uint),('memory',ct.c_uint)]


class Nvidia:
    def __init__(self):
        self.api = None
        self.device = ct.c_void_p()
        for directory in (Path(os.environ.get('SystemRoot','C:/Windows'))/'System32',
                          Path(os.environ.get('ProgramW6432','C:/Program Files'))/'NVIDIA Corporation'/'NVSMI'):
            try:
                lib = ct.CDLL(str(directory/'nvml.dll'))
                if lib.nvmlInit_v2()==0 and lib.nvmlDeviceGetHandleByIndex_v2(0,ct.byref(self.device))==0:
                    self.api=lib
                    break
            except (OSError, AttributeError):
                continue

    def read(self):
        if not self.api:
            return {}
        def query(name, output, *args):
            fn = getattr(self.api,name,None)
            return output if fn and fn(self.device,*args,ct.byref(output))==0 else None
        result = {}
        use = query('nvmlDeviceGetUtilizationRates',GpuUtil())
        memory = query('nvmlDeviceGetMemoryInfo',GpuMemory())
        temp = query('nvmlDeviceGetTemperature',ct.c_uint(),0)
        power = query('nvmlDeviceGetPowerUsage',ct.c_uint())
        if use is not None: result['gpu_percent']=use.gpu
        if memory is not None: result.update(vram_used=memory.used,vram_total=memory.total)
        if temp is not None: result['gpu_celsius']=temp.value
        if power is not None: result['gpu_watts']=power.value/1000
        return result


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[max(0,math.ceil(len(ordered)*fraction)-1)] if ordered else None


def statistics(samples):
    keys = ('cpu_percent','ram_used','gpu_percent','vram_used','gpu_celsius','gpu_watts',
            'backend_cpu_percent','backend_rss','desktop_cpu_percent','desktop_rss','disk_free',
            'read_bytes_per_s','write_bytes_per_s')
    stats = {}
    for key in keys:
        values = [s[key] for s in samples if s.get(key) is not None]
        if values:
            stats[key] = dict(peak=max(values),p50=percentile(values,.5),p95=percentile(values,.95))
    return {'samples':len(samples),'counters':stats}


class ResourceMonitor:
    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.Lock()
        self.history = deque(maxlen=901)
        self.previous = {}
        self.gpu = None

    def process(self, pid, now, prefix):
        kernel = ct.windll.kernel32
        kernel.OpenProcess.restype = wt.HANDLE
        handle = kernel.OpenProcess(0x1010,False,pid)
        if not handle:
            return {}
        handle = wt.HANDLE(handle)
        result={}
        try:
            mem=ProcessMemory()
            mem.size=ct.sizeof(mem)
            if ct.windll.psapi.GetProcessMemoryInfo(handle,ct.byref(mem),mem.size):
                result[prefix+'_rss']=mem.working
            times=(ct.c_ulonglong*4)()
            if kernel.GetProcessTimes(handle,*(ct.byref(times,i*8) for i in range(4))):
                cpu=(times[2]+times[3])*1e-7
                old=self.previous.get((pid,'cpu'))
                if old and now>old[0]:
                    result[prefix+'_cpu_percent']=round(max(0,cpu-old[1])*100/(now-old[0])/(os.cpu_count() or 1),2)
                self.previous[pid,'cpu']=(now,cpu)
            io=(ct.c_ulonglong*6)()
            if kernel.GetProcessIoCounters(handle,ct.byref(io)):
                old=self.previous.get((pid,'io'))
                if old and now>old[0]:
                    tag='' if prefix=='backend' else prefix+'_'
                    result[tag+'read_bytes_per_s']=round(max(0,io[3]-old[1])/(now-old[0]))
                    result[tag+'write_bytes_per_s']=round(max(0,io[4]-old[2])/(now-old[0]))
                self.previous[pid,'io']=(now,io[3],io[4])
            return result
        finally:
            kernel.CloseHandle(handle)

    def _sample(self, desktop_pid):
        with self.lock:
            now=time.monotonic()
            if self.history and now-self.previous.get('sample',0)<.9:
                return dict(self.history[-1])
            row={'time':time.time(),'backend_pid':os.getpid()}
            try:
                disk=shutil.disk_usage(self.directory)
                row.update(disk_free=disk.free,disk_total=disk.total)
            except OSError:
                pass
            if os.name=='nt':
                kernel=ct.windll.kernel32
                memory=MemoryStatus()
                memory.length=ct.sizeof(memory)
                if kernel.GlobalMemoryStatusEx(ct.byref(memory)):
                    row.update(ram_used=memory.total-memory.available,ram_total=memory.total)
                counters=(ct.c_ulonglong*3)()
                if kernel.GetSystemTimes(*(ct.byref(counters,i*8) for i in range(3))):
                    idle,total=counters[0],counters[1]+counters[2]
                    old=self.previous.get('cpu')
                    if old and total>old[1]:
                        row['cpu_percent']=round(max(0,min(100,100*(1-(idle-old[0])/(total-old[1])))),1)
                    self.previous['cpu']=(idle,total)
                row.update(self.process(os.getpid(),now,'backend'))
                if desktop_pid and desktop_pid!=os.getpid():
                    row.update(self.process(desktop_pid,now,'desktop'))
                if self.gpu is None:
                    self.gpu=Nvidia()
                row.update(self.gpu.read())
            self.previous['sample']=now
            self.history.append(row)
            while self.history and self.history[0]['time']<row['time']-900:
                self.history.popleft()
            return dict(row)

    async def sample(self, desktop_pid=None):
        return await asyncio.to_thread(self._sample,desktop_pid)

    def recent(self):
        with self.lock:
            return [dict(s) for s in self.history]

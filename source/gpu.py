import ctypes as ct
import os
import re
import subprocess
from pathlib import Path
from uuid import UUID


class Description(ct.Structure):
    _fields_ = [("name", ct.c_wchar * 128), ("vendor", ct.c_uint), ("device", ct.c_uint),
                ("subsystem", ct.c_uint), ("revision", ct.c_uint), ("video", ct.c_size_t),
                ("system", ct.c_size_t), ("shared", ct.c_size_t), ("luid", ct.c_uint64),
                ("flags", ct.c_uint)]


def adapters():
    # IDXGIFactory1::EnumAdapters1 and IDXGIAdapter1::GetDesc1 use slots 12 and 10.
    release = ct.WINFUNCTYPE(ct.c_ulong)(2, "Release")
    next_adapter = ct.WINFUNCTYPE(ct.c_long, ct.c_uint, ct.POINTER(ct.c_void_p))(12, "EnumAdapters1")
    describe = ct.WINFUNCTYPE(ct.c_long, ct.POINTER(Description))(10, "GetDesc1")
    iid = UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le
    factory = ct.c_void_p()
    result = {}
    if ct.WinDLL("dxgi").CreateDXGIFactory1(iid, ct.byref(factory)) < 0:
        return result
    try:
        for index in range(64):
            adapter = ct.c_void_p()
            try:
                if next_adapter(factory, index, ct.byref(adapter)) < 0:
                    break
                desc = Description()
                if describe(adapter, ct.byref(desc)) < 0:
                    continue
                if not desc.flags & 2:
                    result[desc.luid] = (desc.name, desc.video)
            except OSError:
                if not adapter:
                    break
            finally:
                if adapter:
                    release(adapter)
    finally:
        release(factory)
    return result


def parse(output):
    counters = {}
    for line in output.splitlines():
        match = re.fullmatch(rb"(?:pid_(\d+)_)?luid_0x([\da-f]+)_0x([\da-f]+)_phys_(\d+) (\d+) (\d+)",
                             line.strip(), re.I)
        if not match:
            continue
        pid, high, low, physical, dedicated, shared = match.groups()
        luid = (int(high, 16) << 32) | int(low, 16)
        key = (luid, int(physical), int(pid) if pid else None)
        counters[key] = (int(dedicated), int(shared))
    return counters


def totals(counters, selected=None):
    result = {}
    for (luid, _, pid), (dedicated, shared) in counters.items():
        if selected is None or selected == luid:
            a, b = result.get(pid, (0, 0))
            result[pid] = a + dedicated, b + shared
    return result


def sample():
    try:
        devices = adapters()
    except OSError:
        devices = {}
    try:
        counters = parse(subprocess.check_output([Path(__file__).with_name("wincheck_scan.exe"), "gpu"],
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=3, stderr=subprocess.DEVNULL))
    except (OSError, ValueError, subprocess.SubprocessError):
        counters = {}
    if not any(pid is None for _, _, pid in counters) or not any(pid for _, _, pid in counters):
        for key, value in cim_sample().items():
            counters.setdefault(key, value)
    for luid, _, _ in counters:
        devices.setdefault(luid, (f"기타 어댑터 · {luid:08X}", None))
    return devices, counters


def cim_sample():
    script = r"""
    foreach ($kind in 'Adapter','Process') {
        try {
            Get-CimInstance ("Win32_PerfFormattedData_GPUPerformanceCounters_GPU" + $kind + "Memory") -ErrorAction Stop |
                ForEach-Object { "$($_.Name) $($_.DedicatedUsage) $($_.SharedUsage)" }
        } catch { continue }
    }
    """
    powershell = Path(os.environ["SystemRoot"]) / r"System32\WindowsPowerShell\v1.0\powershell.exe"
    try:
        output = subprocess.check_output([powershell, "-NoProfile", "-NonInteractive", "-Command", script],
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=8, stderr=subprocess.DEVNULL)
        return parse(output)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}

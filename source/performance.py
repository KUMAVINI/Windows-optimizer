"""Session-only CPU scheduling and comparable system samples."""
import os
import time
from statistics import mean
import psutil

NORMAL = psutil.NORMAL_PRIORITY_CLASS
LOW = psutil.BELOW_NORMAL_PRIORITY_CLASS


class Focus:
    def __init__(self):
        self.changed = {}

    def lower(self, paths, processes):
        user = psutil.Process().username()
        for proc in processes:
            try:
                if (proc.pid != os.getpid() and (path := proc.exe()) in paths and proc.is_running()
                        and proc.username() == user and proc.nice() == NORMAL):
                    proc.nice(LOW)
                    self.changed[proc] = path
            except (OSError, psutil.Error):
                continue

    def restore(self, keep=()):
        for proc, path in list(self.changed.items()):
            try:
                if not proc.is_running():
                    del self.changed[proc]
                    continue
                if path in keep:
                    continue
                if proc.nice() == LOW:
                    proc.nice(NORMAL)
            except psutil.NoSuchProcess:
                pass
            except (OSError, psutil.Error):
                continue
            del self.changed[proc]


def sample():
    disk = psutil.disk_io_counters()
    started = time.monotonic()
    cpu, ram, count = [], [], []
    for _ in range(10):
        cpu.append(psutil.cpu_percent(interval=.5))
        vm = psutil.virtual_memory()
        ram.append((vm.total - vm.available) / 2**30)
        count.append(len(psutil.pids()))
    end = psutil.disk_io_counters()
    elapsed = time.monotonic() - started
    rate = None
    if disk and end:
        delta = end.read_bytes + end.write_bytes - disk.read_bytes - disk.write_bytes
        if delta >= 0:
            rate = delta / elapsed / 2**20
    return dict(date=time.strftime("%Y-%m-%d %H:%M"), cpu=mean(cpu), ram=mean(ram),
                count=mean(count), disk=rate, uptime=(time.time()-psutil.boot_time())/60)


def describe(data):
    disk = "측정 불가" if data["disk"] is None else f'{data["disk"]:.2f} MiB/s'
    return (f'{data["date"]}  ·  부팅 후 {data["uptime"]:.0f}분\n'
            f'CPU {data["cpu"]:.1f}%  ·  사용 RAM {data["ram"]:.2f} GiB  ·  '
            f'프로세스 {data["count"]:.0f}개  ·  디스크 읽기+쓰기 {disk}')

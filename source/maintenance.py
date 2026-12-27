import os
import stat
import subprocess
import ctypes as ct
import msvcrt
import time
import winreg as reg
from pathlib import Path

LOCAL = Path(os.environ["LOCALAPPDATA"])
TEMP = LOCAL / "Temp"
DUMPS = LOCAL / "CrashDumps"
ROOTS = {TEMP: {".tmp", ".log", ".dmp"}, DUMPS: {".dmp"}}
WEEK = 7 * 86400
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
BACKUP = r"Software\WinCheck\PausedStartup"


def entries(key):
    try:
        handle = reg.OpenKey(reg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        return {}
    with handle:
        values = [reg.EnumValue(handle, i) for i in range(reg.QueryInfoKey(handle)[1])]
        return {name: (cmd, kind) for name, cmd, kind in values
                if name and cmd and kind in (reg.REG_SZ, reg.REG_EXPAND_SZ)}


def move_entry(name, expected, restore):
    source, target = (BACKUP, RUN) if restore else (RUN, BACKUP)
    access = reg.KEY_QUERY_VALUE | reg.KEY_SET_VALUE
    with reg.OpenKey(reg.HKEY_CURRENT_USER, source, 0, access) as src:
        with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, target, 0, access) as dst:
            if reg.QueryValueEx(src, name) != expected:
                raise ValueError("등록 내용이 변경되었습니다. 새로고침하세요.")
            try:
                existing = reg.QueryValueEx(dst, name)
            except FileNotFoundError:
                reg.SetValueEx(dst, name, 0, expected[1], expected[0])
            else:
                if existing != expected:
                    raise ValueError("같은 이름의 다른 항목이 있어 덮어쓰지 않았습니다.")
            if reg.QueryValueEx(src, name) != expected or reg.QueryValueEx(dst, name) != expected:
                raise ValueError("등록 내용이 변경되어 원본을 유지했습니다.")
            reg.DeleteValue(src, name)


def linked(info):
    return info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT


def candidate(path, root):
    if path.suffix.lower() not in ROOTS[root]:
        return
    info = path.lstat()
    if (stat.S_ISREG(info.st_mode) and not linked(info) and info.st_nlink == 1
            and info.st_size and max(info.st_mtime, info.st_birthtime) < time.time() - WEEK):
        return fingerprint(info)


def fingerprint(info):
    return info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev, info.st_birthtime_ns


def delete_checked(path, stamp):
    # Keep an exclusive handle from identity verification through FileDispositionInfo.
    kernel = ct.windll.kernel32
    kernel.CreateFileW.restype = ct.c_void_p
    handle = kernel.CreateFileW(str(path), 0x10000 | 0x80, 0, None, 3, 0x00200000, None)
    if handle == ct.c_void_p(-1).value:
        return False
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except OSError:
        kernel.CloseHandle(ct.c_void_p(handle))
        raise
    try:
        info = os.fstat(fd)
        if not info.st_ino or info.st_nlink != 1 or linked(info) or fingerprint(info) != stamp:
            return False
        delete = ct.c_ubyte(1)
        return bool(kernel.SetFileInformationByHandle(ct.c_void_p(handle), 4, ct.byref(delete), 1))
    finally:
        os.close(fd)


SCANNER = Path(__file__).with_name("wincheck_scan.exe")


def native_scan(root, mode, cancelled=None):
    with subprocess.Popen([SCANNER, mode, root], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) as child:
        try:
            while True:
                try:
                    data, _ = child.communicate(timeout=0.25 if cancelled else 12)
                    break
                except subprocess.TimeoutExpired:
                    if not cancelled:
                        raise
                    if cancelled():
                        raise InterruptedError("분석을 중지했습니다.")
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
        if child.returncode:
            raise OSError("드라이브 또는 폴더를 읽을 수 없습니다.")
    lines = data.decode("utf8").rstrip("\n").split("\n")
    status, skipped = lines.pop().split("\t")
    if status != "S":
        raise ValueError("검사 결과가 불완전합니다.")
    return lines, int(skipped)


def disk_space(root, cancelled=None):
    lines, skipped = native_scan(root, "space", cancelled)
    rows = []
    for line in lines:
        kind, n, count, name = line.split("\t", 3)
        if kind != "D":
            raise ValueError("폴더 검사 결과를 읽을 수 없습니다.")
        rows.append((name, int(n), int(count)))
    return rows, skipped


def scan(native=True):
    results = []
    skipped = 0
    for root in ROOTS:
        if not root.exists():
            continue
        if native and root == TEMP:
            try:
                lines, errors = native_scan(root, "temp")
            except (subprocess.SubprocessError, OSError, ValueError):
                pass
            else:
                skipped += errors
                for line in lines:
                    path = Path(line[2:])
                    if not line.startswith("F\t") or not path.is_relative_to(root) or ".." in path.parts:
                        continue
                    try:
                        if stamp := candidate(path, root):
                            results.append((root, path, stamp))
                    except OSError:
                        skipped += 1
                continue
        pending = [root]
        while pending:
            folder = pending.pop()
            try:
                if linked(folder.lstat()):
                    continue
                with os.scandir(folder) as items:
                    for item in items:
                        try:
                            path = Path(item.path)
                            if item.is_dir(follow_symlinks=False):
                                if root == TEMP:
                                    pending.append(path)
                            elif stamp := candidate(path, root):
                                results.append((root, path, stamp))
                        except OSError:
                            skipped += 1
            except OSError:
                skipped += 1
    return sorted(results, key=lambda r: -r[2][0]), skipped


def clean(rows):
    count = size = 0
    for root, path, stamp in rows:
        try:
            if root not in ROOTS or not path.is_relative_to(root) or ".." in path.parts:
                continue
            if root == DUMPS and path.parent != root:
                continue
            if any(linked(p.lstat()) for p in path.parents if p.is_relative_to(root)):
                continue
            if not stamp or candidate(path, root) != stamp:
                continue
            if delete_checked(path, stamp):
                count += 1
                size += stamp[0]
        except OSError:
            continue
    return count, size

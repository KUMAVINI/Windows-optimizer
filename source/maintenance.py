import os
import sys
import stat
import uuid
from contextlib import ExitStack, contextmanager
import subprocess
import ctypes as ct
from ctypes import wintypes as wt
import msvcrt
import time
import winreg as reg
from pathlib import Path
from typing import NamedTuple
from PySide6.QtCore import QFile

LOCAL = Path(os.environ["LOCALAPPDATA"])
SHARED = Path(os.environ["ProgramData"])
WINDOWS = Path(os.environ["SystemRoot"])
TEMP = LOCAL / "Temp"
ADMIN = bool(ct.windll.shell32.IsUserAnAdmin())
WEEK = 7 * 86400
BROWSERS = {"Chrome": "Google/Chrome", "Edge": "Microsoft/Edge", "웨일": "Naver/Naver Whale",
            "Brave": "BraveSoftware/Brave-Browser"}
# A file opened from a mail or a ZIP is edited in the temp folder. It may be the only copy.
DOCUMENTS = set(".doc .docx .rtf .xls .xlsx .xlsm .ppt .pptx .hwp .hwpx .pdf .odt .ods .odp .psd .ai".split())

USER, MACHINE = reg.HKEY_CURRENT_USER, reg.HKEY_LOCAL_MACHINE
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN32 = r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
STORE = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel"
FOLDERS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
START_MENU = r"Microsoft\Windows\Start Menu\Programs\Startup"
BACKUP = r"Software\WinCheck\PausedStartup"


def can_elevate():
    """Whether this very user can act as an administrator. Another account would show its own files."""
    kernel, security = ct.windll.kernel32, ct.windll.advapi32
    kernel.GetCurrentProcess.restype = ct.c_void_p
    token, kind = ct.c_void_p(), wt.DWORD()
    if not security.OpenProcessToken(ct.c_void_p(kernel.GetCurrentProcess()), 8, ct.byref(token)):
        return False
    security.GetTokenInformation(token, 18, ct.byref(kind), 4, ct.byref(wt.DWORD()))
    kernel.CloseHandle(token)
    return kind.value == 3


def values(hive, key):
    try:
        with reg.OpenKey(hive, key) as handle:
            return [reg.EnumValue(handle, i) for i in range(reg.QueryInfoKey(handle)[1])]
    except FileNotFoundError:
        return []


def subkeys(hive, key):
    try:
        with reg.OpenKey(hive, key) as handle:
            return [reg.EnumKey(handle, i) for i in range(reg.QueryInfoKey(handle)[0])]
    except FileNotFoundError:
        return []


def entries(key, hive=USER):
    return {name: (cmd, kind) for name, cmd, kind in values(hive, key)
            if name and cmd and kind in (reg.REG_SZ, reg.REG_EXPAND_SZ)}


class StartApp(NamedTuple):
    name: str
    source: str         # run, folder, store, or paused by an earlier version of WinCheck
    hive: int
    key: str            # where the app is registered
    approval: str       # where Windows keeps the switch that Task Manager shows
    value: str
    data: tuple
    on: bool


def approvals(hive, name):
    return {value.casefold(): not data[0] & 1 for value, data, kind in values(hive, APPROVED + "\\" + name)
            if kind == reg.REG_BINARY and data}


def store_name(full):
    package = full.split("_")[0]
    text = entries(STORE + r"\Repository\Packages" + "\\" + full).get("DisplayName", ("",))[0]
    if text.startswith("ms-resource:"):
        if not text.startswith("ms-resource://"):
            text = f"ms-resource://{package}/Resources/{text[12:]}"
        text = f"@{{{full}?{text}}}"
    if text.startswith("@"):
        name = ct.create_unicode_buffer(256)
        text = name.value if ct.windll.shlwapi.SHLoadIndirectString(text, name, 256, None) == 0 else ""
    return text or package.split(".")[-1]


def store_apps():
    packages = {}
    for full in subkeys(USER, STORE + r"\Repository\Packages"):
        parts = full.split("_")
        packages[f"{parts[0]}_{parts[-1]}"] = full
    found = []
    for family in subkeys(USER, STORE + r"\SystemAppData"):
        for task in subkeys(USER, rf"{STORE}\SystemAppData\{family}"):
            key = rf"{STORE}\SystemAppData\{family}\{task}"
            state = next((data for name, data, _ in values(USER, key) if name == "State"), None)
            if family in packages and state in (0, 1, 2):
                found.append(StartApp(store_name(packages[family]), "store", USER, key, "", "State", (), state == 2))
    return found


def start_apps():
    apps = []
    for hive, key, approval in ((USER, RUN, "Run"), (MACHINE, RUN, "Run"), (MACHINE, RUN32, "Run32")):
        on = approvals(hive, approval)
        apps += [StartApp(name, "run", hive, key, approval, name, data, on.get(name.casefold(), True))
                 for name, data in entries(key, hive).items()]
    for hive, base in ((USER, os.environ["APPDATA"]), (MACHINE, SHARED)):
        on = approvals(hive, "StartupFolder")
        folder = Path(base) / START_MENU
        apps += [StartApp(path.stem, "folder", hive, str(folder), "StartupFolder", path.name, (),
                          on.get(path.name.casefold(), True))
                 for path in (folder.iterdir() if folder.is_dir() else ())
                 if path.is_file() and path.name.lower() != "desktop.ini"]
    current = {app.value.casefold() for app in apps if app.hive == USER}
    apps += [StartApp(name, "paused", USER, BACKUP, "Run", name, data, False)
             for name, data in entries(BACKUP).items() if name.casefold() not in current]
    return sorted(apps + store_apps(), key=lambda app: (not app.on, app.name.casefold()))


def restore_entry(name, expected):
    # Earlier versions took entries out of the Run key and kept them in BACKUP.
    access = reg.KEY_QUERY_VALUE | reg.KEY_SET_VALUE
    with reg.OpenKey(USER, BACKUP, 0, access) as src, reg.CreateKeyEx(USER, RUN, 0, access) as dst:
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


def set_start_app(app, on):
    """Use the switch that Windows has for this, so that Task Manager and Settings show the same."""
    if app.source == "folder":
        registered = Path(app.key, app.value).is_file()
    else:
        registered = app.source == "store" or entries(app.key, app.hive).get(app.value) == app.data
    if not registered:
        raise ValueError("등록 내용이 변경되었습니다. 새로고침하세요.")
    try:
        if app.source == "store":
            with reg.OpenKey(app.hive, app.key, 0, reg.KEY_SET_VALUE) as key:
                reg.SetValueEx(key, "State", 0, reg.REG_DWORD, 2 if on else 1)
            return
        if app.source == "paused" and on:
            restore_entry(app.value, app.data)
        since = (time.time_ns() // 100 + 116444736000000000).to_bytes(8, "little")
        with reg.CreateKeyEx(app.hive, APPROVED + "\\" + app.approval, 0, reg.KEY_SET_VALUE) as key:
            reg.SetValueEx(key, app.value, 0, reg.REG_BINARY, b"\2" + bytes(11) if on else b"\3\0\0\0" + since)
    except PermissionError:
        raise ValueError("모든 사용자에게 적용되는 앱이라 관리자 권한이 필요합니다.") from None


class Place(NamedTuple):
    kind: str           # temp, cache or report
    label: str
    root: Path          # only what lies directly in this folder is offered
    names: tuple = ()   # and only these names, if there are any
    age: int = WEEK


def places():
    reports = "Microsoft/Windows/WER/ReportArchive", "Microsoft/Windows/WER/ReportQueue"
    found = [Place("temp", "사용자 임시 폴더", TEMP), Place("report", "앱 오류 덤프", LOCAL / "CrashDumps")]
    found += [Place("report", "앱 오류 보고서", LOCAL / name) for name in reports]
    for name, folder in BROWSERS.items():
        for profile in sorted((LOCAL / folder / "User Data").glob("*/Preferences")):
            found.append(Place("cache", f"{name} · {profile.parent.name}", profile.parent,
                               ("Cache", "Code Cache", "GPUCache"), 0))
    for cache in sorted((LOCAL / "Mozilla/Firefox/Profiles").glob("*/cache2")):
        found.append(Place("cache", "Firefox", cache.parent, ("cache2",), 0))
    if ADMIN:
        found += [Place("temp", "Windows 임시 폴더", WINDOWS / "Temp"),
                  Place("report", "Windows 오류 덤프", WINDOWS / "LiveKernelReports"),
                  Place("report", "Windows 오류 덤프", WINDOWS / "Minidump"),
                  Place("report", "Windows 오류 덤프", WINDOWS, ("MEMORY.DMP",))]
        found += [Place("report", "Windows 오류 보고서", SHARED / name) for name in reports]
    return found


def linked(info):
    return info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT


def raw(path):
    # On most PCs, paths of more than 260 characters only work with this prefix.
    return str(path) if str(path).startswith("\\\\?\\") else "\\\\?\\" + str(path)


def open_handle(path, access, share, flags):
    kernel = ct.windll.kernel32
    kernel.CreateFileW.restype = ct.c_void_p
    handle = kernel.CreateFileW(raw(path), access, share, None, 3, flags, None)
    return None if handle == ct.c_void_p(-1).value else handle


def fingerprint(info):
    return info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev, info.st_birthtime_ns


def candidate(path, place):
    """What identifies a file, or a whole folder, in which nothing has changed for long enough."""
    keep = DOCUMENTS if place.kind == "temp" else ()
    limit = (time.time() - place.age) * 1e9 if place.age else float("inf")
    info = path.lstat()
    newest = max(info.st_mtime_ns, info.st_birthtime_ns)
    if linked(info) or newest >= limit or path.suffix.lower() in keep:
        return
    if not stat.S_ISDIR(info.st_mode):
        return fingerprint(info) if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size else None
    size = files = 0
    pending = [raw(path)]
    while pending:
        with os.scandir(pending.pop()) as items:
            for item in items:
                inside = item.stat(follow_symlinks=False)
                newest = max(newest, inside.st_mtime_ns, inside.st_birthtime_ns)
                if linked(inside) or newest >= limit or os.path.splitext(item.name)[1].lower() in keep:
                    return
                if stat.S_ISDIR(inside.st_mode):
                    pending.append(item.path)
                else:
                    size += inside.st_size
                    files += 1
    return (size, newest, info.st_ino, info.st_dev, info.st_birthtime_ns, files) if size else None


def scan():
    rows, skipped = [], 0
    for place in places():
        try:
            if linked(place.root.lstat()):
                continue
            names = place.names or os.listdir(place.root)
        except FileNotFoundError:
            continue
        except OSError:
            skipped += 1
            continue
        for name in names:
            path = place.root / name
            if path == TEMP / "Low":    # belongs to Windows
                continue
            try:
                if stamp := candidate(path, place):
                    rows.append((place, path, stamp))
            except FileNotFoundError:
                continue
            except OSError:
                skipped += 1
    return sorted(rows, key=lambda row: -row[2][0]), skipped


def delete_checked(path, stamp):
    # Keep an exclusive handle from identity verification through FileDispositionInfo.
    handle = open_handle(path, 0x10000 | 0x80, 0, 0x00200000)
    if handle is None:
        return False
    kernel = ct.windll.kernel32
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except OSError:
        kernel.CloseHandle(ct.c_void_p(handle))
        raise
    try:
        info = os.fstat(fd)
        if not info.st_ino or info.st_nlink != 1 or linked(info) or fingerprint(info) != stamp:
            return False
        # The first way also deletes read-only files, but not every file system knows it.
        return any(kernel.SetFileInformationByHandle(ct.c_void_p(handle), kind, ct.byref(wt.DWORD(flags)), length)
                   for kind, flags, length in ((21, 0x11, 4), (4, 1, 1)))
    finally:
        os.close(fd)


def in_use(path):
    # What a program has open or has loaded cannot be opened for writing. Read-only files never can,
    # and Windows might download files that are only in the cloud.
    special = stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_OFFLINE | 0x400000
    pending = [raw(path)]
    while pending:
        with os.scandir(pending.pop()) as items:
            for item in items:
                info = item.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(item.path)
                    continue
                access = 0x10000 if info.st_file_attributes & special else 0x40000000
                handle = open_handle(item.path, access, 0, 0x00200000)
                if handle is None:
                    return True
                ct.windll.kernel32.CloseHandle(ct.c_void_p(handle))
    return False


def delete_unused(path):
    """Delete a folder completely or, if a program still uses it, not at all."""
    if in_use(path):
        return False
    # Windows refuses the new name while a program has something open in the folder or works in it.
    aside = path.with_name(f"{path.name[:200]}.{uuid.uuid4().hex[:8]}")
    os.rename(path, aside)
    _erase_folder(aside)
    return True


def clean(rows):
    count = size = 0
    known = places()
    for place, path, stamp in rows:
        try:
            if (place not in known or path.parent != place.root or (place.names and path.name not in place.names)
                    or linked(place.root.lstat()) or candidate(path, place) != stamp):
                continue
            if delete_checked(path, stamp) if len(stamp) == 5 else delete_unused(path):
                count += 1
                size += stamp[0]
        except (OSError, ValueError):
            continue
    return count, size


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


FILE_SUMMARY = "현재 폴더의 파일"
PROTECTED = {"windows", "windows.old", "program files", "program files (x86)", "programdata",
             "$recycle.bin", "system volume information", "recovery", "boot", "efi", "windowsapps"}


def folder_path(root, name):
    if (name == FILE_SUMMARY or not name or name in (".", "..") or Path(name).name != name
            or os.path.isreserved(name) or "\ufffd" in name):
        return None
    return root / name


def personal_folders():
    # Desktop, Documents, Downloads and so on, wherever they have been moved to.
    return [Path(os.path.expandvars(folder)) for folder, _ in entries(FOLDERS).values()]


def folder_stamp(path):
    if (not path.is_absolute() or len(path.drive) != 2 or path == path.parent
            or any(part == ".." or os.path.isreserved(part) for part in path.parts[1:])):
        raise ValueError("로컬 드라이브 안의 일반 폴더만 삭제할 수 있습니다.")
    if (path.parts[1].lower() in PROTECTED
            or (path.parts[1].lower() == "users" and len(path.parts) <= 3)
            or any(p.is_relative_to(path) for p in (Path.home(), LOCAL, Path(sys.executable), Path(__file__),
                                                    *personal_folders()))
            or path == TEMP
            or any(path == Path(os.environ[k]) for k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial",
                                                         "APPDATA", "PUBLIC", "SystemRoot") if os.environ.get(k))):
        raise ValueError("Windows, 사용자 또는 WinCheck 보호 폴더입니다.")
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or not info.st_ino or linked(info)
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_SYSTEM):
        raise ValueError("시스템 폴더와 연결된 폴더는 삭제할 수 없습니다.")
    return fingerprint(info)


def folder_report(root, cancelled):
    rows, skipped = disk_space(root, cancelled)
    stamps = {}
    for name, _, _ in rows:
        if cancelled():
            raise InterruptedError()
        if path := folder_path(root, name):
            try:
                stamps[name] = folder_stamp(path)
            except ValueError as exc:
                stamps[name] = str(exc)
            except OSError:
                stamps[name] = "폴더를 확인할 수 없습니다. 새로고침하세요."
    return rows, skipped, stamps


@contextmanager
def pinned_directory(path):
    # Deny rename while traversing. Open the directory itself even if it became a junction.
    handle = open_handle(path, 0x80, 3, 0x02200000)
    if handle is None:
        raise ct.WinError()
    try:
        info = os.lstat(raw(path))
        if linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("연결된 경로는 삭제할 수 없습니다.")
        yield
    finally:
        ct.windll.kernel32.CloseHandle(ct.c_void_p(handle))


def _remove(call, path, info):
    # Git marks its files as read-only, and Windows does not delete those.
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
        os.chmod(path, stat.S_IWRITE)
    call(path)


def _erase_folder(path, expected=None):
    with pinned_directory(path):
        if expected and folder_stamp(path) != expected:
            raise ValueError("선택한 폴더가 바뀌었습니다. 새로고침하세요.")
        with os.scandir(raw(path)) as items:
            for item in items:
                info = item.stat(follow_symlinks=False)
                if linked(info):
                    raise ValueError("연결된 항목이 있어 삭제를 중단했습니다.")
                if stat.S_ISDIR(info.st_mode):
                    _erase_folder(item.path)
                else:
                    _remove(os.unlink, item.path, info)
    _remove(os.rmdir, raw(path), os.lstat(raw(path)))


def remove_folder(path, stamp, size, count, *, permanent):
    changed = "분석 후 폴더가 변경되었습니다. 새로고침한 뒤 다시 확인하세요."
    if not stamp or folder_stamp(path) != stamp:
        raise ValueError(changed)
    with ExitStack() as locks:
        for parent in reversed(path.parents[:-1]):
            locks.enter_context(pinned_directory(parent))
        if path.resolve(strict=True) != path or ct.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
            raise ValueError("원본 로컬 폴더에서만 삭제할 수 있습니다.")
        rows, skipped = disk_space(path, lambda: False)
        if skipped:
            raise ValueError("연결된 항목이나 읽을 수 없는 항목이 있습니다. 폴더 안을 먼저 확인하세요.")
        if (sum(n for _, n, _ in rows) != size or sum(c for _, _, c in rows) != count
                or folder_stamp(path) != stamp):
            raise ValueError(changed)
        if not permanent:
            return QFile.supportsMoveToTrash() and QFile(str(path)).moveToTrash()
        if in_use(path):
            raise ValueError("다른 앱이 쓰고 있거나 권한이 없는 파일이 있어 아무것도 지우지 않았습니다.\n"
                             "그 앱을 닫고 다시 시도하세요.")
        try:
            _erase_folder(path, stamp)
        except (OSError, ValueError) as exc:
            raise OSError(f"삭제를 중단했습니다. 일부 항목은 이미 삭제되었을 수 있습니다.\n{exc}") from exc
        return True

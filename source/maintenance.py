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
            "Brave": "BraveSoftware/Brave-Browser", "Vivaldi": "Vivaldi"}
# What tools for programmers have downloaded. They fetch it again when they need it.
TOOLS = {"pip": ("pip", "cache"), "npm": ("npm-cache", "_cacache"), "uv": ("uv", "cache")}
# Compiled for one version of the graphics driver. The next version makes its own and leaves these behind.
SHADERS = {"NVIDIA": "NVIDIA/DXCache NVIDIA/GLCache NVIDIA/PerDriverVersion/DXCache",
           "Advanced Micro Devices": "AMD/DxCache AMD/DxcCache AMD/GLCache AMD/VkCache",
           "Intel": "Intel/ShaderCache"}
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
ADAPTERS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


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
    before: float = float("inf")    # only what has not changed since then, in the units of st_mtime_ns


def old_shaders():
    """Shader caches from before the current graphics driver was released, so that it cannot have made them."""
    released = {}
    for adapter in subkeys(MACHINE, ADAPTERS):
        if adapter.isdigit():
            driver = {name: data for name, data, _ in values(MACHINE, ADAPTERS + "\\" + adapter)}
            maker = next((name for name in SHADERS if driver.get("ProviderName", "").startswith(name)), None)
            if maker and driver.get("DriverDateData"):
                since = (int.from_bytes(driver["DriverDateData"], "little") - 116444736000000000) * 100
                released[maker] = min(since, released.get(maker, since))
    return [Place("temp", "이전 그래픽 드라이버의 캐시", base / folder, before=since)
            for maker, since in released.items() for folder in SHADERS[maker].split()
            for base in (LOCAL, LOCAL.with_name("LocalLow"))]


def web_apps():
    """Apps that are a browser inside, such as Discord or Steam, and the folder of each that is like a browser profile."""
    found = [(path.name, path) for path in Path(os.environ["APPDATA"]).glob("*")]
    for folders in "*", "Packages/MSTeams_*/LocalCache/Microsoft/MSTeams":
        found += [(path.parents[1].name, path) for path in LOCAL.glob(folders + "/EBWebView/*")]
    found.append(("Steam", LOCAL / "Steam/htmlcache/Default"))
    return [(name[:1].upper() + name[1:], path) for name, path in found
            if (path / "Cache/Cache_Data/index").is_file() and (path / "Local Storage").is_dir()]


def places():
    reports = "Microsoft/Windows/WER/ReportArchive", "Microsoft/Windows/WER/ReportQueue"
    found = [Place("temp", "사용자 임시 폴더", TEMP), Place("report", "앱 오류 덤프", LOCAL / "CrashDumps")]
    found += [Place("report", "앱 오류 보고서", LOCAL / name) for name in reports] + old_shaders()
    for name, folder in BROWSERS.items():
        for profile in sorted((LOCAL / folder / "User Data").glob("*/Preferences")):
            found.append(Place("cache", f"{name} · {profile.parent.name}", profile.parent,
                               ("Cache", "Code Cache", "GPUCache"), 0))
    for cache in sorted((LOCAL / "Mozilla/Firefox/Profiles").glob("*/cache2")):
        found.append(Place("cache", "Firefox", cache.parent, ("cache2",), 0))
    for name, profile in web_apps():
        found += [Place("cache", name, profile / "Cache", ("Cache_Data",), 0),      # an app may keep its own files next to it
                  Place("cache", name, profile, ("Code Cache", "GPUCache"), 0)]
    found += [Place("cache", name, LOCAL / folder, (cache,), 0) for name, (folder, cache) in TOOLS.items()]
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
    limit = min((time.time() - place.age) * 1e9 if place.age else float("inf"), place.before)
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


def clean(rows, progress=lambda done: None):
    count = size = 0
    known = places()
    for done, (place, path, stamp) in enumerate(rows):
        progress(done)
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
LARGE = 1 << 20     # smaller files and folders are only counted
PROTECTED = {"windows", "windows.old", "program files", "program files (x86)", "programdata",
             "$recycle.bin", "system volume information", "recovery", "boot", "efi", "windowsapps",
             "pagefile.sys", "swapfile.sys", "hiberfil.sys"}


class Item:
    """A folder or a large file, as the analysis found it. A file has no list of children."""
    __slots__ = "name", "size", "files", "changed", "parent", "children"

    def __init__(self, name, size, files=1, changed=0, children=None):
        self.name, self.size, self.files, self.changed = name, size, files, changed
        self.parent, self.children = None, children

    @property
    def path(self):
        return self.parent.path / self.name if self.parent else Path(self.name)

    def above(self):
        """The folders that it is in, the nearest one first."""
        item = self
        while item := item.parent:
            yield item

    def count(self, size, files):
        for item in (self, *self.above()):
            item.size += size
            item.files += files

    def add(self, item):
        item.parent = self
        self.children.append(item)

    def drop(self):
        """Take it out after it was deleted."""
        self.parent.count(-self.size, -self.files)
        self.parent.children.remove(self)

    def update(self, now):
        """Take over what a later analysis found."""
        self.count(now.size - self.size, now.files - self.files)
        self.changed = now.changed
        if now.children is not None:
            self.children = []
            for item in now.children:
                self.add(item)

    def find(self, path):
        """What the list has at this path, or nothing."""
        item = self if path.is_relative_to(self.path) else None
        for name in path.relative_to(self.path).parts if item else ():
            item = item and next((child for child in item.children or () if child.name == name), None)
        return item

    def large_files(self):
        pending = [self]
        while pending:
            for item in pending.pop().children:
                if item.children is None:
                    yield item
                else:
                    pending.append(item)


def analyze(root, cancelled=lambda: False, progress=lambda files, size: None, limit=LARGE):
    """What is below a folder, down to the last large file, and how many entries could not be read."""
    levels, skipped = [], None
    with subprocess.Popen([SCANNER, "tree", root, str(limit)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) as child:
        try:
            for line in child.stdout:
                kind, *fields = line.decode("utf8").rstrip("\n").split("\t", 5)
                if kind == "P":
                    if cancelled():
                        raise InterruptedError("분석을 중지했습니다.")
                    progress(int(fields[0]), int(fields[1]))
                elif kind == "S":
                    skipped = int(fields[0])
                else:
                    depth, size, files, changed = map(int, fields[:4])
                    item = Item(fields[4], size, files, changed, [] if kind == "D" else None)
                    if depth:
                        del levels[depth:]
                        levels[-1].add(item)
                    if kind == "D":
                        levels.append(item)
        finally:
            if child.poll() is None:
                child.kill()
    if skipped is None:
        raise OSError("드라이브 또는 폴더를 읽을 수 없습니다.")
    levels[0].name = str(root)
    return levels[0], skipped


def personal_folders():
    # Desktop, Documents, Downloads and so on, wherever they have been moved to.
    return [Path(os.path.expandvars(folder)) for folder, _ in entries(FOLDERS).values()]


def guard(path, personal=None):
    """Refuse what must not be deleted because of where it is. Does not read the disk."""
    if (not path.is_absolute() or len(path.drive) != 2 or path == path.parent or "\ufffd" in str(path)
            or any(part == ".." or os.path.isreserved(part) for part in path.parts[1:])):
        raise ValueError("로컬 드라이브 안의 일반 파일과 폴더만 삭제할 수 있습니다.")
    if (path.parts[1].lower() in PROTECTED
            or (path.parts[1].lower() == "users" and len(path.parts) <= 3)
            or any(p.is_relative_to(path) for p in (Path.home(), LOCAL, Path(sys.executable), Path(__file__),
                                                    *(personal or personal_folders())))
            or path == TEMP
            or any(path == Path(os.environ[k]) for k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial",
                                                         "APPDATA", "PUBLIC", "SystemRoot") if os.environ.get(k))):
        raise ValueError("Windows나 앱, 개인 폴더에 필요해서 여기서는 지울 수 없습니다.")


def identify(path):
    """What stays the same about a file or folder while its contents change. Refuses what must not be deleted."""
    guard(path)
    info = os.lstat(raw(path))
    if (not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)) or not info.st_ino or linked(info)
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_SYSTEM):
        raise ValueError("Windows가 쓰는 항목이나 다른 곳에 연결된 항목은 지울 수 없습니다.")
    return info.st_ino, info.st_dev, info.st_birthtime_ns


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
        if expected and identify(path) != expected:
            raise ValueError("선택한 폴더가 바뀌었습니다. 다시 분석하세요.")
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


class Changed(ValueError):
    """Something was written to a folder after the analysis. Holds what is in it now."""
    def __init__(self, now):
        super().__init__("분석한 뒤에 내용이 바뀌어 지우지 않았습니다. 새 용량을 확인하고 다시 누르세요.")
        self.now = now


def remove(path, known, size, files, *, permanent):
    """Delete a file or folder of which this was shown. False if Windows cannot move it to the recycle bin."""
    gone = "분석한 뒤에 다른 항목으로 바뀌었습니다. 다시 분석하세요."
    if not known or identify(path) != known:
        raise ValueError(gone)
    with ExitStack() as locks:
        for parent in reversed(path.parents[:-1]):
            locks.enter_context(pinned_directory(parent))
        if path.resolve(strict=True) != path or ct.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
            raise ValueError("원본 로컬 폴더에서만 삭제할 수 있습니다.")
        info = os.lstat(raw(path))
        if folder := stat.S_ISDIR(info.st_mode):
            now, skipped = analyze(path)
            if skipped:
                raise ValueError("연결된 항목이나 읽을 수 없는 항목이 있습니다. 폴더 안을 먼저 확인하세요.")
        else:
            now = Item(path.name, info.st_size, 1, info.st_mtime_ns // 100 + 116444736000000000)
        if permanent and (now.size, now.files) != (size, files):
            raise Changed(now)
        if identify(path) != known:
            raise ValueError(gone)
        if not permanent:
            return QFile.supportsMoveToTrash() and QFile(str(path)).moveToTrash()
        if in_use(path) if folder else not delete_checked(path, fingerprint(info)):
            raise ValueError("다른 앱이 쓰고 있거나 권한이 없어 아무것도 지우지 않았습니다. 그 앱을 닫고 다시 시도하세요.")
        if folder:
            try:
                _erase_folder(path, known)
            except (OSError, ValueError) as exc:
                raise OSError(f"삭제를 중단했습니다. 일부 항목은 이미 삭제되었을 수 있습니다. {exc}") from exc
        return True

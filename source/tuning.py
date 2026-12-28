"""Windows settings that WinCheck can change, and checks that only read.

A change first stores the values it replaces, so that it can be undone exactly.
"""
import ctypes as ct
import itertools
import json
import os
import re
import struct
import subprocess
import sys
import time
import winreg as reg
from typing import NamedTuple
from uuid import UUID
import psutil
from maintenance import MACHINE, USER, WINDOWS, values

SAVED = r"Software\WinCheck\Original"
CV = r"Software\Microsoft\Windows\CurrentVersion"
OFFERS = CV + r"\ContentDeliveryManager"
# Registry key, value, what WinCheck sets, what Windows assumes if the value is missing.
SWITCHES = {
    "offers": [(OFFERS, "SilentInstalledAppsEnabled", 0, 1),
               (OFFERS, "SubscribedContent-310093Enabled", 0, 1),
               (OFFERS, "SubscribedContent-338388Enabled", 0, 1),
               (OFFERS, "SubscribedContent-338389Enabled", 0, 1),
               (CV + r"\Explorer\Advanced", "Start_IrisRecommendations", 0, 1),
               (CV + r"\UserProfileEngagement", "ScoobeSystemSettingEnabled", 0, 1)],
    "recording": [(CV + r"\GameDVR", "HistoricalCaptureEnabled", 0, 0)],
    "storage": [(CV + r"\StorageSense\Parameters\StoragePolicy", "01", 1, 0)],
    "widgets": [(r"SOFTWARE\Policies\Microsoft\Dsh", "AllowNewsAndInterests", 0, 1)],
    "transparency": [(CV + r"\Themes\Personalize", "EnableTransparency", 0, 1)],
}
FOR_ALL = {"widgets"}       # these switches are for all users of the PC, so that only an administrator can change them
BALANCED = UUID("381b4222-f694-41f0-9685-ff5bb260df2e")
FAST_PLANS = {UUID("8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"), UUID("e9a42b02-d5df-448d-aa00-03f14749eb61")}
FASTEST = UUID("ded574b5-45a0-4f42-8737-46345c09c238")
DRIVE = os.environ.get("SystemDrive", "C:")


class Setting(NamedTuple):
    key: str
    title: str                  # what happens if it is switched on
    note: str
    tuned: bool
    recommended: bool = False
    admin: bool = False
    fixed: bool = False         # already so without WinCheck, which has nothing to put back


def number(path, name, hive=USER):
    return next((data for value, data, kind in values(hive, path)
                 if value.casefold() == name.casefold() and kind == reg.REG_DWORD), None)


def power_plan():
    plan = ct.c_void_p()
    if ct.windll.powrprof.PowerGetActiveScheme(None, ct.byref(plan)):
        return None
    try:
        return UUID(bytes_le=ct.string_at(plan, 16))
    finally:
        ct.windll.kernel32.LocalFree(plan)


def power_mode():
    mode = (ct.c_ubyte * 16)()
    if ct.windll.powrprof.PowerGetActualOverlayScheme(mode) == 0:
        return UUID(bytes_le=bytes(mode))


def set_power_mode(mode):
    if ct.windll.powrprof.PowerSetActiveOverlayScheme((ct.c_ubyte * 16)(*mode.bytes_le)):
        raise OSError("전원 모드를 바꾸지 못했습니다.")


def animations():
    enabled = ct.c_int(1)
    ct.windll.user32.SystemParametersInfoW(0x1042, 0, ct.byref(enabled), 0)
    return bool(enabled.value)


def set_animations(enabled):
    if not ct.windll.user32.SystemParametersInfoW(0x1043, 0, ct.c_void_p(int(enabled)), 3):
        raise OSError("애니메이션 설정을 바꾸지 못했습니다.")


def hibernation():
    """Size of the file that Windows reserves for it."""
    try:
        return os.stat(DRIVE + "\\hiberfil.sys").st_size
    except OSError:
        return 0


def set_hibernation(enabled):
    done = subprocess.run([WINDOWS / "System32/powercfg.exe", "/hibernate", "on" if enabled else "off"],
                          creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True, timeout=30)
    if done.returncode:
        raise OSError("최대 절전 설정을 바꾸지 못했습니다. 관리자 권한을 확인하세요.")


def saved(key):
    return next((json.loads(data) for name, data, _ in values(USER, SAVED) if name == key), None)


def hive(key):
    return MACHINE if key in FOR_ALL else USER


def switch(key, title, note, recommended=False):
    tuned = True
    for path, name, wanted, assumed in SWITCHES[key]:
        now = number(path, name, hive(key))
        tuned &= (assumed if now is None else now) == wanted
    return Setting(key, title, note, tuned, recommended, key in FOR_ALL)


def settings():
    """The state of every setting. Changes nothing."""
    battery = psutil.sensors_battery() is not None
    plan, mode = power_plan(), power_mode()
    moving, reserved = animations(), hibernation()
    rows = []
    # A plan of the PC's maker has its own rules and is left alone.
    if plan in FAST_PLANS or (plan == BALANCED and mode is not None):
        fast = plan in FAST_PLANS or mode == FASTEST
        cost = "배터리가 더 빨리 닳습니다." if battery else "전기를 조금 더 씁니다."
        rows.append(Setting("power", "전원 모드를 최고 성능으로", "절전보다 속도를 우선합니다. " + cost, fast, not battery))
    rows += [
        switch("offers", "추천 앱과 광고 끄기", "권하는 앱이 저절로 설치되거나 시작 메뉴와 알림에 추천이 뜨는 것을 막습니다.", True),
        switch("recording", "게임 자동 녹화 끄기", "게임하는 동안 계속 녹화해 두는 기능입니다. 꺼도 직접 녹화할 수 있습니다.", True),
        switch("storage", "저장소 센스 켜기", "공간이 부족하면 Windows가 임시 파일과 30일 지난 휴지통 항목을 지웁니다.")]
    if sys.getwindowsversion().build >= 22000:      # Windows 11
        rows.append(switch("widgets", "위젯 끄기", "작업 표시줄의 날씨와 뉴스까지 위젯 전체를 끕니다. 다음 로그인부터 적용됩니다."))
    rows += [
        switch("transparency", "투명 효과 끄기", "창과 작업 표시줄이 비치지 않게 합니다. 그래픽 부담이 조금 줄어듭니다."),
        Setting("animation", "창 애니메이션 끄기", "창이 움직임 없이 바로 뜹니다. 처리 속도는 같습니다.", not moving),
        Setting("hibernation", "최대 절전 모드 끄기",
                (f"{DRIVE}에 {reserved / 2**30:.1f} GB가 생깁니다. " if reserved else "")
                + "최대 절전 모드와 빠른 시작은 쓸 수 없습니다.", not reserved, admin=True)]
    # WinCheck undoes only its own changes. Everything else was somebody's choice.
    return [row._replace(fixed=row.tuned and saved(row.key) is None) for row in rows]


def current(key):
    if key == "power":
        return str(power_mode())
    if key == "animation":
        return animations()
    if key == "hibernation":
        return True
    return [number(path, name, hive(key)) for path, name, _, _ in SWITCHES[key]]


def write(key, data=None):
    """Put back what current() returned earlier or, without it, set what WinCheck offers."""
    if key == "power":
        return set_power_mode(UUID(data) if data else FASTEST)
    if key == "animation":
        return set_animations(bool(data))
    if key == "hibernation":
        return set_hibernation(bool(data))
    for i, (path, name, wanted, _) in enumerate(SWITCHES[key]):
        value = data[i] if data else wanted
        with reg.CreateKeyEx(hive(key), path, 0, reg.KEY_SET_VALUE) as handle:
            if value is not None:
                reg.SetValueEx(handle, name, 0, reg.REG_DWORD, value)
            else:
                try:
                    reg.DeleteValue(handle, name)
                except FileNotFoundError:
                    pass
    ct.windll.user32.SendMessageTimeoutW(0xffff, 0x1A, 0, "ImmersiveColorSet", 2, 200, None)


def change(key, tune):
    before = saved(key)
    if before is None and not tune:
        raise ValueError("WinCheck로 바꾼 설정만 되돌릴 수 있습니다.")
    with reg.CreateKeyEx(USER, SAVED, 0, reg.KEY_SET_VALUE) as handle:
        if before is None:
            reg.SetValueEx(handle, key, 0, reg.REG_SZ, json.dumps(current(key)))
        try:
            write(key, None if tune else before)
        except Exception:
            if before is None:
                reg.DeleteValue(handle, key)
            raise
        if not tune:
            reg.DeleteValue(handle, key)


def spinning(drive):
    """Whether a drive is a hard disk. None if Windows cannot tell."""
    kernel = ct.windll.kernel32
    kernel.CreateFileW.restype = ct.c_void_p
    handle = kernel.CreateFileW("\\\\.\\" + drive, 0, 3, None, 3, 0, None)
    if handle == ct.c_void_p(-1).value:
        return None
    try:
        query, answer = struct.pack("<II4x", 7, 0), ct.create_string_buffer(12)
        if kernel.DeviceIoControl(ct.c_void_p(handle), 0x2D1400, query, len(query), answer, 12,
                                  ct.byref(ct.c_ulong()), None):
            return bool(answer.raw[8])
    finally:
        kernel.CloseHandle(ct.c_void_p(handle))


def optimizes_drives():
    """Whether Windows runs TRIM and defragmentation by itself. None if that cannot be read."""
    try:
        task = subprocess.run([WINDOWS / "System32/schtasks.exe", "/query", "/tn",
                               r"\Microsoft\Windows\Defrag\ScheduledDefrag", "/xml"],
                              creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    options = re.search(rb"<Settings>.*</Settings>", task, re.S)
    return b"<Enabled>false</Enabled>" not in options[0] if options else None


def screens():
    """Width, height, refresh rate and highest refresh rate at this size of every screen in use."""
    user, found = ct.windll.user32, []

    def mode(name, number):
        data = ct.create_string_buffer(220)         # DEVMODEW: colours, width, height, flags, refresh rate
        struct.pack_into("H", data, 68, len(data))
        return struct.unpack_from("5I", data, 168) if user.EnumDisplaySettingsW(name, number, data) else ()

    for i in itertools.count():
        device = ct.create_string_buffer(840)       # DISPLAY_DEVICEW
        struct.pack_into("I", device, 0, len(device))
        if not user.EnumDisplayDevicesW(None, i, device, 0):
            return found
        name = ct.wstring_at(ct.addressof(device) + 4)
        if struct.unpack_from("I", device, 324)[0] & 1 and (now := mode(name, -1)):
            offered = itertools.takewhile(bool, (mode(name, n) for n in itertools.count()))
            found.append((*now[1:3], now[4], max((m[4] for m in offered if m[:4] == now[:4]), default=now[4])))


def exists(path):
    try:
        reg.OpenKey(MACHINE, path).Close()
        return True
    except OSError:
        return False


def checks():
    """What slows a PC down for other reasons than the settings above: (title, advice, what to open)."""
    found = []
    if spinning(DRIVE):
        found.append(("Windows가 하드디스크에 있습니다", f"{DRIVE}를 SSD로 옮기는 것이 속도에 가장 큰 도움이 됩니다.", ""))
    disk = psutil.disk_usage(DRIVE + "\\")
    if disk.free < disk.total / 10:
        found.append((f"{DRIVE} 여유 공간이 {disk.free / disk.total:.0%}뿐입니다",
                      "Windows와 업데이트가 쓸 공간이 부족합니다. 큰 폴더를 찾아 정리하세요.", "drives"))
    days = int((time.time() - psutil.boot_time()) / 86400)
    if exists(CV + r"\Component Based Servicing\RebootPending") or exists(
            CV + r"\WindowsUpdate\Auto Update\RebootRequired"):
        found.append(("다시 시작이 필요합니다", "Windows 업데이트가 다시 시작을 기다리고 있습니다.",
                      "ms-settings:windowsupdate"))
    elif days >= 14:
        found.append((f"{days}일 동안 다시 시작하지 않았습니다",
                      "‘시스템 종료’가 아닌 ‘다시 시작’을 눌러야 Windows가 새로 시작됩니다.", ""))
    if number(r"SYSTEM\CurrentControlSet\Control\FileSystem", "DisableDeleteNotification", MACHINE):
        found.append(("SSD의 TRIM이 꺼져 있습니다",
                      "지운 공간을 SSD에 알리지 않아 쓰기 속도가 점점 느려질 수 있습니다.", ""))
    if optimizes_drives() is False:
        found.append(("드라이브 자동 최적화가 꺼져 있습니다", "여는 창의 ‘설정 변경’에서 예약 실행을 켜세요.", "dfrgui.exe"))
    memory = r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management"
    if not any(any(data) for name, data, kind in values(MACHINE, memory)
               if name == "PagingFiles" and kind == reg.REG_MULTI_SZ):
        found.append(("가상 메모리가 꺼져 있습니다",
                      "메모리가 부족하면 앱이 갑자기 종료될 수 있습니다. 여는 창의 ‘고급’ 탭에서 켜세요.",
                      "SystemPropertiesPerformance.exe"))
    # Laptops lower the rate to save power, and small differences are often intended.
    for width, height, rate, best in dict.fromkeys(screens() if psutil.sensors_battery() is None else ()):
        if 1 < rate <= 75 and best >= 100:
            found.append((f"{width} × {height} 모니터가 {rate} Hz로 동작하고 있습니다",
                          f"{best} Hz까지 쓸 수 있습니다. 여는 화면의 ‘새로 고침 빈도 선택’에서 바꾸면 움직임이 부드러워집니다.",
                          "ms-settings:display-advanced"))
    return found

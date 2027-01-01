import ctypes as ct
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes as wt
from pathlib import Path
from typing import NamedTuple
import psutil
from PySide6.QtCore import QEvent, QFileInfo, QLibraryInfo, QPoint, QSettings, Qt, QThread, QTimer, QTranslator, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QScrollArea, QStackedWidget, QTableWidget, QVBoxLayout, QWidget)
import dashboard
import performance
import gpu
import maintenance as m
import tuning
from dashboard import button, date, fill, size, table
from drive import DrivePage
from programs import Programs, program

WORTH = 50      # MB of RAM that an app must use to be worth reducing
BROWSERS = {"msedge.exe": "Edge", "whale.exe": "웨일"}      # the others are called like their program

LATER, QUIET = "필요할 때 직접 열면 됩니다.", "앱을 열기 전까지 알림이 오지 않습니다."
BROWSER = "브라우저를 처음 열 때 조금 느려질 뿐입니다."
# Start apps by how their names begin: what to call them, what changes without them, and whether nobody misses them.
KNOWN = {
    "googlechromeautolaunch": ("Chrome 미리 실행", BROWSER, True),
    "microsoftedgeautolaunch": ("Edge 미리 실행", BROWSER, True),
    "opera browser assistant": ("Opera 도우미", LATER, True),
    "ccxprocess": ("Adobe CC 도우미", "Adobe 앱은 그대로 쓸 수 있습니다.", True),
    "ituneshelper": ("iTunes 도우미", "iPhone을 연결해도 iTunes가 저절로 열리지 않을 뿐입니다.", True),
    "riotclient": ("Riot Client", LATER, True),
    "eadm": ("EA app", LATER, True),
    "galaxyclient": ("GOG Galaxy", LATER, True),
    **dict.fromkeys(("steam", "epicgames", "battle.net", "robloxplayerbeta", "xbox", "overwolf", "spotify", "copilot"),
                    ("", LATER, True)),
    "com.squirrel.slack": ("Slack", QUIET, False),
    "com.squirrel.teams": ("Microsoft Teams", QUIET, False),
    **dict.fromkeys(("kakaotalk", "discord", "slack", "microsoft teams", "telegram"), ("", QUIET, False)),
    "onedrive": ("", "앱을 열기 전까지 파일 동기화가 멈춥니다.", False),
    "tailscale": ("", "앱을 열기 전까지 VPN 상태를 볼 수 없습니다.", False),
    "securityhealth": ("Windows 보안 알림", "보안 경고 아이콘이 사라집니다. 켜 두세요.", False),
    "rtkaud": ("Realtek 오디오", "이어폰 감지나 음향 효과가 안 될 수 있습니다.", False),
}


def about(app):
    """What to call a start app, what changes without it, and whether it can be left out."""
    title, tip, spare = next((known for start, known in KNOWN.items() if app.name.lower().startswith(start)),
                             ("", "용도를 모르면 그대로 두세요.", False))
    return title or app.name, tip, spare


def window_map(include_dialogs=False):
    user = ct.windll.user32
    user.GetWindow.restype = wt.HWND
    handles = {}

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def collect(hwnd, _):
        pid = wt.DWORD()
        h = wt.HWND(hwnd)
        user.GetWindowThreadProcessId(h, ct.byref(pid))
        if (pid.value != os.getpid() and user.IsWindowVisible(h) and user.GetWindowTextLengthW(h)
                and (include_dialogs or not user.GetWindow(h, 4))):
            handles.setdefault(pid.value, set()).add(hwnd)
        return True

    user.EnumWindows(collect, 0)
    return handles


def app_windows(proc):
    return window_map().get(proc.pid, set())


def close_targets(proc):
    if not proc.is_running() or proc.pid == os.getpid() or proc.username() != psutil.Process().username():
        raise ValueError("현재 사용자의 실행 중인 앱만 선택하세요.")
    if Path(proc.exe()).is_relative_to(Path(os.environ["SystemRoot"])):
        raise ValueError("Windows 시스템 앱은 제외됩니다.")
    handles = set(app_windows(proc))
    if not handles:
        raise ValueError("창이 있는 프로세스를 선택하세요.")
    return handles


def still_minimized(proc, expected):
    if close_targets(proc) != expected:
        return False
    path = proc.exe()
    for pid, handles in window_map(include_dialogs=True).items():
        if pid == proc.pid:
            if handles != expected:
                return False
        else:
            try:
                if psutil.Process(pid).exe() != path:
                    continue
            except psutil.Error:
                continue
        if not all(ct.windll.user32.IsIconic(wt.HWND(h)) for h in handles):
            return False
    return proc.is_running() and all(ct.windll.user32.IsIconic(wt.HWND(h)) for h in expected)


def put_aside(handles):
    """Minimize windows and wait a moment until they are."""
    user, limit = ct.windll.user32, time.monotonic() + 3
    for handle in handles:
        user.ShowWindowAsync(wt.HWND(handle), 6)
    while not all(user.IsIconic(wt.HWND(h)) for h in handles) and time.monotonic() < limit:
        time.sleep(.05)
    time.sleep(.3)      # some work follows


def trim_minimized(proc, expected):
    if not still_minimized(proc, expected):
        return False
    # Browsers and messengers spread their work over many processes of the same program.
    path, user = proc.exe(), proc.username()
    kernel = ct.windll.kernel32
    kernel.OpenProcess.restype = wt.HANDLE
    trimmed = False
    for other in psutil.process_iter():
        try:
            if other.exe() != path or other.username() != user:
                continue
        except (psutil.Error, OSError):
            continue
        handle = wt.HANDLE(kernel.OpenProcess(0x1000 | 0x100, False, other.pid))
        if handle:
            trimmed |= bool(ct.windll.psapi.EmptyWorkingSet(handle))
            kernel.CloseHandle(handle)
    return trimmed


def trim_apps(minimized):
    trimmed = 0
    for proc, handles in minimized:
        try:
            if trim_minimized(proc, handles):
                trimmed += 1
        except (ValueError, psutil.Error, OSError):
            pass
    return trimmed


def close_apps(windows):
    """Ask apps to close if all of their windows are still minimized. Returns how many windows were asked, and how many not."""
    sent = missed = 0
    for proc, expected in windows:
        try:
            if not still_minimized(proc, expected):
                missed += 1
                continue
            for handle in expected:
                pid = wt.DWORD()
                hwnd = wt.HWND(handle)
                ct.windll.user32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
                if (pid.value == proc.pid and ct.windll.user32.IsIconic(hwnd)
                        and ct.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)):
                    sent += 1
                else:
                    missed += 1
        except (ValueError, psutil.Error, OSError):
            missed += 1
    return sent, missed


class Report(NamedTuple):
    removed: int            # files and folders
    freed: int              # and their size
    settings: list          # what was changed in Windows, so that it can be undone
    starts: list
    trimmed: int
    ram: int
    closing: int
    skipped: int
    files: tuple            # what is left
    usage: tuple
    baseline: tuple = ()


def counting(files, progress):
    return lambda done: progress(f"파일 지우는 중 {done:,}/{len(files):,}", done / len(files))


def run_plan(files, plan, progress=lambda text, share: None):
    """Do everything that was chosen. Whatever fails or has changed in the meantime is skipped."""
    changed, skipped = {"setting": [], "start": []}, 0
    progress("설정 바꾸는 중", 0)
    for group, change in (("setting", lambda row: tuning.change(row.key, True)),
                          ("start", lambda app: m.set_start_app(app, False))):
        for item in plan.get(group, ()):
            try:
                change(item)
                changed[group].append(item)
            except (OSError, ValueError, subprocess.SubprocessError):
                skipped += 1
    progress("메모리 정리 중", 0)
    minimized, free = plan.get("trim", ()), psutil.virtual_memory().available
    trimmed = trim_apps(minimized)
    ram = max(0, psutil.virtual_memory().available - free) if trimmed else 0
    closing, missed = close_apps(plan.get("close", ()))
    if plan.get("light"):
        removed = freed = 0
        remaining = None
    else:
        removed, freed = m.clean(files, counting(files, progress))
        remaining = m.scan()
    progress("메모리 다시 측정 중", 1)
    return Report(removed, freed, changed["setting"], changed["start"], trimmed, ram, closing,
                  skipped + len(minimized) - trimmed + missed + len(files) - removed, remaining, usage())


def run_light(plan, progress):
    cpu = psutil.cpu_percent(interval=.55)
    ram = psutil.virtual_memory()
    skipped = 0
    if ram.percent < 85:
        skipped = len(plan["trim"])
        plan = dict(plan, trim=[])
    report = run_plan([], dict(plan, light=True), progress)
    return report._replace(baseline=(cpu, ram.available), skipped=report.skipped + skipped)


def usage():
    psutil.process_iter.cache_clear()
    processes = list(psutil.process_iter())
    for p in processes:
        try:
            p.cpu_percent()
        except psutil.Error:
            pass
    psutil.cpu_percent()
    start = time.monotonic()
    devices, counters = gpu.sample()
    time.sleep(max(0, .55 - (time.monotonic() - start)))
    cpu = psutil.cpu_percent()
    rows = []
    for p in processes:
        try:
            if p.pid and p.is_running():
                rows.append((p.name(), p.pid, round(p.cpu_percent() / (psutil.cpu_count() or 1), 1),
                             round(p.memory_info().rss / 1048576, 1)))
        except psutil.Error:
            pass
    return cpu, psutil.virtual_memory(), devices, counters, rows, {p.pid: p for p in processes}


class Worker(QThread):
    progress = Signal(str, float)      # what is being done, and how much of it is
    counted = Signal(float, float)

    def run(self):
        self.failure = None
        self.cancelled = False
        try:
            self.value = self.task()
        except InterruptedError:
            self.cancelled = True
        except Exception as exc:
            self.failure = str(exc)


def shown(place, path, stamp):
    """What the list calls a file or folder, and where that is. The folder of a cache does not tell whose it is."""
    app, _, profile = place.label.partition(" · ")
    where = [profile, path.name] if place.kind == "cache" else [place.label]
    if len(stamp) > 5:
        where.append(f"파일 {stamp[5]:,}개")
    return app + " 캐시" if place.kind == "cache" else path.name, "  ·  ".join(filter(None, where))


class Option(NamedTuple):
    """Something that a task on the first page can include."""
    key: str                # under which the choice is kept
    title: str
    note: str
    targets: list           # what run_plan needs for it
    default: bool
    ready: bool = True


class Dashboard(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("WinCheck  ·  Windows 최적화" + ("  (관리자)" if m.ADMIN else ""))
        self.setWindowIcon(dashboard.icon("logo"))
        self.setObjectName("window")
        room = self.screen().availableGeometry()
        self.setMinimumSize(940, 520)
        self.resize(min(1180, room.width() * 94 // 100), min(790, room.height() * 90 // 100))
        self.move(room.center() - self.rect().center())
        self.settings = QSettings("WinCheck", "Preferences")
        if place := self.settings.value("window"):
            self.restoreGeometry(place)
        dashboard.use_theme(self.settings.value("theme", ""))
        try:
            self.choices = dict(json.loads(self.settings.value("choices", "{}")))
        except (TypeError, ValueError):
            self.choices = {}
        for path in self.settings.value("closePaths", [], type=list):       # chosen in an earlier version
            self.choices.setdefault("close:" + path, True)
        self.worker = Worker(self)
        self.worker.finished.connect(self.finished)
        frame = QHBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.setSpacing(0)
        self.tabs = QStackedWidget()
        dashboard.sidebar(self, frame)
        body = QWidget()
        body.setMaximumWidth(1200)      # rows stay easy to follow in a wide window
        for widget, share in ((None, 1), (body, 1000), (None, 1)):
            frame.addWidget(widget, share) if widget else frame.addStretch(share)
        main = QVBoxLayout(body)
        main.setContentsMargins(28, 22, 28, 24)
        main.setSpacing(16)
        head = QHBoxLayout()
        head.setSpacing(12)
        main.addLayout(head)
        head.addWidget(self.page_name)
        head.addStretch()
        self.status = QLabel(objectName="muted")
        self.spinner = dashboard.Spinner()
        head.addWidget(self.spinner)
        head.addWidget(self.status)
        self.worker.progress.connect(self.show_stage)
        self.refresh = button(head, "다시 검사", self.reload)
        QShortcut(QKeySequence(Qt.Key_F5), self, lambda: None if self.worker.isRunning() else self.reload())
        dashboard.mark(self.refresh, "reload")
        main.addWidget(self.tabs, 1)
        self.callback = None
        self.plan = {}                  # what the big button would do now, apart from the files
        self.undo = [], []              # settings and start apps that it changed the last time
        self.done = False               # its result is shown
        self.allowed_windows = {}
        self.ready_windows = {}
        self.browsing = set()           # browsers and apps that are running, so that their cache cannot be deleted
        self.programs = Programs()
        self.programs.changed.connect(self.dress)
        self.programs.changed.connect(self.summary)
        self.plain = dashboard.icon("app")
        self.excluded = set()
        self.disabled_groups = {kind for kind, default in (("temp", True), ("cache", False), ("report", False))
                                if not self.choices.get("files:" + kind, default)}
        self.rows = []
        self.visible_files = []
        self.entries = []
        self.tunings = []
        self.scan_errors = 0
        self.problems = []
        self.before = None
        self.processes = {}
        self.app_rows = []
        self.counters = {}
        self.used = 0
        self.video = {}                 # dedicated memory of every graphics card
        self.tight = {}                 # which part of the PC is almost used up
        dashboard.home(self)
        self.admin_link.setVisible(not m.ADMIN)

        layout = self.page("파일 정리", "줄을 누르면 체크가 바뀌고, 제목을 누르면 정렬됩니다. 화면에 보이는 체크된 항목만 삭제합니다.")
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.search = QLineEdit()
        self.search.setPlaceholderText("파일 이름 또는 폴더 검색")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("파일 검색")
        self.search.addAction(dashboard.icon("search"), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self.filter_files)
        bar.addWidget(self.search, 1)
        self.file_filter = QComboBox()
        for label, kind in [("모든 종류", ""), ("임시 파일", "temp"), ("브라우저·앱 캐시", "cache"), ("오류 기록", "report")]:
            self.file_filter.addItem(label, kind)
        self.file_filter.currentIndexChanged.connect(self.filter_files)
        bar.addWidget(self.file_filter)
        self.toggle_button = button(bar, "모두 선택", self.toggle)
        self.files = table(layout, ["이름", "크기", "수정일", "위치"], 0, (1,))
        self.files.setItemDelegateForColumn(0, dashboard.CheckColumn(self.files))
        for i, width in enumerate([110, 130, 270], 1):
            self.files.setColumnWidth(i, width)
        self.files.itemChanged.connect(self.summary)
        self.files.cellClicked.connect(self.tick_file)
        self.files.horizontalHeaderItem(1).setData(Qt.InitialSortOrderRole, Qt.DescendingOrder.value)
        self.files.horizontalHeader().setSortIndicatorShown(True)
        self.files.horizontalHeader().setSortIndicator(1, Qt.DescendingOrder)
        self.files.horizontalHeader().sortIndicatorChanged.connect(
            lambda *_: self.display_files((self.rows, self.scan_errors)))
        self.no_files = QLabel("선택한 조건에 맞는 파일이 없습니다.", objectName="muted")
        self.no_files.setAlignment(Qt.AlignCenter)
        self.no_files.hide()
        layout.addWidget(self.no_files, 1)
        bar = self.bottom_bar(layout)
        self.total = QLabel("검사 전", objectName="strong")
        bar.addWidget(self.total)
        self.outcome = dashboard.Elided(objectName="muted")     # of the last deletion
        bar.addSpacing(8)
        bar.addWidget(self.outcome, 1)
        self.delete = button(bar, "선택 항목 영구 삭제", self.remove)
        self.delete.setObjectName("danger")
        self.delete.setEnabled(False)
        QShortcut(QKeySequence(Qt.Key_Delete), layout.parentWidget(), self.delete.click, Qt.WidgetWithChildrenShortcut)

        layout = self.page("시작 앱", "로그인할 때 저절로 열리는 앱입니다. 스위치를 끄면 다음 로그인부터 열리지 않고, 지금 실행 중인 앱은 그대로입니다.")
        self.startup = table(layout, ["앱 이름", "추천", "끄면 달라지는 점", "자동 실행"], 2)
        for column, width in ((0, 250), (1, 90), (3, 100)):
            self.startup.setColumnWidth(column, width)
        self.startup.setItemDelegateForColumn(1, dashboard.Badge(self.startup))
        self.startup.setSelectionMode(QTableWidget.NoSelection)
        self.startup.setFocusPolicy(Qt.NoFocus)
        bar = self.bottom_bar(layout)
        self.start_count = QLabel(objectName="muted")
        bar.addWidget(self.start_count, 1)
        self.spare_button = button(bar, "꺼도 되는 앱 모두 끄기", self.stop_spare, True)

        layout = self.page("메모리", "")
        bar = QHBoxLayout()
        layout.addLayout(bar)
        modes, self.memory_modes = dashboard.segments(("앱", "모든 프로세스"), lambda _: self.show_gpu())
        modes.setFixedWidth(280)
        self.memory_modes[0].setChecked(True)
        bar.addWidget(modes)
        bar.addStretch()
        self.selector = QComboBox()
        self.selector.setAccessibleName("사용량을 표시할 그래픽 카드")
        self.selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.currentIndexChanged.connect(self.show_gpu)
        self.selector.setMinimumWidth(320)
        self.selector.hide()
        bar.addWidget(self.selector)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.focus = performance.Focus()
        self.focus_timer = QTimer(self, interval=1500)
        self.focus_timer.timeout.connect(self.check_focus)
        self.focus_button = button(controls, "집중 모드", self.toggle_focus)
        button(controls, "5초 부하 비교", self.compare_load)
        self.focus_note = QLabel("최소화한 앱의 CPU 우선순위를 일시적으로 낮춥니다.", objectName="muted")
        self.focus_note.setWordWrap(True)
        controls.addWidget(self.focus_note, 1)
        self.memory_guide = QLabel(objectName="guide")
        self.memory_guide.setWordWrap(True)
        layout.addWidget(self.memory_guide)
        self.apps = table(layout, ["앱 이름", "PID", "CPU %", "RAM", "VRAM", "공유", "창 상태", "실행"], 0,
                          range(1, 6))
        self.apps.setAccessibleName("메모리 사용량과 앱별 작업")
        self.apps.verticalHeader().setDefaultSectionSize(50)
        self.apps.setSelectionMode(QTableWidget.SingleSelection)
        for i, width in enumerate([90, 100, 125, 130, 125, 120, 238], 1):
            self.apps.setColumnWidth(i, width)
        for i in (3, 4, 5):
            self.apps.setItemDelegateForColumn(i, dashboard.Megabytes(self.apps))
        self.apps.sortItems(3, Qt.DescendingOrder)
        self.delta = QLabel(objectName="muted")
        self.delta.setTextFormat(Qt.PlainText)
        self.delta.setWordWrap(True)
        bar = self.bottom_bar(layout)
        bar.addWidget(self.delta, 1)
        self.gpu_status = QLabel(objectName="small")
        bar.addWidget(self.gpu_status)
        self.trim_button = button(bar, "모두 줄이기", lambda: self.trim_now(), True)
        self.window_timer = QTimer(self, interval=1200)
        self.window_timer.timeout.connect(self.check_windows)

        self.drive = DrivePage(self)
        self.tabs.addWidget(self.drive)
        self.worker.counted.connect(self.drive.counted)

        layout = self.page("Windows 설정", "")
        self.advice = QLabel("Windows 설정을 확인하고 있습니다.", objectName="guide")
        self.advice.setWordWrap(True)
        layout.addWidget(self.advice)
        area = QScrollArea(objectName="list")
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rows = QWidget()
        self.setting_rows = QVBoxLayout(rows)
        self.setting_rows.setContentsMargins(0, 2, 0, 2)
        self.setting_rows.setSpacing(0)
        area.setWidget(rows)
        layout.addWidget(area, 1)
        bar = self.bottom_bar(layout)
        bar.addStretch()
        self.untune = button(bar, "모두 되돌리기", self.restore_settings)
        self.tune = button(bar, "권장 설정 적용", self.apply_recommended, True)
        for control in self.findChildren(QPushButton) + self.findChildren(QCheckBox):
            control.setFocusPolicy(Qt.TabFocus)     # the frame of the keyboard, not left behind by a click
        self.setFocusPolicy(Qt.ClickFocus)
        self.setFocus()
        self.tabs.currentChanged.connect(self.page_changed)
        self.tabs.setCurrentIndex(0)
        self.window_timer.start()
        self.reload()

    def page(self, name, note):
        page = QWidget()
        self.tabs.addWidget(page)
        page.setWindowTitle(name)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        if note:
            hint = QLabel(note, objectName="muted")
            hint.setWordWrap(True)
            layout.addWidget(hint)
        return layout

    def bottom_bar(self, layout):
        bar = QHBoxLayout()
        bar.setSpacing(10)
        layout.addLayout(bar)
        return bar

    def set_theme(self, choice):
        self.settings.setValue("theme", choice)
        dashboard.use_theme(choice)

    def event(self, event):
        if event.type() == QEvent.ThemeChange:      # also when Windows itself switches to dark or light
            dashboard.paint_theme()
        return super().event(event)

    def resizeEvent(self, event):
        self.stats.setVisible(self.height() >= 740)     # the menu goes first in a low window

    def page_changed(self, index):
        if index in (0, 3):
            self.window_timer.start()
        else:
            self.window_timer.stop()
        if index == 4:
            self.drive.load()
        if self.worker.isRunning() or not self.refresh.isEnabled():
            return
        self.refresh.setText(self.refresh_title())
        if index in (0, 3):
            self.refresh_targets()
        if index == 0:
            # The result stays as long as something of it can be undone, unless that was done on another page.
            tuned = {row.key for row in self.tunings if row.tuned and not row.fixed}
            off = {app._replace(on=True) for app in self.entries if not app.on}
            self.undo = [row for row in self.undo[0] if row.key in tuned], [app for app in self.undo[1] if app in off]
            self.done = self.done and any(self.undo)
            self.summary()
        elif index == 2:
            self.load_startup()
        elif index == 3:
            self.show_gpu()
        elif index == 5:
            self.show_settings()

    def refresh_title(self):
        return "다시 검사" if self.tabs.currentIndex() != 4 else "다시 분석" if self.drive.root else "새로고침"

    def error(self, text):
        QMessageBox.warning(self, "작업 확인", text)

    # Work in the background

    def show_stage(self, title, share=0):
        self.status.setText(title)
        self.work_bar.setValue(round(100 * share))
        if self.callback in (self.overview, self.optimized):
            self.amount.setText(title + "…")

    def job(self, task, callback, title):
        self.light_button.setEnabled(False)
        self.callback = callback
        if callback in (self.overview, self.optimized):
            looking = callback == self.overview
            self.caption.setText("검사 중" if looking else "최적화 중")
            self.note.setText("아무것도 바꾸지 않고 확인만 합니다." if looking else "사용 중이거나 그 사이에 바뀐 항목은 건너뜁니다.")
            self.note.setToolTip("")
            self.run_button.setText("검사 중…" if looking else "최적화 중…")
            self.run_button.show()
            self.undo_button.hide()
            self.done = False
            self.work_bar.setVisible(not looking)
        self.show_stage(title)
        self.outcome.setText("")
        self.outcome.setToolTip("")
        self.spinner.start()
        self.run_button.setEnabled(False)
        for i in range(self.tabs.count()):
            self.tabs.widget(i).setEnabled(False)
        stoppable = callback is self.drive.analyzed
        self.refresh.setEnabled(stoppable)
        if stoppable:
            self.refresh.setText("분석 중지")
            dashboard.mark(self.refresh, "close")
        self.delete.setEnabled(False)
        self.worker.task = task
        self.worker.start()

    def finished(self):
        self.light_button.setEnabled(True)
        self.spinner.stop()
        self.work_bar.hide()
        dashboard.mark(self.refresh, "reload")
        self.refresh.setEnabled(False)
        self.files.setEnabled(True)
        try:
            if self.worker.failure is not None:
                raise RuntimeError(self.worker.failure)
            if self.worker.cancelled:
                self.drive.stopped("분석을 중지했습니다", "드라이브를 누르면 처음부터 다시 분석합니다.")
                self.status.setText("분석 중지됨")
            else:
                self.callback(self.worker.value)
                self.status.setText(time.strftime("%H:%M 기준"))
        except Exception as exc:
            self.before = None
            if self.callback is self.drive.analyzed:
                self.drive.stopped("분석을 완료하지 못했습니다", "드라이브가 연결되어 있는지 확인한 뒤 다시 누르세요.")
            self.status.setText("작업 실패 · 다시 시도하세요")
            self.error(str(exc))
        for i in range(self.tabs.count()):
            self.tabs.widget(i).setEnabled(True)
        self.refresh.setEnabled(True)
        self.refresh.setText(self.refresh_title())
        self.summary()

    def closeEvent(self, event):
        if self.worker.isRunning():
            reading = self.callback in (self.overview, self.metrics, self.drive.analyzed)
            if reading:
                self.worker.requestInterruption()
                self.worker.finished.connect(self.close)
            self.status.setText("검사를 멈추고 닫는 중…" if reading else "작업이 끝난 뒤 닫아 주세요.")
            return event.ignore()
        self.focus.restore()
        if self.focus.changed:
            if QMessageBox.question(self, "복원 실패", "일부 앱의 CPU 우선순위를 복원하지 못했습니다. 그대로 종료할까요?") != QMessageBox.Yes:
                return event.ignore()
        self.settings.setValue("window", self.saveGeometry())

    def reload(self):
        if self.worker.isRunning():
            if self.callback is self.drive.analyzed:
                self.worker.requestInterruption()
                self.refresh.setEnabled(False)
                self.status.setText("분석 중지 중…")
            return
        if self.tabs.currentIndex() == 4:
            return self.drive.refresh()
        if self.tabs.currentIndex() == 3:
            return self.job(usage, self.metrics, "메모리 사용량 측정 중")

        def inspect():
            with ThreadPoolExecutor(max_workers=2) as pool:
                files, problems = pool.submit(m.scan), pool.submit(tuning.checks)
                metrics = usage()
                return files.result(), metrics, problems.result()

        self.job(inspect, self.overview, "최적화할 항목 찾는 중")

    def overview(self, result):
        files, metrics, self.problems = result
        self.load_startup()
        self.show_settings()
        if files is not None:
            self.display_files(files)
        self.metrics(metrics)

    # The first page

    def options(self, group):
        """Everything that a task could include now."""
        if group == "setting":
            return [Option("setting:" + row.key, row.title, row.note, [row], row.recommended)
                    for row in sorted(self.tunings, key=lambda row: not row.recommended)
                    if not row.tuned and (m.ADMIN or not row.admin)]
        if group == "start":
            apps = [(app, *about(app)) for app in self.entries if app.on and (m.ADMIN or app.hive == m.USER)]
            return [Option("start:" + app.name, title, tip, [app], spare)
                    for app, title, tip, spare in sorted(apps, key=lambda row: not row[3])]
        resting = self.resting_apps()
        if group == "trim":
            ram = self.app_memory()
            return [Option("trim:" + path, self.programs.name(path), f"RAM {size(ram.get(path, 0) * 2**20)} 사용 중",
                           owners[:1], True)
                    for path, owners in sorted(resting.items(), key=lambda app: -ram.get(app[0], 0))
                    if ram.get(path, 0) >= WORTH and not self.choices.get("close:" + path)]
        known = set(self.allowed_windows.values())
        gone = {key[6:] for key, on in self.choices.items() if on and key.startswith("close:")} - known
        return [Option("close:" + path, self.programs.name(path),
                       "지금은 실행 중이 아닙니다." if path in gone else "창이 모두 최소화되어 있습니다." if path in resting
                       else "창을 모두 최소화했을 때만 닫습니다.", resting.get(path, []), False, path in resting)
                for apps in (known, gone) for path in sorted(apps, key=lambda app: self.programs.name(app).lower())]

    def remember(self, choices):
        """For the next start as well."""
        self.choices.update(choices)
        self.settings.setValue("choices", json.dumps(self.choices, ensure_ascii=False))

    def choose(self, key, on):
        """What the first page includes: a whole task, or a single item of it."""
        self.remember({key: on, key.split(":")[0]: True} if on else {key: on})
        self.done = False
        self.summary()

    def pick(self, group):
        """A list of the single items of a task, without leaving the page."""
        page, more = {"setting": (5, "Windows 설정 모두 보기"), "start": (2, "시작 앱 모두 보기")}.get(
            group, (3, "앱별 메모리 사용량 보기"))
        options = self.options(group)
        if not options:
            return self.tabs.setCurrentIndex(page)
        menu = dashboard.picker(self, [(option.title, option.note, self.choices.get(option.key, option.default),
                                        lambda on, key=option.key: self.choose(key, on)) for option in options],
                                more, lambda: self.tabs.setCurrentIndex(page))
        opener = self.tasks[group][2]
        menu.popup(opener.mapToGlobal(QPoint(opener.width() - menu.sizeHint().width(), opener.height())))
        return menu

    def summary(self):
        ready = self.refresh.isEnabled() and not self.worker.isRunning()
        selected = self.checked(self.files, self.rows)
        visible = self.visible_checked()
        self.total.setText(f"{len(visible)}개 선택  ·  {size(sum(s[0] for _, _, s in visible))}"
                           if visible else "선택한 항목 없음")
        self.toggle_button.setText("선택 해제" if visible and len(visible) == len(self.visible_files) else "모두 선택")
        self.toggle_button.setEnabled(bool(self.visible_files) and ready)
        self.delete.setEnabled(bool(visible) and ready)
        self.heading.setText("파일 정리" + (f"  ·  검사 제외 {self.scan_errors}건" if self.scan_errors else ""))
        for kind, (check, _, view) in self.groups.items():
            found = [stamp[0] for place, _, stamp in self.rows if place.kind == kind]
            count = len(found)
            chosen = [stamp[0] for place, _, stamp in selected if place.kind == kind]
            check.setEnabled(bool(count) and ready)
            check.setTristate(False)
            check.setCheckState(Qt.Unchecked if not chosen else
                                Qt.Checked if len(chosen) == count else Qt.PartiallyChecked)
            part = f"{len(chosen):,}/{count:,}개" if chosen and len(chosen) != count else f"{count:,}개"
            view.setText(f"{part}  ·  {size(sum(chosen or found))}" if count else "없음")
            view.setEnabled(bool(count) and ready)
            dashboard.flag(view, "quiet", not chosen)       # an amount that will stay
        busy, note = sorted(self.browsing, key=str.casefold), self.groups["cache"][1]
        more = f" 외 {len(busy) - 2}개" if len(busy) > 2 else ""
        note.setText(f"{', '.join(busy[:2])}{more} 실행 중  ·  닫지 않으면 건너뜁니다" if busy else
                     "방문 기록과 로그인은 그대로입니다")
        note.setToolTip("실행 중: " + ", ".join(busy) if busy else "")

        empty = {"setting": "권장 설정이 모두 적용되어 있습니다", "start": "꺼도 되는 시작 앱이 없습니다",
                 "trim": "쓰지 않는 앱의 창을 최소화하면 여기에 나타납니다", "close": "앱을 골라 두면 창을 최소화했을 때 함께 닫습니다"}
        for group, (check, note, opener) in self.tasks.items():
            options = self.options(group)
            chosen = [option for option in options if self.choices.get(option.key, option.default)]
            usable = [option for option in chosen if option.ready]
            self.plan[group] = usable if self.choices.get(group, True) else []
            check.setEnabled(bool(usable) and ready)
            check.setChecked(bool(self.plan[group]))
            names = ", ".join(option.title for option in usable or chosen)
            note.setText((names if usable else names + "  ·  창을 최소화하면 함께 닫습니다") if names else empty[group])
            note.setToolTip(names)
            opener.setText(f"{len(chosen)}개" if chosen else "고르기" if options else "보기")
            if opener.property("list") != bool(options):
                opener.setProperty("list", bool(options))
                dashboard.mark(opener, "down" if options else "next", dashboard.BLUE, 16, -4)
            opener.setEnabled(ready)
        self.alert_link.setText(f"확인이 필요한 점 {len(self.problems)}개")
        self.alert_link.setVisible(bool(self.problems))

        if not ready or self.done:
            return
        count = sum(map(len, self.plan.values()))
        notes = ["파일은 영구 삭제합니다."] if selected else []
        if self.plan["setting"] or self.plan["start"]:
            notes.append("설정과 시작 앱은 되돌릴 수 있습니다.")
        if self.plan["close"]:
            notes.append("닫을 앱의 작업을 먼저 저장하세요.")
        if selected:
            self.caption.setText(f"지울 항목 {len(selected):,}개" + (f"  ·  최적화 {count}가지" if count else ""))
            self.amount.setText(size(sum(s[0] for _, _, s in selected)))
        else:
            self.caption.setText("지금 할 수 있는 최적화" if count else "검사 완료")
            self.amount.setText(f"{count}가지" if count else "할 일 없음")
        left = sum(s[0] for _, _, s in self.rows) - sum(s[0] for _, _, s in selected)
        self.note.setText((" ".join(notes) or "아래에서 더 고르거나, 드라이브에서 큰 폴더를 찾아보세요.")
                          + (f"\n체크하지 않은 항목이 {size(left)} 더 있습니다." if left >= 100 << 20 else ""))
        self.note.setToolTip(self.note.text())
        self.light_button.show()
        self.undo_button.hide()
        self.run_button.show()
        self.run_button.setEnabled(bool(selected or count))
        self.run_button.setText("한 번에 최적화" if selected or count else "완료")

    def light_options(self, percent):
        effects = {"animation", "transparency", "widgets", "recording"}
        for group in ("setting", "start", "trim"):
            if group == "trim" and percent < 85:
                continue
            for option in self.options(group):
                if group == "setting" and option.targets[0].key not in effects:
                    continue
                if group == "start" and not option.default:
                    continue
                if self.choices.get(group, True) and self.choices.get(option.key, True):
                    yield group, option

    def light_mode(self):
        if self.worker.isRunning() or not self.refresh.isEnabled():
            return
        self.refresh_targets()
        ram = psutil.virtual_memory()
        options = list(self.light_options(ram.percent))
        if not options:
            QMessageBox.information(self, "경량 모드", f"RAM 사용률 {ram.percent:.0f}% · 적용할 항목이 없습니다.\n"
                                    "RAM 사용률이 85% 이상일 때만 최소화한 앱을 제안합니다.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("경량 모드")
        dialog.resize(550, 440)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"RAM {ram.percent:.0f}% 사용 중  ·  사용 가능 {size(ram.available)}"))
        info = QLabel("파일 삭제나 앱 종료 없이 선택한 작업만 적용합니다. 시작 앱 변경은 다음 로그인부터 적용됩니다. "
                      "RAM 정리 후 앱을 다시 열면 일시적으로 느려질 수 있습니다.")
        info.setWordWrap(True)
        layout.addWidget(info)
        area = QScrollArea()
        area.setWidgetResizable(True)
        content = QWidget()
        rows = QVBoxLayout(content)
        checks = []
        for group, option in options:
            action = {"setting": "설정", "start": "자동 시작 끄기", "trim": "RAM 줄이기"}[group]
            check = QCheckBox(f"{action}  ·  {option.title.replace('&', '&&')}")
            check.setChecked(True)
            check.setToolTip(option.note)
            rows.addWidget(check)
            checks.append(check)
        rows.addStretch()
        area.setWidget(content)
        layout.addWidget(area)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("선택 적용")
        buttons.button(QDialogButtonBox.Cancel).setText("취소")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        accepted = dialog.exec()
        plan = {"setting": [], "start": [], "trim": []}
        for check, (group, option) in zip(checks, options):
            if check.isChecked():
                plan[group].extend(option.targets)
        dialog.deleteLater()
        if accepted and any(plan.values()):
            self.job(lambda: run_light(plan, self.worker.progress.emit), self.optimized, "경량 모드 적용 중")

    def optimize(self):
        files = self.checked(self.files, self.rows)
        plan = {group: [target for option in options for target in option.targets] for group, options in self.plan.items()}
        if (files or any(plan.values())) and self.refresh.isEnabled() and not self.worker.isRunning():
            self.job(lambda: run_plan(files, plan, self.worker.progress.emit), self.optimized, "최적화 중")

    def optimized(self, report):
        self.overview((report.files, report.usage, self.problems))
        self.undo = report.settings, report.starts
        parts = [text for number, text in [
            (report.removed, f"파일과 폴더 {report.removed:,}개 삭제"),
            (report.settings, f"Windows 설정 {len(report.settings)}개 적용"),
            (report.starts, f"시작 앱 {len(report.starts)}개 끔"),
            (report.trimmed, f"앱 {report.trimmed}개 RAM 정리" + (f" ({size(report.ram)})" if report.ram else "")),
            (report.closing, f"창 {report.closing}개에 닫기 요청"),
            (report.skipped, f"사용 중이거나 바뀐 {report.skipped}건 제외")] if number]
        if report.baseline:
            cpu, available = report.baseline
            now, memory = report.usage[:2]
            self.show_result("경량 모드 결과", f"여유 RAM {size(available)} → {size(memory.available)}",
                             f"CPU {cpu:.1f}% → {now:.1f}% (순간 측정)  ·  " + ("  ·  ".join(parts) or "변경 없음"))
            return
        self.show_result("최적화를 마쳤습니다", f"{size(report.freed)} 확보" if report.freed else "완료",
                         "  ·  ".join(parts) or "바뀐 것이 없습니다.")

    def show_result(self, caption, amount, note):
        self.done = True
        self.caption.setText(caption)
        self.amount.setText(amount)
        self.note.setText(note)
        self.note.setToolTip(note)
        self.run_button.setText("완료")
        self.run_button.setEnabled(False)
        self.light_button.setVisible(not any(self.undo))
        self.undo_button.setVisible(any(self.undo))
        self.run_button.setVisible(not any(self.undo))

    def take_back(self):
        """Undo what the last run changed in Windows, and leave it out from now on."""
        settings, starts = self.undo
        self.undo = [], []
        undone, failed = {}, []
        for title, key, change in (
                [(row.title, "setting:" + row.key, lambda r=row: tuning.change(r.key, False)) for row in settings]
                + [(about(app)[0], "start:" + app.name, lambda a=app: m.set_start_app(a, True)) for app in starts]):
            try:
                change()
                undone[key] = False
            except Exception as exc:
                failed.append(f"{title} · {exc}")
        self.remember(undone)
        self.load_startup()
        self.show_settings()
        self.summary()
        self.show_result("되돌리기 완료", f"{len(undone)}가지 되돌림",
                         "Windows 설정과 시작 앱이 원래대로 돌아왔습니다. 다음 최적화에서도 빼 둡니다.")
        if failed:
            self.error("\n".join(failed))

    # Settings of Windows

    def show_settings(self):
        """Read the settings again; they may have been changed in Windows in the meantime."""
        while self.setting_rows.count():
            if old := self.setting_rows.takeAt(0).widget():
                old.hide()
                old.deleteLater()
        self.tunings = tuning.settings()

        def opener(title, target):
            line = QHBoxLayout()
            press = button(line, "열기", lambda: self.open_tool(target))
            press.setAccessibleName(title + " 열기")
            return press

        for title, advice, target in self.problems:
            self.setting_rows.addWidget(dashboard.setting_row(
                title, advice, opener(title, target) if target else None, "확인 필요", True))
        for row in self.tunings:
            switch = dashboard.Switch(row.tuned, row.title, lambda on, r=row: self.change_setting(r, on))
            switch.setEnabled(not row.fixed)
            switch.setToolTip("WinCheck를 쓰기 전부터 이렇게 되어 있었습니다." if row.fixed else "")
            self.setting_rows.addWidget(dashboard.setting_row(row.title, row.note, switch, "권장" if row.recommended else ""))
        for title, note, target in [
                ("드라이브 최적화", "SSD의 TRIM과 하드디스크 조각 모음은 Windows가 매주 알아서 합니다. 직접 실행할 수도 있습니다.",
                 "dfrgui.exe"),
                ("업데이트 잔여 파일", "이전 Windows와 업데이트 파일은 Windows의 저장소 화면에서 안전하게 지울 수 있습니다.",
                 "ms-settings:storagesense"),
                ("쓰지 않는 앱", "Windows의 설치된 앱 화면에서 크기순으로 정렬해 큰 앱과 게임부터 지울 수 있습니다.",
                 "ms-settings:appsfeatures")]:
            self.setting_rows.addWidget(dashboard.setting_row(title, note, opener(title, target)))
        self.setting_rows.addStretch()
        count, found = sum(row.recommended and not row.tuned for row in self.tunings), len(self.problems)
        self.tune.setText(f"권장 설정 {count}개 적용" if count else "권장 설정 적용됨")
        self.tune.setEnabled(bool(count))
        self.untune.setVisible(any(row.tuned and not row.fixed for row in self.tunings))
        self.advice.setText(
            (f"<b>점검 결과</b>　확인이 필요한 점이 {found}개 있습니다. 목록 맨 위를 보세요.<br>" if found else
             "<b>점검 결과</b>　여유 공간, 재시작, TRIM, 자동 최적화, 가상 메모리, 모니터 주사율에서 문제를 찾지 못했습니다.<br>")
            + "스위치를 켜면 바로 적용되고, 끄면 바꾸기 전 값으로 돌아갑니다.")

    def open_tool(self, target):
        if target == "drives":
            return self.tabs.setCurrentIndex(4)
        try:
            os.startfile(target if target.startswith("ms-settings:") else m.WINDOWS / "System32" / target)
        except OSError as exc:
            if exc.winerror != 1223:    # cancelled by the user
                self.error(str(exc))

    def change_setting(self, row, on):
        if row.admin and not m.ADMIN:
            self.reopen_as_admin()
        elif row.key != "hibernation" or not on or QMessageBox.question(
                self, row.title, f"{row.note}\n\nPC가 켜지는 시간이 조금 길어질 수 있습니다. 끌까요?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            return self.change_settings([row], on)
        self.show_settings()        # puts the switch back

    def apply_recommended(self):
        self.change_settings([row for row in self.tunings if row.recommended and not row.tuned], True)

    def restore_settings(self):
        self.change_settings([row for row in self.tunings if row.tuned and not row.fixed], False)

    def change_settings(self, rows, on):
        done, failed = {}, []
        for row in rows:
            try:
                tuning.change(row.key, on)
                done["setting:" + row.key] = on
            except Exception as exc:
                failed.append(f"{row.title} · {exc}")
        self.remember(done)     # what was undone is not offered again
        self.show_settings()
        self.metrics_disk()
        self.summary()
        if failed:
            self.error("\n".join(failed))

    def reopen_as_admin(self):
        if self.worker.isRunning():
            return
        if not m.can_elevate():
            return self.error("관리자 계정으로 Windows에 로그인한 뒤 사용할 수 있습니다.")
        if QMessageBox.question(self, "관리자 권한으로 다시 열기",
                "Windows 임시 폴더와 오류 덤프, 모든 사용자에게 적용되는 시작 앱, 최대 절전 모드, 위젯은 관리자 권한이 필요합니다. 드라이브 분석도 더 빠르고, 지금은 읽지 못하는 폴더까지 셉니다.\n\n"
                "WinCheck를 관리자 권한으로 다시 열까요?", QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) != QMessageBox.Yes:
            return
        # The new process must unpack its own files instead of using those of this one.
        os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        script = "" if getattr(sys, "frozen", False) else f'"{os.path.abspath(__file__)}"'
        if ct.windll.shell32.ShellExecuteW(None, "runas", sys.executable, script, None, 1) > 32:
            self.close()

    # Files

    def select_group(self, kind, checked):
        if checked:
            self.disabled_groups.discard(kind)
        else:
            self.disabled_groups.add(kind)
        self.files.blockSignals(True)
        for i, (place, _, _) in enumerate(self.rows):
            if place.kind == kind:
                self.files.item(i, 0).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.files.blockSignals(False)
        self.choose("files:" + kind, checked)

    def view_group(self, kind):
        self.search.clear()
        self.file_filter.setCurrentIndex(max(0, self.file_filter.findData(kind)))
        self.tabs.setCurrentIndex(1)

    def filter_files(self):
        kind = self.file_filter.currentData()
        search = self.search.text().strip().casefold()
        self.visible_files = [i for i, row in enumerate(self.rows) if (not kind or row[0].kind == kind)
                              and (not search or search in f"{shown(*row)[0]} {row[1]}".casefold())]
        visible = set(self.visible_files)
        for i in range(len(self.rows)):
            self.files.setRowHidden(i, i not in visible)
        self.files.setVisible(bool(visible))
        self.no_files.setVisible(not visible)
        self.no_files.setText("조건에 맞는 파일이 없습니다. 검색어나 종류를 바꿔 보세요." if self.rows else "정리할 파일이 없습니다.")
        self.summary()

    def tick_file(self, row, column):
        """The first column does this by itself."""
        if column:
            tick = self.files.item(row, 0)
            tick.setCheckState(Qt.Unchecked if tick.checkState() == Qt.Checked else Qt.Checked)
            self.files.setCurrentCell(row, 0)       # where the space bar changes it as well

    def checked(self, t, data):
        return [row for i, row in enumerate(data) if t.item(i, 0).checkState() == Qt.Checked]

    def visible_checked(self):
        return [self.rows[i] for i in self.visible_files if self.files.item(i, 0).checkState() == Qt.Checked]

    def display_files(self, result):
        self.excluded.update(path for i, (_, path, _) in enumerate(self.rows)
                             if self.files.item(i, 0).checkState() != Qt.Checked)
        for place, path, _ in self.checked(self.files, self.rows):
            self.excluded.discard(path)
            self.disabled_groups.discard(place.kind)
        rows, self.scan_errors = result
        header = self.files.horizontalHeader()
        key = (lambda row: shown(*row)[0].casefold(), lambda row: row[2][0], lambda row: row[2][1],
               lambda row: shown(*row)[1])[header.sortIndicatorSection()]
        self.rows = sorted(sorted(rows, key=lambda row: -row[2][0]), key=key,     # the largest first among equals
                           reverse=header.sortIndicatorOrder() == Qt.DescendingOrder)
        self.browsing = self.caching()
        self.files.blockSignals(True)
        names = [shown(*row) for row in self.rows]
        fill(self.files, [(name, size(s[0]), date(s[1]), where) for (name, where), (_, _, s) in zip(names, self.rows)], True)
        icons = [dashboard.icon("file"), dashboard.icon("folder", dashboard.BLUE)]
        for i, (place, path, stamp) in enumerate(self.rows):
            self.files.item(i, 0).setIcon(icons[len(stamp) > 5])
            self.files.item(i, 0).setToolTip(str(path))
            self.files.item(i, 0).setData(Qt.UserRole, str(path))
            self.files.item(i, 3).setToolTip(str(path.parent))
            if path not in self.excluded and place.kind not in self.disabled_groups:
                self.files.item(i, 0).setCheckState(Qt.Checked)
        self.files.blockSignals(False)
        self.files.setToolTip(f"접근 오류 {self.scan_errors}건 제외")
        self.filter_files()

    def forget(self, paths):
        """Take out what was deleted on the drive page."""
        self.display_files(([row for row in self.rows if not any(row[1].is_relative_to(path) for path in paths)],
                            self.scan_errors))
        self.metrics_disk()

    def toggle(self):
        state = Qt.Unchecked if len(self.visible_checked()) == len(self.visible_files) else Qt.Checked
        self.files.blockSignals(True)
        for i in self.visible_files:
            self.files.item(i, 0).setCheckState(state)
        self.files.blockSignals(False)
        self.summary()

    def remove(self):
        selected = self.visible_checked()
        if QMessageBox.warning(self, "영구 삭제", self.total.text() + "\n휴지통을 거치지 않고 삭제할까요? 복구할 수 없습니다.",
                               QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.files.setEnabled(False)
            self.job(lambda: (m.clean(selected, counting(selected, self.worker.progress.emit)), len(selected), m.scan()),
                     self.cleaned, "파일 지우는 중")

    def cleaned(self, result):
        (count, n), total, remaining = result
        self.display_files(remaining)
        self.metrics_disk()
        parts = [f"{count:,}개 삭제  ·  {size(n)} 확보"] if count else []
        if count < total:
            parts.append(f"사용 중이거나 바뀐 {total - count:,}개는 남김")
        self.outcome.setText("  ·  ".join(parts))
        self.outcome.setToolTip(self.outcome.text())

    # Start apps

    def load_startup(self):
        try:
            self.entries = m.start_apps()
        except OSError as exc:
            self.entries = []
            self.error(str(exc))
        self.entries.sort(key=lambda app: (not app.on, not about(app)[2]))      # those that nobody misses come first
        fill(self.startup, [(about(app)[0], "", about(app)[1], "") for app in self.entries])
        for i, app in enumerate(self.entries):
            shared = "\n모든 사용자에게 적용됩니다. 바꾸려면 관리자 권한이 필요합니다." if app.hive == m.MACHINE else ""
            self.startup.item(i, 0).setToolTip((app.data[0] if app.data else app.name) + shared)
            path = (program(app.data[0]) if app.data else
                    QFileInfo(str(Path(app.key, app.value))).symLinkTarget() if app.source == "folder" else "")
            self.startup.item(i, 0).setData(Qt.UserRole, path and str(Path(path)))
            self.startup.setCellWidget(i, 3, dashboard.boxed(dashboard.Switch(
                app.on, about(app)[0] + " 자동 실행", lambda on, row=i: self.set_start(row, on))))
        self.count_startup()
        self.dress()

    def dress(self):
        """Show the names and symbols of programs as far as they are known by now."""
        self.apps.setSortingEnabled(False)
        for t in (self.apps, self.startup):
            for row in range(t.rowCount()):
                cell = t.item(row, 0)
                path = cell.data(Qt.UserRole)
                name, symbol = self.programs.look(path) if path else (None, None)
                if t is self.startup or path:
                    cell.setIcon(symbol or self.plain)
                if t is self.apps and path:
                    cell.setText(name)
        self.apps.setSortingEnabled(True)

    def spare(self):
        """The rows of apps that can be switched off without missing them."""
        return [i for i, app in enumerate(self.entries) if app.on and about(app)[2] and (m.ADMIN or app.hive == m.USER)]

    def count_startup(self):
        spare = self.spare()
        for i in range(len(self.entries)):
            self.startup.item(i, 1).setText("꺼도 됨" if i in spare else "")
        on = sum(app.on for app in self.entries)
        self.start_count.setText(f"켜진 앱 {on}개" + (f" 중 {len(spare)}개는 꺼도 됩니다" if spare else "") if self.entries else
                                 "관리할 시작 앱 없음")
        self.spare_button.setText(f"꺼도 되는 앱 {len(spare)}개 모두 끄기" if spare else "꺼도 되는 앱 없음")
        self.spare_button.setEnabled(bool(spare))

    def set_start(self, row, on):
        app = self.entries[row]
        if app.hive == m.MACHINE and not m.ADMIN:
            self.reopen_as_admin()
            return self.load_startup()      # puts the switch back
        try:
            m.set_start_app(app, on)
        except (OSError, ValueError) as exc:
            self.error(f"{about(app)[0]} · {exc}")
            return self.load_startup()
        self.entries[row] = app._replace(on=on)     # the row stays where it is
        self.count_startup()
        self.remember({"start:" + app.name: not on})    # what was switched on is not offered again
        self.summary()

    def stop_spare(self):
        failed = []
        for i in self.spare():
            try:
                m.set_start_app(self.entries[i], False)
            except (OSError, ValueError) as exc:
                failed.append(f"{about(self.entries[i])[0]} · {exc}")
        self.load_startup()
        self.summary()
        if failed:
            self.error("\n".join(failed))

    # Apps and memory

    def compare_load(self):
        if not self.worker.isRunning():
            self.job(performance.sample, self.show_load, "시스템 부하 측정 중 · 약 5초")

    def show_load(self, current):
        try:
            last = performance.describe(json.loads(self.settings.value("loadBaseline", "")))
        except (ValueError, KeyError, TypeError):
            last = "저장한 측정값이 없습니다."
        box = QMessageBox(self)
        box.setWindowTitle("5초 평균 부하")
        box.setTextFormat(Qt.PlainText)
        box.setText(f"저장한 기준\n{last}\n\n이번 측정\n{performance.describe(current)}")
        box.setInformativeText("같은 앱을 켜고 부팅 후 비슷한 시간에 비교하세요. 기준은 다음 실행에도 유지됩니다.")
        save = box.addButton("이번 값을 기준으로 저장", QMessageBox.AcceptRole)
        box.addButton("닫기", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() == save:
            self.settings.setValue("loadBaseline", json.dumps(current))
        box.deleteLater()

    def toggle_focus(self):
        if self.focus.changed:
            self.check_focus(stop=True)
            return
        self.refresh_targets()
        paths = self.resting_apps()
        if not paths:
            return QMessageBox.information(self, "집중 모드", "대상 앱의 모든 창을 최소화하세요. 새 앱은 다시 검사 후 표시됩니다.")
        dialog = QDialog(self)
        dialog.setWindowTitle("집중 모드")
        layout = QVBoxLayout(dialog)
        note = QLabel("선택한 앱의 현재 보통 우선순위 프로세스만 낮춥니다. 창을 열면 복원됩니다. "
                      "통화, 녹화, 렌더링 등 지연에 민감한 앱은 제외하세요.")
        note.setWordWrap(True)
        layout.addWidget(note)
        area = QScrollArea()
        area.setWidgetResizable(True)
        content = QWidget()
        rows = QVBoxLayout(content)
        checks = {}
        ram = self.app_memory()
        for path in sorted(paths, key=lambda p: -ram.get(p, 0)):
            check = QCheckBox(f"{Path(path).name.replace('&', '&&')}  ·  {ram.get(path, 0):,.0f} MB")
            check.setToolTip(path)
            rows.addWidget(check)
            checks[path] = check
        rows.addStretch()
        area.setWidget(content)
        layout.addWidget(area)
        button(layout, "선택한 앱 우선순위 낮추기", dialog.accept, True)
        dialog.resize(480, 350)
        accepted = dialog.exec()
        chosen = {path for path, check in checks.items() if check.isChecked()}
        dialog.deleteLater()
        if accepted and chosen:
            self.refresh_targets()
            self.focus.lower(chosen & self.resting_apps().keys(), self.processes.values())
            self.check_focus()
            if not self.focus.changed:
                self.focus_note.setText("변경 가능한 프로세스가 없습니다. 창 상태와 권한을 확인하세요.")

    def check_focus(self, stop=False):
        keep = set()
        if not stop:
            managed = set(self.focus.changed.values())
            active = set()
            for pid, handles in window_map(include_dialogs=True).items():
                try:
                    path = psutil.Process(pid).exe()
                except (psutil.Error, OSError):
                    continue
                if path in managed:
                    if all(ct.windll.user32.IsIconic(wt.HWND(h)) for h in handles):
                        keep.add(path)
                    else:
                        active.add(path)
            keep -= active
        self.focus.restore(keep)
        count = len(self.focus.changed)
        self.focus_button.setText("집중 모드 해제" if count else "집중 모드")
        if count:
            self.focus_timer.start()
            self.focus_note.setText(f"프로세스 {count}개 복원 재시도 필요" if stop else
                                    f"프로세스 {count}개 관리 중 · 창을 다시 열면 해당 앱은 해제됩니다.")
        else:
            self.focus_timer.stop()
            self.focus_note.setText("집중 모드 종료 · 관리 중인 프로세스 없음")

    def check_windows(self):
        """Notice when an app was minimized or restored."""
        memory = self.tabs.currentIndex() == 3
        if (self.worker.isRunning() or not self.isVisible() or self.isMinimized()
                or (memory and self.memory_modes[1].isChecked())
                or QApplication.activeModalWidget() or QApplication.activePopupWidget()):
            return
        previous = self.allowed_windows, self.ready_windows, self.browsing
        self.refresh_targets()
        if previous != (self.allowed_windows, self.ready_windows, self.browsing):
            self.show_gpu() if memory else self.summary()

    def refresh_targets(self):
        self.allowed_windows = {}
        windows = window_map()
        visible = window_map(include_dialogs=True)
        active = set()
        for pid, handles in visible.items():
            proc = self.processes.get(pid)
            if not proc:
                continue
            try:
                path = proc.exe()
                if not path or not proc.is_running() or proc.username() != psutil.Process().username():
                    continue
                if Path(path).is_relative_to(Path(os.environ["SystemRoot"])):
                    continue
                if pid in windows:
                    self.allowed_windows[pid] = path
                if handles != windows.get(pid) or not all(ct.windll.user32.IsIconic(wt.HWND(h)) for h in handles):
                    active.add(path)
            except (psutil.Error, OSError):
                continue
        self.ready_windows = {pid: windows[pid] for pid, path in self.allowed_windows.items() if path not in active}
        self.browsing = self.caching()

    def caching(self):
        """Which of the browsers and apps whose cache was found are running."""
        labels = {label.casefold(): label for label in
                  {place.label.split(" · ")[0] for place, _, _ in self.rows if place.kind == "cache"}}
        return {labels[name] for program, pid, *_ in self.app_rows
                if (name := BROWSERS.get(program.lower(), program[:-4]).casefold()) in labels
                and self.processes[pid].is_running()}

    def resting_apps(self):
        """Apps of which every window is minimized, with the processes that own the windows."""
        apps = {}
        for pid, handles in self.ready_windows.items():
            apps.setdefault(self.allowed_windows[pid], []).append((self.processes[pid], handles))
        return apps

    def app_memory(self):
        """RAM in MB of every app that has a window, added up over all of its processes."""
        names, total = {Path(path).name.lower() for path in self.allowed_windows.values()}, {}
        for name, pid, _, ram in self.app_rows:
            if name.lower() in names:
                try:
                    path = self.processes[pid].exe()
                except (psutil.Error, OSError):
                    continue
                total[path] = total.get(path, 0) + ram
        return total

    def metrics(self, result):
        cpu, ram, devices, self.counters, self.app_rows, self.processes = result
        self.refresh_targets()
        self.used = ram.total - ram.available
        self.cards[0].setText(f"{cpu:.1f}%")
        self.cards[0].setToolTip("검사 시점의 CPU 사용률")
        self.cards[1].setText(f"{ram.percent}%")
        self.cards[1].setToolTip(f"메모리 사용량 {size(self.used)} / {size(ram.total)}")
        self.judge("CPU 바쁨", 0, cpu, 100)
        self.judge("RAM 부족", 1, self.used, ram.total)
        self.video = {str(key): capacity for key, (_, capacity) in devices.items()}
        previous = self.selector.currentData()
        self.selector.blockSignals(True)
        self.selector.clear()
        self.selector.addItem("모든 GPU 합계", "")
        for i, (key, (name, capacity)) in enumerate(devices.items()):
            suffix = f"   ·   전용 용량 {size(capacity)}" if capacity is not None else ""
            self.selector.addItem(f"{i+1}. {name}{suffix}", str(key))
        self.selector.setCurrentIndex(max(0, self.selector.findData(previous)))
        self.selector.blockSignals(False)
        self.selector.setVisible(len(devices) > 1)
        self.show_gpu()
        self.metrics_disk()

    def judge(self, trouble, row, used, total):
        """Fill the bar of a row of the side, and say above it what the PC lacks most."""
        self.tight[trouble] = dashboard.show_share(self.meters[row], used, total)
        found = next((name for name in ("공간 부족", "RAM 부족", "VRAM 부족", "CPU 바쁨") if self.tight.get(name)), "")
        self.verdict.setText(found or "여유 있음")
        dashboard.flag(self.verdict, "low", bool(found))

    def gpu_id(self):
        key = self.selector.currentData()
        return int(key) if key else None

    def show_gpu(self):
        details = self.memory_modes[1].isChecked()
        self.memory_guide.setText(
            "<b>모든 프로세스의 사용량</b>　시스템 프로세스도 포함된 조회 전용 화면입니다.<br>"
            "VRAM은 그래픽 전용 메모리입니다. 공유 메모리는 RAM의 일부입니다." if details else
            "<b>RAM 줄이기</b>　앱을 닫지 않고 RAM 사용량을 줄입니다. 열려 있는 창은 먼저 최소화합니다.<br>"
            "<b>창 닫기</b>　그래픽 메모리(VRAM)가 부족할 때 쓰세요. 먼저 작업을 저장하세요.")
        key = self.gpu_id()
        totals = gpu.totals(self.counters, key)
        total = totals.pop(None, None)
        count, devices = len({luid for luid, _, pid in self.counters if pid is None}), self.selector.count() - 1
        missing = [] if totals else ["앱별 정보 없음"]
        if key is not None and not total:
            missing.insert(0, "장치 합계 없음")
        elif key is None and count < max(1, devices):
            missing.insert(0, f"GPU {devices}개 중 {count}개만 측정" if count else "GPU 측정 불가")
        self.gpu_status.setText("  ·  ".join(missing))
        scope = "합계" if key is None else f"장치 {self.selector.currentIndex()}"
        self.cards[2].setText("측정 불가" if not total else size(total[0]+total[1]))
        self.cards[2].setToolTip("측정값 없음" if not total else f"{scope} · 전용 VRAM {size(total[0])} · 공유 RAM {size(total[1])}")
        capacity = [self.video[str(key)]] if key is not None else self.video.values()
        self.judge("VRAM 부족", 2, total[0] if total else 0, sum(filter(None, capacity)))     # some cards do not tell
        self.memory = (self.used, *total) if total else (self.used,)
        self.delta.setText(f"PC 전체에서 RAM {size(self.used)}" + (
            f"  ·  전용 VRAM {size(total[0])}  ·  공유 {size(total[1])} 사용 중" if total else
            " 사용 중  ·  그래픽 메모리 사용량을 측정할 수 없습니다."))
        comparing = self.before is not None
        if comparing:
            old_scope, old_values = self.before
            if old_scope != self.measured_scope():
                old_values = old_values[:1]
            changes = [f"{label} {(new-old)/1048576:+,.1f} MB" for label, old, new in
                       zip(["RAM", "VRAM", "공유 GPU"], old_values, self.memory)]
            self.delta.setText("사용량 변화  ·  " + "   /   ".join(changes))
            self.before = None
        grouped = not details and bool(self.processes)
        owners = {path: pid for pid, path in self.allowed_windows.items()}
        names = {Path(path).name.lower() for path in owners}
        rows = {}
        for name, pid, cpu, ram in self.app_rows:
            owner = pid
            if grouped:
                if name.lower() not in names:
                    continue
                try:
                    owner = owners.get(self.processes[pid].exe())
                except (psutil.Error, OSError):
                    continue
                if owner is None:
                    continue
            row = rows.setdefault(owner, [name, owner, 0, 0, None, None])
            row[2] = round(row[2] + cpu, 1)
            row[3] = round(row[3] + ram, 1)
            if pid in totals:
                for i, n in enumerate(totals[pid], 4):
                    row[i] = (row[i] or 0) + n
        for pid, row in rows.items():
            row[4:] = ["—" if v is None else round(v/1048576, 1) for v in row[4:]]
            if grouped:
                row.append("최소화됨" if pid in self.ready_windows else "창 열림")
        for column in (1, 2, 5):
            self.apps.setColumnHidden(column, grouped)
        self.apps.setColumnHidden(6, not grouped)
        self.apps.setColumnHidden(7, not grouped)
        self.apps.horizontalHeaderItem(0).setText("앱 이름" if grouped else "프로세스")
        self.apps.setSortingEnabled(False)
        fill(self.apps, list(rows.values()))
        self.apps.setSortingEnabled(True)
        if grouped:
            for i in range(self.apps.rowCount()):
                pid = int(self.apps.item(i, 1).text())
                path = self.allowed_windows[pid]
                title = self.programs.name(path)
                self.apps.item(i, 0).setToolTip(path)
                self.apps.item(i, 0).setData(Qt.UserRole, path)
                actions = QWidget()
                line = QHBoxLayout(actions)
                line.setContentsMargins(12, 6, 12, 6)
                line.setSpacing(8)
                aside = pid in self.ready_windows
                trim = button(line, "RAM 줄이기", lambda _, p=pid: self.trim_now(p), aside)
                trim.setAccessibleName(title + " RAM 줄이기")
                trim.setToolTip(("" if aside else "창을 모두 최소화한 다음 ")
                                + "앱을 닫지 않고 RAM을 줄입니다. 다시 사용할 때 잠시 느려질 수 있습니다.")
                close = button(line, "창 닫기", lambda _, p=pid: self.request_close(p))
                close.setAccessibleName(title + " 창 닫기")
                close.setToolTip("확인 후 앱에 창 닫기를 요청합니다. 강제 종료하지 않습니다.")
                line.setStretch(0, 6)       # the same widths in every row
                line.setStretch(1, 5)
                self.apps.setCellWidget(i, 7, actions)
            self.dress()
        resting = len(self.resting_apps())
        self.trim_button.setVisible(not details)
        self.trim_button.setEnabled(bool(resting))
        self.trim_button.setText(f"최소화한 앱 {resting}개 모두 줄이기" if resting else "최소화한 앱 없음")
        if not rows and not comparing:
            self.delta.setText("표시할 앱이 없습니다. 앱을 실행한 뒤 ‘다시 검사’를 누르세요.")

    def measured_scope(self):
        key = self.gpu_id()
        return {(luid, physical) for luid, physical, pid in self.counters
                if pid is None and (key is None or luid == key)}

    def trim_now(self, pid=None):
        """Reduce the RAM of one app, whose windows are minimized if necessary, or of all that are minimized."""
        if self.worker.isRunning():
            return
        path = self.allowed_windows.get(pid)
        targets = {app: owners[0] for app, owners in self.resting_apps().items() if pid is None or app == path}
        opened = set()
        if path and not targets:
            windows = {p: handles for p, handles in window_map().items() if self.allowed_windows.get(p) == path}
            if pid in windows:
                targets, opened = {path: (self.processes[pid], windows[pid])}, set().union(*windows.values())
        if not targets:
            return self.error("앱의 창을 찾을 수 없습니다. ‘다시 검사’를 누른 뒤 다시 시도하세요.")
        memory = self.app_memory()
        previous = sum(memory.get(app, 0) for app in targets)

        def done(result):
            count, metrics = result
            self.metrics(metrics)
            left = [ram for app, ram in self.app_memory().items() if app in targets]
            title = self.programs.name(path) if path else f"앱 {count}개"
            if not count:
                note = "줄이지 못했습니다. 최소화되지 않는 창이 있거나 권한이 없는 앱입니다."
            elif not left:
                note = "RAM 정리 완료 · 앱 사용량을 다시 측정할 수 없습니다."
            else:
                note = f"RAM {previous:,.1f} MB → {sum(left):,.1f} MB  ·  다시 사용하면 늘어날 수 있습니다."
            self.delta.setText(f"{title}  ·  {note}")

        def work():
            if opened:
                put_aside(opened)
            return trim_apps(list(targets.values())), usage()

        self.job(work, done, "RAM 줄이고 사용량 측정 중")

    def request_close(self, pid):
        proc = self.processes[pid]
        try:
            handles = close_targets(proc)
            if QMessageBox.question(self, "앱 닫기",
                    f"{self.programs.name(proc.exe())}의 창 {len(handles)}개를 닫을까요?\n먼저 작업을 저장하세요. 강제로 종료하지 않습니다.\n"
                    "앱이 백그라운드에 남으면 그래픽 메모리가 줄지 않을 수 있습니다.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            if close_targets(proc) != handles:
                return self.error("창이 변경되었습니다. 새로고침하세요.")
            for hwnd in handles:
                owner = wt.DWORD()
                ct.windll.user32.GetWindowThreadProcessId(wt.HWND(hwnd), ct.byref(owner))
                if owner.value != proc.pid or not ct.windll.user32.PostMessageW(wt.HWND(hwnd), 0x0010, 0, 0):
                    return self.error("창 닫기 요청이 거부되었습니다.")
            self.before = (self.measured_scope(), self.memory)

            def done(metrics):
                self.metrics(metrics)
                self.delta.setText("창 닫기 요청 전송  ·  " + self.delta.text())

            self.job(usage, done, "닫기 요청 후 측정 중…")
        except (OSError, psutil.Error, ValueError) as e:
            self.error(str(e))

    def metrics_disk(self):
        try:
            disk = psutil.disk_usage(os.environ["SystemDrive"] + "\\")
            free = disk.free
            self.disk_label.setText(os.environ["SystemDrive"] + " 여유")
        except (KeyError, OSError):
            self.cards[3].setText("디스크 측정 불가")
            return
        self.cards[3].setText(size(free))
        self.judge("공간 부족", 3, disk.total - free, disk.total)
        self.cards[3].setToolTip(f"시스템 드라이브 여유 공간 {size(free)} / {size(disk.total)}")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    korean = QTranslator(app)       # for the buttons and menus that Qt itself provides
    korean.load("qtbase_ko", QLibraryInfo.path(QLibraryInfo.TranslationsPath))
    app.installTranslator(korean)
    window = Dashboard()
    window.show()
    sys.exit(app.exec())

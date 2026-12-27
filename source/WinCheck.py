import os
import sys
import time
import ctypes as ct
from ctypes import wintypes as wt
import gpu
import dashboard
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import psutil
from PySide6.QtCore import Qt, QThread, Signal, QSettings, QTimer
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox, QFileDialog,
    QAbstractItemView, QComboBox, QCheckBox, QLineEdit, QFrame, QProgressBar, QSizePolicy,
    QDialog, QDialogButtonBox, QScrollArea)
import maintenance as m
import tuning


def size(n):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024 or unit == "TB":
            return f"{n:,.1f} {unit}"
        n /= 1024


def modified_date(ns):
    try:
        return time.strftime("%Y-%m-%d", time.localtime(ns / 1e9))
    except (OSError, ValueError, OverflowError):
        return "날짜 미상"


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


def run_plan(files, startup, windows, minimized=(), progress=lambda text: None):
    paused = sent = 0
    progress("선택한 앱과 메모리 정리 중")
    trimmed = trim_apps(minimized)
    skipped = len(minimized) - trimmed
    for proc, expected, _ in windows:
        try:
            if not still_minimized(proc, expected):
                skipped += 1
                continue
            for handle in expected:
                pid = wt.DWORD()
                hwnd = wt.HWND(handle)
                ct.windll.user32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
                if (pid.value == proc.pid and ct.windll.user32.IsIconic(hwnd)
                        and ct.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)):
                    sent += 1
                else:
                    skipped += 1
        except (ValueError, psutil.Error, OSError):
            skipped += 1
    for entry in startup:
        try:
            m.set_start_app(entry, False)
            paused += 1
        except (OSError, ValueError):
            skipped += 1
    progress("선택한 파일 정리 중")
    count, removed = m.clean(files)
    remaining = m.scan()
    progress("메모리 다시 측정 중")
    return count, removed, paused, sent, skipped + len(files)-count, remaining, usage(), trimmed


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


def drives():
    mask = ct.windll.kernel32.GetLogicalDrives()
    result = []
    for index in range(26):
        if not mask & (1 << index):
            continue
        root = chr(65 + index) + ":\\"
        if ct.windll.kernel32.GetDriveTypeW(root) not in (2, 3):
            continue
        try:
            disk = psutil.disk_usage(root)
        except OSError:
            continue
        if disk.total:
            result.append((root, disk))
    return result


class RecycleInfo(ct.Structure):
    _fields_ = [("length", wt.DWORD), ("size", ct.c_longlong), ("items", ct.c_longlong)]


def recycle_info(root):
    if not root or len(root) != 3 or root[0] not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" or root[1:] != ":\\":
        return None
    info = RecycleInfo(ct.sizeof(RecycleInfo))
    if ct.windll.shell32.SHQueryRecycleBinW(root, ct.byref(info)) == 0:
        return info


class Worker(QThread):
    progress = Signal(str)

    def run(self):
        self.failure = None
        self.cancelled = False
        try:
            self.value = self.task()
        except InterruptedError:
            self.cancelled = True
        except Exception as exc:
            self.failure = str(exc)


def button(layout, title, slot, primary=False):
    b = QPushButton(title)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(slot)
    b.setCursor(Qt.PointingHandCursor)
    layout.addWidget(b)
    return b


def table(layout, labels, stretch):
    t = QTableWidget(0, len(labels))
    t.setWordWrap(False)
    t.setHorizontalHeaderLabels(labels)
    t.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.Stretch)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(40)
    t.setTextElideMode(Qt.ElideMiddle)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    layout.addWidget(t, 1)
    return t


def fill(t, rows, check=False):
    t.setRowCount(0)
    t.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            item = QTableWidgetItem()
            item.setData(Qt.DisplayRole, value)
            item.setToolTip(str(value))
            if check and j == 0:
                item.setCheckState(Qt.Unchecked)
            t.setItem(i, j, item)


class Dashboard(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("WinCheck  ·  Windows 최적화" + ("  (관리자)" if m.ADMIN else ""))
        self.setWindowIcon(dashboard.icon("logo"))
        self.setObjectName("window")
        self.resize(832, 550)
        self.setMinimumSize(742, 510)
        self.worker = Worker(self)
        self.worker.finished.connect(self.finished)
        frame = QHBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.setSpacing(0)
        self.tabs = QStackedWidget()
        dashboard.sidebar(self, frame)
        main = QVBoxLayout()
        frame.addLayout(main, 1)
        main.setContentsMargins(18, 14, 18, 16)
        main.setSpacing(12)
        head = QHBoxLayout()
        main.addLayout(head)
        head.addWidget(self.page_name)
        head.addStretch()
        self.status = QLabel(objectName="muted")
        self.spinner = dashboard.Spinner()
        head.addWidget(self.spinner)
        head.addWidget(self.status)
        self.worker.progress.connect(self.show_stage)
        self.refresh = button(head, "다시 검사", self.reload)
        self.refresh.setIcon(dashboard.icon("reload"))
        main.addWidget(self.tabs, 1)
        self.last_result = None
        self.skipped_actions = set()
        self.pending = {}
        self.minimized = {}
        self.allowed_windows = {}
        self.ready_windows = {}
        self.settings = QSettings("WinCheck", "Preferences")
        self.remembered = set(self.settings.value("closePaths", [], type=list))
        self.trim_paths = set(self.settings.value("trimPaths", [], type=list))
        self.excluded = set()
        self.disabled_groups = {"cache", "report"}
        self.rows = []
        self.visible_files = []
        self.entries = []
        self.scan_errors = 0
        self.problems = []
        self.untuned = []
        dashboard.home(self)
        self.admin_link.setVisible(not m.ADMIN)
        layout = self.page("파일 정리", "이름을 눌러 선택을 바꾸세요. 여기서는 화면에 보이는 체크된 항목만 삭제합니다.")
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
        for label, kind in [("모든 종류", ""), ("임시 파일", "temp"), ("브라우저 캐시", "cache"), ("오류 기록", "report")]:
            self.file_filter.addItem(label, kind)
        self.file_filter.currentIndexChanged.connect(self.filter_files)
        self.file_drive = QComboBox()
        self.file_drive.addItem("모든 드라이브", "")
        self.file_drive.currentIndexChanged.connect(self.filter_files)
        bar.addWidget(self.file_drive)
        bar.addWidget(self.file_filter)
        self.toggle_button = button(bar, "모두 선택", self.toggle)
        self.files = table(layout, ["이름", "크기", "수정일", "위치"], 3)
        self.files.setItemDelegateForColumn(0, dashboard.CheckColumn(self.files))
        self.files.setColumnWidth(0, 204)
        self.files.setColumnWidth(1, 84)
        self.files.setColumnWidth(2, 100)
        self.files.itemChanged.connect(self.summary)
        self.no_files = QLabel("선택한 조건에 맞는 파일이 없습니다.", objectName="muted")
        self.no_files.setAlignment(Qt.AlignCenter)
        self.no_files.hide()
        layout.addWidget(self.no_files, 1)
        bar = self.bottom_bar(layout)
        self.total = QLabel("검사 전")
        bar.addWidget(self.total, 1, Qt.AlignCenter)
        self.delete = button(bar, "선택 항목 영구 삭제", self.remove)
        self.delete.setObjectName("danger")
        self.delete.setEnabled(False)

        layout = self.page("시작 앱", "로그인할 때 자동으로 열지 않을 앱을 선택하세요. 지금 실행 중인 앱은 그대로 유지됩니다.")
        self.startup = table(layout, ["앱 이름", "로그인 시", "자동 실행을 끄면"], 2)
        self.startup.setItemDelegateForColumn(0, dashboard.CheckColumn(self.startup))
        self.startup.setColumnWidth(0, 163)
        self.startup.setColumnWidth(1, 123)
        bar = self.bottom_bar(layout)
        self.startup.itemChanged.connect(self.summary)
        self.start_count = QLabel("앱을 선택하세요", objectName="muted")
        bar.addWidget(self.start_count, 1, Qt.AlignCenter)
        self.restore = button(bar, "다시 켜기", lambda: self.change(True))
        self.pause = button(bar, "자동 실행 끄기", lambda: self.change(False), True)

        layout = self.page("메모리", "")
        bar = QHBoxLayout()
        layout.addLayout(bar)
        modes = QFrame(objectName="modes")
        bar.addWidget(modes)
        choices = QHBoxLayout(modes)
        choices.setContentsMargins(3, 3, 3, 3)
        choices.setSpacing(2)
        self.memory_modes = []
        for title in ("지금 정리", "빠른 정리 설정", "상세 사용량"):
            mode = button(choices, title, self.show_gpu)
            mode.setCheckable(True)
            mode.setAutoExclusive(True)
            self.memory_modes.append(mode)
        self.memory_modes[0].setChecked(True)
        self.selector = QComboBox()
        self.selector.setAccessibleName("사용량을 표시할 그래픽 카드")
        self.selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.currentIndexChanged.connect(self.show_gpu)
        bar.addWidget(self.selector, 1)
        self.memory_guide = QLabel(objectName="guide")
        self.memory_guide.setWordWrap(True)
        layout.addWidget(self.memory_guide)
        self.apps = table(layout, ["앱 이름", "PID", "CPU %", "RAM (MB)", "VRAM (MB)", "공유 (MB)", "창 상태", "실행"], 0)
        self.apps.setAccessibleName("메모리 사용량과 앱별 작업")
        self.apps.verticalHeader().setDefaultSectionSize(44)
        self.apps.setSelectionMode(QAbstractItemView.SingleSelection)
        for i, width in enumerate([59, 57, 83, 88, 79, 80], 1):
            self.apps.setColumnWidth(i, width)
        self.apps.sortItems(3, Qt.DescendingOrder)
        self.delta = QLabel(objectName="muted")
        self.delta.setTextFormat(Qt.PlainText)
        self.delta.setWordWrap(True)
        layout.addWidget(self.delta)
        bar = self.bottom_bar(layout)
        bar.addStretch()
        self.gpu_status = QLabel(objectName="small")
        bar.addWidget(self.gpu_status)
        self.planned = button(bar, "등록 목록", self.manage_apps)
        self.planned.hide()
        self.window_timer = QTimer(self, interval=1200)
        self.window_timer.timeout.connect(self.check_windows)
        self.before = None
        self.processes = {}
        self.app_rows = []
        self.counters = {}
        self.used = 0
        layout = self.page("드라이브", "분석 결과에서 폴더를 한 번 누르면 삭제할 수 있고, 두 번 누르면 안으로 들어갑니다.")
        panel = QFrame(objectName="panel")
        layout.addWidget(panel)
        capacity = QVBoxLayout(panel)
        capacity.setContentsMargins(14, 11, 14, 12)
        line = QHBoxLayout()
        capacity.addLayout(line)
        self.drives = QComboBox()
        self.drives.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        line.addWidget(self.drives, 1)
        self.drives.currentIndexChanged.connect(self.drive_changed)
        button(line, "폴더 선택", self.choose_folder)
        self.analyze = button(line, "드라이브 분석", self.scan_drive, True)
        self.disk_bar = QProgressBar()
        self.disk_bar.setObjectName("capacity")
        self.disk_bar.setTextVisible(False)
        self.disk_bar.setFixedHeight(8)
        capacity.addWidget(self.disk_bar)
        self.capacity_note = QLabel(objectName="muted")
        capacity.addWidget(self.capacity_note)
        self.location = QFrame()
        layout.addWidget(self.location)
        path_bar = QHBoxLayout(self.location)
        path_bar.setContentsMargins(0,0,0,0)
        self.up = button(path_bar, "상위 폴더", lambda: self.open_folder(self.folder_path.parent))
        self.folder_path = None
        self.folder = QLabel()
        self.folder.setTextFormat(Qt.PlainText)
        self.folder.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        path_bar.addWidget(self.folder, 1)
        self.enter = button(path_bar, "하위 분석", self.open_selected)
        self.folder_delete = button(path_bar, "폴더 삭제…", self.delete_selected_folder)
        self.folder_delete.setObjectName("danger")
        self.folder_delete.setIcon(dashboard.icon("bin", "#b9314c"))
        self.space_rows = []
        self.space_stamps = {}
        self.space_summary = ""
        self.space = table(layout, ["폴더", "파일 수", "파일 용량", "비중"], 0)
        self.space.setItemDelegateForColumn(3, dashboard.SpaceBar(self.space))
        self.space.setColumnWidth(2, 111)
        self.space.setColumnWidth(3, 115)
        self.space.cellDoubleClicked.connect(self.descend)
        self.space.setSelectionMode(QAbstractItemView.SingleSelection)
        self.space.itemSelectionChanged.connect(self.space_selection)
        self.drive_tip = QFrame(objectName="panel")
        tip = QVBoxLayout(self.drive_tip)
        tip.setAlignment(Qt.AlignCenter)
        self.tip_icon = QLabel()
        self.tip_icon.setPixmap(dashboard.icon("drive","#5060d9").pixmap(44,44))
        self.tip_title = QLabel(objectName="heading")
        self.tip_text = QLabel(objectName="muted")
        self.tip_text.setWordWrap(True)
        self.tip_text.setMinimumWidth(368)
        for widget in (self.tip_icon, self.tip_title, self.tip_text):
            widget.setAlignment(Qt.AlignCenter)
            tip.addWidget(widget)
        layout.addWidget(self.drive_tip, 1)
        self.space_total = QLabel(objectName="muted")
        self.space_total.setTextFormat(Qt.PlainText)
        self.space_total.setWordWrap(True)
        layout.addWidget(self.space_total)
        bottom = QHBoxLayout()
        layout.addLayout(bottom)
        bottom.addWidget(QLabel("공간 확보", objectName="strong"))
        bottom.addStretch()
        self.review = button(bottom, "정리 파일 보기", self.review_drive)
        self.bin_button = button(bottom, "휴지통", self.empty_drive_bin)
        self.bin_button.setObjectName("danger")
        layout = self.page("Windows 최적화", "")
        self.advice = QLabel("Windows 설정을 확인하고 있습니다.", objectName="guide")
        self.advice.setWordWrap(True)
        layout.addWidget(self.advice)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rows = QWidget(objectName="settings")
        self.setting_rows = QVBoxLayout(rows)
        self.setting_rows.setContentsMargins(0, 2, 0, 2)
        self.setting_rows.setSpacing(0)
        area.setWidget(rows)
        layout.addWidget(area, 1)
        bar = self.bottom_bar(layout)
        bar.addStretch()
        self.tune = button(bar, "권장 설정 적용", self.apply_recommended, True)
        self.load_drives()
        self.tabs.currentChanged.connect(self.page_changed)
        self.tabs.setCurrentIndex(0)
        self.reload()

    def page(self, name, note):
        page = QWidget()
        self.tabs.addWidget(page)
        page.setWindowTitle(name)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        if note:
            hint = QLabel(note, objectName="muted")
            hint.setWordWrap(True)
            layout.addWidget(hint)
        return layout

    def bottom_bar(self, layout):
        bar = QHBoxLayout()
        layout.addLayout(bar)
        back = button(bar, "빠른 정리", lambda: self.tabs.setCurrentIndex(0))
        back.setIcon(dashboard.icon("back"))
        return bar

    def page_changed(self, index):
        if index == 3:
            if not self.worker.isRunning():
                self.refresh_targets()
                self.show_gpu()
            self.window_timer.start()
        else:
            self.window_timer.stop()
        if index == 4 and not self.worker.isRunning():
            self.load_drives()
        if index == 5 and not self.worker.isRunning():
            self.show_settings()
        if index == 0 and self.refresh.isEnabled() and not self.worker.isRunning():
            self.refresh_targets()
            self.summary()
        if self.refresh.isEnabled() and not self.worker.isRunning():
            self.refresh.setText("새로고침" if index == 4 else "다시 검사")

    def load_drives(self):
        current = self.drives.currentData()
        self.disks = dict(drives())
        self.drives.blockSignals(True)
        self.drives.clear()
        for root, disk in self.disks.items():
            self.drives.addItem(f"{root[:2]}   여유 {size(disk.free)} / {size(disk.total)}", root)
            if self.file_drive.findData(root[:2]) < 0:
                self.file_drive.addItem(root[:2], root[:2])
        self.drives.setCurrentIndex(max(0, self.drives.findData(current)))
        self.drives.blockSignals(False)
        if not current or current != self.drives.currentData():
            self.drive_changed()
        self.update_capacity()
        self.review_size()

    def update_capacity(self):
        disk = self.disks.get(self.drives.currentData())
        self.disk_bar.setVisible(bool(disk))
        if disk:
            used = disk.total - disk.free
            percent = round(100 * used / max(1, disk.total))
            self.disk_bar.setValue(percent)
            self.capacity_note.setText(f"{percent}% 사용 중   ·   사용 {size(used)}   ·   여유 {size(disk.free)}")
        else:
            self.capacity_note.setText("연결된 로컬 드라이브가 없습니다.")

    def space_message(self, title, text):
        self.space.hide()
        self.location.hide()
        self.space_total.hide()
        self.tip_title.setText(title)
        self.tip_text.setText(text)
        self.drive_tip.show()

    def drive_changed(self):
        self.folder_path = None
        self.space.setRowCount(0)
        self.up.setEnabled(False)
        root = self.drives.currentData()
        self.analyze.setEnabled(bool(root))
        self.update_capacity()
        self.space_message("큰 폴더 찾기" if root else "드라이브를 연결하세요",
                           "위에서 드라이브를 선택하고 ‘드라이브 분석’을 누르세요." if root else "연결한 뒤 새로고침하세요.")
        self.review_size()

    def review_size(self):
        root = self.drives.currentData()
        drive = (root or "")[:2]
        info = recycle_info(root)
        self.bin_button.setVisible(info is not None)
        if info is not None:
            self.bin_button.setText(f"휴지통 비우기…  {size(info.size)}")
            self.bin_button.setEnabled(info.items > 0)
            self.bin_button.setToolTip("원클릭 관리에 포함되지 않습니다. 비우기 전에 확인합니다.")
        n = sum(stamp[0] for _, path, stamp in self.rows if path.drive.upper() == drive)
        self.review.setEnabled(bool(n))
        self.review.setText(f"정리 후보 보기   {size(n)}" if n else "정리 후보 없음")

    def empty_drive_bin(self):
        root = self.drives.currentData()
        info = recycle_info(root)
        if not info or not info.items:
            return self.review_size()
        answer = QMessageBox.warning(self, f"{root[:2]} 휴지통 비우기",
            f"{root[:2]} 드라이브 휴지통의 {info.items:,}개 항목({size(info.size)})을 모두 영구 삭제할까요?\n"
            "휴지통에서 복원할 수 없게 됩니다. 필요한 파일이 있는지 먼저 확인하세요.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        current = recycle_info(root)
        if (not current or root != self.drives.currentData() or
                (info.size, info.items) != (current.size, current.items)):
            self.review_size()
            return self.error("휴지통 내용이 바뀌어 작업을 중단했습니다.")
        result = ct.windll.shell32.SHEmptyRecycleBinW(wt.HWND(self.winId()), root, 0)
        if result not in (0, 1, -2147023673):
            self.error("휴지통을 모두 비우지 못했습니다. 남은 항목을 확인하세요.")
        self.load_drives()
        self.metrics_disk()
        self.drive_changed()

    def review_drive(self):
        self.search.clear()
        self.file_drive.setCurrentIndex(self.file_drive.findData(self.drives.currentData()[:2]))
        self.file_filter.setCurrentIndex(0)
        self.tabs.setCurrentIndex(1)

    def scan_drive(self):
        self.open_folder(self.drives.currentData())

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "용량을 분석할 폴더 선택")
        self.open_folder(path)

    def descend(self, row, column):
        if self.folder_path and 0 <= row < len(self.space_rows):
            self.open_folder(m.folder_path(self.folder_path, self.space_rows[row][0]))

    def selected_folder(self):
        rows = self.space.selectionModel().selectedRows()
        if not self.folder_path or len(rows) != 1 or rows[0].row() >= len(self.space_rows):
            return
        name, amount, count = self.space_rows[rows[0].row()]
        path = m.folder_path(self.folder_path, name)
        if path:
            return path, self.space_stamps.get(name), amount, count

    def space_selection(self):
        target = self.selected_folder()
        self.enter.setEnabled(bool(target))
        self.folder_delete.setEnabled(bool(target and isinstance(target[1], tuple)))
        hint = "삭제할 폴더를 선택하세요."
        if target:
            path, stamp, amount, count = target
            hint = f"선택한 폴더  ·  파일 {count:,}개  ·  {size(amount)}" if isinstance(stamp, tuple) else stamp
        self.folder_delete.setToolTip(hint)
        self.space_total.setText(hint if target else self.space_summary)

    def open_selected(self):
        if target := self.selected_folder():
            self.open_folder(target[0])

    def folder_choice(self, path, amount, count, failed):
        box = QMessageBox(self)
        box.setWindowTitle("휴지통 이동 실패" if failed else "폴더 삭제")
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.PlainText)
        title = "휴지통으로 옮기지 못했습니다. 영구 삭제할까요?" if failed else "이 폴더와 안의 모든 항목을 삭제할까요?"
        box.setText(f"{title}\n\n{path}\n\n파일 {count:,}개  ·  {size(amount)}")
        box.setInformativeText("영구 삭제하면 휴지통에서 복원할 수 없습니다.")
        trash = None if failed else box.addButton("휴지통으로 보내기", QMessageBox.AcceptRole)
        erase = box.addButton("영구 삭제", QMessageBox.DestructiveRole)
        erase.setStyleSheet("color:#b9314c;border-color:#efb0bc")
        cancel = box.addButton("취소", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        if box.clickedButton() == erase:
            return "erase"
        if trash and box.clickedButton() == trash:
            return "trash"

    def delete_selected_folder(self):
        target = self.selected_folder()
        if target and isinstance(target[1], tuple):
            self.confirm_folder(target)

    def confirm_folder(self, target, failed=False):
        path, _, amount, count = target
        choice = self.folder_choice(path, amount, count, failed)
        if choice not in ("trash", "erase"):
            return
        if self.worker.isRunning() or self.selected_folder() != target or path.anchor.upper() != self.drives.currentData():
            return self.error("선택한 폴더가 변경되어 중단했습니다. 다시 선택하세요.")
        permanent = choice == "erase"

        def done(moved):
            if not moved:
                QTimer.singleShot(0, lambda: self.confirm_folder(target, True))
                return
            self.show_space(([row for row in self.space_rows if row[0] != path.name],
                             self.space_skipped, self.space_stamps))
            note = "영구 삭제했습니다." if permanent else "휴지통으로 보냈습니다. 휴지통을 비우면 공간이 확보됩니다."
            self.space_total.setText(f"{path.name}  ·  {size(amount)}  ·  {note}")
            self.display_files(([row for row in self.rows if not row[1].is_relative_to(path)], self.scan_errors))
            self.load_drives()
            self.metrics_disk()

        self.job(lambda: m.remove_folder(*target, permanent=permanent), done,
                 "폴더 영구 삭제 중" if permanent else "휴지통으로 이동 중")

    def open_folder(self, path):
        if not path:
            return
        drive = self.drives.findData(Path(path).anchor.upper())
        if drive < 0:
            return self.error("연결된 로컬 드라이브에서 폴더를 선택하세요.")
        self.drives.setCurrentIndex(drive)
        self.folder_path = Path(path)
        self.up.setEnabled(self.folder_path.parent != self.folder_path)
        self.folder.setToolTip(str(self.folder_path))
        self.folder.setText(self.folder.fontMetrics().elidedText(str(self.folder_path), Qt.ElideMiddle, 235))
        self.analyze_folder()

    def analyze_folder(self):
        self.space.setRowCount(0)
        self.space_message(f"{self.folder_path.drive} 폴더별 용량 계산 중…", "분석을 중지해도 파일은 그대로 유지됩니다.")
        self.job(lambda: m.folder_report(self.folder_path, self.worker.isInterruptionRequested),
                 self.show_space, f"{self.folder_path.drive} 분석 중…")
        self.refresh.setEnabled(True)
        self.refresh.setText("분석 중지")
        self.refresh.setIcon(dashboard.icon("close"))

    def show_space(self, result):
        rows, skipped, self.space_stamps = result
        self.space_rows = rows
        self.space_skipped = skipped
        self.space.show()
        self.location.show()
        self.space_total.show()
        self.drive_tip.hide()
        total = sum(n for _, n, _ in rows)
        fill(self.space, [(name, f"{count:,}", size(n), f"{n/total:.1%}" if total else "0%")
                          for name, n, count in rows])
        folder_icon = dashboard.icon("folder", "#5b69db")
        for i, (_, n, _) in enumerate(rows):
            if rows[i][0] != m.FILE_SUMMARY:
                self.space.item(i, 0).setIcon(folder_icon)
                self.space.item(i, 0).setToolTip(str(self.folder_path / rows[i][0]))
            self.space.item(i, 3).setData(Qt.UserRole, n/total if total else 0)
        count = sum(c for _, _, c in rows)
        self.space_summary = f"파일 {count:,}개  ·  {size(total)}  ·  제외 {skipped:,}건"
        self.space_selection()

    def error(self, text):
        QMessageBox.warning(self, "작업 확인", text)

    def show_stage(self, title):
        self.status.setText(title)
        if self.callback in (self.overview, self.optimized):
            self.amount.setText(title + "…")

    def job(self, task, callback, title):
        self.callback = callback
        if callback == self.overview:
            self.caption.setText("임시 파일 · 앱 · Windows 설정")
            self.note.setText("파일을 삭제하거나 앱을 닫지 않고 확인합니다.")
        self.show_stage(title.rstrip("…"))
        self.spinner.start()
        self.note.setToolTip("")
        if callback in (self.overview, self.optimized):
            self.run_button.setText("정리 중…" if callback == self.optimized else "검사 중…")
        self.run_button.setEnabled(False)
        for i in range(self.tabs.count()):
            self.tabs.widget(i).setEnabled(False)
        self.refresh.setEnabled(False)
        self.delete.setEnabled(False)
        self.worker.task = task
        self.worker.start()

    def finished(self):
        self.spinner.stop()
        self.refresh.setIcon(dashboard.icon("reload"))
        self.refresh.setText("새로고침" if self.tabs.currentIndex() == 4 else "다시 검사")
        self.files.setEnabled(True)
        try:
            if self.worker.failure is not None:
                raise RuntimeError(self.worker.failure)
            if self.worker.cancelled:
                self.space_message("분석을 중지했습니다", "파일은 변경되지 않았습니다.")
                self.status.setText("분석 중지됨")
            else:
                self.callback(self.worker.value)
                self.status.setText(time.strftime("%H:%M:%S 기준"))
        except Exception as exc:
            self.before = None
            if self.callback == self.show_space:
                self.space_message("분석을 완료하지 못했습니다", "폴더 접근 권한을 확인한 후 다시 시도하세요.")
            self.status.setText("작업 실패 · 새로고침하세요")
            self.error(str(exc))
        for i in range(self.tabs.count()):
            self.tabs.widget(i).setEnabled(True)
        self.refresh.setEnabled(True)
        self.summary()
        if self.last_result:
            report, removed = self.last_result
            self.caption.setText("빠른 정리 결과")
            self.amount.setText(f"{size(removed)} 삭제" if removed else "작업 결과")
            self.note.setText(report)
            self.note.setToolTip(report)
            self.run_button.setDisabled(True)
            self.run_button.setText("처리 완료")
            self.last_result = None

    def closeEvent(self, event):
        if self.worker.isRunning():
            reading = self.callback in (self.overview, self.metrics, self.show_space)
            if reading:
                self.worker.requestInterruption()
                self.worker.finished.connect(self.close)
            self.status.setText("검사를 멈추고 닫는 중…" if reading else "작업이 끝난 뒤 닫아 주세요.")
            event.ignore()

    def reload(self):
        if self.worker.isRunning():
            if self.callback == self.show_space:
                self.worker.requestInterruption()
                self.refresh.setEnabled(False)
                self.status.setText("분석 중지 중…")
            return
        if self.tabs.currentIndex() == 4:
            self.load_drives()
            return self.analyze_folder() if self.folder_path else None
        if self.tabs.currentIndex() == 3:
            return self.job(usage, self.metrics, "메모리 사용량 측정 중")
        def inspect():
            with ThreadPoolExecutor(max_workers=2) as pool:
                files, problems = pool.submit(m.scan), pool.submit(tuning.checks)
                metrics = usage()
                return files.result(), metrics, problems.result()
        self.job(inspect, self.overview, "정리할 항목 찾는 중")

    def overview(self, result):
        files, metrics, self.problems = result
        self.load_startup()
        self.display_files(files)
        self.metrics(metrics)
        self.show_settings()

    def show_settings(self):
        """Read the settings again; they may have been changed in Windows in the meantime."""
        while self.setting_rows.count():
            if old := self.setting_rows.takeAt(0).widget():
                old.hide()
                old.deleteLater()
        rows = tuning.settings()
        for title, advice, target in self.problems:
            self.setting_rows.addWidget(dashboard.setting_row(
                title, advice, "", "열기" if target else "", lambda _, t=target: self.open_tool(t), "확인 필요", True))
        for row in rows:
            self.setting_rows.addWidget(dashboard.setting_row(
                row.title, row.note, row.state, row.action, lambda _, r=row: self.change_setting(r),
                "권장" if row.recommended else ""))
        for title, note, target in [
                ("드라이브 최적화", "SSD의 TRIM과 하드디스크 조각 모음은 Windows가 매주 알아서 합니다. 직접 실행할 수도 있습니다.",
                 "dfrgui.exe"),
                ("업데이트 잔여 파일", "이전 Windows와 업데이트 파일은 Windows의 저장소 화면에서 안전하게 지울 수 있습니다.",
                 "ms-settings:storagesense")]:
            self.setting_rows.addWidget(dashboard.setting_row(
                title, note, "", "열기", lambda _, t=target: self.open_tool(t)))
        self.setting_rows.addStretch()
        self.untuned = [row for row in rows if row.recommended and not row.tuned]
        count, found = len(self.untuned), len(self.problems)
        self.tune.setText(f"권장 설정 {count}개 적용" if count else "권장 설정 적용됨")
        self.tune.setEnabled(bool(count))
        self.tune_summary.setText((f"확인이 필요한 점 {found}개  ·  " if found else "") + (
            f"적용할 권장 설정 {count}개" if count else "권장 설정이 모두 적용되어 있습니다"))
        self.advice.setText(
            (f"<b>점검 결과</b>　확인이 필요한 점이 {found}개 있습니다. 목록 맨 위를 보세요.<br>" if found else
             "<b>점검 결과</b>　여유 공간, 재시작, TRIM, 자동 최적화, 가상 메모리에서 문제를 찾지 못했습니다.<br>")
            + "바꾸기 전 값을 저장해 두므로 <b>되돌리기</b>를 누르면 원래대로 돌아갑니다.")

    def open_tool(self, target):
        if target == "drives":
            return self.tabs.setCurrentIndex(4)
        try:
            os.startfile(target if target.startswith("ms-settings:") else m.WINDOWS / "System32" / target)
        except OSError as exc:
            if exc.winerror != 1223:    # cancelled by the user
                self.error(str(exc))

    def change_setting(self, row):
        if row.admin and not m.ADMIN:
            return self.reopen_as_admin()
        if row.key == "hibernation" and not row.tuned and QMessageBox.question(
                self, "최대 절전 파일 끄기", f"{row.note}\n\nPC가 켜지는 시간이 조금 길어질 수 있습니다. 끌까요?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.change_settings([row], not row.tuned)

    def apply_recommended(self):
        rows = self.untuned
        names = "\n".join(f"· {row.title}: {row.action}" for row in rows)
        if rows and QMessageBox.question(self, "권장 설정 적용", f"{names}\n\n적용할까요? 하나씩 되돌릴 수 있습니다.",
                                         QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) == QMessageBox.Yes:
            self.change_settings(rows, True)

    def change_settings(self, rows, tune):
        for row in rows:
            try:
                tuning.change(row.key, tune)
            except Exception as exc:
                self.error(f"{row.title} · {exc}")
        self.show_settings()
        self.metrics_disk()

    def reopen_as_admin(self):
        if self.worker.isRunning():
            return
        if not m.can_elevate():
            return self.error("관리자 계정으로 Windows에 로그인한 뒤 사용할 수 있습니다.")
        if QMessageBox.question(self, "관리자 권한으로 다시 열기",
                "Windows 임시 폴더와 오류 덤프, 모든 사용자에게 적용되는 시작 앱, 최대 절전 파일은 관리자 권한이 필요합니다.\n\n"
                "WinCheck를 관리자 권한으로 다시 열까요?", QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) != QMessageBox.Yes:
            return
        # The new process must unpack its own files instead of using those of this one.
        os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        script = "" if getattr(sys, "frozen", False) else f'"{os.path.abspath(__file__)}"'
        if ct.windll.shell32.ShellExecuteW(None, "runas", sys.executable, script, None, 1) > 32:
            self.close()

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
        self.summary()

    def view_group(self, kind):
        self.search.clear()
        self.file_drive.setCurrentIndex(0)
        self.file_filter.setCurrentIndex(max(0, self.file_filter.findData(kind)))
        self.tabs.setCurrentIndex(1)

    def filter_files(self):
        kind = self.file_filter.currentData()
        drive = self.file_drive.currentData()
        search = self.search.text().strip().casefold()
        self.visible_files = [i for i, (place, path, _) in enumerate(self.rows)
                              if (not kind or place.kind == kind) and (not drive or path.drive.upper() == drive)
                              and (not search or search in str(path).casefold())]
        visible = set(self.visible_files)
        for i in range(len(self.rows)):
            self.files.setRowHidden(i, i not in visible)
        self.files.setVisible(bool(visible))
        self.no_files.setVisible(not visible)
        self.no_files.setText("조건에 맞는 파일이 없습니다. 검색어나 필터를 바꿔 보세요." if self.rows else "정리할 파일이 없습니다.")
        self.summary()

    def visible_checked(self):
        return [self.rows[i] for i in self.visible_files if self.files.item(i, 0).checkState() == Qt.Checked]

    def manage_apps(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("빠른 정리에 등록한 앱")
        dialog.resize(510, 330)
        box = QVBoxLayout(dialog)
        box.addWidget(QLabel("등록을 해제할 앱에 체크하세요. 실행 중인 앱은 닫지 않습니다."))
        listing = table(box, ["앱", "동작", "위치"], 2)
        paths = sorted(self.remembered | self.trim_paths)
        fill(listing, [(Path(p).name, "창 닫기" if p in self.remembered else "RAM 줄이기",
                        str(Path(p).parent)) for p in paths], True)
        actions = QDialogButtonBox(QDialogButtonBox.Cancel)
        actions.button(QDialogButtonBox.Cancel).setText("돌아가기")
        remove = actions.addButton("선택 앱 등록 해제", QDialogButtonBox.AcceptRole)
        remove.setEnabled(False)
        listing.itemChanged.connect(lambda: remove.setEnabled(bool(self.checked(listing, paths))))
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        box.addWidget(actions)
        if dialog.exec():
            selected = self.checked(listing, paths)
            self.remembered.difference_update(selected)
            self.trim_paths.difference_update(selected)
            self.save_plan()
        dialog.deleteLater()

    def check_windows(self):
        if (self.worker.isRunning() or not self.isVisible() or self.isMinimized() or self.memory_modes[2].isChecked()
                or QApplication.activeModalWidget() or QApplication.activePopupWidget()):
            return
        previous = self.allowed_windows, self.ready_windows
        self.refresh_targets()
        if previous != (self.allowed_windows, self.ready_windows):
            self.show_gpu()

    def update_plans(self):
        if not self.memory_modes[1].isChecked():
            return
        for i in range(self.apps.rowCount()):
            combo = self.apps.cellWidget(i, 7)
            if combo:
                path = self.allowed_windows.get(int(self.apps.item(i, 1).text()))
                combo.setCurrentIndex(2 if path in self.remembered else 1 if path in self.trim_paths else 0)

    def set_plan(self, pid, mode):
        path = self.allowed_windows.get(pid)
        if not path:
            return
        selected = self.trim_paths if mode == 1 else self.remembered
        if mode:
            if path in selected:
                return
            action = "앱을 열어 두고 RAM을 줄입니다." if mode == 1 else "창 닫기를 요청합니다. 먼저 작업을 저장하세요."
            if QMessageBox.question(self, "빠른 정리에 등록",
                    f"{Path(path).stem}을 빠른 정리에 등록할까요?\n\n"
                    f"모든 창을 최소화하고 ‘빠른 정리’를 실행하면 {action}\n지금은 설정만 저장하며 다음 실행에도 유지됩니다.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return self.update_plans()
        self.trim_paths.discard(path)
        self.remembered.discard(path)
        if mode:
            selected.add(path)
            self.skipped_actions.discard("trim" if mode == 1 else "close_choice")
        self.save_plan()

    def refresh_targets(self):
        self.pending.clear()
        self.allowed_windows = {}
        self.minimized.clear()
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
        for pid, handles in self.ready_windows.items():
            path = self.allowed_windows[pid]
            if path in self.remembered:
                self.pending[pid] = self.processes[pid], handles, Path(path).name
            elif path in self.trim_paths:
                self.minimized[pid] = self.processes[pid], handles

    def save_plan(self):
        self.settings.setValue("closePaths", sorted(self.remembered))
        self.settings.setValue("trimPaths", sorted(self.trim_paths))
        self.refresh_targets()
        self.update_plans()
        self.summary()

    def optimize(self):
        files = self.checked(self.files, self.rows)
        startup = [app for app in self.checked(self.startup, self.entries) if app.on] if self.startup_choice.isChecked() else []
        windows = list(self.pending.values()) if self.close_choice.isChecked() else []
        apps = {self.allowed_windows[pid]: v for pid, v in self.minimized.items() if pid not in self.pending}
        minimized = list(apps.values()) if self.trim.isChecked() else []
        if not (files or startup or windows or minimized) or self.worker.isRunning() or not self.refresh.isEnabled():
            return
        self.caption.setText("빠른 정리 중")
        self.amount.setText("정리하고 있습니다…")
        self.note.setText("사용 중이거나 변경된 항목은 건너뜁니다.")
        if windows or minimized:
            self.before = (self.measured_scope(), self.memory)
        self.job(lambda: run_plan(files, startup, windows, minimized, self.worker.progress.emit),
                 self.optimized, "선택 항목 정리 중…")

    def optimized(self, result):
        count, removed, paused, sent, skipped, files, metrics, trimmed = result
        memory_job = self.before is not None
        self.overview((files, metrics, self.problems))
        report = [text for n, text in [(count, f"{count}개 항목 삭제"), (trimmed, f"RAM 정리 {trimmed}개"),
                  (sent, f"창 닫기 요청 {sent}건"), (paused, f"시작 앱 중지 {paused}개"),
                  (skipped, f"변경·사용 중·권한 제한으로 {skipped}건 제외")] if n]
        if memory_job:
            report.append(self.delta.text())
        if sent and self.pending:
            report.append("남은 창은 저장 여부를 확인하세요")
        self.last_result = (" · ".join(report), removed)

    def metrics(self, result):
        cpu, ram, devices, self.counters, self.app_rows, self.processes = result
        self.refresh_targets()
        self.used = ram.total - ram.available
        self.cards[0].setText(f"{cpu:.1f}%")
        self.cards[0].setToolTip("검사 시점의 CPU 사용률")
        self.cards[1].setText(f"{ram.percent}%")
        self.cards[1].setToolTip(f"메모리 사용량 {size(self.used)} / {size(ram.total)}")
        previous = self.selector.currentData()
        self.selector.blockSignals(True)
        self.selector.clear()
        self.selector.addItem("모든 GPU 합계", "")
        for i, (key, (name, capacity)) in enumerate(devices.items()):
            suffix = f"   ·   전용 용량 {size(capacity)}" if capacity is not None else ""
            self.selector.addItem(f"{i+1}. {name}{suffix}", str(key))
        self.selector.setCurrentIndex(max(0, self.selector.findData(previous)))
        self.selector.blockSignals(False)
        self.show_gpu()
        self.metrics_disk()

    def gpu_id(self):
        key = self.selector.currentData()
        return int(key) if key else None

    def show_gpu(self):
        immediate, planning, details = (mode.isChecked() for mode in self.memory_modes)
        self.planned.setVisible(planning)
        if immediate:
            self.memory_guide.setText(
                "<b>앱을 열어 두려면</b>　창을 모두 최소화(－)한 뒤 ‘RAM 줄이기’를 누르세요.<br>"
                "<b>그래픽 메모리(VRAM)가 부족하면</b>　작업을 저장한 뒤 ‘창 닫기’를 누르세요.")
        elif planning:
            self.memory_guide.setText(
                "<b>① 앱별 동작 선택</b>　→　<b>② 앱 창 모두 최소화</b>　→　<b>③ 빠른 정리 화면에서 실행</b><br>"
                "여기서는 설정만 저장합니다. ‘등록 안 함’을 선택하면 다음부터 제외됩니다.")
        else:
            self.memory_guide.setText(
                "<b>모든 프로세스의 사용량</b>　시스템 프로세스도 포함된 조회 전용 화면입니다.<br>"
                "VRAM은 그래픽 전용 메모리입니다. 공유 메모리는 RAM의 일부입니다.")
        key = self.gpu_id()
        totals = gpu.totals(self.counters, key)
        total = totals.pop(None, None)
        count = len({luid for luid, _, pid in self.counters if pid is None})
        if key is None:
            self.gpu_status.setText(f"GPU {count}/{self.selector.count()-1}개 측정" if count else "GPU 측정 불가")
        else:
            self.gpu_status.setText("선택 장치 기준" if total else "장치 합계 없음")
        if not totals:
            self.gpu_status.setText(self.gpu_status.text() + " · 앱별 정보 없음")
        scope = "합계" if key is None else f"장치 {self.selector.currentIndex()}"
        self.cards[2].setText("측정 불가" if not total else size(total[0]+total[1]))
        self.cards[2].setToolTip("측정값 없음" if not total else f"{scope} · 전용 VRAM {size(total[0])} · 공유 RAM {size(total[1])}")
        self.memory = (self.used, *total) if total else (self.used,)
        self.delta.setText("PC 전체 RAM 사용 중  " + size(self.used) +
                           (f"     ·     전용 VRAM  {size(total[0])}     ·     공유  {size(total[1])}" if total else
                            "     ·     그래픽 메모리 사용량을 측정할 수 없습니다."))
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
        self.ram_by_app = {}
        for pid, row in rows.items():
            row[4:] = ["—" if v is None else round(v/1048576, 1) for v in row[4:]]
            if grouped:
                row[0] = Path(row[0]).stem
                row.append("최소화됨" if pid in self.ready_windows else "창 열림")
                self.ram_by_app[self.allowed_windows[pid]] = row[3]
        for column in (1, 2, 5):
            self.apps.setColumnHidden(column, grouped)
        self.apps.setColumnHidden(6, not grouped)
        self.apps.setColumnHidden(7, not grouped)
        self.apps.setColumnWidth(7, 173 if immediate else 136)
        self.apps.horizontalHeaderItem(0).setText("앱 이름" if grouped else "프로세스")
        self.apps.horizontalHeaderItem(7).setText("이번 한 번만" if immediate else "빠른 정리 시")
        self.apps.setSortingEnabled(False)
        fill(self.apps, list(rows.values()))
        self.apps.setSortingEnabled(True)
        if grouped:
            for i in range(self.apps.rowCount()):
                pid = int(self.apps.item(i, 1).text())
                path = self.allowed_windows[pid]
                title = Path(path).stem
                self.apps.item(i, 0).setToolTip(path)
                for column in (3, 4, 6):
                    self.apps.item(i, column).setTextAlignment(Qt.AlignCenter)
                if immediate:
                    actions = QWidget()
                    line = QHBoxLayout(actions)
                    line.setContentsMargins(2, 5, 6, 5)
                    line.setSpacing(5)
                    trim = button(line, "RAM 줄이기", lambda _, p=pid: self.trim_now(p), True)
                    trim.setAccessibleName(title + " RAM 줄이기")
                    trim.setEnabled(pid in self.ready_windows)
                    trim.setToolTip("앱을 닫지 않고 RAM을 줄입니다. 다시 사용할 때 잠시 느려질 수 있습니다."
                                    if trim.isEnabled() else "앱의 모든 창에서 최소화(－)를 누르면 활성화됩니다.")
                    close = button(line, "창 닫기", lambda _, p=pid: self.request_close(p))
                    close.setAccessibleName(title + " 창 닫기")
                    close.setToolTip("확인 후 앱에 창 닫기를 요청합니다. 강제 종료하지 않습니다.")
                    self.apps.setCellWidget(i, 7, actions)
                    continue
                combo = QComboBox()
                combo.setObjectName("mode")
                combo.setAccessibleName(title + " 빠른 정리 동작")
                combo.addItems(["등록 안 함", "RAM 줄이기", "창 닫기"])
                combo.setToolTip("빠른 정리에서 적용할 동작입니다. 지금 실행되지는 않습니다.")
                combo.activated.connect(lambda mode, p=pid: self.set_plan(p, mode))
                self.apps.setCellWidget(i, 7, combo)
            self.update_plans()
        if not rows and not comparing:
            self.delta.setText("표시할 앱이 없습니다. 앱을 실행한 뒤 ‘다시 검사’를 누르세요.")

    def measured_scope(self):
        key = self.gpu_id()
        return {(luid, physical) for luid, physical, pid in self.counters
                if pid is None and (key is None or luid == key)}

    def trim_now(self, pid):
        path = self.allowed_windows.get(pid)
        if not path or self.worker.isRunning():
            return
        targets = [(self.processes[p], handles) for p, handles in self.ready_windows.items()
                   if self.allowed_windows[p] == path][:1]    # reaches every process of the app
        if not targets:
            return self.error("앱의 모든 창을 최소화한 뒤 다시 시도하세요.")
        previous = self.ram_by_app[path]

        def done(result):
            count, metrics = result
            self.metrics(metrics)
            current = self.ram_by_app.get(path)
            if not count:
                note = "건너뜀 · 모든 창을 최소화하고 권한을 확인하세요."
            elif current is None:
                note = "RAM 정리 완료 · 앱 사용량을 다시 측정할 수 없습니다."
            else:
                note = f"RAM {previous:,.1f} MB → {current:,.1f} MB  ·  다시 사용하면 늘어날 수 있습니다."
            self.delta.setText(f"{Path(path).stem}  ·  {note}")

        self.job(lambda: (trim_apps(targets), usage()), done, "RAM 줄이고 사용량 측정 중")

    def request_close(self, pid):
        proc = self.processes[pid]
        try:
            handles = close_targets(proc)
            if QMessageBox.question(self, "앱 닫기",
                    f"{proc.name()}의 창 {len(handles)}개를 닫을까요?\n먼저 작업을 저장하세요. 강제로 종료하지 않습니다.\n"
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

    def load_startup(self):
        previous = self.checked(self.startup, self.entries)
        names = {"googlechromeautolaunch": "Chrome 미리 실행", "microsoftedgeautolaunch": "Edge 미리 실행",
                 "securityhealth": "Windows 보안 알림", "rtkaud": "Realtek 오디오"}
        browser, later = "브라우저를 처음 열 때 조금 느려질 뿐입니다.", "필요할 때 직접 열면 됩니다."
        tips = {"kakaotalk": "앱을 열기 전까지 PC 알림이 오지 않습니다.", "onedrive": "앱을 열기 전까지 파일 동기화가 멈춥니다.",
                "googlechromeautolaunch": browser, "microsoftedgeautolaunch": browser,
                "securityhealth": "보안 경고 아이콘이 사라집니다. 켜 두세요.", "rtkaud": "이어폰 감지나 음향 효과가 안 될 수 있습니다.",
                "tailscale": "앱을 열기 전까지 VPN 상태를 볼 수 없습니다.",
                **dict.fromkeys(("discord", "slack", "microsoft teams", "copilot", "steam", "spotify", "epicgames",
                                 "battle.net", "robloxplayerbeta", "xbox"), later)}
        def about(app, texts, default):
            return next((text for key, text in texts.items() if app.name.lower().startswith(key)), default)
        try:
            self.entries = m.start_apps()
        except OSError as e:
            self.entries = []
            self.error(str(e))
        self.startup.blockSignals(True)
        fill(self.startup, [(about(app, names, app.name), "자동 실행 켜짐" if app.on else "자동 실행 꺼짐",
                             about(app, tips, "용도를 모르면 그대로 두세요.")) for app in self.entries], True)
        for i, app in enumerate(self.entries):
            if app in previous:
                self.startup.item(i, 0).setCheckState(Qt.Checked)
            shared = "\n모든 사용자에게 적용됩니다. 바꾸려면 관리자 권한이 필요합니다." if app.hive == m.MACHINE else ""
            self.startup.item(i, 0).setToolTip((app.data[0] if app.data else app.name) + shared)
        self.startup.blockSignals(False)

    def checked(self, t, data):
        return [row for i, row in enumerate(data) if t.item(i, 0).checkState() == Qt.Checked]

    def change(self, restore):
        selected = self.checked(self.startup, self.entries)
        if not selected or any(app.on == restore for app in selected):
            self.error("꺼진 항목만 선택하세요." if restore else "켜진 항목만 선택하세요.")
            return
        if any(app.hive == m.MACHINE for app in selected) and not m.ADMIN:
            return self.reopen_as_admin()
        title = "자동 실행 복원" if restore else "자동 실행 중지"
        names = "\n".join(app.name for app in selected)
        if QMessageBox.question(self, title, f"{names}\n\n다음 로그인부터 적용할까요?\n작업 관리자와 Windows 설정에도 똑같이 표시됩니다.",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        for app in selected:
            try:
                m.set_start_app(app, restore)
            except (OSError, ValueError) as e:
                self.error(f"{app.name} · {e}")
        self.load_startup()
        self.summary()

    def display_files(self, result):
        self.excluded.update(path for i, (_, path, _) in enumerate(self.rows)
                             if self.files.item(i, 0).checkState() != Qt.Checked)
        for place, path, _ in self.checked(self.files, self.rows):
            self.excluded.discard(path)
            self.disabled_groups.discard(place.kind)
        self.rows, skipped = result
        self.review_size()
        self.scan_errors = skipped
        self.files.blockSignals(True)
        fill(self.files, [(path.name, size(s[0]), modified_date(s[1]), place.label if len(s) == 5 else
                           f"{place.label}  ·  파일 {s[5]:,}개") for place, path, s in self.rows], True)
        icons = [dashboard.icon("file"), dashboard.icon("folder", "#5b69db")]
        for i, (place, path, stamp) in enumerate(self.rows):
            self.files.item(i, 0).setIcon(icons[len(stamp) > 5])
            self.files.item(i, 0).setToolTip(str(path))
            self.files.item(i, 3).setToolTip(str(path.parent))
            if path not in self.excluded and place.kind not in self.disabled_groups:
                self.files.item(i, 0).setCheckState(Qt.Checked)
        self.files.blockSignals(False)
        self.files.setToolTip(f"접근 오류 {skipped}건 제외")
        self.filter_files()

    def toggle_action(self, key, checked):
        if checked:
            self.skipped_actions.discard(key)
        else:
            self.skipped_actions.add(key)
        self.summary()

    def summary(self):
        ready = self.refresh.isEnabled() and not self.worker.isRunning()
        selected = self.checked(self.files, self.rows)
        visible = self.visible_checked()
        self.total.setText(f"{len(visible)}개 선택  ·  {size(sum(s[0] for _, _, s in visible))}"
                           if visible else "선택한 항목 없음")
        self.toggle_button.setText("선택 해제" if visible and len(visible) == len(self.visible_files) else "모두 선택")
        self.toggle_button.setEnabled(bool(self.visible_files) and ready)
        self.delete.setEnabled(bool(visible) and ready)

        for kind, (check, detail) in self.groups.items():
            count = sum(1 for place, _, _ in self.rows if place.kind == kind)
            chosen = [stamp[0] for place, _, stamp in selected if place.kind == kind]
            check.setEnabled(bool(count) and ready)
            check.setTristate(False)
            check.setCheckState(Qt.Unchecked if not chosen else
                                Qt.Checked if len(chosen) == count else Qt.PartiallyChecked)
            detail.setText(f"{len(chosen)} / {count}개   {size(sum(chosen))}" if chosen and len(chosen) != count
                           else f"{count}개   {size(sum(chosen))}" if chosen else f"{count}개" if count else "없음")
            self.views[kind].setEnabled(bool(count) and ready)

        entries = self.checked(self.startup, self.entries)
        startup = [app.name for app in entries if app.on]
        self.pause.setEnabled(ready and bool(startup) and len(startup) == len(entries))
        self.restore.setEnabled(ready and bool(entries) and not startup)
        self.start_count.setText("같은 상태의 앱만 선택하세요" if startup and len(startup) != len(entries)
                                 else f"{len(entries)}개 선택" if entries else
                                 "변경할 앱을 선택하세요" if self.entries else "관리할 시작 앱 없음")
        if startup and len(startup) != len(entries):
            startup = []
        self.planned.setText(f"등록 목록 ({len(self.remembered | self.trim_paths)})")
        self.planned.setEnabled(bool(self.remembered or self.trim_paths) and ready)
        tasks = []
        for key, label, names, empty, verb in [
            ("trim", self.trim_note, list(dict.fromkeys(Path(self.allowed_windows[p]).name for p in self.minimized)),
             "등록한 앱을 최소화한 뒤 다시 검사하세요" if self.trim_paths else "앱을 닫지 않고 메모리 사용량 줄이기", "RAM 정리"),
            ("close_choice", self.close_list, [name for _, _, name in self.pending.values()],
             "등록한 앱을 최소화한 뒤 다시 검사하세요" if self.remembered else "RAM과 그래픽 메모리를 쓰는 앱 종료 요청", "앱 닫기"),
            ("startup_choice", self.start_list, startup, "로그인할 때 켜지는 앱 줄이기", "자동 실행 끄기"),
        ]:
            control = getattr(self, key)
            control.setVisible(bool(names))
            self.action_links[key].setVisible(not names)
            control.setChecked(bool(names) and key not in self.skipped_actions)
            control.setEnabled(bool(names) and ready)
            text = ", ".join(names) or empty
            label.setToolTip(text)
            label.setText(label.fontMetrics().elidedText(text, Qt.ElideRight, 285))
            if control.isChecked():
                tasks.append(f"{verb} {len(names)}개")

        self.heading.setText("파일 정리" + (f"  ·  검사 제외 {self.scan_errors}건" if self.scan_errors else ""))
        if not ready:
            return
        self.run_button.setEnabled(bool(selected or tasks))
        if selected:
            self.caption.setText(f"선택한 항목 {len(selected):,}개")
            self.amount.setText(size(sum(s[0] for _, _, s in selected)))
            self.run_button.setText("한 번에 정리" if tasks else f"{len(selected):,}개 항목 삭제")
            tasks.insert(0, "휴지통을 거치지 않고 영구 삭제합니다.")
        elif tasks:
            self.caption.setText("파일 삭제 없음")
            self.amount.setText("앱 정리 준비 완료")
            self.run_button.setText("선택한 작업 실행")
        else:
            self.caption.setText("검사 완료")
            self.amount.setText("선택한 작업 없음" if self.rows else "정리할 파일 없음")
            self.run_button.setText("선택 필요" if self.rows else "검사 완료")
            tasks.append("아래에서 원하는 작업만 선택하세요." if self.rows else "공간이 더 필요하면 드라이브를 분석해 보세요.")
        if self.close_choice.isChecked():
            tasks.append("먼저 작업을 저장하세요.")
        self.note.setText("  ·  ".join(tasks))
        self.note.setToolTip(self.note.text())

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
            self.job(lambda: (m.clean(selected), len(selected), m.scan()), self.cleaned, "선택 항목 삭제 중…")

    def cleaned(self, result):
        (count, n), total, remaining = result
        self.display_files(remaining)
        self.metrics_disk()
        QMessageBox.information(self, "정리 결과", f"{count}개 삭제 · 파일 크기 {size(n)}\n변경 또는 접근 제한으로 {total-count}개 건너뜀")

    def metrics_disk(self):
        try:
            disk = psutil.disk_usage(os.environ["SystemDrive"] + "\\")
            free = disk.free
            self.disk_label.setText(os.environ["SystemDrive"] + " 여유")
        except (KeyError, OSError):
            self.cards[3].setText("디스크 측정 불가")
            return
        self.cards[3].setText(size(free))
        self.cards[3].setToolTip(f"시스템 드라이브 여유 공간 {size(free)} / {size(disk.total)}")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyle("Fusion")
    app.setStyleSheet(dashboard.STYLE)
    window = Dashboard()
    window.show()
    sys.exit(app.exec())

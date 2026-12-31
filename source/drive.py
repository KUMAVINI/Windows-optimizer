"""The page that shows what takes the space on a drive, and deletes it."""
import ctypes as ct
import heapq
import os
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes as wt
from pathlib import Path
from threading import Thread
import psutil
from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QTableWidgetItem, QVBoxLayout, QWidget)
import dashboard
import maintenance as m
from dashboard import button, date, link, meter, size, table

SYSTEM = os.environ["SystemDrive"] + "\\"
SHOWN = 300             # rows of one folder; the smaller ones are added up in the last row


def drives():
    """Fixed and removable drives, and whether each of them is always there."""
    kernel = ct.windll.kernel32
    mask = kernel.GetLogicalDrives()
    kinds = {root: kernel.GetDriveTypeW(root) for i in range(26) if mask >> i & 1 for root in [chr(65 + i) + ":\\"]}
    return {root: kind == 3 for root, kind in kinds.items() if kind in (2, 3)}


class RecycleInfo(ct.Structure):
    _fields_ = [("length", wt.DWORD), ("size", ct.c_longlong), ("items", ct.c_longlong)]


def recycle_info(root):
    """Size and number of the items that the recycle bin of a drive holds."""
    if not root or len(root) != 3 or root[0] not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" or root[1:] != ":\\":
        return None
    info = RecycleInfo(ct.sizeof(RecycleInfo))
    if ct.windll.shell32.SHQueryRecycleBinW(root, ct.byref(info)) == 0:
        return info.size, info.items


def full_bins(roots):
    with ThreadPoolExecutor() as pool:
        return {root: info for root, info in zip(roots, pool.map(recycle_info, roots)) if info and info[1]}


class Tile(QPushButton):
    """A drive and its free space."""
    def __init__(self, root, action):
        super().__init__(objectName="tile")
        self.setAccessibleName(root[:2] + " 드라이브 분석")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setMinimumHeight(64)
        self.clicked.connect(action)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 13)
        box.setSpacing(8)
        line = QHBoxLayout()
        box.addLayout(line)
        line.addWidget(QLabel(root[:2], objectName="strong"))
        self.free = QLabel("확인 중…", objectName="small")
        line.addWidget(self.free, 1, Qt.AlignRight)
        self.bar = meter(6)
        box.addWidget(self.bar)

    def show_disk(self, disk):
        used = disk.total - disk.free
        self.free.setText("여유 " + size(disk.free))
        self.setToolTip(f"사용 {size(used)} / 전체 {size(disk.total)}")
        dashboard.show_share(self.bar, used, disk.total)


class DrivePage(QWidget):
    measured = Signal(str, object, object)

    def __init__(self, main):
        super().__init__()
        self.main = main        # the window, which does the work in the background
        self.disks = {}         # total and free space of every drive that was read
        self.bins = {}          # size and number of items of every recycle bin that is not empty
        self.reading = set()    # drives of which this is being found out
        self.measured.connect(self.show_disk)
        self.trees = {}         # what was found, by the folder in which the analysis started
        self.root = None        # one of them
        self.folder = None      # the one that is shown, somewhere in that tree
        self.items = []         # and its rows
        self.chosen = {}        # what is ticked, with its identity
        self.unread = {}        # number of entries that could not be read, by the start of the analysis
        self.analyzed = None    # takes the result of the running analysis
        self.pressed = 0, QCursor.pos()     # when and where a row was used the last time
        self.shown = None       # the folder and the kind of list that the table holds
        self.symbols = [dashboard.icon("file"), dashboard.icon("folder", dashboard.BLUE), dashboard.icon("lock")]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.tile_row = QHBoxLayout()
        self.tile_row.setSpacing(10)
        layout.addLayout(self.tile_row)
        self.tiles = {}
        other = QPushButton(objectName="tile")
        other.setText("다른 폴더…")
        other.setToolTip("폴더 하나만 골라 분석합니다.")
        other.setMinimumHeight(64)
        other.setFixedWidth(112)
        other.setCursor(Qt.PointingHandCursor)
        other.clicked.connect(self.choose_folder)
        self.tile_row.addWidget(other)

        self.location = QWidget()
        layout.addWidget(self.location)
        bar = QHBoxLayout(self.location)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(10)
        self.up = button(bar, "", self.go_up)
        self.up.setToolTip("상위 폴더 (Backspace)")
        self.up.setAccessibleName("상위 폴더")
        self.up.setFixedWidth(42)
        dashboard.mark(self.up, "up", gap=0)
        self.trail = QHBoxLayout()
        self.trail.setSpacing(0)
        bar.addLayout(self.trail, 1)
        frame, self.modes = dashboard.segments(("폴더별", "큰 파일"), lambda _: self.show_items())
        self.modes[0].setChecked(True)
        self.modes[1].setToolTip("이 폴더 안에서 가장 큰 파일 200개를 한 번에 봅니다.")
        frame.setFixedWidth(176)
        bar.addWidget(frame)
        explorer = button(bar, "탐색기", self.explore)
        explorer.setToolTip("이 폴더를 Windows 탐색기에서 엽니다.")
        dashboard.mark(explorer, "open")

        self.space = table(layout, ["", "이름", "크기", "비중", "마지막 변경"], 1, (2,))
        self.space.setAccessibleName("폴더와 파일의 크기")
        self.space.setItemDelegateForColumn(0, dashboard.CheckColumn(self.space))
        self.space.setItemDelegateForColumn(3, dashboard.SpaceBar(self.space))
        self.space.horizontalHeader().setMinimumSectionSize(30)
        for column, width in ((0, 42), (2, 106), (3, 200)):
            self.space.setColumnWidth(column, width)
        self.space.setSelectionMode(self.space.SelectionMode.SingleSelection)
        self.space.viewport().setCursor(Qt.PointingHandCursor)
        self.space.itemChanged.connect(self.ticked)
        self.space.cellClicked.connect(self.use_row)
        self.space.cellActivated.connect(self.use_row)

        self.tip = QFrame(objectName="panel")
        layout.addWidget(self.tip, 1)
        tip = QVBoxLayout(self.tip)
        tip.setAlignment(Qt.AlignCenter)
        tip.setSpacing(8)
        symbol = QLabel()
        symbol.setPixmap(dashboard.icon("drive", dashboard.BLUE).pixmap(QSize(44, 44), self.devicePixelRatioF()))
        self.tip_title = QLabel(objectName="heading")
        self.tip_text = QLabel(objectName="muted")
        self.tip_text.setMinimumWidth(480)
        for widget in (symbol, self.tip_title, self.tip_text):
            widget.setAlignment(Qt.AlignCenter)
            tip.addWidget(widget)
        self.tip_bar = meter(10)
        self.tip_bar.setFixedWidth(480)
        tip.addWidget(self.tip_bar)
        self.tip_button = button(tip, "", lambda: self.show_drive(self.root or SYSTEM), True)
        tip.setAlignment(self.tip_button, Qt.AlignCenter)
        tip.insertSpacing(4, 6)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        layout.addLayout(bar)
        self.total = dashboard.Elided(objectName="strong")
        bar.addWidget(self.total, 1)
        self.clear = link("선택 해제", self.untick, False)
        bar.addWidget(self.clear)
        self.bin_button = button(bar, "휴지통 비우기", self.empty_bin)
        self.delete_button = button(bar, "삭제…", lambda: self.delete(self.targets()))
        self.delete_button.setObjectName("danger")
        dashboard.mark(self.delete_button, "bin", dashboard.RED)
        for key, action in ((Qt.Key_Backspace, self.go_up), (Qt.Key_Delete, self.delete_button.click)):
            QShortcut(QKeySequence(key), self, action, Qt.WidgetWithChildrenShortcut)
        self.message()

    # Drives

    def load(self):
        """Show the drives again. Their free space follows, because a sleeping hard disk takes long to answer."""
        found = drives()
        if list(found) != list(self.tiles):
            for tile in self.tiles.values():
                tile.hide()
                tile.deleteLater()
            self.tiles = {root: Tile(root, lambda _, r=root: self.show_drive(r)) for root in found}
            for i, (root, tile) in enumerate(self.tiles.items()):
                self.tile_row.insertWidget(i, tile, 1)
                if root in self.disks:
                    tile.show_disk(self.disks[root])
                else:
                    tile.setVisible(found[root])    # a card reader may be empty
        for root in found.keys() - self.reading:
            self.reading.add(root)
            Thread(target=self.measure, args=(root,), daemon=True).start()
        if self.root and Path(self.root).anchor not in found:
            self.root = self.folder = None
            self.message()
        if any(Path(root).anchor not in found for root in self.trees):      # another stick may take its letter
            self.trees = {root: tree for root, tree in self.trees.items() if Path(root).anchor in found}
            self.chosen = {item: known for item, known in self.chosen.items() if item.path.anchor in found}
            if self.folder:
                self.summary()
        self.mark_drive()
        self.show_bin()

    def measure(self, root):
        """Runs in a thread of its own."""
        try:
            disk = psutil.disk_usage(root)
        except OSError:
            disk = None
        self.measured.emit(root, disk, recycle_info(root) if disk else None)

    def show_disk(self, root, disk, waste):
        self.reading.discard(root)
        self.disks.pop(root, None)
        self.bins.pop(root, None)
        if disk and disk.total:
            self.disks[root] = disk
        if waste and waste[1]:
            self.bins[root] = waste
        if root in self.tiles:
            self.tiles[root].setVisible(root in self.disks)
            if root in self.disks:
                self.tiles[root].show_disk(disk)
        self.show_bin()

    def mark_drive(self):
        current = Path(self.root).anchor if self.root else None
        for root, tile in self.tiles.items():
            tile.setChecked(root == current)

    def show_drive(self, root):
        self.root = root
        self.mark_drive()
        if root in self.trees:
            self.open(self.trees[root])
        else:
            self.analyze()

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "용량을 분석할 폴더 선택", str(self.folder.path) if self.folder else "")
        if not path:
            return
        path = Path(path)
        if path.anchor not in self.tiles:
            return self.main.error("이 PC에 연결된 드라이브의 폴더를 선택하세요.")
        self.root = str(path)
        self.mark_drive()
        self.analyze()

    # Analysis

    def message(self, title="무엇이 공간을 쓰고 있나요?", text="큰 폴더와 파일을 찾아 줍니다. 다른 드라이브는 위에서 고르세요."):
        """Instead of the list, as long as there is none."""
        for widget in (self.location, self.space, self.clear, self.delete_button):
            widget.hide()
        self.delete_button.setEnabled(False)        # its key would still work, for a choice that cannot be seen
        self.total.setText("")
        self.tip_title.setText(title)
        self.tip_text.setText(text)
        self.tip_bar.hide()
        root = self.root or SYSTEM
        self.tip_button.setText(f"{root[:2]} 드라이브 분석" if len(root) == 3 else "이 폴더 분석")
        self.tip_button.show()
        self.tip.show()

    def analyze(self):
        root, worker = self.root, self.main.worker
        way = self.way(self.folder)
        names = [item.name for item in way[1:]] if way and way[0] is self.trees.get(root) else []
        self.folder = None
        self.message(f"{root} 분석 중")
        self.tip_button.hide()
        self.counted(0, 0)

        def show(result):
            tree, self.unread[root] = result
            self.trees[root] = tree
            self.chosen.clear()
            for name in names:      # back to where the analysis was started
                tree = next((item for item in tree.children if item.name == name and item.children is not None), None) or tree
            self.open(tree)

        self.analyzed = show
        self.main.job(lambda: m.analyze(root, worker.isInterruptionRequested, worker.counted.emit), show, f"{root} 분석 중")

    def stopped(self, title, text):
        if self.root in self.trees:
            self.open(self.trees[self.root])
        else:
            self.message(title, text)

    def counted(self, files, amount):
        self.tip_text.setText(f"파일 {files:,.0f}개  ·  {size(amount)} 확인" if files else
                              "읽기만 하고 아무것도 바꾸지 않습니다. 잠든 하드디스크는 깨어나는 데 몇 초 걸립니다.")
        disk = self.disks.get(self.root)        # nothing to compare with if it is only a folder
        self.tip_bar.setVisible(bool(disk))
        if disk:
            self.tip_bar.setValue(min(99, round(100 * amount / max(1, disk.total - disk.free))))

    def refresh(self):
        self.load()
        if self.root:
            self.analyze()

    # The list

    def way(self, folder):
        """The folders from the start of the analysis to this one."""
        return [folder, *folder.above()][::-1] if folder else []

    def open(self, folder):
        came_from, self.folder = self.folder, folder
        while self.trail.count():
            if old := self.trail.takeAt(0).widget():
                old.hide()
                old.deleteLater()
        way = self.way(folder)
        deep = len(way) > 4
        for item in [way[0], way[-3], way[-2]] if deep else way[:-1]:
            hidden = deep and item is way[-3]
            crumb = QPushButton("…" if hidden else "", objectName="crumb")
            if not hidden:
                name = item.name if item.parent else item.name.rstrip("\\")
                crumb.setText(crumb.fontMetrics().elidedText(name, Qt.ElideMiddle, 150).replace("&", "&&"))
            crumb.setToolTip(str(item.path))
            crumb.setCursor(Qt.PointingHandCursor)
            crumb.setFocusPolicy(Qt.TabFocus)
            crumb.clicked.connect(lambda _, i=item: self.open(i))
            self.trail.addWidget(crumb)
            self.trail.addWidget(QLabel("›", objectName="muted"))
        here = dashboard.Elided(Qt.ElideMiddle, objectName="strong")
        here.setText(folder.name if folder.parent else folder.name.rstrip("\\"))
        here.setToolTip(str(folder.path))
        self.trail.addSpacing(7 if folder.parent else 0)
        self.trail.addWidget(here, 1)
        self.up.setEnabled(folder.parent is not None)
        self.tip.hide()
        for widget in (self.location, self.space, self.delete_button):
            widget.show()
        self.show_items()
        if came_from in self.items:
            self.space.setCurrentCell(self.items.index(came_from), 1)

    def go_up(self):
        if self.folder and self.folder.parent and self.isEnabled():
            self.open(self.folder.parent)

    def show_items(self):
        folder, flat = self.folder, self.modes[1].isChecked()
        self.items = heapq.nlargest(200 if flat else SHOWN, folder.large_files() if flat else folder.children,
                                    key=lambda item: item.size)
        bar = self.space.verticalScrollBar()
        place_before = bar.value() if self.shown == (folder, flat) else 0
        self.shown = folder, flat
        rest = 0 if flat else folder.files - sum(item.files for item in self.items)
        personal = m.personal_folders()
        self.space.blockSignals(True)
        self.space.horizontalHeaderItem(4).setText("위치" if flat else "마지막 변경")
        self.space.setColumnHidden(3, flat)
        self.space.setColumnWidth(4, 260 if flat else 124)
        self.space.setRowCount(0)
        self.space.setRowCount(len(self.items) + bool(rest))
        for i, item in enumerate(self.items):
            path = item.path
            place = item.parent.path
            tick = QTableWidgetItem()
            tick.setData(Qt.UserRole, str(path))
            tick.setData(Qt.AccessibleTextRole, item.name + " 선택")
            if any(above in self.chosen for above in item.above()):
                tick.setCheckState(Qt.Checked)
                tick.setFlags(Qt.ItemIsSelectable)
                tick.setToolTip("이 항목이 든 폴더를 이미 골랐습니다.")
            else:
                try:
                    m.guard(path, personal)
                    tick.setCheckState(Qt.Checked if item in self.chosen else Qt.Unchecked)
                    tick.setToolTip("지울 항목으로 고르기")
                except ValueError as exc:
                    self.lock(tick, exc)
            share = item.size / folder.size if folder.size else 0
            self.fill_row(i, tick, item.name, item.size, share,
                          (str(place.relative_to(folder.path)) if place != folder.path else "이 폴더") if flat else
                          date((item.changed - 116444736000000000) * 100) if item.changed else "—")
            name = self.space.item(i, 1)
            name.setIcon(self.symbols[item.children is not None])
            name.setToolTip(f"{path}\n파일 {item.files:,}개" if item.children is not None else str(path))
        if rest:
            amount = folder.size - sum(item.size for item in self.items)
            tick = QTableWidgetItem()
            tick.setFlags(Qt.ItemIsEnabled)
            self.fill_row(len(self.items), tick, f"그 밖의 작은 파일 {rest:,}개", amount,
                          amount / folder.size if folder.size else 0, "")
        self.space.blockSignals(False)
        self.space.doItemsLayout()
        bar.setValue(place_before)
        self.summary()

    def lock(self, tick, reason):
        """Show that an item cannot be chosen."""
        tick.setData(Qt.CheckStateRole, None)
        tick.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        tick.setIcon(self.symbols[2])
        tick.setToolTip(str(reason))

    def fill_row(self, row, tick, name, amount, share, last):
        self.space.setItem(row, 0, tick)
        for column, text in enumerate((name, size(amount), f"{share:.1%}", last), 1):
            cell = QTableWidgetItem(text)
            cell.setToolTip(text)
            cell.setTextAlignment(dashboard.align(column, self.space.numbers))
            self.space.setItem(row, column, cell)
        self.space.item(row, 3).setData(Qt.UserRole, share)

    def use_row(self, row, column):
        """Pressing a row opens a folder and ticks a file."""
        # The second half of a double click would undo the first, or reach the list of the folder that it opened.
        before, place = self.pressed
        again = (time.monotonic() - before < QApplication.doubleClickInterval() / 1000
                 and (QCursor.pos() - place).manhattanLength() < 8)
        if again or not column or row >= len(self.items):
            return
        item, tick = self.items[row], self.space.item(row, 0)
        if item.children is not None:
            self.open(item)
        elif column == 4 and self.modes[1].isChecked():
            self.modes[0].setChecked(True)
            self.open(item.parent)
        elif tick.flags() & Qt.ItemIsUserCheckable:
            tick.setCheckState(Qt.Unchecked if tick.checkState() == Qt.Checked else Qt.Checked)
        self.pressed = time.monotonic(), QCursor.pos()

    def ticked(self, cell):
        if cell.column():
            return
        item = self.items[cell.row()]
        if cell.checkState() != Qt.Checked:
            self.chosen.pop(item, None)
            return self.summary()
        try:
            known = m.identify(item.path)
        except (OSError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "지금은 없거나 읽을 수 없습니다. 다시 분석하세요."
            self.space.blockSignals(True)
            self.lock(cell, reason)
            self.space.blockSignals(False)
            return QTimer.singleShot(0, lambda: self.main.error(f"{item.name}\n\n{reason}"))
        for inside in [other for other in self.chosen if item in other.above()]:
            del self.chosen[inside]
        self.chosen[item] = known
        self.summary()

    def untick(self):
        self.chosen.clear()
        self.show_items()

    def targets(self):
        return sorted(self.chosen, key=lambda item: -item.size)

    def summary(self):
        chosen = self.targets()
        self.clear.setVisible(bool(chosen))
        self.delete_button.setEnabled(bool(chosen))
        self.total.setText(f"{len(chosen)}개 선택  ·  {size(sum(item.size for item in chosen))}" if chosen else
                           f"파일 {self.folder.files:,}개  ·  {size(self.folder.size)}")
        unread = self.unread.get(self.root)
        self.total.setToolTip(f"읽을 수 없거나 다른 곳에 연결된 {unread:,}개는 뺐습니다." if unread else "")

    def explore(self):
        try:
            os.startfile(self.folder.path)
        except OSError as exc:
            self.main.error(str(exc))

    # Deleting

    def ask(self, items, failed=False):
        """Returns trash, erase or nothing."""
        box = QMessageBox(self)
        box.setWindowTitle("휴지통 이동 실패" if failed else "삭제")
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.PlainText)
        names = [str(items[0].path)] if len(items) == 1 else [f"{item.name}  ·  {size(item.size)}" for item in items[:8]]
        if len(items) > 8:
            names.append(f"외 {len(items) - 8:,}개")
        box.setText(("휴지통으로 옮기지 못했습니다. 영구 삭제할까요?" if failed else
                     "이 항목을 삭제할까요?" if len(items) == 1 else f"{len(items):,}개 항목을 삭제할까요?")
                    + "\n\n" + "\n".join(names)
                    + f"\n\n파일 {sum(item.files for item in items):,}개  ·  {size(sum(item.size for item in items))}")
        box.setInformativeText("영구 삭제하면 휴지통에서 복원할 수 없습니다.")
        trash = None if failed else box.addButton("휴지통으로 보내기", QMessageBox.AcceptRole)
        erase = box.addButton("영구 삭제", QMessageBox.DestructiveRole)
        erase.setStyleSheet(f"color:{dashboard.colors['danger']}")
        cancel = box.addButton("취소", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        if box.clickedButton() == erase:
            return "erase"
        if trash and box.clickedButton() == trash:
            return "trash"

    def delete(self, items, failed=False):
        choice = self.ask(items, failed) if items else None
        if choice not in ("trash", "erase") or self.main.worker.isRunning():
            return
        permanent = choice == "erase"
        progress = self.main.worker.progress.emit
        plan = [(item.path, self.chosen[item], item.size, item.files) for item in items]

        def work():
            results = []
            for i, args in enumerate(plan, 1):
                progress(f"{len(plan)}개 중 {i}번째 삭제 중", (i - 1) / len(plan))
                try:
                    results.append(m.remove(*args, permanent=permanent))
                except (OSError, ValueError) as exc:
                    results.append(exc)
            return results

        self.main.job(work, lambda results: self.deleted(items, permanent, results), "삭제 중")

    def deleted(self, items, permanent, results):
        done = [item for item, result in zip(items, results) if result is True]
        full = [item for item, result in zip(items, results) if result is False]
        kept = [(item, result) for item, result in zip(items, results) if isinstance(result, Exception)]
        amount, paths = sum(item.size for item in done), [item.path for item in done]
        for item, path in zip(done, paths):
            if item in (self.folder, *self.folder.above()):
                self.folder = item.parent
            for root, tree in list(self.trees.items()):     # a folder of a drive may have been analyzed by itself as well
                if tree.path.is_relative_to(path):
                    del self.trees[root]
                elif same := tree.find(path):
                    same.drop()
        self.chosen = {item: known for item, known in self.chosen.items()
                       if not any(item.path.is_relative_to(path) for path in paths)}
        for item, problem in kept:
            if isinstance(problem, m.Changed):
                if item in self.folder.above():     # what is shown was replaced
                    self.folder = item
                item.update(problem.now)
        self.open(self.folder)
        self.load()
        self.main.forget(paths)
        if done and not self.chosen:
            self.total.setText(f"{len(done)}개  ·  {size(amount)}  ·  " + (
                "영구 삭제했습니다." if permanent else "휴지통으로 보냈습니다. 휴지통을 비워야 공간이 생깁니다."))
        if kept:
            text = "\n\n".join(f"{item.name}\n{problem}" for item, problem in kept[:5])
            QTimer.singleShot(0, lambda: self.main.error(f"{len(kept)}개를 지우지 못했습니다.\n\n{text}"))
        if full:
            QTimer.singleShot(0, lambda: self.delete(full, True))

    # Recycle bin

    def show_bin(self):
        amount = sum(amount for amount, _ in self.bins.values())
        self.bin_button.setEnabled(bool(self.bins))
        self.bin_button.setText(f"휴지통 비우기  {size(amount)}" if self.bins else
                                "휴지통 확인 중…" if self.reading else "휴지통 비어 있음")

    def empty_bin(self):
        roots = list(self.tiles)
        self.main.job(lambda: full_bins(roots), lambda found: QTimer.singleShot(0, lambda: self.confirm_bin(found)),
                      "휴지통 확인 중")

    def confirm_bin(self, found):
        if not found:
            return self.load()
        lines = "\n".join(f"{root[:2]}  {count:,}개  ·  {size(amount)}" for root, (amount, count) in found.items())
        if QMessageBox.warning(self, "휴지통 비우기", f"휴지통의 항목을 모두 영구 삭제할까요?\n\n{lines}\n\n비우면 복원할 수 없습니다.",
                               QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        if full_bins(list(self.tiles)) != found:
            self.load()
            return self.main.error("그 사이 휴지통 내용이 바뀌어 비우지 않았습니다. 다시 확인하세요.")
        for root in found:
            if ct.windll.shell32.SHEmptyRecycleBinW(wt.HWND(self.main.winId()), root, 1):     # 1: do not ask again
                self.main.error(f"{root[:2]} 휴지통을 모두 비우지 못했습니다. 남은 항목을 확인하세요.")
        for tree in self.trees.values():
            for item in tree.children:
                if item.name.lower() == "$recycle.bin":
                    item.update(m.Item(item.name, 0, 0, item.changed, []))
        if self.folder:
            self.open(self.folder)
        self.load()
        self.main.metrics_disk()

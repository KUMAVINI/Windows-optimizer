import os
import re
import subprocess
import time
from pathlib import Path
from PySide6.QtCore import Qt, QDir, QEvent, QRectF, QSize, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication, QCheckBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QMenu, QProgressBar,
                               QPushButton, QScrollArea, QSizePolicy, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget, QWidgetAction)

QDir.addSearchPath("art", str(Path(__file__).with_name("art")))

# Text stands out from what is behind it by at least 5.5:1, on coloured buttons by 4.5:1. A test checks this.
THEMES = {
    "light": dict(bg="#f2f4f8", side="#ffffff", panel="#ffffff", field="#ffffff", quiet="#f4f6fb", track="#e7ebf3",
                  line="#e1e5ed", edge="#cfd6e2", ink="#1c2333", muted="#4d576c", faint="#7d879c", accent="#3547c4",
                  soft="#e8ecff", primary="#4256d8", hover="#3345c0", danger="#b3263f", alert="#fdebee",
                  scroll="#c3cad8", hero="#4a5bd2"),
    "dark": dict(bg="#16181d", side="#1a1d23", panel="#1f2229", field="#272b34", quiet="#262a33", track="#2c313b",
                 line="#2e333d", edge="#434a58", ink="#e9ecf3", muted="#b4bccb", faint="#7f889a", accent="#a9b6ff",
                 soft="#2a3052", primary="#5063e0", hover="#5767e6", danger="#ff9dac", alert="#40262d",
                 scroll="#474e5d", hero="#343f86"),
}
colors = dict(THEMES["light"])      # those in use; whatever is painted here looks them up each time
GRAY, BLUE, RED = "#76829a", "#6a7bf0", "#d9566f"       # icons, clear in both themes

PATHS = {
    "bolt": "M13 2L5 14h6l-1 8 9-12h-7Z",
    "drive": "M3 14L6 5h12l3 9v5H3Z M3 14h18 M17 16.5h.6 M13.5 16.5h.6",
    "file": "M6 3h8l5 5v13H6Z M14 3v6h5 M9 13h7 M9 17h5",
    "start": "M12 2v10 M6 5a9 9 0 1 0 12 0",
    "ram": "M5 5h14v14H5Z M9 9h6v6H9Z M9 2v3 M15 2v3 M9 19v3 M15 19v3 M2 9h3 M2 15h3 M19 9h3 M19 15h3",
    "reload": "M20 10a8 8 0 1 0 -1 6 M20 4v6h-6",
    "next": "M9 5l7 7-7 7",
    "down": "M5 9l7 7 7-7",
    "up": "M12 20V5 M5 12l7-7 7 7",
    "open": "M14 4h6v6 M20 4l-9 9 M18 14v6H4V6h6",
    "lock": "M6 11h12v9H6Z M8.5 11V8a3.5 3.5 0 0 1 7 0v3",
    "folder": "M3 6h7l2 2h9v12H3Z M3 11h18",
    "search": "M17 10A7 7 0 1 1 3 10a7 7 0 0 1 14 0 M15 15l6 6",
    "bin": "M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
    "close": "M5 5l14 14 M19 5L5 19",
    "tune": "M4 7h9 M17 7h3 M15 5v4 M4 12h3 M11 12h9 M9 10v4 M4 17h10 M18 17h2 M16 15v4",
    "shield": "M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6Z",
    "app": "M4 5h16v14H4Z M4 9.5h16",
}

MARK = """<rect width="24" height="24" rx="7" fill="#4559e7"/>
<path d="M5 12l5 5L19 7" fill="none" stroke="white" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M7 5l.8 2.2L10 8l-2.2.8L7 11l-.8-2.2L4 8l2.2-.8Z" fill="#b8fafa"/>"""


def icon(name, color=GRAY, gap=0):
    """The gap is empty room on the right of the symbol, or on its left if negative. A symbol is 24 wide."""
    width = 24 + abs(gap)
    body = MARK if name == "logo" else (
        f'<path d="{PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round"/>')
    svg = QSvgRenderer(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{min(gap, 0)} 0 {width} 24">{body}</svg>'.encode())
    result = QIcon()
    for side in (16, 20, 22, 24, 30, 33, 44, 66, 96):       # drawn for each size, so that thin lines stay sharp
        pix = QPixmap(side * width // 24, side)
        pix.fill(Qt.transparent)
        with QPainter(pix) as painter:
            svg.render(painter)
        result.addPixmap(pix)
    return result


def mark(button, name, color=GRAY, side=18, gap=8):
    button.setIcon(icon(name, color, gap))
    button.setIconSize(QSize(side * (24 + abs(gap)) // 24, side))


def flag(widget, name, on):
    """Set a property that the style sheet looks at."""
    if widget.property(name) != on:
        widget.setProperty(name, on)
        widget.style().polish(widget)


def font():
    """Without hinting, thin Korean strokes and the gaps between letters stay even."""
    result = QFont(["Segoe UI", "Malgun Gothic"])
    result.setPixelSize(15)
    result.setHintingPreference(QFont.PreferNoHinting)
    return result


def use_theme(choice):
    """Switch to "light" or "dark". Anything else follows the setting of Windows."""
    schemes = {"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}
    QApplication.styleHints().setColorScheme(schemes.get(str(choice), Qt.ColorScheme.Unknown))
    paint_theme()


def paint_theme():
    app = QApplication.instance()
    colors.update(THEMES["dark" if app.styleHints().colorScheme() == Qt.ColorScheme.Dark else "light"])
    style = re.sub(r"@(\w+)", lambda name: colors[name[1]], STYLE)
    if app.styleSheet() != style:       # setting it draws every window again
        app.setStyleSheet(style)
    app.setFont(font())     # last, because a new theme or style brings back the fonts of Windows


class Spinner(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(22, 22)
        self.timer = QTimer(self, interval=35)
        self.timer.timeout.connect(self.advance)
        self.angle = 0
        self.hide()

    def start(self):
        self.show()
        self.timer.start()

    def stop(self):
        self.timer.stop()
        self.hide()

    def advance(self):
        self.angle = (self.angle + 14) % 360
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(colors["track"]), 3))
        p.drawEllipse(3, 3, 16, 16)
        p.setPen(QPen(QColor(BLUE), 3, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(3, 3, 16, 16, -self.angle*16, 110*16)


class Elided(QLabel):
    """One line of text, shortened to the room it has."""
    def __init__(self, mode=Qt.ElideRight, **options):
        super().__init__(**options)
        self.mode = mode
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine,
                   self.fontMetrics().elidedText(self.text(), self.mode, self.width()))


class Banner(QWidget):
    def __init__(self):
        super().__init__()
        self.art = QSvgRenderer(b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 110 106">
        <defs>
          <linearGradient id="tile" x1="0" y1="0" x2="0.7" y2="1">
            <stop stop-color="#fafcff"/><stop offset="1" stop-color="#aac7ff"/>
          </linearGradient>
          <linearGradient id="face" x1="0" y1="0" x2=".8" y2="1">
            <stop stop-color="#9fffee"/><stop offset="1" stop-color="#38dbb9"/>
          </linearGradient>
        </defs>
        <g transform="translate(2 3)">
          <ellipse cx="50" cy="86" rx="33" ry="7" fill="#1c32a2" opacity=".33"/>
          <path d="M13 60q-4 4 0 8l31 18q6 4 12 0l31-18q4-4 0-8L50 40Z" fill="#758af6"/>
          <path d="M13 60l32-18q5-3 10 0l32 18q5 3 0 6L55 84q-5 3-10 0L13 66q-5-3 0-6" fill="url(#tile)"/>
          <path d="M13 46q-4 4 0 8l31 18q6 4 12 0l31-18q4-4 0-8L50 26Z" fill="#738be6"/>
          <path d="M13 46l32-18q5-3 10 0l32 18q5 3 0 6L55 70q-5 3-10 0L13 52q-5-3 0-6" fill="url(#tile)"/>
          <path d="M13 32q-4 4 0 8l31 18q6 4 12 0l31-18q4-4 0-8L50 12Z" fill="#1bafaa"/>
          <path d="M13 32l32-18q5-3 10 0l32 18q5 3 0 6L55 56q-5 3-10 0L13 38q-5-3 0-6" fill="url(#face)"/>
          <path d="M35 35l12 7 19-14" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
          <path d="M82 3q1 11 10 12-9 1-10 12-1-11-10-12 9-1 10-12M16 12q1 6 6 7-5 1-6 7-1-6-6-7 5-1 6-7M94 63q1 7 7 8-6 1-7 8-1-7-7-8 6-1 7-8" fill="white"/>
        </g></svg>""")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(colors["hero"]))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(self.rect(), 16, 16)
        self.art.render(p, QRectF(24, (self.height()-100)/2, 104, 100))


class CheckColumn(QStyledItemDelegate):
    def editorEvent(self, event, model, option, index):
        if (event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton
                and option.state & QStyle.State_Enabled and index.flags() & Qt.ItemIsUserCheckable):
            state = Qt.Unchecked if index.data(Qt.CheckStateRole) == Qt.Checked.value else Qt.Checked
            return model.setData(index, state.value, Qt.CheckStateRole)
        return super().editorEvent(event, model, option, index)


class Megabytes(QStyledItemDelegate):
    """Shows 1300.5 as 1.3 GB while the table still sorts by the exact number."""
    def displayText(self, value, locale):
        if not isinstance(value, (int, float)):
            return str(value)
        return f"{value / 1024:,.1f} GB" if value >= 1000 else f"{value:,.0f} MB"


class Drawn(QStyledItemDelegate):
    """Draws something of its own instead of the text of a cell."""
    def empty(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        option.text = ""
        option.widget.style().drawControl(QStyle.CE_ItemViewItem, option, painter, option.widget)


class Badge(Drawn):
    def paint(self, painter, option, index):
        self.empty(painter, option, index)
        if not index.data():
            return
        face = font()
        face.setPixelSize(13)
        face.setBold(True)
        pill = QRectF(option.rect.left() + 10, option.rect.center().y() - 11, QFontMetrics(face).horizontalAdvance(index.data()) + 16, 23)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(face)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(colors["soft"]))
        painter.drawRoundedRect(pill, 6, 6)
        painter.setPen(QColor(colors["accent"]))
        painter.drawText(pill, Qt.AlignCenter, index.data())
        painter.restore()


class SpaceBar(Drawn):
    def paint(self, painter, option, index):
        self.empty(painter, option, index)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        room = QRectF(option.rect).adjusted(12, 0, -10, 0)
        painter.setPen(QColor(colors["ink"]))
        painter.drawText(room, Qt.AlignRight | Qt.AlignVCenter, index.data())
        bar = QRectF(room.left(), room.center().y() - 4, room.width() - 58, 8)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(colors["track"]))
        painter.drawRoundedRect(bar, 4, 4)
        if value := index.data(Qt.UserRole):
            bar.setWidth(max(8, bar.width() * value))
            painter.setBrush(QColor(BLUE))
            painter.drawRoundedRect(bar, 4, 4)
        painter.restore()


def meter(height, **options):
    """A bar without a number."""
    bar = QProgressBar(**options)
    bar.setTextVisible(False)
    bar.setFixedHeight(height)
    return bar


def show_share(bar, used, total, limit=.9):
    """How much of something is used, in red if hardly any is left. Returns whether it is."""
    share = used / total if total else 0
    bar.setValue(round(100 * share))
    flag(bar, "low", share > limit)
    return share > limit


def segments(titles, action):
    """Buttons side by side, one of which is always chosen."""
    frame = QFrame(objectName="modes")
    line = QHBoxLayout(frame)
    line.setContentsMargins(4, 4, 4, 4)
    line.setSpacing(2)
    buttons = []
    for i, title in enumerate(titles):
        b = QPushButton(title)
        b.setCheckable(True)
        b.setAutoExclusive(True)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda _, chosen=i: action(chosen))
        line.addWidget(b, 1)
        buttons.append(b)
    return frame, buttons


def sidebar(window, frame):
    pane = QFrame(objectName="side")
    pane.setFixedWidth(228)
    frame.addWidget(pane)
    nav = QVBoxLayout(pane)
    nav.setContentsMargins(14, 22, 14, 18)
    nav.setSpacing(4)
    logo = QHBoxLayout()
    logo.setContentsMargins(8, 0, 0, 0)
    logo.setSpacing(10)
    symbol = QLabel()
    symbol.setPixmap(window.windowIcon().pixmap(QSize(32, 32), window.devicePixelRatioF()))
    logo.addWidget(symbol)
    logo.addWidget(QLabel("WinCheck", objectName="logo"), 1)
    nav.addLayout(logo)
    nav.addSpacing(20)
    window.page_name = QLabel(objectName="brand")
    buttons = {}
    pages = [("한 번에 최적화", "bolt"), ("파일 정리", "file"), ("시작 앱", "start"),
             ("메모리", "ram"), ("드라이브", "drive"), ("Windows 설정", "tune")]
    for index in (0, 5, 1, 4, 3, 2):
        title, symbol = pages[index]
        if index in (1, 3):
            nav.addSpacing(12)
            nav.addWidget(QLabel("저장 공간" if index == 1 else "앱 관리", objectName="section"))
        b = QPushButton("  " + title, objectName="nav")
        b.setCheckable(True)
        b.setAccessibleName(title)
        b.setCursor(Qt.PointingHandCursor)
        b.setAutoExclusive(True)
        b.setIconSize(QSize(22, 22))
        if index == 3:
            b.clicked.connect(lambda: window.memory_modes[0].setChecked(True) if window.tabs.currentIndex() != 3 else None)
        b.clicked.connect(lambda _, i=index: window.tabs.setCurrentIndex(i))
        nav.addWidget(b)
        buttons[index] = b
    nav.addStretch()
    window.stats = QFrame(objectName="stats")
    metrics = QVBoxLayout(window.stats)
    metrics.setContentsMargins(14, 11, 14, 14)
    metrics.setSpacing(4)
    head = QHBoxLayout()
    head.addWidget(QLabel("PC 상태", objectName="strong"))
    window.verdict = QLabel(objectName="badge")
    head.addWidget(window.verdict, 0, Qt.AlignRight)
    metrics.addLayout(head)
    window.cards, window.meters = [], []
    for title in ("CPU", "RAM", "그래픽", "C: 여유"):
        metrics.addSpacing(3)
        row = QHBoxLayout()
        row.addWidget(QLabel(title, objectName="small"))
        value = QLabel("—", objectName="value")
        row.addWidget(value, 1, Qt.AlignRight)
        window.cards.append(value)
        window.meters.append(meter(4))
        metrics.addLayout(row)
        metrics.addWidget(window.meters[-1])
    window.disk_label = row.itemAt(0).widget()
    nav.addWidget(window.stats)
    nav.addSpacing(12)
    themes = "", "light", "dark"
    chooser, window.theme_buttons = segments(("자동", "밝게", "어둡게"), lambda i: window.set_theme(themes[i]))
    chosen = window.settings.value("theme", "")
    for name, b in zip(themes, window.theme_buttons):
        b.setAccessibleName("테마 " + b.text())
        b.setChecked(name == (chosen if chosen in themes else ""))
    window.theme_buttons[0].setToolTip("Windows의 밝은 모드와 어두운 모드를 따릅니다.")
    nav.addWidget(QLabel("테마", objectName="section"))
    nav.addWidget(chooser)

    def switch(index):
        buttons[index].setChecked(True)
        window.page_name.setText(pages[index][0])
        for i, b in buttons.items():
            b.setIcon(icon(pages[i][1], BLUE if i == index else GRAY))

    window.tabs.currentChanged.connect(switch)


def link(label, action, arrow=True):
    b = QPushButton(label, objectName="link")
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(action)
    if arrow:
        mark(b, "next", BLUE, 16, -4 if label else 0)
        b.setLayoutDirection(Qt.RightToLeft)
    return b


class Line(QFrame):
    """Something with a check box. Pressing it anywhere has the same effect."""
    opener = None       # a button that is pressed instead while the check box cannot be used

    def __init__(self, title, **options):
        super().__init__(**options)
        self.setAttribute(Qt.WA_Hover)
        self.setCursor(Qt.PointingHandCursor)
        self.check = QCheckBox(title)
        self.check.setAttribute(Qt.WA_TransparentForMouseEvents)    # it would keep them to itself while it is disabled

    def mousePressEvent(self, event):
        event.accept()      # otherwise a menu takes it and closes

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            (self.check if self.check.isEnabled() or not self.opener else self.opener).click()


def home(window):
    def section(title, lines):
        panel = QFrame(objectName="panel")
        panel.setMaximumHeight(57 + 52 * lines)
        layout.addWidget(panel, 100)
        rows = QVBoxLayout(panel)
        rows.setContentsMargins(1, 10, 1, 1)
        rows.setSpacing(0)
        header = QHBoxLayout()
        header.setContentsMargins(20, 0, 14, 6)
        header.setSpacing(6)
        header.addStrut(36)
        heading = QLabel(title, objectName="heading")
        header.addWidget(heading, 1)
        rows.addLayout(header)
        return rows, header, heading

    def add_row(rows, title, text, action):
        frame = Line(title, objectName="row")
        frame.setMinimumHeight(40)
        line = QHBoxLayout(frame)
        line.setContentsMargins(20, 0, 14, 0)
        line.setSpacing(12)
        rows.addWidget(frame, 1)
        frame.check.setFixedWidth(160)
        line.addWidget(frame.check)
        note = Elided(objectName="muted")
        note.setText(text)
        line.addWidget(note, 1)
        frame.opener = link("", action, False)
        frame.opener.setLayoutDirection(Qt.RightToLeft)
        line.addWidget(frame.opener)
        return frame.check, note, frame.opener

    page = QWidget()
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(page)
    window.tabs.addWidget(area)
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(16)
    hero = Banner()
    hero.setMinimumHeight(136)
    hero.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)     # as tall as its text needs in a narrow window
    layout.addWidget(hero)
    row = QHBoxLayout(hero)
    row.setContentsMargins(148, 12, 26, 12)
    row.setSpacing(20)
    intro = QVBoxLayout()
    intro.setSpacing(3)
    row.addLayout(intro, 1)
    window.caption = QLabel("검사 중", objectName="caption")
    window.amount = QLabel("검사 중", objectName="amount")
    window.note = QLabel(objectName="note")
    for label in (window.amount, window.note):
        label.setWordWrap(True)
    window.note.setTextFormat(Qt.PlainText)
    intro.addStretch()
    window.work_bar = meter(10, objectName="work")      # with the gap above it, so that nothing moves while it is hidden
    window.work_bar.hide()
    for widget in (window.caption, window.amount, window.note, window.work_bar):
        intro.addWidget(widget)
    intro.addStretch()
    window.run_button = QPushButton("검사 중…", objectName="run")
    window.run_button.clicked.connect(window.optimize)
    window.run_button.setEnabled(False)
    window.undo_button = QPushButton("되돌리기", objectName="undo")
    window.undo_button.setToolTip("방금 바꾼 Windows 설정과 시작 앱을 원래대로 돌립니다. 지운 파일은 돌아오지 않습니다.")
    window.undo_button.clicked.connect(window.take_back)
    window.undo_button.hide()
    actions = QVBoxLayout()
    row.addLayout(actions)
    for press in (window.run_button, window.undo_button):
        press.setCursor(Qt.PointingHandCursor)
        actions.addWidget(press)
    window.light_button = button(actions, "경량 모드", window.light_mode)
    window.light_button.setToolTip("파일 삭제나 앱 종료 없이 시각 효과, 시작 앱과 RAM 관리 항목을 선택합니다.")

    rows, header, window.heading = section("파일 정리", 3)
    window.admin_link = link("시스템 파일도 찾기", window.reopen_as_admin, False)
    mark(window.admin_link, "shield", BLUE, 20, 4)
    window.admin_link.setToolTip("Windows 임시 폴더와 오류 덤프까지 찾으려면 관리자 권한이 필요합니다.")
    header.addWidget(window.admin_link)
    header.addWidget(link("전체 파일 보기", lambda: window.view_group("")))
    window.groups = {}
    for kind, title, description in [("temp", "임시 파일", "7일 넘게 바뀌지 않은 파일과 폴더"),
                                     ("cache", "브라우저·앱 캐시", "방문 기록과 로그인은 그대로입니다"),
                                     ("report", "오류 기록", "앱이나 Windows가 멈췄을 때 남은 파일")]:
        check, note, view = add_row(rows, title, description, lambda _, key=kind: window.view_group(key))
        check.clicked.connect(lambda checked, key=kind: window.select_group(key, checked))
        view.setText("검사 중")
        mark(view, "next", BLUE, 16, -4)
        view.setAccessibleName(title + " 목록 보기")
        view.setToolTip(title + " 목록 보기")
        window.groups[kind] = check, note, view
    view.parentWidget().setProperty("last", True)

    rows, header, _ = section("앱과 Windows", 4)
    window.alert_link = link("", lambda: window.tabs.setCurrentIndex(5))
    window.alert_link.hide()
    header.addWidget(window.alert_link)
    window.tasks = {}
    for key, title in [("setting", "Windows 설정"), ("start", "시작 앱 끄기"), ("trim", "RAM 줄이기"), ("close", "앱 닫기")]:
        check, note, pick = add_row(rows, title, "확인 중", lambda _, group=key: window.pick(group))
        check.clicked.connect(lambda checked, group=key: window.choose(group, checked))
        pick.setAccessibleName(title + " 항목 고르기")
        window.tasks[key] = check, note, pick
    pick.parentWidget().setProperty("last", True)
    layout.addStretch(1)


class Choice(Line):
    """A check box with a line that explains it."""
    def __init__(self, title, note, ticked, action):
        super().__init__(title, objectName="choice")
        lines = QVBoxLayout(self)
        lines.setContentsMargins(12, 5, 18, 7)
        lines.setSpacing(0)
        self.check.setChecked(ticked)
        self.check.toggled.connect(action)
        lines.addWidget(self.check)
        if note:
            lines.addWidget(QLabel(note, objectName="hint"))
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFocusProxy(self.check)


def picker(parent, options, more, action):
    """A menu with check boxes that stays open while they are changed. Options are (title, note, ticked, action)."""
    menu = QMenu(parent, objectName="pick")
    menu.setWindowFlags(menu.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WA_TranslucentBackground)
    menu.setAttribute(Qt.WA_DeleteOnClose)
    for option in options:
        entry = QWidgetAction(menu)
        entry.setDefaultWidget(Choice(*option))
        menu.addAction(entry)
    menu.addSeparator()
    menu.addAction(more, action)
    return menu


class Switch(QCheckBox):
    def __init__(self, on, name, action):
        super().__init__()
        self.setChecked(on)
        self.setAccessibleName(name)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setFixedSize(48, 28)
        self.clicked.connect(action)

    def hitButton(self, place):
        return self.rect().contains(place)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, usable = self.isChecked(), self.isEnabled()
        body = QRectF(3, 3, 42, 22)
        p.setPen(QPen(QColor(colors["accent"]), 1.5) if self.hasFocus() else Qt.NoPen)
        p.setBrush(QColor(colors["edge" if not usable else "primary" if on else "faint"]))
        p.drawRoundedRect(body, 11, 11)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("white" if usable else colors["panel"]))
        p.drawEllipse(QRectF(body.right() - 19 if on else body.left() + 3, body.top() + 3, 16, 16))


def boxed(widget):
    """For a cell of a table, which would stretch it."""
    cell = QWidget()
    line = QHBoxLayout(cell)
    line.setContentsMargins(10, 0, 10, 0)
    line.addWidget(widget)
    line.addStretch()
    return cell


def setting_row(title, note, control=None, badge="", alert=False):
    row = QFrame(objectName="setting")
    line = QHBoxLayout(row)
    line.setContentsMargins(20, 13, 20, 14)
    line.setSpacing(18)
    text = QVBoxLayout()
    text.setSpacing(4)
    line.addLayout(text, 1)
    head = QHBoxLayout()
    head.setSpacing(9)
    head.addWidget(QLabel(title, objectName="strong"))
    if badge:
        head.addWidget(QLabel(badge, objectName="alert" if alert else "badge"))
    head.addStretch()
    text.addLayout(head)
    hint = QLabel(note, objectName="small")
    hint.setWordWrap(True)
    text.addWidget(hint)
    if control:
        line.addWidget(control)
    return row


# Parts that several pages use

def size(n):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024 or unit == "TB":
            return f"{n:,.1f} {unit}"
        n /= 1024


def date(ns):
    try:
        return time.strftime("%Y-%m-%d", time.localtime(ns / 1e9))
    except (OSError, ValueError, OverflowError):
        return "날짜 미상"


def button(layout, title, slot, primary=False):
    b = QPushButton(title)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(slot)
    b.setCursor(Qt.PointingHandCursor)
    b.setFocusPolicy(Qt.TabFocus)
    layout.addWidget(b)
    return b


def align(column, numbers):
    return (Qt.AlignRight if column in numbers else Qt.AlignLeft) | Qt.AlignVCenter


def place_menu(t, point):
    """Opened by a right click on a row whose first cell knows a path."""
    cell = t.item(t.rowAt(point.y()), 0)
    if path := cell and cell.data(Qt.UserRole):
        menu = QMenu(t)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        menu.addAction("탐색기에서 보기", lambda: subprocess.Popen(
            f'"{os.environ["SystemRoot"]}\\explorer.exe" /select,"{path}"'))
        menu.addAction("경로 복사", lambda: QApplication.clipboard().setText(path))
        menu.popup(t.viewport().mapToGlobal(point))
        return menu


def table(layout, labels, stretch, numbers=()):
    t = QTableWidget(0, len(labels))
    t.numbers = numbers         # columns whose digits line up on the right
    t.setWordWrap(False)
    t.setHorizontalHeaderLabels(labels)
    for i in range(len(labels)):
        t.horizontalHeaderItem(i).setTextAlignment(align(i, numbers))
    t.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.Stretch)
    t.horizontalHeader().setHighlightSections(False)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(46)
    t.setIconSize(QSize(20, 20))
    t.setTextElideMode(Qt.ElideMiddle)
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectRows)
    t.setShowGrid(False)
    t.setContextMenuPolicy(Qt.CustomContextMenu)
    t.customContextMenuRequested.connect(lambda point: place_menu(t, point))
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
            item.setTextAlignment(align(j, t.numbers))
            if check and j == 0:
                item.setCheckState(Qt.Unchecked)
            t.setItem(i, j, item)


STYLE = """
QWidget {font-size:15px;color:@ink}
QWidget#window {background:@bg}
QDialog {background:@panel}
QLabel {background:transparent}
QLabel#brand {font-size:26px;font-weight:bold}
QLabel#muted {color:@muted}
QLabel#small {font-size:14px;color:@muted}
QLabel#section {font-size:13px;font-weight:bold;color:@muted;padding:2px 10px}
QLabel#value,QLabel#strong {font-weight:bold}
QLabel#heading {font-size:17px;font-weight:bold}
QLabel#logo {font-size:21px;font-weight:bold}
QLabel#badge,QLabel#alert {border-radius:6px;padding:1px 8px;font-size:13px;font-weight:bold;color:@accent;background:@soft}
QLabel#alert,QLabel#badge[low="true"] {color:@danger;background:@alert}
QLabel#guide {background:@quiet;border:1px solid @line;border-radius:12px;padding:12px 18px;color:@muted}
QLabel#caption {color:white;font-weight:bold}
QLabel#amount {color:white;font-size:32px;font-weight:bold}
QLabel#note {color:white}
QFrame#side {background:@side;border:0;border-right:1px solid @line}
QFrame#stats {background:@quiet;border-radius:12px}
QFrame#panel {background:@panel;border:1px solid @line;border-radius:14px}
QFrame#row {border:0;border-top:1px solid @line}
QFrame#row:hover,QFrame#choice:hover {background:@quiet}
QFrame#row[last="true"] {border-bottom-left-radius:13px;border-bottom-right-radius:13px}
QFrame#choice {border:0;border-radius:8px}
QFrame#setting {border:0;border-bottom:1px solid @line}
QLabel#qt_msgbox_label {min-width:340px;padding:8px 14px 4px 6px}
QLabel#qt_msgbox_informativelabel {min-width:340px;padding:0 14px 10px 6px;color:@muted}
QLabel#qt_msgboxex_icon_label {padding:10px 4px 0 10px}
QDialogButtonBox QPushButton {min-width:76px}
QScrollArea,QScrollArea > QWidget > QWidget {background:transparent;border:0}
QScrollArea#list {background:@panel;border:1px solid @line;border-radius:12px}
QPushButton,QComboBox,QLineEdit {background:@field;border:1px solid @edge;border-radius:9px;padding:9px 16px}
QPushButton:hover,QComboBox:hover {background:@quiet;border-color:@faint}
QPushButton:pressed {background:@track}
QPushButton#primary {background:@primary;color:white;border-color:@primary;font-weight:bold}
QPushButton#primary:hover {background:@hover;border-color:@hover}
QPushButton#danger {color:@danger}
QPushButton#danger:hover {background:@alert;border-color:@danger}
QPushButton#nav {background:transparent;text-align:left;border:1px solid transparent;border-radius:10px;padding:0 10px;height:42px}
QPushButton#nav:hover {background:@quiet}
QPushButton#nav:checked {background:@soft;color:@accent;font-weight:bold}
QPushButton#run {background:#f1f3ff;color:#3143b8;border:2px solid transparent;border-radius:12px;padding:13px 26px;font-size:17px;font-weight:bold}
QPushButton#run:hover {background:white}
QPushButton#link {background:transparent;color:@accent;border-color:transparent;padding:6px 8px}
QPushButton#link[quiet="true"] {color:@muted}
QPushButton#link:hover {background:@soft}
QPushButton#crumb {background:transparent;color:@accent;border-color:transparent;padding:6px 7px}
QPushButton#crumb:hover {background:@soft}
QPushButton#undo {background:transparent;color:white;border:2px solid #b4bdf0;border-radius:12px;padding:13px 26px;font-size:17px;font-weight:bold}
QPushButton#undo:hover {background:rgba(255,255,255,30)}
QPushButton#tile {background:@panel;border:1px solid @line;border-radius:12px;padding:0}
QPushButton#tile:hover {border-color:@faint}
QPushButton#tile:checked {background:@soft;border-color:@accent}
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#danger:disabled {background:@track;color:@faint;border-color:transparent}
QPushButton#link:disabled {background:transparent;color:@faint}
QPushButton#tile:disabled {background:@panel;border-color:@line}
QPushButton#tile:checked:disabled {background:@soft;border-color:@accent}
QPushButton#run:disabled {background:rgba(255,255,255,38);color:white}
QFrame#modes {background:@track;border-radius:11px}
QFrame#modes QPushButton {background:transparent;border-color:transparent;border-radius:8px;color:@muted;padding:7px 4px}
QFrame#modes QPushButton:hover {color:@ink}
QFrame#modes QPushButton:checked {background:@field;border-color:@edge;color:@accent;font-weight:bold}
QTableWidget QPushButton {border-radius:8px;padding:6px 10px;font-size:14px}
QTableWidget QPushButton#primary {background:@soft;color:@accent;border-color:@soft}
QTableWidget QPushButton#primary:hover {background:@primary;color:white}
QTableWidget QPushButton#primary:disabled {background:transparent;color:@faint;border-color:@line}
QPushButton:focus,QPushButton#nav:focus,QPushButton#link:focus,QPushButton#crumb:focus,QPushButton#tile:focus,QPushButton#primary:focus,QPushButton#danger:focus,QFrame#modes QPushButton:focus,QComboBox:focus,QLineEdit:focus {border-color:@accent}
QPushButton#run:focus,QPushButton#undo:focus {border-color:white}
QLineEdit {padding-left:8px}
QComboBox::drop-down {border:0;width:34px}
QComboBox::down-arrow {image:url(art:down.svg);width:14px;height:14px}
QComboBox QAbstractItemView {background:@panel;border:1px solid @edge;outline:0;selection-background-color:@soft;selection-color:@ink}
QCheckBox {font-weight:bold;spacing:10px;padding:5px 0}
QCheckBox:hover {color:@accent}
QCheckBox:focus {color:@accent}
QCheckBox:disabled {color:@faint}
QCheckBox::indicator,QTableWidget::indicator {width:18px;height:18px;border:1px solid @faint;border-radius:5px;background:@field}
QCheckBox::indicator:checked,QTableWidget::indicator:checked {background:@primary;border-color:@primary;image:url(art:check.svg)}
QCheckBox::indicator:indeterminate {background:@primary;border-color:@primary;image:url(art:dash.svg)}
QCheckBox::indicator:unchecked:disabled {background:@track;border-color:@edge}
QTableWidget::indicator:checked:disabled {background:@faint;border-color:@faint}
QMenu {background:@panel;border:1px solid @edge;padding:6px}
QMenu#pick {border-radius:12px}
QMenu::item {padding:8px 18px;border-radius:8px}
QMenu#pick::item {color:@accent}
QMenu::item:selected {background:@soft}
QMenu::separator {height:1px;background:@line;margin:6px 8px}
QMenu QLabel#hint {font-size:13px;color:@muted;padding-left:28px}
QTableWidget {background:@panel;border:1px solid @line;border-radius:12px;padding:1px;outline:0;selection-background-color:@soft;selection-color:@ink}
QTableWidget::item {padding:0 10px;border:0;border-bottom:1px solid @line}
QTableWidget::item:selected {background:@soft;color:@ink}
QHeaderView {background:transparent;border:0}
QHeaderView::section {background:transparent;color:@muted;border:0;border-bottom:1px solid @line;padding:12px 12px;font-size:14px;font-weight:bold}
QHeaderView::down-arrow {image:url(art:down.svg);width:12px;height:12px}
QHeaderView::up-arrow {image:url(art:up.svg);width:12px;height:12px}
QTableCornerButton::section {background:transparent;border:0}
QProgressBar {background:@track;border:0;border-radius:5px}
QProgressBar::chunk {background:#6a7bf0;border-radius:5px}
QPushButton#tile QProgressBar,QPushButton#tile QProgressBar::chunk {border-radius:3px}
QFrame#stats QProgressBar,QFrame#stats QProgressBar::chunk {border-radius:2px}
QProgressBar[low="true"]::chunk {background:#d9566f}
QProgressBar#work {background:rgba(255,255,255,60);border-radius:3px;margin-top:4px}
QProgressBar#work::chunk {background:white;border-radius:3px}
QScrollBar:vertical {background:transparent;width:13px;margin:3px}
QScrollBar:horizontal {background:transparent;height:13px;margin:3px}
QScrollBar::handle {background:@scroll;border-radius:3px}
QScrollBar::handle:vertical {min-height:40px}
QScrollBar::handle:horizontal {min-width:40px}
QScrollBar::handle:hover {background:@faint}
QScrollBar::add-line,QScrollBar::sub-line {width:0;height:0}
QScrollBar::add-page,QScrollBar::sub-page {background:transparent}
QToolTip {background:@panel;color:@ink;border:1px solid @edge;padding:6px 8px;font-size:14px}
"""

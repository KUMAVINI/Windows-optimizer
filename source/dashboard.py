from PySide6.QtCore import Qt, QRectF, QSize, QTimer, QEvent
from PySide6.QtGui import QColor, QPainter, QPen, QIcon, QPixmap, QLinearGradient
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
                               QPushButton, QCheckBox, QStyledItemDelegate, QSizePolicy, QStyle)


PATHS = {
    "home": "M3 10L12 3l9 7v10H15v-6H9v6H3Z",
    "drive": "M3 14L6 5h12l3 9v5H3Z M3 14h18 M17 16.5h.6 M13.5 16.5h.6",
    "file": "M6 3h8l5 5v13H6Z M14 3v6h5 M9 13h7 M9 17h5",
    "start": "M12 2v10 M6 5a9 9 0 1 0 12 0",
    "ram": "M5 5h14v14H5Z M9 9h6v6H9Z M9 2v3 M15 2v3 M9 19v3 M15 19v3 M2 9h3 M2 15h3 M19 9h3 M19 15h3",
    "reload": "M20 10a8 8 0 1 0 -1 6 M20 4v6h-6",
    "next": "M9 5l7 7-7 7",
    "back": "M20 12H4 M11 5l-7 7 7 7",
    "folder": "M3 6h7l2 2h9v12H3Z M3 11h18",
    "search": "M17 10A7 7 0 1 1 3 10a7 7 0 0 1 14 0 M15 15l6 6",
    "bin": "M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
    "check": "M4 12l5 5L20 6",
    "close": "M5 5l14 14 M19 5L5 19",
    "tune": "M4 7h9 M17 7h3 M15 5v4 M4 12h3 M11 12h9 M9 10v4 M4 17h10 M18 17h2 M16 15v4",
    "shield": "M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6Z",
}

MARK = """<rect width="24" height="24" rx="7" fill="#4559e7"/>
<path d="M5 12l5 5L19 7" fill="none" stroke="white" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M7 5l.8 2.2L10 8l-2.2.8L7 11l-.8-2.2L4 8l2.2-.8Z" fill="#b8fafa"/>"""


def icon(name, color="#56617b"):
    body = MARK if name == "logo" else (
        f'<path d="{PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round"/>')
    svg = QSvgRenderer(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'.encode())
    pix = QPixmap(96, 96)
    pix.fill(Qt.transparent)
    with QPainter(pix) as painter:
        svg.render(painter)
    return QIcon(pix)


class Spinner(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(21, 21)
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
        p.setPen(QPen(QColor("#dce4fc"), 3))
        p.drawEllipse(3, 3, 15, 15)
        p.setPen(QPen(QColor("#4356dc"), 3, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(3, 3, 15, 15, -self.angle*16, 110*16)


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
        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0, QColor("#354acb"))
        gradient.setColorAt(1, QColor("#6454de"))
        p.setBrush(gradient)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(self.rect(), 16, 16)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 20), 1.2))
        for r in range(116, 221, 15):
            p.drawEllipse(QRectF(self.width() - 135 - r, self.height()+105-r, 2*r, 2*r))
        self.art.render(p, QRectF(12, (self.height()-95)/2, 96, 95))


class CheckColumn(QStyledItemDelegate):
    def editorEvent(self, event, model, option, index):
        if (event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton
                and option.state & QStyle.State_Enabled and index.flags() & Qt.ItemIsUserCheckable):
            state = Qt.Unchecked if index.data(Qt.CheckStateRole) == Qt.Checked.value else Qt.Checked
            return model.setData(index, state.value, Qt.CheckStateRole)
        return super().editorEvent(event, model, option, index)


class SpaceBar(QStyledItemDelegate):
    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(option.rect).adjusted(5, 10, -6, -10)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#e5eaf7"))
        painter.drawRoundedRect(bounds, 5, 5)
        value = index.data(Qt.UserRole) or 0
        if value:
            bar = QRectF(bounds)
            bar.setWidth(bounds.width() * value)
            painter.setBrush(QColor("#acbcff"))
            painter.drawRoundedRect(bar, 5, 5)
        painter.setPen(QColor("#18254b"))
        painter.drawText(bounds, Qt.AlignCenter, index.data())
        painter.restore()


def sidebar(window, frame):
    pane = QFrame(objectName="side")
    pane.setFixedWidth(170)
    frame.addWidget(pane)
    nav = QVBoxLayout(pane)
    nav.setContentsMargins(10, 18, 10, 15)
    nav.setSpacing(5)
    logo = QHBoxLayout()
    logo.setContentsMargins(7, 0, 0, 0)
    mark = QLabel()
    mark.setPixmap(window.windowIcon().pixmap(QSize(28, 28), window.devicePixelRatioF()))
    logo.addWidget(mark)
    logo.addWidget(QLabel("WinCheck", objectName="logo"), 1)
    nav.addLayout(logo)
    nav.addSpacing(18)
    window.page_name = QLabel(objectName="brand")
    buttons = {}
    pages = [("빠른 정리", "home"), ("파일 정리", "file"), ("시작 앱", "start"),
             ("메모리", "ram"), ("드라이브", "drive"), ("Windows 최적화", "tune")]
    for index in (0, 5, 1, 4, 3, 2):
        title, symbol = pages[index]
        if index in (1, 3):
            nav.addSpacing(9)
            nav.addWidget(QLabel("  저장 공간" if index == 1 else "  앱 관리", objectName="section"))
        b = QPushButton("  " + title, objectName="nav")
        b.setCheckable(True)
        b.setAccessibleName(title)
        b.setCursor(Qt.PointingHandCursor)
        b.setAutoExclusive(True)
        b.setIconSize(QSize(19, 19))
        if index == 3:
            b.clicked.connect(lambda: window.memory_modes[0].setChecked(True) if window.tabs.currentIndex() != 3 else None)
        b.clicked.connect(lambda _, i=index: window.tabs.setCurrentIndex(i))
        nav.addWidget(b)
        buttons[index] = b
    nav.addStretch()
    panel = QFrame(objectName="stats")
    metrics = QVBoxLayout(panel)
    metrics.setContentsMargins(10, 10, 10, 11)
    metrics.setSpacing(6)
    metrics.addWidget(QLabel("PC 상태", objectName="strong"))
    window.cards = []
    for title in ("CPU", "RAM", "그래픽", "C: 여유"):
        row = QHBoxLayout()
        row.addWidget(QLabel(title, objectName="small"))
        value = QLabel("—", objectName="value")
        row.addWidget(value, 1, Qt.AlignRight)
        window.cards.append(value)
        metrics.addLayout(row)
    window.disk_label = row.itemAt(0).widget()
    nav.addWidget(panel)

    def switch(index):
        buttons[index].setChecked(True)
        window.page_name.setText(pages[index][0])
        for i, b in buttons.items():
            b.setIcon(icon(pages[i][1], "#3d4dd6" if i == index else "#626e86"))

    window.tabs.currentChanged.connect(switch)


def link(label, action):
    b = QPushButton(label, objectName="link")
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(action)
    return b


def home(window):
    def select_apps(tab):
        if tab == 3:
            window.memory_modes[1].setChecked(True)
        window.tabs.setCurrentIndex(tab)

    page = QWidget()
    window.tabs.addWidget(page)
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(12)
    hero = Banner()
    row = QHBoxLayout(hero)
    row.setContentsMargins(114, 15, 19, 15)
    intro = QVBoxLayout()
    intro.setSpacing(4)
    row.addLayout(intro, 1)
    window.caption = QLabel("검사 중", objectName="caption")
    window.amount = QLabel("검사 중", objectName="amount")
    window.note = QLabel(objectName="note")
    window.note.setWordWrap(True)
    window.note.setTextFormat(Qt.PlainText)
    for widget in (window.caption, window.amount, window.note):
        intro.addWidget(widget)
    window.run_button = QPushButton("검사 중…", objectName="run")
    window.run_button.setCursor(Qt.PointingHandCursor)
    window.run_button.clicked.connect(window.optimize)
    window.run_button.setEnabled(False)
    row.addWidget(window.run_button)
    hero.setMinimumHeight(122)
    layout.addWidget(hero)
    for index in range(2):
        panel = QFrame(objectName="panel")
        options = QVBoxLayout(panel)
        options.setContentsMargins(16, 10, 16, 10)
        options.setSpacing(1)
        header = QHBoxLayout()
        header.setSpacing(10)
        heading = QLabel("앱과 Windows" if index else "파일 정리", objectName="heading")
        header.addWidget(heading)
        if index:
            header.addStretch()
            header.addWidget(QLabel("선택한 것만 적용합니다", objectName="small"))
        else:
            window.heading = heading
            header.addStretch()
            window.admin_link = link("시스템 파일도 찾기", window.reopen_as_admin)
            window.admin_link.setIcon(icon("shield", "#394fcb"))
            window.admin_link.setToolTip("Windows 임시 폴더와 오류 덤프까지 찾으려면 관리자 권한이 필요합니다.")
            header.addWidget(window.admin_link)
            header.addWidget(link("전체 파일 보기  ›", lambda: window.view_group("")))
        options.addLayout(header)
        options.addSpacing(4)
        if not index:
            window.groups = {}
            window.views = {}
            for kind, title, description in [("temp", "임시 파일", "7일 넘게 바뀌지 않은 파일과 폴더"),
                                             ("cache", "브라우저 캐시", "브라우저를 닫은 뒤에 지울 수 있습니다"),
                                             ("report", "오류 기록", "앱이나 Windows가 멈췄을 때 남은 파일")]:
                line = QHBoxLayout()
                check = QCheckBox(title)
                check.setFixedWidth(120)
                check.setCursor(Qt.PointingHandCursor)
                check.clicked.connect(lambda checked, key=kind: window.select_group(key, checked))
                line.addWidget(check)
                line.addWidget(QLabel(description, objectName="muted"), 1)
                detail = QLabel("검사 중", objectName="small")
                line.addWidget(detail)
                view = link("", lambda _, key=kind: window.view_group(key))
                view.setIcon(icon("next"))
                view.setAccessibleName(title + " 목록 보기")
                view.setToolTip(title + " 목록 보기")
                view.setFixedSize(30, 30)
                line.addWidget(view)
                options.addLayout(line, 1)
                window.groups[kind] = check, detail
                window.views[kind] = view
        else:
            window.action_links = {}
            for attr, label, tab in [("trim", "RAM 줄이기", 3), ("close_choice", "앱 닫기", 3),
                                     ("startup_choice", "자동 실행 끄기", 2)]:
                line = QHBoxLayout()
                check = QCheckBox(label)
                check.setFixedWidth(120)
                check.setCursor(Qt.PointingHandCursor)
                check.clicked.connect(lambda checked, key=attr: window.toggle_action(key, checked))
                setattr(window, attr, check)
                line.addWidget(check)
                check.hide()
                setup = link(" " + label, lambda _, i=tab: select_apps(i))
                setup.setObjectName("setup")
                setup.setFixedWidth(120)
                setup.setIcon(icon({"trim":"ram", "close_choice":"close", "startup_choice":"start"}[attr], "#5165d8"))
                line.addWidget(setup)
                window.action_links[attr] = setup
                summary = QLabel("대상 확인 중", objectName="muted")
                summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                summary.setTextFormat(Qt.PlainText)
                line.addWidget(summary, 1)
                choose = link("앱 선택  ›", lambda _, i=tab: select_apps(i))
                choose.setAccessibleName(label + " 대상 앱 선택")
                line.addWidget(choose)
                options.addLayout(line, 1)
                if tab == 2:
                    window.start_list = summary
                elif attr == "trim":
                    window.trim_note = summary
                else:
                    window.close_list = summary
            line = QHBoxLayout()
            setup = link(" Windows 설정", lambda: window.tabs.setCurrentIndex(5))
            setup.setObjectName("setup")
            setup.setFixedWidth(120)
            setup.setIcon(icon("tune", "#5165d8"))
            line.addWidget(setup)
            window.tune_summary = QLabel("확인 중", objectName="muted")
            window.tune_summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            line.addWidget(window.tune_summary, 1)
            line.addWidget(link("설정 보기  ›", lambda: window.tabs.setCurrentIndex(5)))
            options.addLayout(line, 1)
        layout.addWidget(panel, 1)


def setting_row(title, note, state, action, callback, badge="", alert=False):
    row = QFrame(objectName="setting")
    line = QHBoxLayout(row)
    line.setContentsMargins(14, 8, 12, 9)
    line.setSpacing(12)
    text = QVBoxLayout()
    text.setSpacing(3)
    line.addLayout(text, 1)
    head = QHBoxLayout()
    head.setSpacing(7)
    head.addWidget(QLabel(title, objectName="strong"))
    if badge:
        head.addWidget(QLabel(badge, objectName="alert" if alert else "badge"))
    head.addStretch()
    text.addLayout(head)
    hint = QLabel(note, objectName="small")
    hint.setWordWrap(True)
    text.addWidget(hint)
    if state:
        line.addWidget(QLabel(state, objectName="value"))
    if action:
        press = QPushButton(action)
        press.setCursor(Qt.PointingHandCursor)
        press.setFixedWidth(104)
        press.setAccessibleName(f"{title} {action}")
        press.clicked.connect(callback)
        line.addWidget(press)
    else:
        line.addSpacing(116)
    return row


STYLE = """
QWidget {font:13px 'Malgun Gothic';color:#1c2840}
QWidget#window {background:#f5f7fc}
QLabel {background:transparent}
QLabel#brand {font-size:21px;font-weight:bold;letter-spacing:-1px}
QLabel#small,QLabel#section {font-size:12px;color:#5c6881}
QLabel#value {font:bold 12px 'Segoe UI'}
QLabel#muted {color:#53607a}
QLabel#strong {font-size:13px;font-weight:bold}
QLabel#heading {font-size:15px;font-weight:bold}
QLabel#logo {font:bold 19px 'Segoe UI';letter-spacing:-0.5px;color:#18223b}
QFrame#side {background:#fff;border-right:1px solid #e3e7f0}
QFrame#stats {background:#f3f6fb;border-radius:11px}
QFrame#panel {background:white;border:1px solid #e1e6f0;border-radius:14px}
QFrame#setting {background:transparent;border:none;border-bottom:1px solid #eff1f6}
QScrollArea {background:white;border:1px solid #e1e6f0;border-radius:10px}
QWidget#settings {background:white}
QLabel#badge {background:#e7ecff;color:#3a4fcb;border-radius:5px;padding:1px 6px;font-size:11px;font-weight:bold}
QLabel#alert {background:#fdebee;color:#b9314c;border-radius:5px;padding:1px 6px;font-size:11px;font-weight:bold}
QFrame#modes {background:#e7ebf6;border-radius:10px}
QFrame#modes QPushButton {background:transparent;border:1px solid transparent;color:#4f5d79;padding:6px 11px}
QFrame#modes QPushButton:hover {background:#f2f5ff}
QFrame#modes QPushButton:checked {background:white;color:#374cc9;border-color:#dce1f7}
QFrame#modes QPushButton:focus {border-color:#7486f2}
QLabel#guide {background:#eaf0ff;color:#34456e;border-radius:10px;padding:10px 12px}
QTableWidget QPushButton,QTableWidget QPushButton#primary {font-size:12px;padding:6px 7px;border-radius:7px}
QLabel#caption {color:#eef1ff;font-size:13px;font-weight:bold}
QLabel#amount {color:white;font:bold 25px 'Segoe UI','Malgun Gothic'}
QLabel#note {color:#f2f5ff;font-size:12px}
QPushButton,QComboBox,QLineEdit {background:white;border:1px solid #d7ddea;border-radius:8px;padding:7px 10px;font-weight:bold}
QComboBox#mode {margin:3px;border-radius:6px;padding:3px 4px;color:#3349c3;font-size:12px}
QProgressBar#capacity {margin:0;border-radius:4px}
QProgressBar#capacity::chunk {background:#5463de;border-radius:4px}
QPushButton:hover,QComboBox:hover {background:#f0f3ff;border-color:#aab4e9}
QPushButton:pressed {background:#dee5ff}
QPushButton#primary {background:#4154dc;color:white;border:1px solid #4154dc;padding:8px 14px}
QPushButton#primary:hover {background:#2e40c6}
QPushButton#nav {background:transparent;text-align:left;border:0;padding:0 3px 0 10px;height:39px;color:#414d67;font-weight:bold}
QPushButton#nav:hover {background:#f2f5fa}
QPushButton#nav:checked {background:#eaf0ff;color:#354bd1}
QPushButton#run {background:white;color:#3748c4;border:0;font-size:14px;padding:12px 19px;border-radius:10px}
QPushButton#run:hover {background:#e6edff}
QPushButton#link {color:#394fcb;border:0;padding:6px 5px;background:transparent}
QPushButton#link:hover {background:#eef2ff}
QPushButton#setup {background:transparent;text-align:left;border:none;padding:6px 0}
QPushButton#setup:hover {color:#344acb;background:#f3f6ff}
QPushButton#setup:focus {border:1px solid #7486f2}
QLineEdit {font-weight:normal}
QPushButton#danger {color:#b9314c;background:#fff;border:1px solid #f1c9cf}
QPushButton#danger:hover {background:#fff1f3}
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#danger:disabled {background:#e9edf5;color:#7a8396;border:1px solid #e4e8f0}
QPushButton#run:disabled {color:#f3f5ff;background:rgba(255,255,255,40);border:1px solid rgba(255,255,255,80)}
QPushButton#link:disabled {background:transparent;color:#8993a7;border:0}
QPushButton:focus,QComboBox:focus,QLineEdit:focus,QCheckBox:focus,QPushButton#nav:focus,QPushButton#link:focus,QPushButton#primary:focus {border:1px solid #7486f2}
QCheckBox {font-weight:bold;spacing:8px;padding:4px 0}
QCheckBox::indicator,QTableWidget::indicator {width:16px;height:16px}
QCheckBox:disabled {color:#798297}
QTableWidget {background:white;border:1px solid #e0e5f0;alternate-background-color:#fafbfe;border-radius:10px;selection-background-color:#e6edff;selection-color:#192665}
QTableWidget::item {padding:4px;border-bottom:1px solid #eff1f6}
QHeaderView::section {background:#e9edf6;padding:8px 5px;border:none;font-weight:bold;color:#45516c;font-size:12px}
QComboBox QAbstractItemView {background:white;color:#202c49;selection-background-color:#e9eeff;selection-color:#243ba9}
QProgressBar {background:#e6ebf7;border:none;border-radius:4px}
QScrollBar:vertical {background:transparent;width:11px;margin:2px}
QScrollBar::handle:vertical {background:#cbd3e4;border-radius:3px;min-height:34px}
QScrollBar::handle:vertical:hover {background:#a9b5d0}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent}
QToolTip {background:#152241;color:white;border:none;padding:5px}
"""

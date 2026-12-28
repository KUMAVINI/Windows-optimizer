"""The name that a program gives itself, and its symbol."""
import ctypes as ct
import os
from ctypes import wintypes as wt
from pathlib import Path
from threading import Thread
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap


def program(command):
    """The path of the program in a command line, or nothing."""
    command = os.path.expandvars(command.strip())
    end = command.lower().find(".exe") + 4
    path = command[1:].split('"')[0] if command.startswith('"') else command[:end] if end > 3 else ""
    return path if Path(path).is_absolute() else ""


def description(path):
    version, place, length = ct.windll.version, ct.c_void_p(), wt.UINT()
    data = ct.create_string_buffer(version.GetFileVersionInfoSizeW(path, None) or 1)
    if (version.GetFileVersionInfoW(path, 0, len(data), data)
            and version.VerQueryValueW(data, r"\VarFileInfo\Translation", ct.byref(place), ct.byref(length)) and length.value > 3):
        language, page = (ct.c_ushort * 2).from_address(place.value)
        if version.VerQueryValueW(data, rf"\StringFileInfo\{language:04x}{page:04x}\FileDescription",
                                  ct.byref(place), ct.byref(length)) and length.value:
            name = ct.wstring_at(place).strip()
            return "" if name.startswith("TODO") else name      # as some tools for programmers fill it in
    return ""


def picture(path):
    user, handle = ct.windll.user32, wt.HICON()
    if user.PrivateExtractIconsW(path, 0, 48, 48, ct.byref(handle), None, 1, 0) != 1 or not handle:
        return QImage()
    try:
        return QImage.fromHICON(handle.value)
    finally:
        user.DestroyIcon(handle)


class Programs(QObject):
    """Reads every program once in a thread of its own, because the disk that it is on may be asleep."""
    read = Signal(str, str, QImage)
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.known = {}
        self.read.connect(self.keep)
        self.timer = QTimer(self, interval=80, singleShot=True)     # several of them arrive together
        self.timer.timeout.connect(self.changed)

    def look(self, path):
        """What is known by now. The symbol may be missing."""
        if path not in self.known:
            self.known[path] = Path(path).stem, None
            Thread(target=self.find, args=(path,), daemon=True).start()
        return self.known[path]

    def name(self, path):
        return self.look(path)[0]

    def find(self, path):
        """Runs in a thread of its own."""
        try:
            self.read.emit(path, description(path), picture(path))
        except RuntimeError:        # the window was closed in the meantime
            pass

    def keep(self, path, name, image):
        self.known[path] = name or Path(path).stem, None if image.isNull() else QIcon(QPixmap.fromImage(image))
        self.timer.start()

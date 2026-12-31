import time
from pathlib import Path
from threading import Event
from unittest.mock import patch, Mock
import WinCheck as w
import drive
import maintenance as m
from PySide6.QtTest import QTest
from test_dashboard import WindowTest

READ_BIN = drive.recycle_info


def folder(name, *children, small=0):
    item = m.Item(name, small, 1 if small else 0, 0, [])
    for child in children:
        item.add(child)
        item.size += child.size
        item.files += child.files
    return item


def tree():
    return folder("D:\\", folder("videos", folder("old", m.Item("a.mov", 40), small=5), m.Item("b.mov", 30)),
                  m.Item("setup.iso", 20), folder("Windows", small=10), small=3)


class DriveTests(WindowTest):
    def setUp(self):
        super().setUp()
        drive.drives.return_value = {"C:\\": True, "D:\\": True, "E:\\": False}
        for change in (patch.object(drive.psutil, "disk_usage", return_value=Mock(total=300, free=200)),
                       patch.object(m, "identify", side_effect=lambda path: ("identity of", path.name)),
                       patch.object(m, "remove")):
            change.start()
            self.addCleanup(change.stop)
        self.win = self.window()
        self.page = self.win.drive

    def show(self):
        """Open the page and wait for the drives."""
        self.win.tabs.setCurrentIndex(4)
        self.until(lambda: not self.page.reading)

    def analyze(self):
        self.show()
        with patch.object(m, "analyze", return_value=(tree(), 0)) as analyze:
            self.page.tiles["D:\\"].click()
            self.wait(self.win)
        self.assertEqual(analyze.call_args.args[0], "D:\\")

    def names(self):
        return [self.page.space.item(row, 1).text() for row in range(self.page.space.rowCount())]

    def click(self, name, column=1):
        cell = self.page.space.visualItemRect(self.page.space.item(self.names().index(name), column))
        QTest.mouseClick(self.page.space.viewport(), w.Qt.LeftButton, pos=cell.center())

    def pause(self):
        """As if the next click was not part of a double click."""
        self.page.pressed = 0, self.page.pressed[1]

    def test_drives_are_shown_before_they_answer(self):
        awake = Event()
        def slow(root):
            awake.wait(5)
            if root == "E:\\":
                raise OSError("no card")
            return Mock(total=300, free=20 if root == "C:\\" else 200)
        with patch.object(drive.psutil, "disk_usage", side_effect=slow):
            self.win.tabs.setCurrentIndex(4)
            shown = {root: tile.isVisible() for root, tile in self.page.tiles.items()}
            self.assertEqual(shown, {"C:\\": True, "D:\\": True, "E:\\": False})
            self.assertEqual(self.page.tiles["C:\\"].free.text(), "확인 중…")
            awake.set()
            self.show()
            self.assertEqual(self.page.tiles["C:\\"].free.text(), "여유 20.0 B")
            self.assertEqual([self.page.tiles[root].bar.property("low") for root in ("C:\\", "D:\\")], [True, False])
            self.assertFalse(self.page.tiles["E:\\"].isVisible())

    def test_first_look_needs_one_click(self):
        self.show()
        with patch.object(drive, "SYSTEM", "C:\\"), patch.object(m, "analyze", return_value=(tree(), 0)) as analyze:
            self.page.message()
            self.assertEqual(self.page.tip_button.text(), "C: 드라이브 분석")
            self.page.tip_button.click()
            self.assertTrue(self.page.tip_button.isHidden())
            self.wait(self.win)
        self.assertEqual((analyze.call_args.args[0], self.page.tiles["C:\\"].isChecked()), ("C:\\", True))

    def test_moving_around_needs_no_second_analysis(self):
        self.analyze()
        top = ["videos", "setup.iso", "Windows", "그 밖의 작은 파일 1개"]
        self.assertEqual(self.names(), top)
        self.click("videos")
        self.assertEqual(self.names(), ["old", "b.mov"])
        self.click("old")                                       # the second half of a double click
        self.assertEqual(self.names(), ["old", "b.mov"])
        self.pause()
        self.click("old")
        self.assertEqual(self.names(), ["a.mov", "그 밖의 작은 파일 1개"])
        self.press(self.page, w.Qt.Key_Backspace)
        self.assertEqual(self.page.space.currentRow(), 0)       # the folder that was left
        self.page.trail.itemAt(0).widget().click()
        self.assertEqual(self.names(), top)
        self.page.modes[1].click()
        self.assertEqual(self.names(), ["a.mov", "b.mov", "setup.iso"])
        self.assertEqual(self.page.space.item(0, 4).text(), "videos\\old")
        self.pause()
        self.click("a.mov", 4)
        self.assertEqual(self.page.folder.path, Path("D:/videos/old"))
        with patch.object(m, "analyze", return_value=(tree(), 0)) as analyze:
            self.page.tiles["C:\\"].click()
            self.wait(self.win)
            self.page.tiles["D:\\"].click()
            self.assertEqual(self.names(), top)
            self.assertEqual(analyze.call_count, 1)
            self.page.open(self.page.items[0])
            self.win.refresh.click()                            # comes back to the same folder
            self.wait(self.win)
            self.assertEqual(self.names(), ["old", "b.mov"])

    def test_choices_are_kept_while_moving(self):
        self.analyze()
        self.assertFalse(self.page.delete_button.isEnabled())
        self.assertFalse(self.page.space.item(2, 0).flags() & w.Qt.ItemIsUserCheckable)     # Windows
        self.click("Windows", 0)
        self.click("setup.iso")
        self.click("setup.iso")                                 # a double click does not undo itself
        self.page.open(self.page.items[0])
        self.click("b.mov", 0)
        self.assertEqual({item.name: known for item, known in self.page.chosen.items()},
                         {"setup.iso": ("identity of", "setup.iso"), "b.mov": ("identity of", "b.mov")})
        self.assertIn("2개 선택  ·  50.0 B", self.page.total.text())
        self.page.go_up()
        self.click("videos", 0)                                 # contains b.mov
        self.assertEqual([item.name for item in self.page.targets()], ["videos", "setup.iso"])
        self.assertIn("95.0 B", self.page.total.text())
        self.page.open(self.page.items[0])
        self.assertEqual([self.page.space.item(i, 0).checkState() for i in range(2)], [w.Qt.Checked] * 2)
        self.assertFalse(self.page.space.item(0, 0).flags() & w.Qt.ItemIsUserCheckable)
        self.page.clear.click()
        self.assertEqual((self.page.chosen, self.page.delete_button.isEnabled()), ({}, False))
        with patch.object(m, "identify", side_effect=ValueError("Windows가 쓰는 항목")), \
                patch.object(w.Dashboard, "error") as error:
            self.click("b.mov", 0)
            self.app.processEvents()
            self.assertIn("Windows가 쓰는 항목", error.call_args.args[0])
            self.assertEqual(self.page.chosen, {})
            self.assertFalse(self.page.space.item(1, 0).flags() & w.Qt.ItemIsUserCheckable)

    def test_several_items_are_deleted_together(self):
        self.analyze()
        for name in ("videos", "setup.iso"):
            self.click(name, 0)
        videos, setup = self.page.targets()
        now = folder("videos", m.Item("b.mov", 30))
        with patch.object(self.page, "ask", side_effect=[None, "trash", "erase", "erase"]) as ask, \
                patch.object(w.Dashboard, "error") as error:
            self.press(self.page, w.Qt.Key_Delete)
            m.remove.assert_not_called()
            m.remove.side_effect = [False, True, m.Changed(now)]
            self.page.delete_button.click()     # Windows cannot recycle the folder, so there is a second question
            self.until(lambda: error.called)
            self.assertEqual([call.args for call in m.remove.call_args_list[:2]],
                             [(Path("D:/videos"), ("identity of", "videos"), 75, 3),
                              (Path("D:/setup.iso"), ("identity of", "setup.iso"), 20, 1)])
            self.assertEqual(ask.call_args.args, ([videos], True))
            self.assertEqual([call.kwargs["permanent"] for call in m.remove.call_args_list], [False, False, True])
            error.assert_called_once()          # its contents have changed, so it was left and shows the new size
            self.assertEqual(self.names(), ["videos", "Windows", "그 밖의 작은 파일 1개"])
            self.assertEqual((videos.size, self.page.folder.size, self.page.targets()), (30, 43, [videos]))
            m.remove.side_effect = [True]
            self.page.open(videos)
            self.page.delete_button.click()     # deletes the folder that is open
            self.wait(self.win)
            self.assertEqual(m.remove.call_args.args[2:], (30, 1))
            self.assertEqual(self.names(), ["Windows", "그 밖의 작은 파일 1개"])
            self.assertIn("영구 삭제", self.page.total.text())
            self.assertFalse(self.page.delete_button.isEnabled())

    def test_cancel_is_the_default_even_when_the_recycle_bin_fails(self):
        self.analyze()
        items = self.page.items[:2]
        for chosen, failed, expected in ((items[:1], False, "D:\\videos"), (items, True, "setup.iso  ·  20.0 B")):
            seen = []
            def cancel():
                box = self.app.activeModalWidget()
                seen.append((box.defaultButton().text(), box.informativeText(), box.text(),
                             [button.text() for button in box.buttons()]))
                box.defaultButton().click()
            w.QTimer.singleShot(0, cancel)
            self.assertIsNone(self.page.ask(chosen, failed))
            default, warning, summary, buttons = seen[0]
            self.assertEqual(default, "취소")
            self.assertIn("복원할 수 없습니다", warning)
            self.assertIn(expected, summary)
            self.assertIn("영구 삭제", buttons)
            self.assertEqual("휴지통으로 보내기" in buttons, not failed)

    def test_analysis_can_be_stopped(self):
        self.show()
        def slow(root, cancelled, progress):
            progress(1234, 50)
            while not cancelled():
                time.sleep(.005)
            raise InterruptedError
        with patch.object(m, "analyze", side_effect=slow):
            self.page.tiles["D:\\"].click()
            self.until(lambda: "1,234" in self.page.tip_text.text())
            self.assertEqual(self.page.tip_bar.value(), 50)
            self.assertEqual(self.win.refresh.text(), "분석 중지")
            self.win.refresh.click()
            self.wait(self.win)
            self.assertIn("중지", self.page.tip_title.text())
            self.assertTrue(self.page.tip.isVisible())

    def test_what_cannot_be_seen_is_not_deleted(self):
        self.analyze()
        self.click("setup.iso", 0)
        with patch.object(m, "analyze", side_effect=InterruptedError):      # stopped on another drive
            self.page.tiles["C:\\"].click()
            self.wait(self.win)
        with patch.object(self.page, "ask", return_value=None) as ask:
            self.press(self.page, w.Qt.Key_Delete)
            ask.assert_not_called()
            self.page.tiles["D:\\"].click()                                 # the choice is still there
            self.assertIn("1개 선택", self.page.total.text())
            self.press(self.page, w.Qt.Key_Delete)
            ask.assert_called_once()
        drive.drives.return_value = {"C:\\": True}                          # the drive was taken out
        self.show()
        self.page.load()
        self.assertEqual((self.page.trees, self.page.chosen, self.page.folder), ({}, {}, None))
        self.until(lambda: not self.page.reading)

    def test_deleted_folder_leaves_every_list(self):
        self.analyze()
        whole = self.page.trees["D:\\"]
        part = folder("D:\\videos", folder("old", m.Item("a.mov", 40), small=5), m.Item("b.mov", 30))
        self.page.trees["D:\\videos\\old"] = folder("D:\\videos\\old", m.Item("a.mov", 40), small=5)
        self.page.root = "D:\\videos"
        with patch.object(m, "analyze", return_value=(part, 0)):
            self.page.analyze()
            self.wait(self.win)
        self.click("old", 0)
        m.remove.return_value = True
        with patch.object(self.page, "ask", return_value="trash"):
            self.page.delete_button.click()
            self.wait(self.win)
        self.assertEqual((self.names(), part.size, whole.size), (["b.mov"], 30, 63))
        self.assertEqual((set(self.page.trees), self.page.chosen), ({"D:\\", "D:\\videos"}, {}))

    def test_bins_are_emptied_only_after_confirmation(self):
        for place in ("", None, "D:/folder"):
            self.assertIsNone(READ_BIN(place))
        full = {"D:\\": (123, 4)}
        drive.recycle_info.side_effect = lambda root: full.get(root, (0, 0))
        self.show()
        self.assertIn("123.0 B", self.page.bin_button.text())
        with patch.object(w.ct.windll.shell32, "SHEmptyRecycleBinW", return_value=0) as empty, \
                patch.object(w.Dashboard, "error") as error, \
                patch.object(w.QMessageBox, "warning", return_value=w.QMessageBox.No) as question:
            def press():
                self.page.bin_button.click()
                self.wait(self.win)
            press()
            self.assertIn("D:  4개", question.call_args.args[2])
            empty.assert_not_called()
            question.return_value = w.QMessageBox.Yes
            question.side_effect = lambda *_: full.update({"D:\\": (200, 5)}) or w.QMessageBox.Yes
            press()                             # something was added while the question was open
            error.assert_called_once()
            empty.assert_not_called()
            press()
            self.assertEqual([call.args[1:] for call in empty.call_args_list], [("D:\\", 1)])

import tempfile
import time
import unittest
from pathlib import Path
from subprocess import list2cmdline
from threading import Event
from unittest.mock import patch, Mock
import WinCheck as w
import drive
import programs
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtTest import QTest

TEMP = w.m.Place("temp", "임시 폴더", Path("C:/"))
NO_APPS = 1, w.psutil.virtual_memory(), {}, {}, [], {}
ME = w.psutil.Process().username()
make = w.tuning.Setting


def start_app(name="demo", hive=w.m.USER, on=True):
    return w.m.StartApp(name, "run", hive, w.m.RUN, "Run", name, ("example", 1), on)


def process(pid, name):
    return Mock(pid=pid, exe=Mock(return_value=f"C:/Demo/{name}.exe"), username=Mock(return_value=ME))


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.app = w.QApplication.instance() or w.QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # Nothing here may reach the files, start apps, drives or settings of this PC.
        for change in (patch.multiple(w.m, places=Mock(return_value=[]), start_apps=Mock(return_value=[]),
                                      set_start_app=Mock()),
                       patch.multiple(w.tuning, settings=Mock(return_value=[]), checks=Mock(return_value=[]),
                                      change=Mock()),
                       patch.multiple(drive, drives=Mock(return_value={}), recycle_info=Mock(return_value=None)),
                       patch.object(w, "QSettings", return_value=w.QSettings(folder.name+"/prefs.ini", w.QSettings.IniFormat))):
            change.start()
            self.addCleanup(change.stop)

    def window(self, scan=False):
        with patch.object(w.Dashboard, "job", w.Dashboard.job if scan else Mock()):
            win = w.Dashboard()
        win.setAttribute(w.Qt.WA_DontShowOnScreen)
        win.show()
        self.addCleanup(self.app.processEvents)
        self.addCleanup(win.close)
        return win

    def press(self, widget, key):
        """Shortcuts only work in the active window, which a test does not have."""
        next(shortcut for shortcut in widget.findChildren(QShortcut) if shortcut.key() == QKeySequence(key)).activated.emit()

    def wait(self, win):
        self.assertTrue(win.worker.wait(5000))
        self.app.processEvents()
        self.app.processEvents()
        self.assertTrue(win.refresh.isEnabled())

    def until(self, condition):
        limit = time.monotonic() + 5
        while not condition() and time.monotonic() < limit:
            self.app.processEvents()
        self.assertTrue(condition())


class DashboardTests(WindowTest):
    def test_one_click_does_everything_and_can_be_undone(self):
        chrome, shared = start_app("GoogleChromeAutoLaunch_1"), start_app("Steam", w.m.MACHINE)
        w.m.start_apps.return_value = [chrome, start_app("KakaoTalk"), shared]
        w.tuning.settings.return_value = [make("animation", "움직임 끄기", "설명", False), make("offers", "추천 끄기", "설명", False, True)]
        with tempfile.TemporaryDirectory() as folder, patch.object(w, "usage", return_value=NO_APPS), \
                patch.object(w.m, "ADMIN", False), \
                patch.object(w.m.time, "time", return_value=time.time()+2*w.m.WEEK):
            temp, reports = Path(folder)/"temp", Path(folder)/"reports"
            w.m.places.return_value = [w.m.Place("temp", "임시 폴더", temp), w.m.Place("report", "덤프", reports)]
            keep, remove = reports/"keep.dmp", temp/"old app"
            reports.mkdir()
            remove.mkdir(parents=True)
            for path in (keep, remove/"data"):
                path.write_bytes(b"1234")
            win = self.window(scan=True)
            self.assertTrue(win.spinner.timer.isActive())
            self.wait(win)
            self.assertFalse(win.spinner.timer.isActive())
            self.assertEqual(win.amount.text(), "4.0 B")
            self.assertIn("최적화 2가지", win.caption.text())
            self.assertFalse(win.groups["report"][0].isChecked())
            win.groups["report"][0].click()
            self.assertEqual(win.files.item(0, 3).text(), "임시 폴더  ·  파일 1개")
            win.view_group("temp")
            self.assertEqual([r[1] for r in win.visible_checked()], [remove])
            win.toggle()
            self.assertFalse(win.delete.isEnabled())
            self.assertEqual([r[1] for r in win.checked(win.files, win.rows)], [keep])
            win.toggle()
            win.tabs.setCurrentIndex(0)
            win.groups["report"][0].click()
            win.refresh.click()
            self.wait(win)
            self.assertEqual(win.amount.text(), "4.0 B")
            self.assertTrue(remove.exists())
            for call in (w.tuning.change, w.m.set_start_app):
                call.assert_not_called()

            win.run_button.click()
            self.assertFalse(win.run_button.isEnabled())
            self.wait(win)
            self.assertFalse(remove.exists())
            self.assertTrue(keep.exists())
            w.tuning.change.assert_called_once_with("offers", True)
            w.m.set_start_app.assert_called_once_with(chrome, False)
            self.assertIn("4.0 B", win.amount.text())
            self.assertFalse(win.undo_button.isHidden())
            w.tuning.settings.return_value = [make("offers", "추천 끄기", "설명", True, True)]
            w.m.start_apps.return_value = [chrome._replace(on=False)]
            for index in (5, 2, 0):         # still there after a look at what was changed
                win.tabs.setCurrentIndex(index)
            self.assertFalse(win.undo_button.isHidden())
            win.undo_button.click()
            w.tuning.change.assert_called_with("offers", False)
            w.m.set_start_app.assert_called_with(chrome, True)
            self.assertTrue(win.undo_button.isHidden())
            w.tuning.settings.return_value = [make("offers", "추천 끄기", "설명", False, True)]
            w.m.start_apps.return_value = [chrome]
            again = self.window(scan=True)      # what was undone stays out of it, also after a restart
            self.wait(again)
            self.assertEqual(again.amount.text(), "할 일 없음")
            self.assertFalse(again.run_button.isEnabled())

    def test_plan_reports_what_was_done_and_what_was_skipped(self):
        app, setting, stages = start_app(), make("offers", "추천 끄기", "설명", False), []
        with patch.object(w, "usage"), patch.object(w.m, "scan", return_value=([], 0)), \
                patch.object(w.psutil, "virtual_memory", side_effect=[Mock(available=100), Mock(available=164)]*2), \
                patch.object(w, "close_targets", return_value={12}), \
                patch.object(w, "trim_minimized", side_effect=[True, False]) as trim:
            plan = {"setting": [setting], "start": [app], "trim": [(1, {1}), (2, {2})], "close": [(None, {15})]}
            report = w.run_plan([], plan, lambda text, share: stages.append(text))
            self.assertEqual(trim.call_count, 2)
            self.assertEqual((report.settings, report.starts), ([setting], [app]))
            self.assertEqual((report.trimmed, report.ram, report.closing, report.skipped), (1, 64, 0, 2))
            self.assertIn("메모리", stages[-1])
            w.tuning.change.side_effect, w.m.set_start_app.side_effect = OSError, ValueError
            report = w.run_plan([], {"setting": [setting], "start": [app]})
            self.assertEqual((report.settings, report.starts, report.skipped), ([], [], 2))

    def test_search_and_quick_choices(self):
        win = self.window()
        win.display_files(([(TEMP, Path(f"C:/{name}.tmp"), (10, 0, 0, 0, 0)) for name in ("a", "b")], 0))
        win.view_group("temp")
        win.search.setText("b.tmp")
        self.app.processEvents()
        self.assertEqual(len(win.visible_checked()), 1)
        cell = win.files.visualItemRect(win.files.item(1, 0))
        QTest.mouseClick(win.files.viewport(), w.Qt.LeftButton, pos=cell.center())
        self.assertEqual(win.visible_checked(), [])
        self.assertEqual(len(win.checked(win.files, win.rows)), 1)
        QTest.mouseClick(win.files.viewport(), w.Qt.LeftButton, pos=win.files.visualItemRect(win.files.item(1, 2)).center())
        self.assertEqual(len(win.visible_checked()), 1)
        QTest.keyClick(win.files, w.Qt.Key_Space)
        self.assertEqual(win.visible_checked(), [])
        win.view_group("")
        self.assertEqual(len(win.visible_files), 2)
        win.tabs.setCurrentIndex(0)
        win.groups["temp"][0].click()
        self.assertEqual(len(win.visible_checked()), 2)
        win.groups["temp"][0].click()
        self.assertFalse(win.run_button.isEnabled())
        self.assertIn("temp", self.window().disabled_groups)        # remembered

    def test_files_are_sorted_and_the_result_is_shown_below(self):
        win = self.window()
        win.display_files(([(TEMP, Path(f"C:/{name}"), (size, day, 0, 0, 0)) for name, size, day in
                            (("b", 30, 1), ("a", 10, 3), ("c", 20, 2))], 0))
        win.tabs.setCurrentIndex(1)
        win.files.item(1, 0).setCheckState(w.Qt.Unchecked)              # c
        header = win.files.horizontalHeader()
        for column, expected in ((None, "bca"), (0, "abc"), (2, "bca"), (2, "acb"), (1, "bca")):
            if column is not None:
                QTest.mouseClick(header.viewport(), w.Qt.LeftButton,
                                 pos=w.QPoint(win.files.columnViewportPosition(column) + 20, 20))
            self.assertEqual("".join(win.files.item(i, 0).text() for i in range(3)), expected)
            self.assertEqual({row[1].name for row in win.visible_checked()}, {"a", "b"})
        with patch.object(w.QMessageBox, "warning", return_value=w.QMessageBox.Yes), \
                patch.object(w.m, "clean", return_value=(1, 30)) as clean:
            self.press(win.tabs.widget(1), w.Qt.Key_Delete)
            self.wait(win)
            self.assertEqual({row[1].name for row in clean.call_args.args[0]}, {"a", "b"})
        self.assertIn("1개 삭제  ·  30.0 B 확보", win.outcome.text())
        self.assertIn("1개는 남김", win.outcome.text())

    def test_first_page_shows_every_amount_and_reacts_everywhere(self):
        browser = process(7, "msedge")
        cache = w.m.Place("cache", "Edge · Default", Path("C:/"))
        with patch.object(w, "window_map", return_value={}):
            win = self.window()
            win.metrics((1, w.psutil.virtual_memory(), {}, {}, [("msedge.exe", 7, 0, 90)], {7: browser}))
            win.display_files(([(cache, Path("C:/Cache"), (2048, 0, 0, 0, 0, 3))], 0))
            check, note, view = win.groups["cache"]
            self.assertEqual((check.isChecked(), view.text()), (False, "1개  ·  2.0 KB"))
            self.assertIn("Edge 실행 중", note.text())
            QTest.mouseClick(note, w.Qt.LeftButton)
            self.assertEqual((check.isChecked(), win.amount.text()), (True, "2.0 KB"))
            browser.is_running.return_value = False
            win.check_windows()
            self.assertNotIn("Edge", note.text())
            check = win.tasks["trim"][0]        # nothing to tick, so that a click shows where to find something
            place = check.mapTo(win, check.rect().center())
            under = win.childAt(place)
            QTest.mouseClick(under, w.Qt.LeftButton, pos=under.mapFrom(win, place))
            self.assertEqual(win.tabs.currentIndex(), 3)

    def test_first_page_tells_what_is_running_and_what_is_left(self):
        names = "discord", "Steam", "slack", "Code"
        with patch.object(w, "window_map", return_value={}):
            win = self.window()
            win.metrics((1, w.psutil.virtual_memory(), {}, {}, [(name + ".exe", i, 0, 9) for i, name in enumerate(names)],
                         {i: process(i, name) for i, name in enumerate(names)}))
            win.display_files(([(w.m.Place("cache", name, Path("C:/")), Path("C:/", name), (60 << 20, 0, 0, 0, 0, 3))
                                for name in ("Discord", "Slack", "Steam", "pip")], 0))
            self.assertIn("Discord, Slack 외 1개 실행 중", win.groups["cache"][1].text())
            self.assertIn("240.0 MB 더", win.note.text())
            win.groups["cache"][0].click()
            self.assertEqual(win.amount.text(), "240.0 MB")
            self.assertNotIn("더 있습니다", win.note.text())
            win.view_group("cache")
            win.search.setText("discord 캐시")         # the folder itself has another name in most apps
            self.assertEqual([win.files.item(i, 0).text() for i in win.visible_files], ["Discord 캐시"])

    def test_side_tells_what_the_pc_lacks(self):
        win, GB = self.window(), 1 << 30
        for free, ram, video, expected in ((50, 8, 2, "여유 있음"), (50, 8, 7.9, "VRAM 부족"), (50, 1, 7.9, "RAM 부족"), (5, 1, 2, "공간 부족")):
            with patch.object(w.psutil, "disk_usage", return_value=Mock(total=100*GB, free=free*GB)):
                win.metrics((5, Mock(total=16*GB, available=ram*GB, percent=1), {1: ("Card", 8*GB), 2: ("Basic", None)},
                             {(1, 0, None): (int(video*GB), 0)}, [], {}))
            self.assertEqual((win.verdict.text(), win.verdict.property("low")), (expected, expected != "여유 있음"))
        self.assertEqual([bar.value() for bar in win.meters], [5, 94, 25, 95])

    def test_progress_of_the_big_button(self):
        gate = Event()

        def clean(files, progress):
            progress(1)
            gate.wait(5)
            return 2, 20
        with patch.object(w.m, "clean", side_effect=clean), patch.object(w, "usage", return_value=NO_APPS):
            win = self.window()
            win.display_files(([(TEMP, Path(f"C:/{name}.tmp"), (10, 0, 0, 0, 0)) for name in "ab"], 0))
            win.run_button.click()
            self.until(lambda: win.work_bar.value() == 50)
            self.assertTrue(win.work_bar.isVisible())
            self.assertIn("1/2", win.amount.text())
            gate.set()
            self.wait(win)
        self.assertFalse(win.work_bar.isVisible())
        self.assertIn("20.0 B", win.amount.text())

    def test_place_of_a_row_can_be_opened(self):
        win = self.window()
        win.display_files(([(TEMP, Path("C:/my files, new/b.tmp"), (10, 0, 0, 0, 0))], 0))
        win.tabs.setCurrentIndex(1)
        self.assertIsNone(w.dashboard.place_menu(win.files, w.QPoint(5, 400)))
        with patch.object(w.dashboard, "subprocess") as start, patch.object(w.dashboard.QMenu, "popup"):
            show, copy = w.dashboard.place_menu(win.files, win.files.visualItemRect(win.files.item(0, 2)).center()).actions()
            show.trigger()
            self.assertTrue(start.Popen.call_args.args[0].endswith('explorer.exe" /select,"C:\\my files, new\\b.tmp"'))
            before = self.app.clipboard().text()
            copy.trigger()
            self.assertEqual(self.app.clipboard().text(), "C:\\my files, new\\b.tmp")
            self.app.clipboard().setText(before)

    def test_window_keeps_its_size_and_f5_checks_again(self):
        win = self.window()
        win.resize(1000, 600)
        with patch.object(win, "reload") as reload:
            self.press(win, w.Qt.Key_F5)
            reload.assert_called_once()
        win.close()
        self.assertEqual((self.window().width(), self.window().height()), (1000, 600))

    def test_programs_have_their_own_names_and_symbols(self):
        ping = str(Path(w.os.environ["SystemRoot"])/"System32"/"PING.EXE")
        explorer = str(Path(w.os.environ["SystemRoot"])/"explorer.exe")
        for command, expected in ((list2cmdline(["C:\\My apps\\a.exe", "-x"]), "C:\\My apps\\a.exe"), ("a.exe -x", ""), ("", ""),
                                  ("C:\\My apps\\a.EXE -x b.exe", "C:\\My apps\\a.EXE"), ("%SystemRoot%\\explorer.exe", explorer)):
            self.assertEqual(programs.program(command), expected)
        looks, changed = programs.Programs(), []
        looks.changed.connect(lambda: changed.append(1))
        self.assertEqual([looks.look(path) for path in (ping, "C:/no/such app.exe")], [("PING", None), ("such app", None)])
        looks.look(explorer)
        self.until(lambda: changed)
        self.assertGreater(len(looks.name(ping)), 4)
        self.assertEqual(looks.look("C:/no/such app.exe"), ("such app", None))
        self.assertFalse(looks.look(explorer)[1].isNull())

    def test_single_items_are_picked_and_remembered(self):
        w.m.start_apps.return_value = [start_app("Steam"), start_app("KakaoTalk")]
        def titles(win):
            return [option.title for option in win.plan["start"]]
        def restart():
            win = self.window()
            win.load_startup()
            win.summary()
            return win
        with patch.object(w.dashboard.QMenu, "popup"):
            win = restart()
            self.assertEqual(titles(win), ["Steam"])
            self.assertTrue(win.run_button.isEnabled())
            rows = win.pick("start").findChildren(w.dashboard.Choice)
            self.assertEqual([(row.check.text(), row.check.isChecked()) for row in rows], [("Steam", True), ("KakaoTalk", False)])
            for row in rows:        # the explanation can be pressed as well
                QTest.mouseClick(row.findChild(w.QLabel, "hint"), w.Qt.LeftButton)
            self.assertEqual(titles(win), ["KakaoTalk"])
            win.tasks["start"][0].click()
            self.assertEqual(titles(win), [])
            self.assertFalse(win.run_button.isEnabled())
            win = restart()
            self.assertEqual(titles(win), [])
            win.tasks["start"][0].click()
            self.assertEqual(titles(win), ["KakaoTalk"])

    def test_app_is_closed_only_if_chosen_and_minimized(self):
        proc = process(101, "App")
        def metrics(ram):
            return 1, w.psutil.virtual_memory(), {}, {}, [("App.exe", 101, 0, ram)], {101: proc}
        def plan(win):
            return [[option.title for option in win.plan[group]] for group in ("trim", "close")]
        with patch.object(w, "window_map", return_value={101: {999}}), \
                patch.object(w.ct.windll.user32, "IsIconic", return_value=True) as minimized:
            win = self.window()
            for ram, expected in ((20, [[], []]), (60, [["App"], []])):     # too little is not worth it
                win.metrics(metrics(ram))
                win.summary()
                self.assertEqual(plan(win), expected)
            win.choose("close:C:/Demo/App.exe", True)
            self.assertEqual(plan(win), [[], ["App"]])
            self.assertEqual(win.plan["close"][0].targets, [(proc, {999})])
            win = self.window()
            win.metrics(metrics(60))
            win.summary()
            self.assertEqual(plan(win), [[], ["App"]])
            minimized.return_value = False
            win.check_windows()
            self.assertEqual(plan(win), [[], []])
            self.assertIn("App", win.tasks["close"][1].text())

    def test_restored_window_is_not_trimmed(self):
        with patch.object(w, "close_targets", return_value={1}), \
                patch.object(w.ct.windll.user32, "IsIconic", return_value=False), \
                patch.object(w.ct.windll.psapi, "EmptyWorkingSet") as trim:
            self.assertFalse(w.trim_minimized(w.psutil.Process(), {1}))
            trim.assert_not_called()

    def test_ram_buttons_only_trim_minimized_apps(self):
        """An app that is open is minimized first, but only by its own button."""
        procs = {pid: process(pid, name) for pid, name in [(101, "Demo"), (102, "Demo"), (103, "Other")]}
        def metrics(ram):
            return (0, w.psutil.virtual_memory(), {}, {},
                    [("Demo.exe", 101, 0, ram), ("Demo.exe", 102, 0, 10), ("Other.exe", 103, 0, 60)], procs)
        with patch.object(w, "QSettings") as prefs, \
                patch.object(w, "window_map", return_value={101: {1, 2}, 103: {3}}), \
                patch.object(w.ct.windll.user32, "IsIconic", side_effect=lambda h: h.value != 2) as iconic, \
                patch.object(w, "trim_minimized", return_value=True) as trim, \
                patch.object(w, "usage", return_value=metrics(20)), patch.object(w.m, "clean") as clean, \
                patch.object(w.ct.windll.user32, "ShowWindowAsync") as minimize, \
                patch.object(w.ct.windll.user32, "PostMessageW") as close:
            prefs.return_value.value.return_value = []
            win = self.window()
            win.metrics(metrics(90))
            win.tabs.setCurrentIndex(3)
            self.app.processEvents()
            self.assertEqual(win.apps.item(0, 0).text(), "Demo")
            def ram_button():
                return win.apps.cellWidget(0, 7).layout().itemAt(0).widget()
            self.assertEqual(win.apps.item(0, 6).text(), "창 열림")
            self.assertIn("1개", win.trim_button.text())
            def minimized(window, how):
                self.assertEqual((window.value in (1, 2), how), (True, 6))
                iconic.side_effect = None
                iconic.return_value = True
            minimize.side_effect = minimized
            QTest.mouseClick(ram_button(), w.Qt.LeftButton)
            self.wait(win)
            self.assertEqual(minimize.call_count, 2)
            trim.assert_called_once_with(procs[101], {1, 2})
            self.assertEqual({win.apps.item(i, 6).text() for i in range(2)}, {"최소화됨"})
            self.assertIn("100.0 MB → 30.0 MB", win.delta.text())
            self.assertEqual(win.apps.item(0, 0).text(), "Other")
            win.trim_button.click()
            self.wait(win)
            self.assertEqual([call.args[0] for call in trim.call_args_list[1:]], [procs[101], procs[103]])
            self.assertEqual(minimize.call_count, 2)
            for call in (clean, close, w.m.set_start_app, prefs.return_value.setValue):
                call.assert_not_called()
            win.memory_modes[1].click()
            self.assertTrue(win.apps.isColumnHidden(7))
            self.assertIsNone(win.apps.cellWidget(0, 7))

    def test_close_button_requires_confirmation_and_same_windows(self):
        with patch.object(w, "window_map", return_value={101: {1}}), \
                patch.object(w.ct.windll.user32, "PostMessageW") as close, \
                patch.object(w.QMessageBox, "question", return_value=w.QMessageBox.No) as confirm, \
                patch.object(w.Dashboard, "error") as error:
            win = self.window()
            win.metrics((0, w.psutil.virtual_memory(), {}, {}, [("Demo.exe", 101, 0, 20)], {101: process(101, "Demo")}))
            win.tabs.setCurrentIndex(3)
            button = win.apps.cellWidget(0, 7).layout().itemAt(1).widget()
            button.click()
            confirm.assert_called_once()
            close.assert_not_called()
            confirm.return_value = w.QMessageBox.Yes
            with patch.object(w, "app_windows", side_effect=[{1}, {2}]):
                button.click()
            error.assert_called_once()
            close.assert_not_called()

    def test_no_close_when_one_window_is_active(self):
        proc = Mock(pid=33)
        proc.exe.return_value = "D:/example.exe"
        with patch.object(w, "close_targets", return_value={101, 102}), \
                patch.object(w, "window_map", return_value={33: {101, 102}}), \
                patch.object(w.ct.windll.user32, "IsIconic", side_effect=[True, False]):
            self.assertFalse(w.still_minimized(proc, {101, 102}))

    def test_ram_button_reaches_every_process_of_the_app(self):
        processes = [Mock(pid=pid, exe=Mock(return_value=f"C:/Demo/{name}.exe"), username=Mock(return_value=user))
                     for pid, name, user in [(1, "app", ME), (2, "app", ME), (3, "other", ME), (4, "app", "another")]]
        processes.append(Mock(pid=5, exe=Mock(side_effect=w.psutil.AccessDenied(5))))
        kernel = w.ct.windll.kernel32
        with patch.object(w, "still_minimized", return_value=True), \
                patch.object(w.psutil, "process_iter", return_value=processes), \
                patch.object(kernel, "OpenProcess", side_effect=lambda access, inherit, pid: pid) as opened, \
                patch.object(kernel, "CloseHandle") as closed, \
                patch.object(w.ct.windll.psapi, "EmptyWorkingSet", return_value=1) as trim:
            self.assertTrue(w.trim_minimized(processes[0], {1}))
        self.assertEqual([call.args[2] for call in opened.call_args_list], [1, 2])
        self.assertEqual((trim.call_count, closed.call_count), (2, 2))

    def test_closing_waits_only_while_something_is_being_changed(self):
        jobs = ("overview", (([], 0), NO_APPS, []), True), ("cleaned", ((0, 0), 0, ([], 0)), False)
        for name, result, closes in jobs:
            win = self.window()
            ready = Event()
            win.job(lambda: ready.wait(5) and result, getattr(win, name), "test")
            win.close()
            self.assertTrue(win.isVisible())
            ready.set()
            self.assertTrue(win.worker.wait(5000))
            self.app.processEvents()
            self.assertEqual(win.isVisible(), not closes, name)

    def test_windows_settings(self):
        w.tuning.settings.return_value = [
            make("offers", "추천 끄기", "설명", False, True), make("recording", "녹화 끄기", "설명", True, True, fixed=True),
            make("animation", "움직임 끄기", "설명", False), make("hibernation", "절전 끄기", "설명", False, admin=True)]
        with patch.object(w.m, "ADMIN", False), patch.object(w.Dashboard, "reopen_as_admin") as admin, \
                patch.object(w.os, "startfile") as opened, \
                patch.object(w.QMessageBox, "question", return_value=w.QMessageBox.No) as ask:
            win = self.window()
            win.problems = [("문제", "설명", "dfrgui.exe"), ("공간", "설명", "drives")]
            win.tabs.setCurrentIndex(5)
            def control(name):
                rows = [win.setting_rows.itemAt(i).widget() for i in range(win.setting_rows.count())]
                found = [c for row in rows if row for kind in (w.QPushButton, w.QCheckBox) for c in row.findChildren(kind)]
                return next(c for c in found if c.accessibleName() == name)
            self.assertEqual(win.tune.text(), "권장 설정 1개 적용")
            self.assertIn("2개", win.advice.text())
            self.assertFalse(control("녹화 끄기").isEnabled())      # was so before
            control("움직임 끄기").click()
            w.tuning.change.assert_called_once_with("animation", True)
            control("절전 끄기").click()
            admin.assert_called_once()
            self.assertFalse(control("절전 끄기").isChecked())
            win.tune.click()
            ask.assert_not_called()
            w.tuning.change.assert_called_with("offers", True)
            with patch.object(w.m, "ADMIN", True):
                control("절전 끄기").click()
                self.assertEqual(w.tuning.change.call_count, 2)
                ask.return_value = w.QMessageBox.Yes
                control("절전 끄기").click()
                w.tuning.change.assert_called_with("hibernation", True)
            control("문제 열기").click()
            self.assertEqual(opened.call_args.args[0].name, "dfrgui.exe")
            self.assertTrue(win.untune.isHidden())
            w.tuning.settings.return_value = [make("offers", "추천 끄기", "설명", True, True)]
            win.show_settings()
            win.untune.click()
            w.tuning.change.assert_called_with("offers", False)
            w.tuning.settings.return_value = [make("offers", "추천 끄기", "설명", False, True)]
            win.show_settings()
            win.summary()
            self.assertEqual(win.plan["setting"], [])       # not offered again
            control("공간 열기").click()
            self.assertEqual(win.tabs.currentIndex(), 4)

    def test_start_apps(self):
        own, shared, spare = start_app("KakaoTalk"), start_app("RtkAudUService", w.m.MACHINE), start_app("Steam")
        w.m.start_apps.side_effect = lambda: [own, shared, spare, start_app("Spotify", on=False)]
        with patch.object(w.m, "ADMIN", False), patch.object(w.Dashboard, "reopen_as_admin") as admin:
            win = self.window()
            win.tabs.setCurrentIndex(2)
            def switch(row):
                return win.startup.cellWidget(row, 3).findChild(w.QCheckBox)
            self.assertEqual([(win.startup.item(i, 0).text(), win.startup.item(i, 1).text(), switch(i).isChecked())
                              for i in range(4)], [("Steam", "꺼도 됨", True), ("KakaoTalk", "", True),
                                                   ("Realtek 오디오", "", True), ("Spotify", "", False)])
            switch(2).click()
            admin.assert_called_once()
            w.m.set_start_app.assert_not_called()
            self.assertTrue(switch(2).isChecked())
            switch(1).click()
            w.m.set_start_app.assert_called_once_with(own, False)
            self.assertFalse(switch(1).isChecked())
            win.spare_button.click()
            w.m.set_start_app.assert_called_with(spare, False)
            switch(3).click()
            self.assertEqual(w.m.set_start_app.call_args.args[1], True)
            self.assertFalse(win.choices["start:Spotify"])      # wanted, so it is not offered

    def test_theme_is_chosen_and_kept(self):
        win = self.window()
        self.assertTrue(win.theme_buttons[0].isChecked())       # follows Windows until something is chosen
        for index, name in ((2, "dark"), (1, "light")):
            win.theme_buttons[index].click()
            self.assertEqual(self.app.styleHints().colorScheme().name.lower(), name)
            self.assertEqual(w.dashboard.colors, w.dashboard.THEMES[name])
            again = self.window()
            self.assertTrue(again.theme_buttons[index].isChecked())
            again.files.ensurePolished()
            self.assertEqual(again.files.font().families(), w.dashboard.font().families())
        win.theme_buttons[0].click()
        self.assertEqual(win.settings.value("theme"), "")

    def test_text_is_readable_in_both_themes(self):
        def light(color):
            parts = [int(color[i:i+2], 16) / 255 for i in (1, 3, 5)]
            r, g, b = [c / 12.92 if c <= .04 else ((c + .055) / 1.055) ** 2.4 for c in parts]
            return .2126 * r + .7152 * g + .0722 * b + .05
        pairs = [("ink", "bg panel side field quiet soft track", 5.5), ("muted", "bg panel side quiet soft track", 5.5),
                 ("accent", "bg panel soft field", 5.5), ("danger", "panel field alert", 5.5), ("#ffffff", "hero primary hover", 4.5)]
        for name, theme in w.dashboard.THEMES.items():
            for text, places, least in pairs:
                for place in places.split():
                    values = sorted((light(theme.get(text, text)), light(theme[place])))
                    self.assertGreaterEqual(values[1] / values[0], least, (name, text, place))

    def test_reopening_as_administrator(self):
        with patch.object(w.Dashboard, "error") as error, \
                patch.object(w.m, "can_elevate", return_value=False) as possible, patch.dict(w.os.environ), \
                patch.object(w.QMessageBox, "question", return_value=w.QMessageBox.Yes), \
                patch.object(w.ct.windll.shell32, "ShellExecuteW", return_value=5) as start:
            win = self.window()
            win.reopen_as_admin()
            error.assert_called_once()
            start.assert_not_called()
            possible.return_value = True
            win.reopen_as_admin()       # refused in the question of Windows
            self.assertTrue(win.isVisible())
            start.return_value = 42
            win.reopen_as_admin()
            self.assertFalse(win.isVisible())
            self.assertEqual(start.call_args.args[1], "runas")

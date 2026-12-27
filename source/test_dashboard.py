import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch, Mock
import WinCheck as w
from PySide6.QtTest import QTest

TEMP = w.m.Place("temp", "임시 폴더", Path("C:/"))
NO_APPS = 1, w.psutil.virtual_memory(), {}, {}, [], {}


def start_app(name="demo", hive=w.m.USER, on=True):
    return w.m.StartApp(name, "run", hive, w.m.RUN, "Run", name, ("example", 1), on)


class DashboardTests(unittest.TestCase):
    def setUp(self):
        # Nothing here may reach the files, startup apps or settings of this PC.
        for change in (patch.multiple(w.m, places=Mock(return_value=[]), start_apps=Mock(return_value=[]),
                                      set_start_app=Mock()),
                       patch.multiple(w.tuning, settings=Mock(return_value=[]), checks=Mock(return_value=[]),
                                      change=Mock())):
            change.start()
            self.addCleanup(change.stop)

    def test_one_click(self):
        app = w.QApplication.instance() or w.QApplication([])
        with tempfile.TemporaryDirectory() as folder, patch.object(w, "usage", return_value=NO_APPS), \
                patch.object(w.m.time, "time", return_value=time.time()+2*w.m.WEEK):
            temp, reports = Path(folder)/"temp", Path(folder)/"reports"
            w.m.places.return_value = [w.m.Place("temp", "임시 폴더", temp), w.m.Place("report", "덤프", reports)]
            keep, remove = reports/"keep.dmp", temp/"old app"
            reports.mkdir()
            remove.mkdir(parents=True)
            for path in (keep, remove/"data"):
                path.write_bytes(b"1234")
            win = w.Dashboard()
            self.assertTrue(win.spinner.timer.isActive())
            def wait():
                self.assertTrue(win.worker.wait(5000))
                app.processEvents()
                self.assertTrue(win.refresh.isEnabled())
            wait()
            self.assertFalse(win.spinner.timer.isActive())
            self.assertEqual(len(win.visible_checked()), 1)
            self.assertFalse(win.groups["report"][0].isChecked())
            win.groups["report"][0].click()
            self.assertTrue(remove.exists())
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
            wait()
            self.assertEqual(win.amount.text(), "4.0 B")
            win.run_button.click()
            self.assertFalse(win.run_button.isEnabled())
            wait()
            self.assertFalse(remove.exists())
            self.assertTrue(keep.exists())
            self.assertFalse(win.run_button.isEnabled())
            self.assertIn("4.0 B", win.amount.text())
            win.close()

    def test_memory_requests(self):
        with patch.object(w, "usage"), patch.object(w.m, "scan", return_value=([], 0)), \
                patch.object(w, "trim_minimized", side_effect=[True, False]) as trim:
            stages = []
            report = w.run_plan([], [], [], [(1,{1}), (2,{2})], stages.append)
            self.assertEqual(trim.call_count, 2)
            self.assertEqual(report[-1], 1)
            self.assertEqual(report[4], 1)
            self.assertIn("메모리", stages[-1])

    def test_search_and_quick_choices(self):
        app = w.QApplication.instance() or w.QApplication([])
        with patch.object(w.Dashboard, "reload"):
            win = w.Dashboard()
            win.setAttribute(w.Qt.WA_DontShowOnScreen)
            win.show()
            win.display_files(([(TEMP, Path(f"C:/{name}.tmp"), (10, 0, 0, 0, 0)) for name in ("a", "b")], 0))
            win.view_group("temp")
            win.search.setText("b.tmp")
            app.processEvents()
            self.assertEqual(len(win.visible_checked()), 1)
            cell = win.files.visualItemRect(win.files.item(1, 0))
            QTest.mouseClick(win.files.viewport(), w.Qt.LeftButton, pos=cell.center())
            self.assertEqual(win.visible_checked(), [])
            self.assertEqual(len(win.checked(win.files, win.rows)), 1)
            win.view_group("")
            self.assertEqual(len(win.visible_files), 2)
            win.tabs.setCurrentIndex(0)
            win.groups["temp"][0].click()
            self.assertEqual(len(win.visible_checked()), 2)
            win.groups["temp"][0].click()
            self.assertFalse(win.run_button.isEnabled())
            win.entries = [start_app()]
            w.fill(win.startup, [("demo", "on", "")], True)
            win.startup.item(0,0).setCheckState(w.Qt.Checked)
            self.assertTrue(win.run_button.isEnabled())
            win.startup_choice.click()
            self.assertFalse(win.run_button.isEnabled())
            self.assertTrue(win.pause.isEnabled())
            win.close()
            app.processEvents()

    def test_restored_window_is_not_trimmed(self):
        with patch.object(w, "close_targets", return_value={1}), \
                patch.object(w.ct.windll.user32, "IsIconic", return_value=False), \
                patch.object(w.ct.windll.psapi, "EmptyWorkingSet") as trim:
            self.assertFalse(w.trim_minimized(w.psutil.Process(), {1}))
            trim.assert_not_called()

    def test_one_time_ram_button_only_trims_the_selected_minimized_app(self):
        app = w.QApplication.instance() or w.QApplication([])
        procs = {pid: Mock(pid=pid, exe=Mock(return_value=f"C:/Demo/{name}.exe"),
                           username=Mock(return_value=w.psutil.Process().username()))
                 for pid, name in [(101, "Demo"), (102, "Demo"), (103, "Other")]}
        def metrics(ram):
            return (0, w.psutil.virtual_memory(), {}, {},
                    [("Demo.exe", 101, 0, ram), ("Demo.exe", 102, 0, 10), ("Other.exe", 103, 0, 60)], procs)
        with patch.object(w.Dashboard, "reload"), patch.object(w, "QSettings") as prefs, \
                patch.object(w, "window_map", return_value={101: {1, 2}, 103: {3}}), \
                patch.object(w.ct.windll.user32, "IsIconic", side_effect=lambda h: h.value != 2) as iconic, \
                patch.object(w, "trim_minimized", return_value=True) as trim, \
                patch.object(w, "usage", return_value=metrics(20)), patch.object(w.m, "clean") as clean, \
                patch.object(w.m, "set_start_app") as startup, patch.object(w.ct.windll.user32, "PostMessageW") as close:
            prefs.return_value.value.return_value = []
            win = w.Dashboard()
            win.setAttribute(w.Qt.WA_DontShowOnScreen)
            win.show()
            win.metrics(metrics(90))
            win.tabs.setCurrentIndex(3)
            app.processEvents()
            self.assertEqual(win.apps.item(0, 0).text(), "Demo")
            def ram_button():
                return win.apps.cellWidget(0, 7).findChild(w.QPushButton, "primary")
            self.assertFalse(ram_button().isEnabled())
            self.assertEqual(win.apps.item(0, 6).text(), "창 열림")
            iconic.side_effect = None
            iconic.return_value = True
            win.check_windows()
            self.assertEqual(win.apps.item(0, 6).text(), "최소화됨")
            QTest.mouseClick(ram_button(), w.Qt.LeftButton)
            self.assertTrue(win.worker.wait(5000))
            app.processEvents()
            trim.assert_called_once_with(procs[101], {1, 2})
            self.assertIn("100.0 MB → 30.0 MB", win.delta.text())
            self.assertEqual(win.apps.item(0, 0).text(), "Other")
            clean.assert_not_called()
            close.assert_not_called()
            startup.assert_not_called()
            prefs.return_value.setValue.assert_not_called()
            win.memory_modes[2].click()
            self.assertTrue(win.apps.isColumnHidden(7))
            self.assertIsNone(win.apps.cellWidget(0, 7))
            win.close()
            app.processEvents()

    def test_close_button_requires_confirmation_and_same_windows(self):
        app = w.QApplication.instance() or w.QApplication([])
        proc = Mock(pid=101, exe=Mock(return_value="C:/Demo/Demo.exe"),
                    username=Mock(return_value=w.psutil.Process().username()))
        with patch.object(w.Dashboard, "reload"), patch.object(w, "window_map", return_value={101:{1}}), \
                patch.object(w.ct.windll.user32, "PostMessageW") as close, \
                patch.object(w.QMessageBox, "question", return_value=w.QMessageBox.No) as confirm, \
                patch.object(w.Dashboard, "error") as error:
            win = w.Dashboard()
            win.metrics((0, w.psutil.virtual_memory(), {}, {}, [("Demo.exe",101,0,20)], {101:proc}))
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
            win.close()
            app.processEvents()

    def test_memory_app_registration(self):
        app = w.QApplication.instance() or w.QApplication([])
        proc = Mock(pid=101)
        proc.exe.return_value = r"C:\Example\App.exe"
        proc.name.return_value = "App.exe"
        proc.username.return_value = w.psutil.Process().username()
        metrics = (1, w.psutil.virtual_memory(), {}, {}, [("App.exe",101,0,20)], {101: proc})
        with tempfile.TemporaryDirectory() as folder, patch.object(w, "window_map", return_value={101:{999}}), \
                patch.object(w.ct.windll.user32, "IsIconic", return_value=True) as minimized, \
                patch.object(w, "QSettings", return_value=w.QSettings(folder+"/prefs.ini", w.QSettings.IniFormat)), \
                patch.object(w.Dashboard, "reload"), patch.object(w.QMessageBox,"question",return_value=w.QMessageBox.Yes):
            win = w.Dashboard()
            win.metrics(metrics)
            self.assertFalse(win.pending)
            self.assertFalse(win.minimized)
            win.action_links["trim"].click()
            self.assertEqual(win.tabs.currentIndex(), 3)
            self.assertTrue(win.memory_modes[1].isChecked())
            combo = win.apps.cellWidget(0, 7)
            self.assertEqual(combo.currentText(), "등록 안 함")
            combo.activated.emit(1)
            self.assertEqual(combo.currentText(), "RAM 줄이기")
            self.assertIn(101, win.minimized)
            combo.activated.emit(2)
            self.assertEqual(combo.currentText(), "창 닫기")
            win.close()
            win = w.Dashboard()
            win.metrics(metrics)
            self.assertIn(101, win.pending)
            self.assertFalse(win.minimized)
            minimized.return_value = False
            win.refresh_targets()
            self.assertFalse(win.pending)
            win.action_links["close_choice"].click()
            win.apps.cellWidget(0, 7).activated.emit(0)
            self.assertFalse(win.remembered)
            win.metrics(metrics)
            self.assertFalse(win.pending)
            win.close()
            app.processEvents()

    def test_native_scan_and_folder_totals(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sub = root / "한글 경로"
            sub.mkdir()
            (sub / "하위").mkdir()
            (sub / "하위" / "a.TMP").write_bytes(b"123456")
            (sub / "b.txt").write_bytes(b"123")
            (root / "c.log").write_bytes(b"12")
            rows, errors = w.m.disk_space(root)
            self.assertEqual(errors, 0)
            self.assertEqual(rows, [("한글 경로", 9, 2), ("현재 폴더의 파일", 2, 1)])
            subprocess.run(["attrib", "+o", sub / "b.txt"], check=True)     # only in the cloud
            self.assertEqual(w.m.disk_space(root)[0][0], ("한글 경로", 6, 2))

    def test_drive_switch(self):
        app = w.QApplication.instance() or w.QApplication([])
        disk = Mock(free=200, total=300)
        with patch.object(w, "drives", return_value=[("C:\\",disk),("D:\\",disk)]), \
                patch.object(w.Dashboard, "reload"), patch.object(w, "usage"):
            win = w.Dashboard()
            win.display_files(([(TEMP, Path("C:/a.tmp"), (5,0,0,0,0)), (TEMP, Path("D:/b.tmp"), (3,0,0,0,0))], 0))
            win.drives.setCurrentIndex(1)
            self.assertIn("3.0 B",win.review.text())
            win.review_drive()
            self.assertEqual([p.drive for _,p,_ in win.visible_checked()], ["D:"])
            with patch.object(w.m, "disk_space", return_value=([("sample",100,1)],0)) as scan:
                win.scan_drive()
                self.assertTrue(win.worker.wait(3000))
                app.processEvents()
                self.assertEqual(scan.call_args.args[0], Path("D:/"))
                self.assertEqual(win.space.rowCount(),1)
            win.close()

    def test_folder_deletion_requires_explicit_permanent_choice(self):
        app = w.QApplication.instance() or w.QApplication([])
        disk = Mock(free=100, total=200)
        with patch.object(w, "drives", return_value=[("D:\\", disk)]), patch.object(w.Dashboard, "reload"), \
                patch.object(w, "recycle_info", return_value=None), \
                patch.object(w.m, "remove_folder", side_effect=[False, False, True]) as remove:
            win = w.Dashboard()
            win.setAttribute(w.Qt.WA_DontShowOnScreen)
            win.show()
            win.tabs.setCurrentIndex(4)
            win.folder_path = Path("D:/")
            rows = [("demo", 60 << 30, 2), ("Windows", 1000, 3), (w.m.FILE_SUMMARY, 100, 1)]
            win.show_space((rows, 0, {"demo": (1, 2), "Windows": "보호 폴더"}))
            for i in (1, 2):
                win.space.selectRow(i)
                self.assertFalse(win.folder_delete.isEnabled())
            win.space.selectRow(0)
            self.assertTrue(win.folder_delete.isEnabled())
            def wait():
                self.assertTrue(win.worker.wait(5000))
                app.processEvents()
                app.processEvents()
            with patch.object(win, "folder_choice", side_effect=[None, "trash", None, "trash", "erase"]) as ask:
                win.folder_delete.click()
                remove.assert_not_called()
                win.folder_delete.click()
                wait()
                ask.assert_called_with(Path("D:/demo"), 60 << 30, 2, True)
                remove.assert_called_once_with(Path("D:/demo"), (1, 2), 60 << 30, 2, permanent=False)
                self.assertEqual(win.space.rowCount(), 3)
                win.folder_delete.click()
                wait()
                wait()
                self.assertEqual([call.kwargs["permanent"] for call in remove.call_args_list], [False, False, True])
                self.assertIn("영구 삭제", win.space_total.text())
                self.assertEqual(win.space.rowCount(), 2)
                self.assertFalse(win.folder_delete.isEnabled())
            win.close()
            app.processEvents()

    def test_folder_warning_cancel_is_default_even_when_trash_fails(self):
        app = w.QApplication.instance() or w.QApplication([])
        with patch.object(w.Dashboard, "reload"):
            win = w.Dashboard()
            for failed in (False, True):
                seen = []
                def cancel():
                    box = app.activeModalWidget()
                    seen.append((box.defaultButton().text(), box.informativeText(), box.text(),
                                 [button.text() for button in box.buttons()]))
                    box.defaultButton().click()
                w.QTimer.singleShot(0, cancel)
                path = Path("D:/Demo/backup")
                self.assertIsNone(win.folder_choice(path, 60 << 30, 2, failed))
                default, warning, summary, buttons = seen[0]
                self.assertEqual(default, "취소")
                self.assertIn("복원할 수 없습니다", warning)
                self.assertIn(str(path), summary)
                self.assertIn("60.0 GB", summary)
                self.assertIn("영구 삭제", buttons)
                self.assertEqual("휴지통으로 보내기" in buttons, not failed)
            win.close()
            app.processEvents()

    def test_no_close_when_one_window_is_active(self):
        proc = Mock(pid=33)
        proc.exe.return_value = "D:/example.exe"
        with patch.object(w,"close_targets",return_value={101,102}), \
                patch.object(w,"window_map",return_value={33:{101,102}}), \
                patch.object(w.ct.windll.user32,"IsIconic",side_effect=[True,False]):
            self.assertFalse(w.still_minimized(proc,{101,102}))

    def test_drive_bin_is_separate_and_requires_confirmation(self):
        app = w.QApplication.instance() or w.QApplication([])
        self.assertIsNone(w.recycle_info(""))
        self.assertIsNone(w.recycle_info(None))
        self.assertIsNone(w.recycle_info("D:/folder"))
        info = Mock(size=123, items=1)
        with patch.object(w.ct.windll.shell32, "SHEmptyRecycleBinW", return_value=0) as empty, \
                patch.object(w, "recycle_info", return_value=info), \
                patch.object(w, "drives", return_value=[("D:\\",Mock(free=200,total=300))]), \
                patch.object(w.Dashboard, "reload"), \
                patch.object(w.QMessageBox, "warning", return_value=w.QMessageBox.No) as question:
            win = w.Dashboard()
            win.empty_drive_bin()
            empty.assert_not_called()
            question.return_value = w.QMessageBox.Yes
            win.empty_drive_bin()
            self.assertEqual(empty.call_args.args[1:], ("D:\\", 0))
            win.close()
            app.processEvents()

    def test_changed_window_and_startup_are_skipped(self):
        with patch.object(w, "close_targets", return_value={12}), \
                patch.object(w.m, "set_start_app", side_effect=ValueError), \
                patch.object(w.m, "scan", return_value=([],0)), patch.object(w, "usage"):
            report = w.run_plan([], [start_app()], [(None, {15}, "demo")])
            self.assertEqual(report[:5], (0,0,0,0,2))

    def test_ram_button_reaches_every_process_of_the_app(self):
        me = w.psutil.Process().username()
        processes = [Mock(pid=pid, exe=Mock(return_value=f"C:/Demo/{name}.exe"), username=Mock(return_value=user))
                     for pid, name, user in [(1, "app", me), (2, "app", me), (3, "other", me), (4, "app", "another")]]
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
        app = w.QApplication.instance() or w.QApplication([])
        jobs = ("overview", (([], 0), NO_APPS, []), True), ("cleaned", ((0, 0), 0, ([], 0)), False)
        for name, result, closes in jobs:
            with patch.object(w.Dashboard, "reload"), patch.object(w.QMessageBox, "information"):
                win = w.Dashboard()
                win.setAttribute(w.Qt.WA_DontShowOnScreen)
                win.show()
                ready = Event()
                win.job(lambda: ready.wait(5) and result, getattr(win, name), "test")
                win.close()
                self.assertTrue(win.isVisible())
                ready.set()
                self.assertTrue(win.worker.wait(5000))
                app.processEvents()
                self.assertEqual(win.isVisible(), not closes, name)
                win.close()
                app.processEvents()

    def test_windows_settings(self):
        app = w.QApplication.instance() or w.QApplication([])
        make = w.tuning.Setting
        w.tuning.settings.return_value = [
            make("offers", "추천", "설명", False, "켜짐", "끄기", True), make("recording", "녹화", "설명", True, "꺼짐", "", True),
            make("animation", "움직임", "설명", False, "켜짐", "끄기"),
            make("hibernation", "절전", "설명", False, "켜짐", "끄기", admin=True)]
        with patch.object(w.Dashboard, "reload"), patch.object(w.m, "ADMIN", False), \
                patch.object(w.Dashboard, "reopen_as_admin") as admin, patch.object(w.os, "startfile") as opened, \
                patch.object(w.QMessageBox, "question", return_value=w.QMessageBox.No) as ask:
            win = w.Dashboard()
            win.problems = [("문제", "설명", "dfrgui.exe"), ("공간", "설명", "drives")]
            win.tabs.setCurrentIndex(5)
            def press(name):
                rows = [win.setting_rows.itemAt(i).widget() for i in range(win.setting_rows.count())]
                buttons = [b for row in rows if row for b in row.findChildren(w.QPushButton)]
                next(b for b in buttons if b.accessibleName() == name).click()
            self.assertEqual(win.tune.text(), "권장 설정 1개 적용")
            self.assertIn("2개", win.tune_summary.text())
            press("움직임 끄기")
            w.tuning.change.assert_called_once_with("animation", True)
            press("절전 끄기")
            admin.assert_called_once()
            win.tune.click()
            self.assertEqual(w.tuning.change.call_count, 1)
            ask.return_value = w.QMessageBox.Yes
            win.tune.click()
            w.tuning.change.assert_called_with("offers", True)
            with patch.object(w.m, "ADMIN", True):
                ask.return_value = w.QMessageBox.No
                press("절전 끄기")
                self.assertEqual(w.tuning.change.call_count, 2)
                ask.return_value = w.QMessageBox.Yes
                press("절전 끄기")
                w.tuning.change.assert_called_with("hibernation", True)
            press("문제 열기")
            self.assertEqual(opened.call_args.args[0].name, "dfrgui.exe")
            press("공간 열기")
            self.assertEqual(win.tabs.currentIndex(), 4)
            win.close()
            app.processEvents()

    def test_startup_apps_for_all_users_need_an_administrator(self):
        app = w.QApplication.instance() or w.QApplication([])
        own, shared = start_app("KakaoTalk"), start_app("RtkAudUService", w.m.MACHINE)
        w.m.start_apps.return_value = [own, shared, start_app("Steam", on=False)]
        with patch.object(w.Dashboard, "reload"), patch.object(w.m, "ADMIN", False), \
                patch.object(w.Dashboard, "reopen_as_admin") as admin, \
                patch.object(w.QMessageBox, "question", return_value=w.QMessageBox.Yes):
            win = w.Dashboard()
            win.load_startup()
            self.assertEqual([win.startup.item(i, 0).text() for i in range(3)], ["KakaoTalk", "Realtek 오디오", "Steam"])
            win.startup.item(1, 0).setCheckState(w.Qt.Checked)
            win.pause.click()
            admin.assert_called_once()
            w.m.set_start_app.assert_not_called()
            win.startup.item(1, 0).setCheckState(w.Qt.Unchecked)
            win.startup.item(0, 0).setCheckState(w.Qt.Checked)
            win.pause.click()
            w.m.set_start_app.assert_called_once_with(own, False)
            win.close()
            app.processEvents()

    def test_reopening_as_administrator(self):
        app = w.QApplication.instance() or w.QApplication([])
        with patch.object(w.Dashboard, "reload"), patch.object(w.Dashboard, "error") as error, \
                patch.object(w.m, "can_elevate", return_value=False) as possible, patch.dict(w.os.environ), \
                patch.object(w.QMessageBox, "question", return_value=w.QMessageBox.Yes), \
                patch.object(w.ct.windll.shell32, "ShellExecuteW", return_value=5) as start:
            win = w.Dashboard()
            win.setAttribute(w.Qt.WA_DontShowOnScreen)
            win.show()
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
            app.processEvents()

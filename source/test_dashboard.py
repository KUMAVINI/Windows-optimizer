import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
import WinCheck as w
from PySide6.QtTest import QTest


class DashboardTests(unittest.TestCase):
    def test_one_click(self):
        app = w.QApplication.instance() or w.QApplication([])
        stats = (1, w.psutil.virtual_memory(), {}, {}, [], {})
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(w.m, "ROOTS", {Path(folder): {".tmp", ".log"}}), \
                patch.object(w.m.time, "time", return_value=time.time()+2*w.m.WEEK), \
                patch.object(w.m, "entries", return_value={}), \
                patch.object(w, "usage", return_value=stats):
            keep = Path(folder)/"keep.log"
            remove = Path(folder)/"remove.tmp"
            for path in (keep, remove):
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
            self.assertFalse(win.groups[".log"][0].isChecked())
            win.groups[".log"][0].click()
            self.assertTrue(remove.exists())
            win.view_group(".tmp")
            self.assertEqual([r[1] for r in win.visible_checked()], [remove])
            win.toggle()
            self.assertFalse(win.delete.isEnabled())
            self.assertEqual([r[1] for r in win.checked(win.files, win.rows)], [keep])
            win.toggle()
            win.tabs.setCurrentIndex(0)
            win.groups[".log"][0].click()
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
        with patch.object(w.Dashboard, "reload"), patch.object(w.m, "entries", return_value={}):
            win = w.Dashboard()
            win.setAttribute(w.Qt.WA_DontShowOnScreen)
            win.show()
            win.display_files(([(None, Path(f"C:/{name}.tmp"), (10, 0)) for name in ("a", "b")], 0))
            win.view_group(".tmp")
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
            win.groups[".tmp"][0].click()
            self.assertEqual(len(win.visible_checked()), 2)
            win.groups[".tmp"][0].click()
            self.assertFalse(win.run_button.isEnabled())
            win.entries = [("demo", ("example", 1), 0)]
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
            win.apps.selectRow(0)
            win.plan_close(True)
            self.assertIn(101, win.minimized)
            win.plan_close()
            win.close()
            win = w.Dashboard()
            win.metrics(metrics)
            self.assertIn(101, win.pending)
            self.assertFalse(win.minimized)
            minimized.return_value = False
            win.refresh_targets()
            self.assertFalse(win.pending)
            win.clear_plan()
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
            with patch.object(w.m, "ROOTS", {root: {".tmp", ".log"}}), \
                    patch.object(w.m, "TEMP", root), \
                    patch.object(w.m.time, "time", return_value=time.time()+2*w.m.WEEK):
                self.assertEqual(w.m.scan(), w.m.scan(False))
                self.assertEqual(len(w.m.scan()[0]), 2)
                with patch.object(w.m, "SCANNER", root / "missing.exe"):
                    self.assertEqual(w.m.scan(), w.m.scan(False))

    def test_drive_switch(self):
        app = w.QApplication.instance() or w.QApplication([])
        disk = Mock(free=200, total=300)
        with patch.object(w, "drives", return_value=[("C:\\",disk),("D:\\",disk)]), \
                patch.object(w.Dashboard, "reload"), patch.object(w, "usage"):
            win = w.Dashboard()
            win.display_files(([(None, Path("C:/a.tmp"), (5,0)), (None, Path("D:/b.tmp"), (3,0))], 0))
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
                patch.object(w.m, "move_entry", side_effect=ValueError), \
                patch.object(w.m, "scan", return_value=([],0)), patch.object(w, "usage"):
            report = w.run_plan([], [("app", (), False)], [(None, {15}, "demo")])
            self.assertEqual(report[:5], (0,0,0,0,2))

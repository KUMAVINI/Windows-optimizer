import sys
import subprocess
import unittest
from unittest.mock import Mock, patch
import psutil
import performance as perf
from test_dashboard import WindowTest
import WinCheck as w


class Scheduling(unittest.TestCase):
    def test_real_child(self):
        with subprocess.Popen([sys.executable, "-I", "-c", "import sys;sys.stdin.read()"],
                              stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW | perf.NORMAL) as child:
            proc = psutil.Process(child.pid)
            focus = perf.Focus()
            focus.lower({proc.exe()}, [proc, psutil.Process()])
            self.assertEqual(set(focus.changed), {proc})
            self.assertEqual(proc.nice(), perf.LOW)
            focus.restore({proc.exe()})
            self.assertEqual(proc.nice(), perf.LOW)
            focus.restore()
            self.assertEqual(proc.nice(), perf.NORMAL)
            self.assertFalse(focus.changed)

    def test_respect_external_change_or_exit(self):
        for alive in (False, True):
            proc = Mock()
            proc.is_running.return_value = alive
            proc.nice.return_value = psutil.HIGH_PRIORITY_CLASS
            focus = perf.Focus()
            focus.changed[proc] = "demo"
            focus.restore()
            self.assertFalse(focus.changed)
            self.assertFalse(proc.nice.call_args_list if not alive else proc.nice.call_args.args)

    def test_unavailable_disk(self):
        with patch.object(psutil, "disk_io_counters", return_value=None), patch.object(psutil, "cpu_percent", return_value=7):
            result = perf.sample()
            self.assertEqual(result["cpu"], 7)
            self.assertIsNone(result["disk"])
            self.assertIn("측정 불가", perf.describe(result))


class FocusWindow(WindowTest):
    def test_restores_on_window_open(self):
        win = self.window()
        proc = Mock()
        proc.exe.return_value = "demo"
        proc.nice.return_value = perf.LOW
        win.focus.changed[proc] = "demo"
        with patch.object(w, "window_map", return_value={55: {1, 2}}), patch.object(psutil, "Process", return_value=proc), patch.object(w.ct.windll.user32, "IsIconic", side_effect=[True, True, True, False]):
            win.check_focus()
            self.assertTrue(win.focus_timer.isActive())
            win.check_focus()
            self.assertFalse(win.focus_timer.isActive())
            proc.nice.assert_called_with(perf.NORMAL)

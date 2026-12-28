import unittest
import uuid
from types import SimpleNamespace as Fake
from unittest.mock import patch
import tuning as t
from test_wincheck import delete_key

NORMAL = {"plan": t.BALANCED, "mode": t.UUID(int=0), "moving": True, "reserved": 5 << 30}


class SettingTests(unittest.TestCase):
    def setUp(self):
        self.base = "Software\\WinCheckTest_" + uuid.uuid4().hex
        self.addCleanup(delete_key, self.base)
        self.pc = dict(NORMAL)
        switches = {key: [(f"{self.base}\\{path}", *rest) for path, *rest in rows] for key, rows in t.SWITCHES.items()}
        # The real functions change the PC, so these tests use a made-up one.
        for change in (
                patch.multiple(t, SWITCHES=switches, SAVED=self.base + "\\Original", MACHINE=t.USER,
                               power_plan=lambda: self.pc["plan"], power_mode=lambda: self.pc["mode"],
                               animations=lambda: self.pc["moving"], hibernation=lambda: self.pc["reserved"],
                               set_power_mode=lambda mode: self.pc.update(mode=mode),
                               set_animations=lambda on: self.pc.update(moving=on),
                               set_hibernation=lambda on: self.pc.update(reserved=5 << 30 if on else 0)),
                patch.object(t.ct.windll.user32, "SendMessageTimeoutW"),
                patch.object(t.psutil, "sensors_battery", return_value=None)):
            change.start()
            self.addCleanup(change.stop)

    def rows(self):
        return {row.key: row for row in t.settings()}

    def everything(self):
        return dict(self.pc), {key: t.current(key) for key in t.SWITCHES}

    def test_every_change_can_be_undone(self):
        path, name, _, _ = t.SWITCHES["offers"][1]
        with t.reg.CreateKey(t.USER, path) as key:      # one value exists, the others do not
            t.reg.SetValueEx(key, name, 0, t.reg.REG_DWORD, 1)
        before, shown = self.everything(), self.rows()
        self.assertEqual({key for key, row in shown.items() if row.tuned}, {"recording"})
        for key, row in shown.items():
            if not row.tuned:
                t.change(key, True)
                self.assertEqual((self.rows()[key].tuned, self.rows()[key].fixed), (True, False), key)
        self.assertNotEqual(self.everything(), before)
        for key, row in self.rows().items():
            if not row.fixed:
                t.change(key, False)
        self.assertEqual(self.everything(), before)
        self.assertEqual(self.rows(), shown)
        self.assertEqual(t.values(t.USER, t.SAVED), [])

    def test_applying_twice_keeps_the_first_values(self):
        t.change("transparency", True)
        path, name, _, _ = t.SWITCHES["transparency"][0]
        with t.reg.CreateKey(t.USER, path) as key:      # switched on again in Windows Settings
            t.reg.SetValueEx(key, name, 0, t.reg.REG_DWORD, 1)
        self.assertFalse(self.rows()["transparency"].tuned)
        t.change("transparency", True)
        t.change("transparency", False)
        self.assertEqual(t.current("transparency"), [None])

    def test_choices_of_the_user_are_not_undone(self):
        self.pc["moving"] = False
        self.assertEqual((self.rows()["animation"].tuned, self.rows()["animation"].fixed), (True, True))
        with self.assertRaises(ValueError):
            t.change("animation", False)
        self.assertFalse(self.pc["moving"])

    def test_failure_leaves_nothing_behind(self):
        with patch.object(t, "set_hibernation", side_effect=OSError("denied")):
            with self.assertRaises(OSError):
                t.change("hibernation", True)
        self.assertEqual(t.values(t.USER, t.SAVED), [])
        self.assertFalse(self.rows()["hibernation"].tuned)

    def test_power_mode(self):
        self.assertTrue(self.rows()["power"].recommended)
        with patch.object(t.psutil, "sensors_battery", return_value=Fake(percent=50)):
            self.assertFalse(self.rows()["power"].recommended)
        self.pc["plan"] = min(t.FAST_PLANS)
        self.assertTrue(self.rows()["power"].tuned)
        self.pc["plan"] = uuid.uuid4()                  # made by the PC's maker
        self.assertNotIn("power", self.rows())


class ReadingTests(unittest.TestCase):
    def test_reading_this_pc_changes_nothing(self):
        with patch.object(t.reg, "SetValueEx") as write, patch.object(t.reg, "CreateKeyEx") as create, \
                patch.object(t.reg, "DeleteValue") as delete:
            rows = t.settings()
            self.assertGreaterEqual(len(rows), 6)
            self.assertLessEqual({row.key for row in rows if row.admin}, {"hibernation", "widgets"})
            self.assertIsInstance(t.checks(), list)
            for width, height, rate, best in t.screens():
                self.assertTrue(width and height and rate <= best, (width, height, rate, best))
            for call in (write, create, delete):
                call.assert_not_called()

    def test_checks_name_every_problem(self):
        disk, day = Fake(free=5, total=100), 86400
        good = dict(spinning=lambda drive: False, exists=lambda path: False, optimizes_drives=lambda: True,
                    number=lambda *_: 0, values=lambda *_: [("PagingFiles", ["?:\\pagefile.sys"], t.reg.REG_MULTI_SZ)],
                    screens=lambda: [(1920, 1080, 60, 75), (2560, 1440, 120, 144)])
        slow = {"screens": lambda: [(2560, 1440, 60, 144)] * 2}
        with patch.object(t.psutil, "disk_usage", return_value=Fake(free=50, total=100)), \
                patch.object(t.psutil, "sensors_battery", return_value=None) as battery, \
                patch.object(t.psutil, "boot_time", return_value=t.time.time() - 2*day), patch.multiple(t, **good):
            self.assertEqual(t.checks(), [])
            for change, word in [({"spinning": lambda drive: True}, "하드디스크"), ({"exists": lambda path: True}, "다시 시작"),
                                 ({"optimizes_drives": lambda: False}, "자동 최적화"), ({"number": lambda *_: 1}, "TRIM"),
                                 ({"values": lambda *_: [("PagingFiles", [""], t.reg.REG_MULTI_SZ)]}, "가상 메모리"),
                                 ({"values": lambda *_: []}, "가상 메모리"), (slow, "2560 × 1440 모니터가 60 Hz")]:
                with patch.multiple(t, **change):
                    self.assertEqual([word in title for title, _, _ in t.checks()], [True], word)
            with patch.object(t.psutil, "disk_usage", return_value=disk):
                self.assertEqual([target for _, _, target in t.checks()], ["drives"])
            with patch.object(t.psutil, "boot_time", return_value=t.time.time() - 20*day):
                self.assertIn("20일", t.checks()[0][0])
            battery.return_value = Fake(percent=50)     # a laptop does this on purpose
            with patch.multiple(t, **slow):
                self.assertEqual(t.checks(), [])

    def test_schedule(self):
        task = "<Task><Triggers><Enabled>false</Enabled></Triggers><Settings><Enabled>%s</Enabled></Settings></Task>"
        for text, expected in [(task % "true", True), (task % "false", False), ("", None)]:
            with patch.object(t.subprocess, "run", return_value=Fake(stdout=text.encode())):
                self.assertIs(t.optimizes_drives(), expected)

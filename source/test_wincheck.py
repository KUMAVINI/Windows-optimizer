import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import maintenance as m


class MaintenanceTests(unittest.TestCase):
    def test_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(m, "ROOTS", {root: {".tmp"}}):
                keep, changed, delete = [root / name for name in ("keep.txt", "changed.tmp", "delete.tmp")]
                for p in (keep, changed, delete):
                    p.write_text("test")
                self.assertEqual(m.scan()[0], [])
                with patch.object(m.time, "time", return_value=time.time() + 2*m.WEEK):
                    rows, skipped = m.scan()
                    self.assertEqual((len(rows), skipped), (2, 0))
                    changed.write_text("edited")
                    self.assertEqual(m.clean(rows), (1, 4))
                    self.assertTrue(keep.exists() and changed.exists() and not delete.exists())

    def test_locked_replaced_and_linked(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            locked = root / "locked.tmp"
            linked = root / "linked.tmp"
            replaced = root / "replaced.tmp"
            for p in (locked, linked, replaced):
                p.write_bytes(b"test")
            os.link(linked, root / "alias.tmp")
            with patch.object(m, "ROOTS", {root: {".tmp"}}), \
                    patch.object(m.time, "time", return_value=time.time() + 2*m.WEEK):
                rows, _ = m.scan()
                self.assertEqual(len(rows), 2)
                stamp = m.candidate(replaced, root)
                replaced.rename(root / "old")
                replaced.write_bytes(b"test")
                os.utime(replaced, ns=(stamp[1], stamp[1]))
                self.assertFalse(m.delete_checked(replaced, stamp))
                with locked.open("rb"):
                    self.assertEqual(m.clean(rows), (0, 0))
                self.assertTrue(locked.exists() and replaced.exists() and linked.exists())

    def test_startup_roundtrip(self):
        import uuid
        base = "Software\\WinCheckTest_" + uuid.uuid4().hex
        reg = m.reg
        with patch.object(m, "RUN", base + "A"), patch.object(m, "BACKUP", base + "B"):
            expected = ("%TEMP%\\example.exe", reg.REG_EXPAND_SZ)
            try:
                with reg.CreateKey(reg.HKEY_CURRENT_USER, m.RUN) as k:
                    reg.SetValueEx(k, "example", 0, expected[1], expected[0])
                m.move_entry("example", expected, False)
                self.assertEqual(m.entries(m.RUN), {})
                self.assertEqual(m.entries(m.BACKUP)["example"], expected)
                with reg.CreateKey(reg.HKEY_CURRENT_USER, m.RUN) as k:
                    reg.SetValueEx(k, "example", 0, reg.REG_SZ, "changed")
                    with self.assertRaises(ValueError):
                        m.move_entry("example", expected, True)
                    self.assertEqual(reg.QueryValueEx(k, "example")[0], "changed")
                    reg.DeleteValue(k, "example")
                m.move_entry("example", expected, True)
                self.assertEqual(m.entries(m.RUN)["example"], expected)
                self.assertEqual(m.entries(m.BACKUP), {})
            finally:
                for key in (m.RUN, m.BACKUP):
                    try:
                        reg.DeleteKey(reg.HKEY_CURRENT_USER, key)
                    except FileNotFoundError:
                        pass


if __name__ == "__main__":
    unittest.main()

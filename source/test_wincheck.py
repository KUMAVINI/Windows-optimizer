import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import maintenance as m


class MaintenanceTests(unittest.TestCase):
    def test_folder_guards(self):
        root = Path("C:/")
        for name in ("..", ".", "../other", "D:/docs", "C:other", "name.", "nul", m.FILE_SUMMARY):
            self.assertIsNone(m.folder_path(root, name))
        for path in (root, root/"Windows"/"System32", root/"Users", root/"Program Files",
                     root/"$Recycle.Bin", Path.home(), Path(m.__file__).parent):
            with self.assertRaises(ValueError):
                m.folder_stamp(path)

    def test_delete_only_confirmed_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            selected = root/"선택한 폴더"
            nested = selected/"child"
            nested.mkdir(parents=True)
            (nested/"sample.txt").write_bytes(b"test")
            sibling = root/"keep.txt"
            sibling.write_bytes(b"keep")
            rows, skipped, stamps = m.folder_report(root, lambda: False)
            self.assertEqual(skipped, 0)
            self.assertIn((selected.name, 4, 1), rows)
            args = selected, stamps[selected.name], 4, 1
            self.assertEqual(selected.resolve().parent, root)
            with patch.object(m, "QFile") as file:
                file.return_value.moveToTrash.return_value = False
                self.assertFalse(m.remove_folder(*args, permanent=False))
                file.assert_called_once_with(str(selected))
                self.assertTrue((nested/"sample.txt").is_file())
                self.assertTrue(m.remove_folder(*args, permanent=True))
                file.return_value.moveToTrash.assert_called_once()
            self.assertFalse(selected.exists())
            self.assertEqual(sibling.read_bytes(), b"keep")

    def test_delete_rejects_changed_tree_and_incomplete_scan(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(m, "QFile") as trash, \
                patch.object(m, "_erase_folder") as erase:
            root = Path(directory).resolve()
            target = root/"demo"
            target.mkdir()
            stamp = m.folder_stamp(target)
            with patch.object(m, "disk_space", return_value=([], 1)):
                with self.assertRaises(ValueError):
                    m.remove_folder(target, stamp, 0, 0, permanent=True)
            with self.assertRaises(ValueError):
                m.remove_folder(target, stamp, 42, 1, permanent=True)
            target.rename(root/"previous")
            target.mkdir()
            for permanent in (True, False):
                with self.assertRaises(ValueError):
                    m.remove_folder(target, stamp, 0, 0, permanent=permanent)
            erase.assert_not_called()
            trash.assert_not_called()

    def test_folder_link_cannot_escape_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            outside, target = root/"outside", root/"target"
            outside.mkdir()
            target.mkdir()
            (outside/"keep.txt").write_bytes(b"keep")
            link = target/"link"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("Link creation unavailable")
            with self.assertRaises(ValueError):
                m.folder_stamp(link)
            for permanent in (True, False):
                with self.assertRaises(ValueError):
                    m.remove_folder(target, m.folder_stamp(target), 0, 0, permanent=permanent)
            self.assertEqual((outside/"keep.txt").read_bytes(), b"keep")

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

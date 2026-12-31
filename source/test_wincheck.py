import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
import uuid
import _winapi
from pathlib import Path
from unittest.mock import patch
import maintenance as m


def later():
    """Two weeks from now, everything made by a test is old."""
    return patch.object(m.time, "time", return_value=time.time() + 2*m.WEEK)


def only(root, kind="temp", **options):
    return patch.object(m, "places", return_value=[m.Place(kind, "test", root, **options)])


PING = Path(os.environ["SystemRoot"])/"System32"/"PING.EXE"


def run(program, folder):
    return subprocess.Popen([program, "-n", "60", "127.0.0.1"], cwd=folder, stdout=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def delete_key(key):
    for name in m.subkeys(m.USER, key):
        delete_key(key + "\\" + name)
    try:
        m.reg.DeleteKey(m.USER, key)
    except FileNotFoundError:
        pass


class MaintenanceTests(unittest.TestCase):
    def test_guards(self):
        root = Path("C:/")
        for path in (root, root/"docs"/".."/"other", Path("C:other"), Path("//server/share/docs"), root/"name.", root/"nul",
                     root/"Windows"/"System32", root/"Users", root/"Users"/"Somebody", root/"Program Files"/"App",
                     root/"$Recycle.Bin", root/"pagefile.sys", Path.home(), m.TEMP, Path(m.__file__).parent,
                     *m.personal_folders()):
            for check in (m.guard, m.identify):
                with self.assertRaises(ValueError, msg=path):
                    check(path)

    def test_analysis(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sub = root/"한글 경로"
            (sub/"하위").mkdir(parents=True)
            for path, data in ((sub/"하위"/"a.TMP", b"123456"), (sub/"b.txt", b"123"), (root/"c.log", b"12")):
                path.write_bytes(data)
            tree, skipped = m.analyze(root, limit=3)
            self.assertEqual((tree.path, tree.size, tree.files, skipped), (root, 11, 3, 0))
            item, = tree.children       # the small file is only counted
            self.assertEqual((item.path, item.size, item.files), (sub, 9, 2))
            self.assertEqual({file.path: file.size for file in tree.large_files()}, {sub/"하위"/"a.TMP": 6, sub/"b.txt": 3})
            self.assertAlmostEqual((item.changed - 116444736000000000) / 1e7, time.time(), delta=60)
            next(file for file in item.children if file.name == "b.txt").drop()
            self.assertEqual((item.size, item.files, tree.size, tree.files), (6, 1, 8, 2))
            subprocess.run(["attrib", "+o", sub/"b.txt"], check=True)       # only in the cloud
            item.update(m.analyze(sub, limit=1)[0])
            self.assertEqual((item.size, item.files, tree.size, tree.files), (6, 2, 8, 3))
            self.assertEqual([child.path for child in item.children], [sub/"하위"])
            with self.assertRaises(OSError):
                m.analyze(root/"missing")

    @unittest.skipUnless(m.ADMIN, "Only an administrator may read the file table of a drive")
    def test_whole_drive_shows_the_same_as_its_folders(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            sub = root/"한글 경로"/("긴 이름 " * 20 + "끝")
            sub.mkdir(parents=True)
            for path, size in ((sub/"large.bin", 3 << 20), (sub/"small.txt", 3), (root/"cloud.bin", 2 << 20),
                               (root/"gone.bin", 4 << 20)):
                path.write_bytes(bytes(size))
            os.link(sub/"large.bin", root/"second name.bin")
            _winapi.CreateJunction(str(sub), str(root/"link"))
            subprocess.run(["attrib", "+o", root/"cloud.bin"], check=True)
            (root/"gone.bin").unlink()

            def content(item):
                return item.path, item.size, item.files, sorted(map(content, item.children or ()))
            by_folder, skipped = m.analyze(root)
            self.assertEqual((by_folder.size, by_folder.files, skipped), ((6 << 20) + 3, 4, 1))
            self.assertEqual(content(m.analyze(Path(root.anchor))[0].find(root)), content(by_folder))

    def test_analysis_can_be_stopped(self):
        with patch.object(m.subprocess, "Popen") as start:
            child = start.return_value.__enter__.return_value
            child.stdout, child.poll.return_value = [b"P\t5\t100\n", b"P\t9\t200\n"], None
            seen = []
            with self.assertRaises(InterruptedError):
                m.analyze(Path("D:/"), cancelled=lambda: bool(seen), progress=lambda *counts: seen.append(counts))
            self.assertEqual(seen, [(5, 100)])
            child.kill.assert_called_once()

    def test_delete_only_confirmed_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            selected = root/"선택한 폴더"
            nested = selected/"child"
            nested.mkdir(parents=True)
            (nested/"sample.txt").write_bytes(b"test")
            sibling = root/"keep.txt"
            sibling.write_bytes(b"keep")
            item = next(item for item in m.analyze(root, limit=1)[0].children if item.name == selected.name)
            args = item.path, m.identify(item.path), item.size, item.files
            self.assertEqual((args[0], *args[2:]), (selected, 4, 1))
            with patch.object(m, "QFile") as file:
                file.return_value.moveToTrash.return_value = False
                self.assertFalse(m.remove(*args, permanent=False))
                file.assert_called_once_with(str(selected))
                self.assertTrue((nested/"sample.txt").is_file())
                self.assertTrue(m.remove(*args, permanent=True))
                file.return_value.moveToTrash.assert_called_once()
            self.assertFalse(selected.exists())
            self.assertEqual(sibling.read_bytes(), b"keep")

    def test_delete_one_file(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve()/"setup.iso"
            target.write_bytes(b"1234")
            args = target, m.identify(target)
            with open(target, "rb"), self.assertRaisesRegex(ValueError, "아무것도 지우지"):
                m.remove(*args, 4, 1, permanent=True)
            with self.assertRaises(m.Changed) as changed:
                m.remove(*args, 3, 1, permanent=True)
            now = changed.exception.now
            self.assertEqual((now.size, now.files, now.children), (4, 1, None))
            os.chmod(target, stat.S_IREAD)
            self.assertTrue(m.remove(*args, 4, 1, permanent=True))
            self.assertEqual(os.listdir(directory), [])

    def test_delete_rejects_changed_tree_and_incomplete_scan(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(m, "QFile") as trash, \
                patch.object(m, "_erase_folder") as erase:
            root = Path(directory).resolve()
            target = root/"demo"
            target.mkdir()
            known = m.identify(target)
            with patch.object(m, "analyze", return_value=(m.Item("demo", 0, 0, 0, []), 1)):
                for permanent in (True, False):
                    with self.assertRaisesRegex(ValueError, "읽을 수 없는"):
                        m.remove(target, known, 0, 0, permanent=permanent)
            with self.assertRaises(m.Changed):
                m.remove(target, known, 42, 1, permanent=True)
            trash.assert_not_called()
            m.remove(target, known, 42, 1, permanent=False)     # comes back from the recycle bin if it was a mistake
            trash.assert_called_once()
            target.rename(root/"previous")
            target.mkdir()
            for permanent in (True, False):
                with self.assertRaisesRegex(ValueError, "다른 항목"):
                    m.remove(target, known, 0, 0, permanent=permanent)
            erase.assert_not_called()
            trash.assert_called_once()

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
                m.identify(link)
            for permanent in (True, False):
                with self.assertRaises(ValueError):
                    m.remove(target, m.identify(target), 0, 0, permanent=permanent)
            self.assertEqual((outside/"keep.txt").read_bytes(), b"keep")

    def test_delete_reaches_readonly_and_very_long_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root/"repository"
            objects = target/"objects"
            objects.mkdir(parents=True)
            (objects/"ab").write_bytes(b"git")
            deep = m.raw(target)
            for _ in range(12):
                deep += "\\a folder with a longer name"
                os.mkdir(deep)
            for path in (deep + "\\index.js", m.raw(target) + "\\nul"):
                with open(path, "wb") as file:
                    file.write(b"js")
            self.assertGreater(len(deep), 300)
            os.chmod(objects/"ab", stat.S_IREAD)
            subprocess.run(["attrib", "+r", str(objects)], check=True)
            self.assertTrue(m.remove(target, m.identify(target), 7, 3, permanent=True))
            self.assertEqual(os.listdir(root), [])

    def test_folder_with_an_open_file_is_not_half_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve()/"project"
            target.mkdir()
            for name in ("a.txt", "b.txt", "c.txt"):
                (target/name).write_bytes(b"1")
            with open(target/"b.txt", "rb"), self.assertRaisesRegex(ValueError, "아무것도 지우지"):
                m.remove(target, m.identify(target), 3, 3, permanent=True)
            self.assertEqual(len(os.listdir(target)), 3)

    def test_cleanup(self):
        with tempfile.TemporaryDirectory() as folder, only(Path(folder)):
            root = Path(folder)
            keep, changed, delete = [root / name for name in ("keep.HWP", "changed.png", "delete.zip")]
            for p in (keep, changed, delete):
                p.write_text("test")
            self.assertEqual(m.scan(), ([], 0))
            with later():
                rows, skipped = m.scan()
                self.assertEqual((len(rows), skipped), (2, 0))
                changed.write_text("edited")
                self.assertEqual(m.clean(rows), (1, 4))
                self.assertTrue(keep.exists() and changed.exists() and not delete.exists())

    def test_read_only_file_goes_and_running_program_stays(self):
        with tempfile.TemporaryDirectory() as folder, only(Path(folder)), later():
            readonly, program = Path(folder)/"readonly.bin", Path(folder)/"program.exe"
            readonly.write_bytes(b"1234")
            os.chmod(readonly, stat.S_IREAD)
            shutil.copy(PING, program)
            process = run(program, None)
            try:
                rows, _ = m.scan()
                self.assertEqual(len(rows), 2)
                self.assertEqual(m.clean(rows), (1, 4))
                self.assertEqual(os.listdir(folder), ["program.exe"])
            finally:
                process.kill()
                process.wait()

    def test_folders_go_completely_or_not_at_all(self):
        with tempfile.TemporaryDirectory() as folder, only(Path(folder)):
            root = Path(folder)
            names = "unused", "changed", "document", "open", "loaded", "working"
            for name in names:
                (root/name/"sub").mkdir(parents=True)
                (root/name/"sub"/"data.bin").write_bytes(b"1234")
                (root/name/"readme.txt").write_bytes(b"12")
            os.chmod(root/"unused"/"readme.txt", stat.S_IREAD)
            (root/"document"/"sub"/"보고서.hwp").write_bytes(b"1")
            program = root/"loaded"/"sub"/"program.exe"
            shutil.copy(PING, program)
            started = [run(program, folder), run(PING, root/"working"/"sub")]
            try:
                with later(), open(root/"open"/"sub"/"data.bin", "rb"):
                    rows, _ = m.scan()
                    self.assertEqual({path.name for _, path, _ in rows}, set(names) - {"document"})
                    (root/"changed"/"new.txt").write_bytes(b"1")
                    self.assertEqual(m.clean(rows), (1, 6))
            finally:
                for process in started:
                    process.kill()
                    process.wait()
            self.assertEqual(set(os.listdir(root)), set(names) - {"unused"})
            for name in set(names) - {"unused"}:
                self.assertTrue((root/name/"sub"/"data.bin").exists() and (root/name/"readme.txt").exists(), name)

    def test_recent_change_deep_inside_keeps_the_folder(self):
        with tempfile.TemporaryDirectory() as folder, only(Path(folder)), later():
            data = Path(folder)/"app"/"cache"/"data.bin"
            data.parent.mkdir(parents=True)
            data.write_bytes(b"1")
            self.assertEqual(len(m.scan()[0]), 1)
            os.utime(data, (time.time() - 3600, time.time() - 3600))
            self.assertEqual(m.scan(), ([], 0))

    def test_only_offered_names_are_deleted(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("Cache", "Bookmarks"):
                (root/name).mkdir()
                (root/name/"data").write_bytes(b"1")
            with only(root, "cache", names=("Cache",), age=0):
                rows, _ = m.scan()
                self.assertEqual([path.name for _, path, _ in rows], ["Cache"])
                place, path, stamp = rows[0]
                other = root/"Bookmarks"
                self.assertEqual(m.clean([(place, other, m.candidate(other, place)),
                                          (place, root/"Cache"/"data", stamp)]), (0, 0))
                self.assertEqual(m.clean(rows), (1, 1))
            self.assertEqual(os.listdir(root), ["Bookmarks"])

    def test_apps_and_tools_lose_nothing_but_their_cache(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, APPDATA=folder + "\\Roaming"), \
                patch.multiple(m, LOCAL=Path(folder)/"Local", TEMP=Path(folder)/"Temp", BROWSERS={}, ADMIN=False), \
                patch.object(m, "old_shaders", return_value=[]):
            chat, game, other = Path(folder)/"Roaming"/"chat", m.LOCAL/"Game"/"EBWebView"/"Default", Path(folder)/"Roaming"/"Editor"
            caches = {"Cache/Cache_Data/index", "Code Cache/js/1", "GPUCache/data_0"}
            keep = {"Cache/own.txt", "Local Storage/login", "Network/Cookies"}
            files = [app/name for app in (chat, game, other) for name in caches | keep]
            for path in (*files, m.LOCAL/"pip"/"cache"/"wheels"/"a.whl", m.LOCAL/"pip"/"pip.ini"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"1")
            (other/"Cache"/"Cache_Data"/"index").rename(other/"Cache"/"Cache_Data"/"notes.txt")     # not made by a browser
            rows, skipped = m.scan()
            self.assertEqual((sorted(place.label for place, _, _ in rows), skipped), (["Chat"]*3 + ["Game"]*3 + ["pip"], 0))
            self.assertEqual(m.clean(rows), (7, 7))
            for app, expected in ((chat, 3), (game, 3), (other, 6), (m.LOCAL/"pip", 1)):
                self.assertEqual(sum(path.is_file() for path in app.rglob("*")), expected, app)
            self.assertTrue(all((app/name).exists() for app in (chat, game) for name in keep))

    def test_caches_of_an_earlier_graphics_driver(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(m, "LOCAL", Path(folder)/"Local"):
            caches = m.LOCAL/"NVIDIA"/"DXCache", Path(folder)/"LocalLow"/"NVIDIA"/"PerDriverVersion"/"DXCache"
            for cache in caches:
                (cache/"old").mkdir(parents=True)
                (cache/"old"/"data").write_bytes(b"12")
            (caches[0]/"used.nvph").write_bytes(b"1")
            time.sleep(.05)
            now = time.time_ns()        # when the driver was released
            time.sleep(.05)
            (caches[0]/"used.nvph").write_bytes(b"123")
            (caches[0]/"new.nvph").write_bytes(b"123")
            drivers = {"0000": ("NVIDIA", now), "0001": ("NVIDIA", now + 10**12), "0002": ("Virtual screen", 0), "0003": ("Intel", None)}

            def values(_, key):
                maker, date = drivers[key[-4:]]
                return [("ProviderName", maker, 1)] + ([] if date is None else [
                    ("DriverDateData", (date // 100 + 116444736000000000).to_bytes(8, "little"), 3)])

            with patch.object(m, "subkeys", return_value=[*drivers, "Properties"]), later(), \
                    patch.object(m, "values", side_effect=values), patch.object(m, "places", m.old_shaders):
                rows, skipped = m.scan()
                self.assertEqual(({path for _, path, _ in rows}, skipped), ({cache/"old" for cache in caches}, 0))
                self.assertEqual(m.clean(rows), (2, 4))
            self.assertEqual((sorted(os.listdir(caches[0])), os.listdir(caches[1])), (["new.nvph", "used.nvph"], []))

    def test_locked_replaced_and_linked(self):
        with tempfile.TemporaryDirectory() as folder, only(Path(folder)) as places, later():
            root = Path(folder)
            locked, linked, replaced = [root / name for name in ("locked.tmp", "linked.tmp", "replaced.tmp")]
            for p in (locked, linked, replaced):
                p.write_bytes(b"test")
            os.link(linked, root / "alias.tmp")
            rows, _ = m.scan()
            self.assertEqual(len(rows), 2)
            stamp = m.candidate(replaced, places.return_value[0])
            replaced.rename(root / "old")
            replaced.write_bytes(b"test")
            os.utime(replaced, ns=(stamp[1], stamp[1]))
            self.assertFalse(m.delete_checked(replaced, stamp))
            with locked.open("rb"):
                self.assertEqual(m.clean(rows), (0, 0))
            self.assertTrue(locked.exists() and replaced.exists() and linked.exists())


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.base = "Software\\WinCheckTest_" + uuid.uuid4().hex
        self.addCleanup(delete_key, self.base)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        menu = Path(self.folder.name)/m.START_MENU
        menu.mkdir(parents=True)
        (menu/"Link app.lnk").write_bytes(b"link")
        (menu/"desktop.ini").write_bytes(b"")
        for change in (patch.multiple(m, SHARED=Path(self.folder.name)/"none", **{name: f"{self.base}\\{name}" for name in (
                "RUN", "RUN32", "APPROVED", "STORE", "BACKUP")}), patch.dict(os.environ, APPDATA=self.folder.name)):
            change.start()
            self.addCleanup(change.stop)

    def put(self, key, name, value, kind=m.reg.REG_SZ):
        with m.reg.CreateKey(m.USER, key) as handle:
            m.reg.SetValueEx(handle, name, 0, kind, value)

    def state(self):
        return {app.name: app.on for app in m.start_apps()}

    def test_shows_and_uses_the_switch_of_windows(self):
        for name in ("Never touched", "Off in Task Manager", "On in Task Manager"):
            self.put(m.RUN, name, "app.exe")
        self.put(m.APPROVED + "\\Run", "off in task manager", b"\3" + bytes(11), m.reg.REG_BINARY)
        self.put(m.APPROVED + "\\Run", "On in Task Manager", b"\2" + bytes(11), m.reg.REG_BINARY)
        family = r"\SystemAppData\Vendor.Chat_abc\Start"
        self.put(m.STORE + r"\Repository\Packages\Vendor.Chat_1.0_x64__abc", "DisplayName", "Store chat")
        self.put(m.STORE + family, "State", 2, m.reg.REG_DWORD)
        self.put(m.STORE + r"\SystemAppData\Removed.App_abc\Start", "State", 2, m.reg.REG_DWORD)
        self.assertEqual(self.state(), {"Never touched": True, "Off in Task Manager": False, "On in Task Manager": True,
                                        "Link app": True, "Store chat": True})
        for wanted in (False, True):
            for app in m.start_apps():
                m.set_start_app(app, wanted)
            self.assertEqual(set(self.state().values()), {wanted})
            self.assertEqual(len(self.state()), 5)
            self.assertEqual(dict((n, v) for n, v, _ in m.values(m.USER, m.STORE + family))["State"], 2 if wanted else 1)
        self.assertEqual(len(m.entries(m.RUN)), 3)
        self.assertEqual({len(data) for _, data, _ in m.values(m.USER, m.APPROVED + "\\Run")}, {12})

    def test_changed_entry_is_left_alone(self):
        self.put(m.RUN, "Demo", "old.exe")
        app = next(app for app in m.start_apps() if app.name == "Demo")
        self.put(m.RUN, "Demo", "new.exe")
        with self.assertRaises(ValueError):
            m.set_start_app(app, False)
        self.assertTrue(self.state()["Demo"])

    def test_needs_administrator(self):
        app = m.StartApp("Demo", "store", m.USER, m.STORE, "", "State", (), True)
        with patch.object(m.reg, "OpenKey", side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError, "관리자"):
                m.set_start_app(app, False)

    def test_entries_paused_by_an_earlier_version_come_back(self):
        expected = "%TEMP%\\example.exe", m.reg.REG_EXPAND_SZ
        self.put(m.BACKUP, "example", *expected)
        self.put(m.APPROVED + "\\Run", "example", b"\3" + bytes(11), m.reg.REG_BINARY)
        app = next(app for app in m.start_apps() if app.name == "example")
        self.assertEqual((app.source, app.on), ("paused", False))
        self.put(m.RUN, "example", "changed")
        self.assertTrue(all(app.source != "paused" for app in m.start_apps()))
        with self.assertRaises(ValueError):
            m.set_start_app(app, True)
        self.assertEqual(m.entries(m.RUN)["example"][0], "changed")
        with m.reg.OpenKey(m.USER, m.RUN, 0, m.reg.KEY_SET_VALUE) as key:
            m.reg.DeleteValue(key, "example")
        m.set_start_app(app, True)
        self.assertEqual((m.entries(m.RUN), m.entries(m.BACKUP)), ({"example": expected}, {}))
        self.assertTrue(self.state()["example"])


if __name__ == "__main__":
    unittest.main()

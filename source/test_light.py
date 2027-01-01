from unittest.mock import patch, Mock
import WinCheck as w
from test_dashboard import WindowTest, NO_APPS, make, start_app


class LightTests(WindowTest):
    def test_preview_cancel_apply_and_undo(self):
        steam = start_app("Steam")
        w.m.start_apps.return_value = [steam, start_app("OneDrive"), start_app("Discord")]
        w.tuning.settings.return_value = [make(k, k, "", False) for k in
                                          ("animation", "power", "hibernation", "storage")]
        with patch.object(w, "usage", return_value=NO_APPS), patch.object(w.m, "clean", return_value=(0, 0)) as clean:
            win = self.window(scan=True)
            self.wait(win)
            self.assertEqual([o.key for g, o in win.light_options(80)], ["setting:animation", "start:Steam"])
            with patch.object(w.QDialog, "exec", return_value=0):
                win.light_button.click()
            clean.assert_not_called()
            w.tuning.change.assert_not_called()
            with patch.object(w.QDialog, "exec", return_value=1):
                win.light_button.click()
            self.wait(win)
            clean.assert_not_called()
            w.tuning.change.assert_called_once_with("animation", True)
            w.m.set_start_app.assert_called_once_with(steam, False)
            self.assertIn("여유 RAM", win.amount.text())
            self.assertIn("CPU", win.note.text())
            self.assertTrue(win.undo_button.isVisible())
            win.undo_button.click()
            w.tuning.change.assert_called_with("animation", False)
            w.m.set_start_app.assert_called_with(steam, True)

    def test_pressure_and_exclusions(self):
        win = self.window()
        opt = w.Option("trim:demo", "demo", "", [1], True)
        win.options = lambda group: [opt] if group == "trim" else []
        self.assertFalse(list(win.light_options(84.9)))
        self.assertEqual(list(win.light_options(85)), [("trim", opt)])
        win.choices[opt.key] = False
        self.assertFalse(list(win.light_options(95)))

    def test_pressure_rechecked_after_dialog(self):
        with patch.object(w.psutil, "virtual_memory", return_value=Mock(percent=70, available=100)), \
                patch.object(w.psutil, "cpu_percent", return_value=10), patch.object(w, "run_plan") as run:
            run.return_value.skipped = 0
            w.run_light({"trim": [1]}, None)
            self.assertEqual(run.call_args.args[1]["trim"], [])

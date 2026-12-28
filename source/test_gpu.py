import subprocess
import unittest
from unittest.mock import patch, Mock
import gpu
import WinCheck as w

INTEL = 0x101
NVIDIA = 0x8000000100000202
AMD = 0x303
DEVICES = {INTEL: ("Intel Iris Xe", 128 << 20), NVIDIA: ("NVIDIA GeForce RTX", 24 << 30),
           AMD: ("AMD Radeon RX", 16 << 30)}
DATA = b"""
luid_0x00000000_0x00000101_phys_0 0 104857600
luid_0x80000001_0x00000202_phys_0 8589934592 1048576
luid_0x00000000_0x00000303_phys_0 4294967296 0
pid_77_luid_0x00000000_0x00000101_phys_0 0 10485760
pid_77_luid_0x80000001_0x00000202_phys_0 6442450944 0
pid_77_luid_0x00000000_0x00000303_phys_0 1048576 0
pid_0_luid_0x00000000_0x00000303_phys_0 200 200
_Total 999 999
invalid
"""


class GPUChecks(unittest.TestCase):
    def test_complete_native_counters_skip_cim(self):
        with patch.object(gpu, "adapters", return_value=DEVICES.copy()), \
                patch.object(subprocess, "check_output", return_value=DATA) as run:
            self.assertEqual(gpu.sample()[1], gpu.parse(DATA))
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][1], "gpu")

    def test_partial_sample_falls_back_without_overwriting(self):
        data = b"luid_0x0_0x101_phys_0 14 18"
        with patch.object(gpu, "adapters", return_value=DEVICES.copy()), \
                patch.object(subprocess, "check_output", side_effect=[data, DATA]):
            counters = gpu.sample()[1]
            self.assertEqual(gpu.totals(counters, INTEL)[None], (14, 18))
            self.assertIn(77, gpu.totals(counters, NVIDIA))

    def test_mixed_cards(self):
        c = gpu.parse(DATA + DATA)
        self.assertEqual(gpu.totals(c)[None], (12 << 30, 101 << 20))
        self.assertEqual(gpu.totals(c, INTEL)[77], (0, 10 << 20))
        self.assertEqual(gpu.totals(c, NVIDIA)[77], (6 << 30, 0))
        self.assertEqual(gpu.totals(c, AMD)[None], (4 << 30, 0))
        self.assertEqual(gpu.totals(c, 42), {})

    def test_linked_devices(self):
        c = gpu.parse(b"luid_0x0_0x1_phys_0 123 0\nluid_0x0_0x1_phys_1 456 10")
        self.assertEqual(gpu.totals(c), {None: (579, 10)})

    def test_timeout_and_missing_powershell(self):
        for error in (subprocess.TimeoutExpired("test", 8), FileNotFoundError()):
            with patch.object(gpu, "adapters", return_value=DEVICES.copy()), \
                    patch.object(subprocess, "check_output", side_effect=error):
                self.assertEqual(gpu.sample(), (DEVICES, {}))

    def test_unmapped_counter(self):
        with patch.object(gpu, "adapters", side_effect=OSError), \
                patch.object(subprocess, "check_output", return_value=DATA):
            devices, c = gpu.sample()
            self.assertEqual(set(devices), set(DEVICES))
            self.assertEqual(gpu.totals(c, AMD)[77], (1048576, 0))

    def test_ui_select_refresh_unplug(self):
        app = w.QApplication.instance() or w.QApplication([])
        with patch.object(w.Dashboard, "job"), patch.object(w.Dashboard, "load_startup"), \
                patch.object(w, "QSettings", return_value=Mock(value=Mock(return_value=""))):     # not those of this PC
            window = w.Dashboard()
        rows = [("demo", 77, 0, 10)]
        ram = w.psutil.virtual_memory()
        result = (0, ram, DEVICES, gpu.parse(DATA), rows, {})
        window.metrics(result)
        for key, expected in ((INTEL, 0), (NVIDIA, 6144), (AMD, 1)):
            window.selector.setCurrentIndex(window.selector.findData(str(key)))
            self.assertEqual(window.gpu_id(), key)
            self.assertEqual(float(window.apps.item(0, 4).text()), expected)
            window.metrics(result)
            self.assertEqual(window.gpu_id(), key)
        window.metrics((0, ram, {INTEL: DEVICES[INTEL]}, {(INTEL, 0, None): (0, 0)}, rows, {}))
        self.assertIsNone(window.gpu_id())
        self.assertEqual(window.apps.item(0, 4).text(), "—")
        window.metrics((0, ram, {}, {}, rows, {}))
        self.assertIn("측정 불가", window.cards[2].text())
        window.close()
        app.processEvents()

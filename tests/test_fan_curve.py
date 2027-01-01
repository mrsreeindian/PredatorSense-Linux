"""Unit and GUI integration tests for intelligent fan curve control and temp cross-checking."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from predatorsense.fan_curve import (
    SMART_FAN_PRESETS,
    SmartFanController,
    interpolate_curve,
    normalize_curve,
    probe_trusted_cpu_temp,
    reconcile_cpu_temp,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestTempCrossCheck(unittest.TestCase):
    def test_probe_coretemp_prefers_package_id_0(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hw = root / "class" / "hwmon" / "hwmon6"
            _write(hw / "name", "coretemp\n")
            _write(hw / "temp1_label", "Package id 0\n")
            _write(hw / "temp1_input", "84000\n")
            _write(hw / "temp2_label", "Core 0\n")
            _write(hw / "temp2_input", "91000\n")
            temp_c, src = probe_trusted_cpu_temp(root)
            self.assertEqual(temp_c, 84)
            self.assertEqual(src, "coretemp (Package id 0)")

    def test_probe_k10temp_prefers_tctl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hw = root / "class" / "hwmon" / "hwmon3"
            _write(hw / "name", "k10temp\n")
            _write(hw / "temp1_label", "Tctl\n")
            _write(hw / "temp1_input", "72500\n")
            temp_c, src = probe_trusted_cpu_temp(root)
            self.assertEqual(temp_c, 72)
            self.assertEqual(src, "k10temp (Tctl)")

    def test_probe_thermal_zone_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tz0 = root / "class" / "thermal" / "thermal_zone0"
            tz1 = root / "class" / "thermal" / "thermal_zone1"
            _write(tz0 / "type", "acpitz\n")
            _write(tz0 / "temp", "55000\n")
            _write(tz1 / "type", "x86_pkg_temp\n")
            _write(tz1 / "temp", "68000\n")
            temp_c, src = probe_trusted_cpu_temp(root)
            self.assertEqual(temp_c, 68)
            self.assertEqual(src, "thermal (x86_pkg_temp)")

    def test_reconcile_rejects_wmi_cold_glitch_with_coretemp(self) -> None:
        temp_c, src = reconcile_cpu_temp(25, 92, "coretemp (Package id 0)", sys_temp_c=62)
        self.assertEqual(temp_c, 92)
        self.assertIn("WMI glitch 25°C ignored", src)

    def test_reconcile_rejects_wmi_cold_glitch_with_chassis_fallback(self) -> None:
        temp_c, src = reconcile_cpu_temp(25, None, None, sys_temp_c=62)
        self.assertEqual(temp_c, 62)
        self.assertIn("chassis fallback", src)
        self.assertIn("WMI glitch 25°C ignored", src)

    def test_reconcile_keeps_wmi_when_reasonable_and_no_coretemp(self) -> None:
        temp_c, src = reconcile_cpu_temp(58, None, None, sys_temp_c=52)
        self.assertEqual(temp_c, 58)
        self.assertEqual(src, "predator_sense WMI")

    def test_reconcile_handles_invalid_wmi_with_trusted_sensor(self) -> None:
        temp_c, src = reconcile_cpu_temp(0, 74, "coretemp (Package id 0)", sys_temp_c=55)
        self.assertEqual(temp_c, 74)
        self.assertEqual(src, "coretemp (Package id 0)")


class TestSmartFanController(unittest.TestCase):
    def test_normalize_and_interpolate(self) -> None:
        pts = normalize_curve([(80, 110), (40, 10), (40, 30), (15, 5), (120, 95)])
        self.assertEqual(pts, [(30, 20), (40, 30), (80, 100), (100, 95)])
        self.assertEqual(interpolate_curve(20, pts), 20)
        self.assertEqual(interpolate_curve(60, pts), 65)
        self.assertEqual(interpolate_curve(105, pts), 95)

    def test_cold_glitch_ignored_after_warmup(self) -> None:
        ctrl = SmartFanController(ema_alpha=0.5)
        cpu_c = SMART_FAN_PRESETS["balanced"]["cpu"]
        gpu_c = SMART_FAN_PRESETS["balanced"]["gpu"]
        d1 = ctrl.compute(cpu_temp_c=88, gpu_temp_c=60, cpu_curve=cpu_c, gpu_curve=gpu_c, fan_keys=["cpu", "gpu1"], now=0.0)
        self.assertEqual(d1.smoothed_cpu_c, 88.0)
        d2 = ctrl.compute(cpu_temp_c=25, gpu_temp_c=60, cpu_curve=cpu_c, gpu_curve=gpu_c, fan_keys=["cpu", "gpu1"], now=2.0)
        self.assertEqual(d2.smoothed_cpu_c, 88.0)
        self.assertEqual(d2.targets["cpu"], d1.targets["cpu"])

    def test_hysteresis_and_ramp_down_hold_time(self) -> None:
        ctrl = SmartFanController(ema_alpha=1.0, hysteresis_c=3.0, hold_down_s=6.0, max_ramp_down_pct=6, deadband_pct=1)
        curve = [(35, 20), (60, 50), (80, 80)]
        d0 = ctrl.compute(cpu_temp_c=80, gpu_temp_c=80, cpu_curve=curve, gpu_curve=curve, fan_keys=["cpu"], now=0.0)
        self.assertEqual(d0.targets["cpu"], 80)

        # Tiny drop inside hysteresis window holds speed
        d1 = ctrl.compute(cpu_temp_c=78, gpu_temp_c=78, cpu_curve=curve, gpu_curve=curve, fan_keys=["cpu"], now=10.0)
        self.assertEqual(d1.targets["cpu"], 80)

        # Larger drop before hold_down_s expires still holds speed
        d2 = ctrl.compute(cpu_temp_c=60, gpu_temp_c=60, cpu_curve=curve, gpu_curve=curve, fan_keys=["cpu"], now=3.0)
        self.assertEqual(d2.targets["cpu"], 80)

        # After hold_down_s and beyond hysteresis, steps down at max_ramp_down_pct
        d3 = ctrl.compute(cpu_temp_c=60, gpu_temp_c=60, cpu_curve=curve, gpu_curve=curve, fan_keys=["cpu"], now=7.0)
        self.assertEqual(d3.targets["cpu"], 74)

    def test_ramp_up_limit_and_critical_override(self) -> None:
        ctrl = SmartFanController(ema_alpha=1.0, max_ramp_up_pct=12, deadband_pct=3)
        curve = [(35, 20), (60, 40), (90, 90)]
        d0 = ctrl.compute(cpu_temp_c=40, gpu_temp_c=40, cpu_curve=curve, gpu_curve=curve, fan_keys=["cpu", "gpu1", "sys1"], now=0.0)
        self.assertEqual(d0.targets["cpu"], 24)
        # Jump to 85 C (desired ~82%): capped to +12%
        d1 = ctrl.compute(cpu_temp_c=85, gpu_temp_c=40, cpu_curve=curve, gpu_curve=curve, fan_keys=["cpu", "gpu1", "sys1"], now=2.0)
        self.assertEqual(d1.targets["cpu"], 36)
        self.assertEqual(d1.targets["sys1"], 36)
        # Emergency critical override at 95 C jumps straight to 100%
        d2 = ctrl.compute(cpu_temp_c=95, gpu_temp_c=40, cpu_curve=curve, gpu_curve=curve, fan_keys=["cpu", "gpu1", "sys1"], now=4.0)
        self.assertTrue(d2.critical_override)
        self.assertTrue(d2.should_apply)
        self.assertEqual(d2.targets["cpu"], 100)


class _MockSmartBackend:
    def __init__(self, wmi_dir: Path) -> None:
        self.wmi_dir = wmi_dir
        self.wmi_dir.mkdir(parents=True, exist_ok=True)
        (self.wmi_dir / "power_mode").write_text("balanced\n", encoding="utf-8")
        self.fan_calls: List[tuple[str, Optional[Dict[str, int]]]] = []
        self.cpu_temp_c = 78
        self.gpu_temp_c = 64
        self.cpu_temp_source = "coretemp (Package id 0) (WMI glitch 25°C ignored)"
        self.fan_mode = "auto"

    def analyze_hardware(self) -> Dict[str, Any]:
        return {
            "identity": {"vendor": "Acer", "product": "Predator PHN16-71", "board": "PHN16-71", "bios": "V1.18", "series": "predator"},
            "driver": {
                "loaded": True,
                "wmi_path": str(self.wmi_dir),
                "permissions_summary": {"wmi_writable": True, "hwmon_pwm_writable": True},
            },
            "thermal": {"available_power_modes": ["quiet", "balanced", "turbo"], "fans": ["cpu", "gpu1"]},
            "lighting": {"keyboard_mode": "4zone", "zone_count": 4, "has_kbd_rgb": True},
            "misc": {"supported_toggles": {}},
        }

    def get_status(self) -> Dict[str, Any]:
        return {
            "driver_loaded": True,
            "power_mode": "balanced",
            "available_power_modes": ["quiet", "balanced", "turbo"],
            "cpu_temp_c": self.cpu_temp_c,
            "cpu_temp_source": self.cpu_temp_source,
            "gpu_temp_c": self.gpu_temp_c,
            "sys_temp_c": 58,
            "fans": {
                "cpu": {"rpm": 3200, "mode": self.fan_mode, "pct": 60},
                "gpu1": {"rpm": 2900, "mode": self.fan_mode, "pct": 55},
            },
        }

    def set_fan_mode(self, mode: str, speeds: Optional[Dict[str, int]] = None) -> None:
        self.fan_mode = mode
        self.fan_calls.append((mode, dict(speeds) if speeds else None))

    def set_power_mode(self, mode: str) -> None:
        pass


class TestSmartFanGui(unittest.TestCase):
    def test_smart_fan_ui_toggle_presets_and_glitch_label(self) -> None:
        from PySide6.QtWidgets import QApplication
        from predatorsense.gui import PredatorSenseWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["PREDATORSENSE_UI_PREFS"] = str(Path(tmp) / "ui_prefs.json")
            try:
                backend = _MockSmartBackend(Path(tmp) / "mock_wmi")
                win = PredatorSenseWindow(backend=backend, sysfs_root=tmp, auto_start=False)
                win._select_page(1)
                win.show()
                app.processEvents()
                self.assertIn("smart", win.perf_page.fan_buttons)
                self.assertEqual(win.overview_page.tile_cpu.sub_lbl.text(), "EC glitch filtered")
                self.assertIn("WMI glitch 25°C ignored", win.perf_page.lbl_temp_source.text())

                # Enable Smart mode
                win.perf_page.fan_buttons["smart"].click()
                app.processEvents()
                self.assertTrue(win.perf_page.smart_panel.isVisible())
                self.assertTrue(win.perf_page.fan_buttons["smart"].isChecked())
                self.assertTrue(backend.fan_calls)
                self.assertEqual(backend.fan_calls[-1][0], "custom")
                self.assertIsNotNone(backend.fan_calls[-1][1])
                assert backend.fan_calls[-1][1] is not None
                self.assertGreater(backend.fan_calls[-1][1]["cpu"], 50)

                # Switch to Performance preset & GPU curve
                win.perf_page.smart_preset_btns["performance"].click()
                win.perf_page.btn_curve_gpu.click()
                self.assertEqual(win.perf_page._smart_preset, "performance")
                self.assertEqual(win.perf_page._curve_channel, "gpu")

                # Ctrl+K search discovers Smart Auto Curve even with typo
                entries = win._build_search_entries()
                self.assertTrue(any(e.entry_id == "fan.smart" for e in entries))

                # Clicking AUTO disables smart mode and calls backend auto
                win.perf_page.fan_buttons["auto"].click()
                app.processEvents()
                self.assertFalse(win.perf_page.smart_panel.isVisible())
                self.assertEqual(backend.fan_calls[-1], ("auto", None))
                win.close()
            finally:
                os.environ.pop("PREDATORSENSE_UI_PREFS", None)


if __name__ == "__main__":
    unittest.main()

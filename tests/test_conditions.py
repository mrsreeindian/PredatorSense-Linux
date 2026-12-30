"""Multi-condition hardware tests: Predator, Triton 3-fan, Nitro thermal, RTD3 dGPU, Lightbar, fallback."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from predatorsense.cli import main as cli_main
from predatorsense.protocol import WMI_GUID, PredatorSenseBackend


def _create_dmi(sys_root: Path, product: str, vendor: str = "Acer") -> None:
    dmi = sys_root / "class/dmi/id"
    dmi.mkdir(parents=True, exist_ok=True)
    (dmi / "sys_vendor").write_text(vendor + "\n")
    (dmi / "product_name").write_text(product + "\n")
    (dmi / "board_name").write_text("TestBoard\n")
    (dmi / "bios_version").write_text("V1.00\n")


class HardwareConditionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sys = self.root / "sys"
        self.dev = self.root / "dev"
        self.sys.mkdir()
        self.dev.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_triton_ptx17_multifan_and_ec_lightbar(self) -> None:
        _create_dmi(self.sys, "Predator PTX17-71")
        wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        hwmon = self.sys / "class/hwmon/hwmon4"
        wmi.mkdir(parents=True)
        hwmon.mkdir(parents=True)

        (wmi / "power_mode").write_text("balanced\n")
        (wmi / "available_power_modes").write_text("eco quiet balanced extreme turbo\n")
        (wmi / "available_fans").write_text("cpu gpu1 gpu2\n")
        (wmi / "fan_support_mask").write_text("0x0122\n")
        (wmi / "cpu_fan_mode").write_text("auto\n")
        (wmi / "gpu1_fan_mode").write_text("auto\n")
        (wmi / "gpu2_fan_mode").write_text("auto\n")
        (wmi / "cpu_fan_speed").write_text("40\n")
        (wmi / "gpu1_fan_speed").write_text("45\n")
        (wmi / "gpu2_fan_speed").write_text("50\n")
        (wmi / "lightbar_effect").write_text("0 5 100 1 0 200 255\n")
        (wmi / "lightbar_color").write_text("100 0 200 255\n")

        (hwmon / "name").write_text("predator_sense\n")
        (hwmon / "temp1_input").write_text("62000\n")
        (hwmon / "temp2_input").write_text("55000\n")
        (hwmon / "temp3_input").write_text("44000\n")
        (hwmon / "fan1_input").write_text("2100\n")
        (hwmon / "fan2_input").write_text("2200\n")
        (hwmon / "fan5_input").write_text("2300\n")

        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev))
        rep = be.analyze_hardware()
        self.assertEqual(rep["identity"]["series"], "triton")
        self.assertEqual(rep["fans"]["supported"], ["cpu", "gpu1", "gpu2"])
        self.assertTrue(rep["lighting"]["ec_lightbar"])

        st = be.get_status()
        assert st.fans is not None
        self.assertEqual(set(st.fans.keys()), {"cpu", "gpu1", "gpu2"})
        self.assertEqual(st.fans["gpu2"]["rpm"], 2300)

        be.set_single_fan("gpu2", "custom", pct=85)
        self.assertEqual((wmi / "gpu2_fan_speed").read_text().strip(), "85")

        be.set_lightbar("wave", rgb=(255, 0, 128), speed=7, brightness=90, direction="ltr")
        self.assertEqual((wmi / "lightbar_effect").read_text().strip(), "3 7 90 2 255 0 128")

    def test_nitro_anv15_no_turbo_and_mode_alias(self) -> None:
        _create_dmi(self.sys, "Nitro ANV15-51")
        wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        wmi.mkdir(parents=True)
        (wmi / "power_mode").write_text("balanced\n")
        (wmi / "available_power_modes").write_text("quiet balanced extreme\n")

        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev))
        rep = be.analyze_hardware()
        self.assertEqual(rep["identity"]["series"], "nitro")
        self.assertFalse(rep["thermal"]["has_turbo"])

        # Alias "performance" normalizes to "extreme" cleanly
        be.set_power_mode("performance")
        self.assertEqual((wmi / "power_mode").read_text().strip(), "extreme")

        # Turbo must be rejected on no-Turbo Nitro hardware
        with self.assertRaises(ValueError):
            be.set_power_mode("turbo")

    def test_dgpu_rtd3_suspended_vs_active(self) -> None:
        _create_dmi(self.sys, "Predator PHN16-71")
        wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        hwmon = self.sys / "class/hwmon/hwmon4"
        drm = self.sys / "class/drm/card0/device/power"
        wmi.mkdir(parents=True)
        hwmon.mkdir(parents=True)
        drm.mkdir(parents=True)
        (wmi / "power_mode").write_text("balanced\n")
        (hwmon / "name").write_text("predator_sense\n")
        (hwmon / "temp1_input").write_text("50000\n")
        (hwmon / "temp2_input").write_text("0\n")

        (self.sys / "class/drm/card0/device/vendor").write_text("0x10de\n")
        (self.sys / "class/drm/card0/device/device").write_text("0x28e1\n")
        (self.sys / "class/drm/card0/device/subsystem_vendor").write_text("0x1025\n")
        (self.sys / "class/drm/card0/device/subsystem_device").write_text("0x170f\n")
        (drm / "runtime_status").write_text("suspended\n")

        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev))
        st_susp = be.get_status()
        self.assertEqual(st_susp.dgpu_status, "suspended")
        self.assertIsNone(st_susp.gpu_temp_c)

        # Verify OC table matched exact subsystem 1025:170f
        rep = be.analyze_hardware()
        self.assertEqual(rep["gpus"][0]["oc_offsets_mhz"]["Turbo"], [100, 200])

        # Now wake GPU up -> active & 53C
        (drm / "runtime_status").write_text("active\n")
        (hwmon / "temp2_input").write_text("53000\n")
        st_act = be.get_status()
        self.assertEqual(st_act.dgpu_status, "active")
        self.assertEqual(st_act.gpu_temp_c, 53)

    def test_unbound_driver_fallback_and_unknown_dynamic_probing(self) -> None:
        # Unknown model + predator_sense NOT loaded -> must NOT fake driver_loaded=True
        _create_dmi(self.sys, "Predator FutureModel-X99")
        pp = self.sys / "class/platform-profile/platform-profile-0"
        pp.mkdir(parents=True)
        (pp / "choices").write_text("low-power quiet balanced balanced-performance performance\n")
        (pp / "profile").write_text("balanced\n")

        bat = self.sys / "class/power_supply/BAT1"
        bat.mkdir(parents=True)
        (bat / "type").write_text("Battery\n")
        (bat / "capacity").write_text("82\n")
        (bat / "status").write_text("Not charging\n")
        (bat / "charge_control_end_threshold").write_text("80\n")

        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev))
        rep = be.analyze_hardware()
        self.assertTrue(rep["identity"]["dynamic_probed"])
        self.assertFalse(rep["driver"]["predator_sense_loaded"])
        self.assertEqual(rep["thermal"]["available_power_modes"], ["low-power", "quiet", "balanced", "balanced-performance", "performance"])

        st = be.get_status()
        self.assertFalse(st.driver_loaded)
        self.assertEqual(st.platform_profile, "balanced")
        self.assertEqual(st.battery["charge_control_end_threshold"], 80)

        # Fallback power mode writes platform_profile when predator_sense isn't loaded
        be.set_power_mode("turbo")
        self.assertEqual((pp / "profile").read_text().strip(), "performance")

        # Battery limit fallback writes charge_control_end_threshold
        be.set_setting("battery_charge_limit", 100)
        self.assertEqual((bat / "charge_control_end_threshold").read_text().strip(), "100")

    def test_cli_analyze_and_settings(self) -> None:
        _create_dmi(self.sys, "Predator PH16-72")
        wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        wmi.mkdir(parents=True)
        (wmi / "power_mode").write_text("balanced\n")
        (wmi / "available_power_modes").write_text("eco quiet balanced extreme turbo\n")
        (wmi / "lcd_overdrive").write_text("0\n")
        (wmi / "gpu_mode").write_text("1\n")
        (wmi / "boot_sound_logo").write_text("0\n")
        (wmi / "lightbar_behavior").write_text("1 0x0f\n")
        (wmi / "lightbar_color").write_text("100 0 200 255\n")

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(
                ["analyze", "--direct", "--sysfs-root", str(self.sys), "--dev-root", str(self.dev), "--json"]
            )
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["identity"]["matched_profile"], "Predator PH16-72")
        self.assertTrue(parsed["settings"]["lcd_overdrive"])
        self.assertTrue(parsed["settings"]["boot_sound_logo"])

        rc2 = cli_main(
            ["--direct", "--sysfs-root", str(self.sys), "--dev-root", str(self.dev), "setting", "lcd_overdrive", "on"]
        )
        self.assertEqual(rc2, 0)
        self.assertEqual((wmi / "lcd_overdrive").read_text().strip(), "1")

        rc3 = cli_main(
            ["--direct", "--sysfs-root", str(self.sys), "--dev-root", str(self.dev), "setting", "boot_sound_logo", "2"]
        )
        self.assertEqual(rc3, 0)
        self.assertEqual((wmi / "boot_sound_logo").read_text().strip(), "2")

        rc4 = cli_main(
            ["--direct", "--sysfs-root", str(self.sys), "--dev-root", str(self.dev), "lightbar", "off"]
        )
        self.assertEqual(rc4, 0)
        self.assertEqual((wmi / "lightbar_behavior").read_text().strip(), "off")

    def test_wmi_capabilities_fallback_lightbar_suppression_and_battery_limit(self) -> None:
        _create_dmi(self.sys, "Predator PHN16-71")
        wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        wmi.mkdir(parents=True)
        (wmi / "power_mode").write_text("balanced\n")
        (wmi / "wmi_capabilities").write_text(
            "sysinfo_fan_mask=0x0227\nsupported_profiles_mask=0x73\n"
        )
        # Generic sysfs lightbar nodes present on kernel driver, but PHN16-71 has no lightbar
        (wmi / "lightbar_effect").write_text("0 5 100 1 0 200 255\n")
        (wmi / "lightbar_color").write_text("100 0 200 255\n")
        (wmi / "lightbar_behavior").write_text("0 0x00\n")
        (wmi / "battery_charge_limit").write_text("100\n")

        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev))
        rep = be.analyze_hardware()
        self.assertEqual(rep["fans"]["sysinfo_mask"], 0x0227)
        self.assertEqual(rep["fans"]["supported"], ["cpu", "gpu1"])
        self.assertEqual(
            rep["thermal"]["available_power_modes"],
            ["eco", "quiet", "balanced", "extreme", "turbo"],
        )
        self.assertFalse(rep["lighting"]["ec_lightbar"])
        self.assertEqual(rep["lighting"]["lightbar_type"], 255)

        # WMI battery_charge_limit rejects unsupported intermediate thresholds
        with self.assertRaises(ValueError):
            be.set_setting("battery_charge_limit", 65)
        self.assertEqual((wmi / "battery_charge_limit").read_text().strip(), "100")

        be.set_setting("battery_charge_limit", 80)
        self.assertEqual((wmi / "battery_charge_limit").read_text().strip(), "80")

        # Unknown model with SMBIOS Type 172 record 0x10 0xFF (no lightbar) also suppresses false positive
        _create_dmi(self.sys, "Predator Unknown-99")
        (wmi / "smbios_type172").write_text(
            "ac3c1c000259" + "01ff00" + "10ff00" + "\n"
        )
        rep_unknown = be.analyze_hardware()
        self.assertFalse(rep_unknown["lighting"]["ec_lightbar"])

    def test_serial_and_snid_detection_and_permission_denied(self) -> None:
        _create_dmi(self.sys, "Predator PHN16-71")
        dmi = self.sys / "class/dmi/id"
        serial_file = dmi / "product_serial"
        serial_file.write_text("NHQNHAA001342002033400\n")

        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev))
        rep = be.analyze_hardware()
        self.assertEqual(rep["identity"]["serial_number"], "NHQNHAA001342002033400")
        self.assertEqual(rep["identity"]["snid"], "34200051534")

        st = be.get_status()
        self.assertEqual(st.serial_number, "NHQNHAA001342002033400")
        self.assertEqual(st.snid, "34200051534")
        self.assertEqual(st.to_dict()["serial_number"], "NHQNHAA001342002033400")
        self.assertEqual(st.to_dict()["snid"], "34200051534")

        # Simulate root-only /sys/class/dmi/id/product_serial (chmod 0000 when non-root)
        import os

        if os.geteuid() != 0:
            serial_file.chmod(0o000)
            try:
                rep_perm = be.analyze_hardware()
                self.assertIsNone(rep_perm["identity"]["serial_number"])
                self.assertIsNone(rep_perm["identity"]["snid"])
                st_perm = be.get_status()
                self.assertIsNone(st_perm.serial_number)
                self.assertIsNone(st_perm.snid)
            finally:
                serial_file.chmod(0o644)

    def test_platform_profile_prefers_predator_sense_and_source_metadata(self) -> None:
        _create_dmi(self.sys, "Predator PHN16-71")
        wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        wmi.mkdir(parents=True)
        (wmi / "power_mode").write_text("balanced\n")
        (wmi / "lcd_overdrive").write_text("0\n")
        (wmi / "win_key_lock").write_text("0\n")
        (wmi / "kbd_timeout_30s").write_text("0\n")
        (wmi / "usb_charging").write_text("0\n")
        (wmi / "boot_sound_logo").write_text("0\n")

        pp0 = self.sys / "class/platform-profile/platform-profile-0"
        pp1 = self.sys / "class/platform-profile/platform-profile-1"
        pp0.mkdir(parents=True)
        pp1.mkdir(parents=True)
        (pp0 / "name").write_text("acer-wmi\n")
        (pp0 / "profile").write_text("balanced\n")
        (pp1 / "name").write_text("predator_sense\n")
        (pp1 / "profile").write_text("balanced\n")

        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev))
        self.assertEqual(be.find_platform_profile_dir(), pp1)

        rep = be.analyze_hardware()
        utils = rep["utilities"]
        self.assertEqual(utils["lcd_overdrive"]["source"], "apge_action")
        self.assertEqual(utils["win_key_lock"]["source"], "apge_action")
        self.assertEqual(utils["kbd_timeout_30s"]["source"], "apge_action")
        self.assertEqual(utils["usb_charging"]["source"], "wmi")
        self.assertEqual(utils["boot_sound_logo"]["source"], "wmi")

    def test_settings_normalization_validation_and_cli(self) -> None:
        _create_dmi(self.sys, "Predator PHN16-71")
        wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        wmi.mkdir(parents=True)
        (wmi / "power_mode").write_text("balanced\n")
        (wmi / "wmi_capabilities").write_text("dgpu_mode_cap=0x5\n")
        (wmi / "battery_charge_limit").write_text("100\n")
        (wmi / "gpu_mode").write_text("0\n")
        (wmi / "usb_charging").write_text("0\n")
        (wmi / "lcd_overdrive").write_text("0\n")
        (wmi / "turbo_led").write_text("0\n")

        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev))

        # battery_charge_limit: int 0 -> 100, 1 -> 80, str off/on
        be.set_setting("battery_charge_limit", 1)
        self.assertEqual((wmi / "battery_charge_limit").read_text().strip(), "80")
        be.set_setting("battery_charge_limit", 0)
        self.assertEqual((wmi / "battery_charge_limit").read_text().strip(), "100")
        be.set_setting("battery_charge_limit", "on")
        self.assertEqual((wmi / "battery_charge_limit").read_text().strip(), "80")
        be.set_setting("battery_charge_limit", "off")
        self.assertEqual((wmi / "battery_charge_limit").read_text().strip(), "100")

        # gpu_mode: aliases, range 0..2, dgpu_mode_cap bitmask (0x5 allows 0 and 2, rejects 1)
        be.set_setting("gpu_mode", "discrete")
        self.assertEqual((wmi / "gpu_mode").read_text().strip(), "2")
        be.set_setting("gpu_mode", "optimus")
        self.assertEqual((wmi / "gpu_mode").read_text().strip(), "0")
        for bad_gpu in (1, "mshybrid", "auto", 3, -1, True):
            with self.assertRaises(ValueError):
                be.set_setting("gpu_mode", bad_gpu)

        # strict bool parsing ("0"/"false"/"off" must write "0")
        for truthy in ("1", "true", "on", "ON", True, 1):
            be.set_setting("lcd_overdrive", truthy)
            self.assertEqual((wmi / "lcd_overdrive").read_text().strip(), "1")
        for falsy in ("0", "false", "off", "OFF", False, 0):
            be.set_setting("lcd_overdrive", falsy)
            self.assertEqual((wmi / "lcd_overdrive").read_text().strip(), "0")
        with self.assertRaises(ValueError):
            be.set_setting("lcd_overdrive", "maybe")
        be.set_setting("turbo_led", "off")
        self.assertEqual((wmi / "turbo_led").read_text().strip(), "0")

        # usb_charging format validation + CLI "1 20"
        be.set_setting("usb_charging", "1 20")
        self.assertEqual((wmi / "usb_charging").read_text().strip(), "1 20")
        be.set_setting("usb_charging", "off")
        self.assertEqual((wmi / "usb_charging").read_text().strip(), "0")
        for bad_usb in ("2 20", "1 95", "1 abc", "1 2 3"):
            with self.assertRaises(ValueError):
                be.set_setting("usb_charging", bad_usb)

        rc = cli_main(
            ["--direct", "--sysfs-root", str(self.sys), "--dev-root", str(self.dev), "setting", "usb_charging", "1 20"]
        )
        self.assertEqual(rc, 0)
        self.assertEqual((wmi / "usb_charging").read_text().strip(), "1 20")
        rc_gpu = cli_main(
            ["--direct", "--sysfs-root", str(self.sys), "--dev-root", str(self.dev), "setting", "gpu_mode", "dgpu"]
        )
        self.assertEqual(rc_gpu, 0)
        self.assertEqual((wmi / "gpu_mode").read_text().strip(), "2")

        # power_supply charge_control_end_threshold also normalizes 0->100, 1->80
        (wmi / "battery_charge_limit").unlink()
        bat = self.sys / "class/power_supply/BAT1"
        bat.mkdir(parents=True)
        (bat / "type").write_text("Battery\n")
        (bat / "charge_control_end_threshold").write_text("100\n")
        be.set_setting("battery_charge_limit", 1)
        self.assertEqual((bat / "charge_control_end_threshold").read_text().strip(), "80")
        be.set_setting("battery_charge_limit", 0)
        self.assertEqual((bat / "charge_control_end_threshold").read_text().strip(), "100")

    def test_perkey_hid_ready_checks_writable_and_clear_kwarg(self) -> None:
        import os

        _create_dmi(self.sys, "Predator PH16-72")
        h = self.sys / "class/hidraw/hidraw0/device"
        h.mkdir(parents=True, exist_ok=True)
        (h / "uevent").write_text("HID_ID=0003:000005AF:0000667A\n")
        (h / "report_descriptor").write_bytes(bytes([0x06, 0x02, 0xFF, 0x09, 0x01]))
        dev_node = self.dev / "hidraw0"
        dev_node.write_bytes(b"")
        os.chmod(dev_node, 0o600)

        class _FakeTransport:
            def __init__(self) -> None:
                self.outputs: list[bytes] = []

            def set_feature(self, _path: str, report: bytes) -> int:
                self.outputs.append(report)
                return len(report)

            def get_feature(self, _path: str, _report: bytes) -> bytes:
                return b"\x00" * 8

            def write_output(self, _path: str, report: bytes) -> int:
                self.outputs.append(report)
                return len(report)

        tr = _FakeTransport()
        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev), hid_transport=tr)
        rep_rw = be.analyze_hardware()
        self.assertTrue(rep_rw["lighting"]["perkey_hid_ready"])
        self.assertTrue(rep_rw["lighting"]["perkey_hid_writable"])

        chunks = be.set_perkey_rgb(clear=True)
        self.assertEqual(chunks, 8)
        self.assertTrue(tr.outputs)

        if os.geteuid() != 0:
            os.chmod(dev_node, 0o444)
            try:
                rep_ro = be.analyze_hardware()
                self.assertFalse(rep_ro["lighting"]["perkey_hid_ready"])
                self.assertFalse(rep_ro["lighting"]["perkey_hid_writable"])
            finally:
                os.chmod(dev_node, 0o600)


if __name__ == "__main__":
    unittest.main()

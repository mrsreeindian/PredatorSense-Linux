"""Unit tests for PredatorSense Linux protocol encoding and sysfs backend."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from predatorsense.cli import main as cli_main
from predatorsense.protocol import (
    WMI_GUID,
    PredatorSenseBackend,
    compute_snid,
    encode_effect_payload,
    encode_fan_behavior,
    encode_fan_speed,
    encode_static_zone_u64,
    parse_hex_color,
)


class ProtocolTests(unittest.TestCase):
    def test_encode_effect_payload_matches_ghidra_layout(self) -> None:
        # AcerECKeyboardController.dll::SetMode places byte[8]=0x03, byte[9]=0x01
        payload = encode_effect_payload(
            mode=3, speed=7, brightness=80, direction=1, rgb=(0x12, 0x34, 0x56)
        )
        self.assertEqual(len(payload), 16)
        self.assertEqual(
            list(payload),
            [3, 7, 80, 0x08, 1, 0x12, 0x34, 0x56, 0x03, 0x01, 0, 0, 0, 0, 0, 0],
        )
        breathing = encode_effect_payload(
            mode=1, speed=5, brightness=100, direction=1, rgb=(0xFF, 0x00, 0x80)
        )
        self.assertEqual(
            list(breathing),
            [1, 5, 100, 0x00, 1, 0xFF, 0x00, 0x80, 0x03, 0x01, 0, 0, 0, 0, 0, 0],
        )

    def test_encode_effect_payload_bounds(self) -> None:
        with self.assertRaises(ValueError):
            encode_effect_payload(8, 5, 100, 1, (0, 0, 0))
        with self.assertRaises(ValueError):
            encode_effect_payload(1, 10, 100, 1, (0, 0, 0))
        with self.assertRaises(ValueError):
            encode_effect_payload(1, 5, 101, 1, (0, 0, 0))

    def test_encode_static_zone_u64(self) -> None:
        # Zone 2 (0-based index 1 -> bitmask 0x02), RGB=(0xAA, 0xBB, 0xCC) -> (B<<24)|(G<<16)|(R<<8)|mask
        val = encode_static_zone_u64(1, (0xAA, 0xBB, 0xCC))
        self.assertEqual(val, 0xCCBBAA02)

    def test_encode_fan_behavior_phn16_71(self) -> None:
        # PHN16-71: CPU (bit 0, shift 16) + GPU1 (bit 3, shift 22)
        self.assertEqual(encode_fan_behavior(cpu_mode=1, gpu1_mode=1), 0x00410009)
        self.assertEqual(encode_fan_behavior(cpu_mode=2, gpu1_mode=2), 0x00820009)
        self.assertEqual(encode_fan_behavior(cpu_mode=3, gpu1_mode=3), 0x00C30009)
        self.assertEqual(encode_fan_behavior(cpu_mode=3, gpu1_mode=1), 0x00430009)

    def test_encode_fan_speed(self) -> None:
        self.assertEqual(encode_fan_speed(1, 75), (75 << 8) | 1)
        self.assertEqual(encode_fan_speed(4, 100), (100 << 8) | 4)

    def test_parse_hex_color(self) -> None:
        self.assertEqual(parse_hex_color("#00C8FF"), (0, 200, 255))
        self.assertEqual(parse_hex_color("ff1020"), (255, 16, 32))

    def test_compute_snid(self) -> None:
        # 0x00203 == 515 -> zero-padded to 000515, '4' -> 4, 'A' -> 10
        self.assertEqual(compute_snid("NHQNHAA001342002033400"), "34200051534")
        self.assertEqual(compute_snid("NHQNHAA001342002033A00"), "342000515310")
        self.assertIsNone(compute_snid(None))
        self.assertIsNone(compute_snid("SHORT123"))
        self.assertIsNone(compute_snid("NHQNHAA001342ZZZZZ3400"))
        self.assertIsNone(compute_snid("NHQNHAA001342002033-00"))


class MockSysfsBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.wmi = self.root / "bus/wmi/devices" / f"{WMI_GUID}-8"
        self.hwmon = self.root / "class/hwmon/hwmon9"
        self.wmi.mkdir(parents=True)
        self.hwmon.mkdir(parents=True)

        (self.wmi / "power_mode").write_text("balanced\n")
        (self.wmi / "available_power_modes").write_text("eco quiet balanced extreme turbo\n")
        (self.wmi / "fan_mode").write_text("auto\n")
        (self.wmi / "cpu_fan_mode").write_text("auto\n")
        (self.wmi / "gpu_fan_mode").write_text("auto\n")
        (self.wmi / "cpu_fan_speed").write_text("45\n")
        (self.wmi / "gpu_fan_speed").write_text("50\n")
        (self.wmi / "turbo_led").write_text("0\n")
        (self.wmi / "kbd_rgb_effect").write_text("0 5 100 1 0 200 255\n")
        (self.wmi / "kbd_rgb_zones").write_text("100 0 200 255 0 200 255 0 200 255 0 200 255\n")

        (self.hwmon / "name").write_text("predator_sense\n")
        (self.hwmon / "temp1_input").write_text("54000\n")
        (self.hwmon / "temp2_input").write_text("49000\n")
        (self.hwmon / "temp3_input").write_text("38000\n")
        (self.hwmon / "fan1_input").write_text("2650\n")
        (self.hwmon / "fan2_input").write_text("2400\n")

        self.backend = PredatorSenseBackend(sysfs_root=str(self.root))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_status_and_controls(self) -> None:
        st = self.backend.get_status()
        self.assertTrue(st.driver_loaded)
        self.assertEqual(st.power_mode, "balanced")
        self.assertEqual(st.cpu_temp_c, 54)
        self.assertEqual(st.gpu_temp_c, 49)
        self.assertEqual(st.cpu_fan_rpm, 2650)

        self.backend.set_power_mode("turbo")
        self.assertEqual((self.wmi / "power_mode").read_text().strip(), "turbo")

        self.backend.set_fan_mode("custom", cpu_pct=80, gpu_pct=90)
        self.assertEqual((self.wmi / "cpu_fan_speed").read_text().strip(), "80")
        self.assertEqual((self.wmi / "gpu_fan_speed").read_text().strip(), "90")

        self.backend.set_rgb_effect("wave", speed=6, brightness=90, direction="ltr", rgb=(255, 0, 128))
        self.assertEqual(
            (self.wmi / "kbd_rgb_effect").read_text().strip(),
            "3 6 90 2 255 0 128",
        )

        self.backend.set_rgb_zones([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)], 75)
        self.assertEqual(
            (self.wmi / "kbd_rgb_zones").read_text().strip(),
            "75 255 0 0 0 255 0 0 0 255 255 255 255",
        )

    def test_cli_parser_smoke(self) -> None:
        # Ensure CLI help/parsing works without touching real /sys
        with self.assertRaises(SystemExit) as cm:
            cli_main(["--help"])
        self.assertEqual(cm.exception.code, 0)

    def test_set_lightbar_static_vs_dynamic_with_zones(self) -> None:
        (self.wmi / "lightbar_behavior").write_text("off\n")
        (self.wmi / "lightbar_zones").write_text("0 0 0 0 0 0 0\n")
        (self.wmi / "lightbar_effect").write_text("0 0 0 0 0 0 0\n")

        # Dynamic mode with zones must NOT take lightbar_zones early return; must set behavior=on + effect
        self.backend.set_lightbar(
            "breathing",
            rgb=(10, 20, 30),
            speed=6,
            brightness=80,
            direction="ltr",
            zones=[(255, 0, 0), (0, 0, 255)],
        )
        self.assertEqual((self.wmi / "lightbar_behavior").read_text().strip(), "on")
        self.assertEqual((self.wmi / "lightbar_zones").read_text().strip(), "0 0 0 0 0 0 0")
        self.assertEqual((self.wmi / "lightbar_effect").read_text().strip(), "1 6 80 2 255 0 0")

        # Static mode with zones writes behavior=on + lightbar_zones
        (self.wmi / "lightbar_behavior").write_text("off\n")
        self.backend.set_lightbar(
            "static",
            brightness=75,
            zones=[(255, 0, 0), (0, 255, 0)],
        )
        self.assertEqual((self.wmi / "lightbar_behavior").read_text().strip(), "on")
        self.assertEqual((self.wmi / "lightbar_zones").read_text().strip(), "75 255 0 0 0 255 0")

    def test_set_fan_mode_rejects_speeds_when_not_custom(self) -> None:
        with self.assertRaises(ValueError):
            self.backend.set_fan_mode("auto", speeds={"cpu": 60})
        self.assertEqual((self.wmi / "cpu_fan_speed").read_text().strip(), "45")
        self.backend.set_fan_mode("custom", speeds={"cpu": 70})
        self.assertEqual((self.wmi / "cpu_fan_speed").read_text().strip(), "70")

    def test_load_presets_non_dict_json_returns_empty_dict(self) -> None:
        from unittest.mock import patch

        preset_file = self.root / "presets.json"
        preset_file.write_text('["not", "a", "dict"]\n')
        with patch.object(PredatorSenseBackend, "presets_path", return_value=preset_file):
            self.assertEqual(PredatorSenseBackend.load_presets(), {})
        preset_file.write_text('{"ok": {"mode": "static"}}\n')
        with patch.object(PredatorSenseBackend, "presets_path", return_value=preset_file):
            self.assertEqual(PredatorSenseBackend.load_presets(), {"ok": {"mode": "static"}})

    def test_kernel_kbd_timeout_and_protocol_md_shift(self) -> None:
        repo = Path(__file__).resolve().parent.parent
        c_src = (repo / "kernel/predator_sense.c").read_text(encoding="utf-8")
        self.assertIn("data->kbd_timeout_30s = ((out >> 40) & 0xFF) != 0;", c_src)
        proto_md = (repo / "PROTOCOL.md").read_text(encoding="utf-8")
        self.assertIn("`0x000`: Fan support bitmask in `(out >> 24) & 0xFFFF`:", proto_md)


if __name__ == "__main__":
    unittest.main()

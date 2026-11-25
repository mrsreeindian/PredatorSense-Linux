"""Tests for Predator / Nitro / Triton model registry and RGBDevice.ini database."""

from __future__ import annotations

import unittest

from predatorsense.models import (
    INI_MODEL_IDS,
    MODEL_REGISTRY,
    USB_RGB_REGISTRY,
    decode_operating_mode_mask,
    decode_sysinfo_fan_mask,
    detect_series_from_name,
    lookup_usb_rgb_device,
    resolve_model_profile,
)


class ModelRegistryTests(unittest.TestCase):
    def test_all_42_ini_models_present(self) -> None:
        self.assertEqual(len(INI_MODEL_IDS), 42)
        for model_id in INI_MODEL_IDS:
            self.assertIn(model_id, MODEL_REGISTRY)

    def test_uwp_2025_2026_models_present(self) -> None:
        for model_id in (
            "Predator PH16-73",
            "Predator PH18-73",
            "Predator PT14-52T",
            "Predator PHN16-I71",
            "Nitro AN16-74",
            "Nitro ANV16S-71",
        ):
            prof = resolve_model_profile(model_id)
            self.assertIsNotNone(prof, f"Missing model {model_id}")

    def test_aliases_and_unknown_models(self) -> None:
        prof = resolve_model_profile("Predator PHN16_I71")
        self.assertIsNotNone(prof)
        assert prof is not None
        self.assertEqual(prof.model_id, "Predator PHN16-I71")

        # Unknown laptop must return None (never hardcode PHN16-71!)
        self.assertIsNone(resolve_model_profile("Predator PH99-99"))
        self.assertIsNone(resolve_model_profile("Generic Linux Laptop"))
        self.assertIsNone(resolve_model_profile(None))

    def test_series_detection(self) -> None:
        self.assertEqual(detect_series_from_name("Predator PHN16-71"), "predator")
        self.assertEqual(detect_series_from_name("Predator PTX17-71"), "triton")
        self.assertEqual(detect_series_from_name("Predator PTN16-51"), "triton")
        self.assertEqual(detect_series_from_name("Nitro ANV15-51"), "nitro")
        self.assertEqual(detect_series_from_name("Nitro AN515-58"), "nitro")
        self.assertEqual(detect_series_from_name("ThinkPad X1"), "unknown")

    def test_usb_rgb_registry_counts(self) -> None:
        # RGBDevice.ini: 3 (04F2) + 40 (05AF) + 8 (0D62) = 51 USB HID devices
        self.assertEqual(len(USB_RGB_REGISTRY), 51)
        self.assertEqual(sum(1 for (v, _) in USB_RGB_REGISTRY if v == 0x04F2), 3)
        self.assertEqual(sum(1 for (v, _) in USB_RGB_REGISTRY if v == 0x05AF), 40)
        self.assertEqual(sum(1 for (v, _) in USB_RGB_REGISTRY if v == 0x0D62), 8)

        self.assertEqual(lookup_usb_rgb_device(0x04F2, 0x0119).usage_page, 0xFF02)  # type: ignore[union-attr]
        self.assertEqual(lookup_usb_rgb_device(0x05AF, 0x667A).driver, "usb_05af")  # type: ignore[union-attr]
        self.assertEqual(lookup_usb_rgb_device(0x0D62, 0xBA51).usage_page, 0xFF01)  # type: ignore[union-attr]
        self.assertIsNone(lookup_usb_rgb_device(0x1234, 0x5678))

    def test_triton_ptx17_multi_fan_and_nitro_no_turbo(self) -> None:
        ptx = resolve_model_profile("Predator PTX17-71")
        assert ptx is not None
        self.assertEqual(ptx.series, "triton")
        self.assertEqual(ptx.fans.supported_fans(), ["cpu", "gpu1", "gpu2"])

        anv = resolve_model_profile("Nitro ANV15-51")
        assert anv is not None
        self.assertFalse(anv.has_turbo)
        self.assertEqual(anv.scheme_modes(), ["quiet", "balanced", "extreme"])

    def test_sysinfo_and_operating_mode_masks(self) -> None:
        # 0x22 = BIT(1) CPU + BIT(5) GPU1
        self.assertEqual(decode_sysinfo_fan_mask(0x0022).supported_fans(), ["cpu", "gpu1"])
        # 0x122 = BIT(1) CPU + BIT(5) GPU1 + BIT(8) GPU2
        self.assertEqual(decode_sysinfo_fan_mask(0x0122).supported_fans(), ["cpu", "gpu1", "gpu2"])
        # All 5 fans: 0x01AA = BIT(1)|BIT(3)|BIT(5)|BIT(7)|BIT(8)
        self.assertEqual(decode_sysinfo_fan_mask(0x01AA).supported_fans(), ["cpu", "sys1", "sys2", "gpu1", "gpu2"])

        self.assertEqual(
            decode_operating_mode_mask((1 << 0) | (1 << 1) | (1 << 4) | (1 << 5) | (1 << 6)),
            ["eco", "quiet", "balanced", "extreme", "turbo"],
        )


if __name__ == "__main__":
    unittest.main()

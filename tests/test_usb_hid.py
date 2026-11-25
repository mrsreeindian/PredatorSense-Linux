"""Tests for pure-stdlib USB HID controllers (04F2, 05AF, 0D62, KeyboardHID, EcHID)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import List, Tuple

from predatorsense.usb_hid import (
    AcerUsbController,
    DarfonUsbController,
    EcHidController,
    KeyboardHidMiscController,
    SunrexUsbKeyboard,
    build_feature_report_8b,
    build_feature_report_9b,
    discover_hidraw_devices,
    hid_checksum,
    hidiocgfeature,
    hidiocsfeature,
    parse_usage_pages_from_descriptor,
)


class RecordingHidTransport:
    def __init__(self, get_reply: bytes = b"\x00" * 64) -> None:
        self.features_set: List[Tuple[str, bytes]] = []
        self.features_get: List[Tuple[str, bytes]] = []
        self.outputs: List[Tuple[str, bytes]] = []
        self.get_reply = get_reply

    def set_feature(self, device_path: str, report: bytes) -> int:
        self.features_set.append((device_path, report))
        return len(report)

    def get_feature(self, device_path: str, report: bytes) -> bytes:
        self.features_get.append((device_path, report))
        return self.get_reply[: len(report)]

    def write_output(self, device_path: str, report: bytes) -> int:
        self.outputs.append((device_path, report))
        return len(report)


class UsbHidProtocolTests(unittest.TestCase):
    def test_checksum_and_ioctl_numbers(self) -> None:
        # Matches verified examples in docs/DEVICES_AND_PROTOCOLS.md
        self.assertEqual(hid_checksum([0x08, 0x01, 0, 0, 0, 0, 0]), 0xF6)
        self.assertEqual(hid_checksum([0xB1, 0, 0, 0, 0, 0, 0]), 0x4E)
        self.assertEqual(hid_checksum([0x08, 0x02, 0, 0, 0, 0, 0]), 0xF5)
        self.assertEqual(hid_checksum([0x14, 0, 0, 0, 0, 0, 0]), 0xEB)
        self.assertEqual(
            list(build_feature_report_9b([0x12, 0, 0, 0x08, 0, 0, 0])),
            [0x00, 0x12, 0x00, 0x00, 0x08, 0x00, 0x00, 0x00, 0xE5],
        )
        self.assertEqual(
            list(build_feature_report_8b([0xB0, 0, 0, 0, 0, 0, 0])),
            [0xB0, 0, 0, 0, 0, 0, 0, 0x4F],
        )
        # Linux ioctl dir=3 ('RW'), type='H' (0x48), nr=0x06/0x07, size=9
        self.assertNotEqual(hidiocsfeature(9), hidiocgfeature(9))

    def test_acer_usb_04f2(self) -> None:
        tr = RecordingHidTransport()
        ctrl = AcerUsbController("/dev/hidraw2", transport=tr)
        ctrl.set_off(role="global")
        self.assertEqual(
            list(tr.features_set[0][1]),
            [0x00, 0x08, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0xF6],
        )

        tr.features_set.clear()
        ctrl.set_effect(mode=0x03, rgb=(10, 20, 30), speed=6, brightness=80, direction=1, role="keyboard")
        self.assertEqual(len(tr.features_set), 4)
        self.assertEqual(tr.features_set[2][1][1:7], bytes([0x14, 0x00, 0x00, 10, 20, 30]))
        self.assertEqual(tr.features_set[3][1][1:8], bytes([0x08, 0x02, 0x03, 4, 80, 0x01, 2]))

        tr.features_set.clear()
        ctrl.set_effect(mode=0x22, rgb=(255, 0, 0), role="keyboard")
        self.assertEqual(tr.features_set[-1][1][1:8], bytes([0x08, 0x03, 0x22, 0x05, 0x32, 0x02, 0x01]))

    def test_sunrex_05af_effect_and_perkey_65b_writes(self) -> None:
        tr = RecordingHidTransport()
        ctrl = SunrexUsbKeyboard("/dev/hidraw3", transport=tr)
        ctrl.set_effect(mode=0x49, rgb=(255, 128, 0), speed=7, brightness=90, direction=2)
        # 0x49 remaps to 0x4C, is_perkey_4x=1
        self.assertEqual(tr.features_set[2][1][3], 0x4C)
        self.assertEqual(tr.features_set[3][1][3], 1)

        tr.features_set.clear()
        tr.outputs.clear()
        matrix = bytes(range(256)) + bytes(range(256))
        chunks = ctrl.send_perkey_frame(matrix, layout="matrix")
        self.assertEqual(chunks, 8)
        self.assertEqual(list(tr.features_set[0][1]), [0x00, 0x12, 0x00, 0x00, 0x08, 0x00, 0x00, 0x00, 0xE5])
        self.assertEqual(len(tr.outputs), 8)
        self.assertTrue(all(len(pkt) == 65 and pkt[0] == 0x00 for _, pkt in tr.outputs))

        tr.features_set.clear()
        tr.outputs.clear()
        chunks_o = ctrl.send_perkey_frame(b"\xFF\x00\x00" * 10, layout="O")
        self.assertEqual(chunks_o, 1)
        self.assertEqual(list(tr.features_set[0][1]), [0x00, 0x13, 0x00, 0x00, 0x08, 0x00, 0x00, 0x00, 0xE4])
        self.assertEqual(len(tr.outputs[0][1]), 65)

    def test_darfon_0d62_with_sleep_and_per_led(self) -> None:
        tr = RecordingHidTransport()
        sleeps: List[float] = []
        ctrl = DarfonUsbController("/dev/hidraw4", transport=tr, sleep_fn=sleeps.append)
        ctrl.set_effect(mode=0x04, rgb=(1, 2, 3), speed=4, brightness=75, direction=0)
        # 0x04 remaps to 0x03; speed=4 -> 11 - 2*4 = 3; 15ms sleep between feature packets
        self.assertEqual(sleeps, [0.015])
        self.assertEqual(tr.features_set[1][1][3:5], bytes([0x03, 3]))

        ctrl.set_effect(mode=0xFF, rgb=(200, 100, 50))
        self.assertEqual(tr.outputs[0][1], bytes([0x00, 200, 100, 50, 0, 200, 100, 50, 0]))

    def test_keyboard_hid_misc_and_ec_hid(self) -> None:
        tr = RecordingHidTransport(get_reply=bytes([0xB0, 0x00, 0x01, 0, 0, 0, 0, 0x00]))
        misc = KeyboardHidMiscController("/dev/hidraw3", transport=tr, sleep_fn=lambda _: None)
        misc.set_backlight_30s(True)
        self.assertEqual(list(tr.features_set[0][1]), [0x30, 0x01, 0x01, 0, 0, 0, 0, 0xCD])
        self.assertTrue(misc.get_backlight_30s())

        tr.features_set.clear()
        misc.set_win_key_lock(True)
        self.assertEqual(list(tr.features_set[0][1]), [0x03, 0x00, 0, 0, 0, 0, 0, 0xFC])

        ec = EcHidController("/dev/hidraw5", transport=tr)
        ec.query(cmd=3, subcmd=0)
        self.assertEqual(len(tr.features_set[-1][1]), 64)
        self.assertEqual(tr.features_set[-1][1][1:5], bytes([0xA0, 0x08, 0x00, 0x03]))

    def test_hidraw_discovery_filters_usage_page_and_checks_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sysfs = root / "sys"
            dev = root / "dev"
            dev.mkdir()

            # hidraw0: Sunrex 05AF:667A boot keyboard interface (UsagePage 0x0001) -> skipped
            h0 = sysfs / "class/hidraw/hidraw0/device"
            h0.mkdir(parents=True)
            (h0 / "uevent").write_text("HID_ID=0003:000005AF:0000667A\n")
            (h0 / "report_descriptor").write_bytes(bytes([0x05, 0x01, 0x09, 0x06]))  # UsagePage 0x01
            (dev / "hidraw0").write_bytes(b"")

            # hidraw1: Sunrex 05AF:667A vendor RGB interface (UsagePage 0xFF02) -> matched
            h1 = sysfs / "class/hidraw/hidraw1/device"
            h1.mkdir(parents=True)
            (h1 / "uevent").write_text("HID_ID=0003:000005AF:0000667A\n")
            # Long/2-byte UsagePage 0xFF02 = tag 0x06, 0x02, 0xFF
            (h1 / "report_descriptor").write_bytes(bytes([0x06, 0x02, 0xFF, 0x09, 0x01]))
            (dev / "hidraw1").write_bytes(b"")
            os.chmod(dev / "hidraw1", 0o600)

            self.assertEqual(parse_usage_pages_from_descriptor(bytes([0x06, 0x02, 0xFF])), [0xFF02])
            found = discover_hidraw_devices(sysfs_root=str(sysfs), dev_root=str(dev))
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].hidraw_name, "hidraw1")
            self.assertEqual(found[0].driver, "usb_05af")
            self.assertEqual(found[0].usage_page, 0xFF02)
            self.assertTrue(found[0].writable)


if __name__ == "__main__":
    unittest.main()

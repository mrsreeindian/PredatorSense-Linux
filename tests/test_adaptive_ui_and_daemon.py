"""Tests for adaptive machine capabilities, Per-Key RGB, daemon access control, CLI, and headless GUI."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import List, Tuple
from unittest.mock import patch

from predatorsense.cli import main as cli_main
from predatorsense.client import BackendClient
from predatorsense.daemon import (
    DaemonDispatcher,
    PolkitAuthCache,
    _is_socket_peer_authorized,
    handle_socket_line,
)
from predatorsense.models import parse_smbios_type172
from predatorsense.protocol import WMI_GUID, PredatorSenseBackend
from predatorsense.usb_hid import (
    PERKEY_MATRIX_BYTES,
    SunrexUsbKeyboard,
    map_4zone_to_grid,
    map_4zone_to_n,
    map_auxiliary_colors,
)


def _create_dmi(sys_root: Path, product: str, vendor: str = "Acer") -> None:
    dmi = sys_root / "class/dmi/id"
    dmi.mkdir(parents=True, exist_ok=True)
    (dmi / "sys_vendor").write_text(vendor + "\n")
    (dmi / "product_name").write_text(product + "\n")
    (dmi / "board_name").write_text("TestBoard\n")
    (dmi / "bios_version").write_text("V1.00\n")


def _create_sunrex_hidraw(sys_root: Path, dev_root: Path, idx: int = 0) -> Path:
    h = sys_root / f"class/hidraw/hidraw{idx}/device"
    h.mkdir(parents=True, exist_ok=True)
    (h / "uevent").write_text("HID_ID=0003:000005AF:0000667A\n")
    (h / "report_descriptor").write_bytes(bytes([0x06, 0x02, 0xFF, 0x09, 0x01]))
    dev_node = dev_root / f"hidraw{idx}"
    dev_node.write_bytes(b"")
    os.chmod(dev_node, 0o600)
    return dev_node


class _RecordingTransport:
    def __init__(self, get_reply: bytes = b"\x00" * 64) -> None:
        self.features_set: List[Tuple[str, bytes]] = []
        self.outputs: List[Tuple[str, bytes]] = []
        self.get_reply = get_reply

    def set_feature(self, device_path: str, report: bytes) -> int:
        self.features_set.append((device_path, report))
        return len(report)

    def get_feature(self, _device_path: str, report: bytes) -> bytes:
        return self.get_reply[: len(report)]

    def write_output(self, device_path: str, report: bytes) -> int:
        self.outputs.append((device_path, report))
        return len(report)


class AdaptiveCapabilitiesAndAccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sys = self.root / "sys"
        self.dev = self.root / "dev"
        self.sys.mkdir()
        self.dev.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_polkit_cache_and_socket_peer_authorization(self) -> None:
        cache = PolkitAuthCache(ttl_s=15.0)
        self.assertFalse(cache.is_authorized(":1.10", "org.predatorsense.Daemon.control", now=100.0))
        cache.record(":1.10", "org.predatorsense.Daemon.control", now=100.0)
        self.assertTrue(cache.is_authorized(":1.10", "org.predatorsense.Daemon.control", now=114.9))
        self.assertFalse(cache.is_authorized(":1.10", "org.predatorsense.Daemon.control", now=115.0))

        cache.record(":1.10", "org.predatorsense.Daemon.control", now=200.0)
        cache.record(":1.10", "org.predatorsense.Daemon.settings", now=200.0)
        cache.invalidate_sender(":1.10")
        self.assertFalse(cache.is_authorized(":1.10", "org.predatorsense.Daemon.control", now=201.0))
        self.assertFalse(cache.is_authorized(":1.10", "org.predatorsense.Daemon.settings", now=201.0))

        # Socket peer auth: nobody (65534) allowed for .read, denied for .control when daemon_euid==0
        self.assertTrue(_is_socket_peer_authorized((123, 65534, 65534), "org.predatorsense.Daemon.read", 0, None))
        self.assertFalse(_is_socket_peer_authorized((123, 65534, 65534), "org.predatorsense.Daemon.control", 0, None))
        self.assertTrue(_is_socket_peer_authorized((123, 0, 0), "org.predatorsense.Daemon.control", 0, None))

        _create_dmi(self.sys, "Predator PHN16-71")
        disp = DaemonDispatcher(PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev)))
        denied = json.loads(
            handle_socket_line(
                disp,
                b'{"id":1,"method":"SetPowerMode","params":{"mode":"turbo"}}',
                peer_cred=(999, 65534, 65534),
                socket_mode=None,
                daemon_euid=0,
            ).decode("utf-8")
        )
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"]["code"], "PermissionError")

        ok_read = json.loads(
            handle_socket_line(
                disp,
                b'{"id":2,"method":"Ping","params":{}}',
                peer_cred=(999, 65534, 65534),
                socket_mode=None,
                daemon_euid=0,
            ).decode("utf-8")
        )
        self.assertTrue(ok_read["ok"])

    def test_smbios_172_mapping_and_perkey_usb_helpers(self) -> None:
        raw_hex = "ac3c1c00025901ff0008040010ff00"
        dec = parse_smbios_type172(raw_hex)
        self.assertEqual(dec["keyboard_led_type"], 4)
        self.assertEqual(dec["lightbar_type"], 0xFF)
        self.assertEqual(dec["led_init_len"], 12)
        self.assertEqual(parse_smbios_type172("ac3c1c00025b01ff00")["led_init_len"], 16)

        zones = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)]
        self.assertEqual(len(map_4zone_to_n(zones, 1)), 1)
        self.assertEqual(len(map_4zone_to_n(zones, 3)), 3)
        grid = map_4zone_to_grid(zones, rows=6, cols=21)
        self.assertEqual(len(grid), 126)
        aux = map_auxiliary_colors(zones, led_count=2, is_beat=True, brightness=50)
        self.assertEqual(len(aux), 2)

        tr = _RecordingTransport()
        ctrl = SunrexUsbKeyboard("/dev/hidraw0", transport=tr)
        self.assertEqual(ctrl.set_all_keys_color((10, 20, 30), brightness=100), 8)
        self.assertEqual(len(tr.outputs), 8)
        tr.outputs.clear()
        self.assertEqual(ctrl.clear_perkey(), 8)
        self.assertTrue(all(pkt[1:] == b"\x00" * 64 for _, pkt in tr.outputs))

    def test_daemon_set_perkey_rgb_and_cli_perkey_setting_list(self) -> None:
        _create_dmi(self.sys, "Predator PH16-72")
        _create_sunrex_hidraw(self.sys, self.dev, idx=0)
        wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        wmi.mkdir(parents=True)
        (wmi / "power_mode").write_text("balanced\n")
        (wmi / "available_power_modes").write_text("eco quiet balanced extreme turbo\n")
        (wmi / "kbd_timeout_30s").write_text("0\n")
        (wmi / "lightbar_zones").write_text("100 0 200 255 0 200 255\n")

        tr = _RecordingTransport(get_reply=bytes([0xB0, 0x00, 0x01, 0, 0, 0, 0, 0]))
        be = PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev), hid_transport=tr)
        rep = be.analyze_hardware()
        self.assertEqual(rep["lighting"]["keyboard_mode"], "per_key")
        self.assertTrue(rep["lighting"]["perkey_rgb"])
        self.assertTrue(rep["lighting"]["perkey_hid_ready"])
        self.assertEqual(rep["lighting"]["perkey_matrix_bytes"], PERKEY_MATRIX_BYTES)
        self.assertTrue(rep["lighting"]["has_lightbar"])
        self.assertTrue(rep["utilities"]["kbd_timeout_30s"]["supported"])
        self.assertIn("backlight_30s", rep["utilities"]["kbd_timeout_30s"]["aliases"])

        disp = DaemonDispatcher(be)
        r_fill = disp.dispatch("SetPerkeyRgb", {"fill_rgb": [0, 200, 255], "brightness": 80})
        self.assertEqual(r_fill["chunks"], 8)
        r_clr = disp.dispatch("SetPerkeyRgb", {"clear": True})
        self.assertEqual(r_clr["chunks"], 8)
        with self.assertRaises(ValueError):
            disp.dispatch("SetPerkeyRgb", {})

        # Setting alias backlight_30s updates kbd_timeout_30s
        be.set_setting("backlight_30s", True)
        self.assertEqual((wmi / "kbd_timeout_30s").read_text().strip(), "1")

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--direct", "--sysfs-root", str(self.sys), "--dev-root", str(self.dev), "setting", "--list"])
        self.assertEqual(rc, 0)
        self.assertIn("kbd_timeout_30s", buf.getvalue())

    def test_client_does_not_swallow_daemon_permission_error(self) -> None:
        _create_dmi(self.sys, "Predator PHN16-71")
        sock_file = self.root / "fake.sock"
        sock_file.write_text("")
        os.chmod(sock_file, 0o600)
        client = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), socket_path=str(sock_file))
        client._dbus_available = lambda: False  # type: ignore[method-assign]
        with patch.object(client, "_call_socket", side_effect=PermissionError("Peer denied")):
            with self.assertRaises(PermissionError):
                client.set_power_mode("turbo")


@unittest.skipUnless(importlib.util.find_spec("PySide6") is not None, "PySide6 not installed in this Python env")
class HeadlessGuiAdaptiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sys = self.root / "sys"
        self.dev = self.root / "dev"
        self.sys.mkdir()
        self.dev.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_gui_adapts_perkey_lightbar_vs_4zone_vs_mono_nitro(self) -> None:
        from predatorsense.gui import PredatorSenseWindow

        # 1. Per-Key + Lightbar + GPU MUX + Boot Sound (PH16-72)
        s1 = self.root / "s1"
        d1 = self.root / "d1"
        d1.mkdir()
        _create_dmi(s1, "Predator PH16-72")
        _create_sunrex_hidraw(s1, d1, idx=0)
        w1 = s1 / "bus/wmi/devices" / f"{WMI_GUID}-8"
        w1.mkdir(parents=True)
        (w1 / "power_mode").write_text("balanced\n")
        (w1 / "available_power_modes").write_text("eco quiet balanced extreme turbo\n")
        (w1 / "lightbar_zones").write_text("100 0 200 255 0 200 255\n")
        (w1 / "boot_sound_logo").write_text("1\n")
        (w1 / "gpu_mode").write_text("1\n")
        (w1 / "lcd_overdrive").write_text("0\n")

        c1 = BackendClient(sysfs_root=str(s1), dev_root=str(d1), prefer_daemon=False)
        win1 = PredatorSenseWindow(backend=c1, sysfs_root=str(s1), auto_start=False)
        win1.refresh_status()
        lt1 = win1.lighting_page.lighting_tabs
        self.assertTrue(lt1.isTabVisible(win1.lighting_page._perkey_tab_idx))
        self.assertTrue(lt1.isTabVisible(win1.lighting_page._lightbar_tab_idx))
        self.assertTrue(win1.lighting_page.zones_widget.isHidden())
        self.assertFalse(win1.settings_page.gpu_card.isHidden())
        self.assertFalse(win1.settings_page._enum_rows["boot_sound_logo"].isHidden())
        win1.close()

        # 2. 4-Zone without lightbar (PHN16-71)
        s2 = self.root / "s2"
        d2 = self.root / "d2"
        d2.mkdir()
        _create_dmi(s2, "Predator PHN16-71")
        w2 = s2 / "bus/wmi/devices" / f"{WMI_GUID}-8"
        w2.mkdir(parents=True)
        (w2 / "power_mode").write_text("balanced\n")
        (w2 / "available_power_modes").write_text("eco quiet balanced extreme turbo\n")
        (w2 / "kbd_rgb_effect").write_text("0 5 100 1 0 200 255\n")
        (w2 / "kbd_rgb_zones").write_text("100 0 200 255 0 200 255 0 200 255 0 200 255\n")
        (w2 / "lightbar_effect").write_text("0 5 100 1 0 200 255\n")
        led2 = s2 / "class/leds/predator::kbd_backlight"
        led2.mkdir(parents=True)
        (led2 / "brightness").write_text("100\n")
        (led2 / "max_brightness").write_text("100\n")

        c2 = BackendClient(sysfs_root=str(s2), dev_root=str(d2), prefer_daemon=False)
        win2 = PredatorSenseWindow(backend=c2, sysfs_root=str(s2), auto_start=False)
        win2.refresh_status()
        lt2 = win2.lighting_page.lighting_tabs
        self.assertFalse(lt2.isTabVisible(win2.lighting_page._perkey_tab_idx))
        self.assertFalse(lt2.isTabVisible(win2.lighting_page._lightbar_tab_idx))
        self.assertFalse(win2.lighting_page.preview_card.isHidden())
        self.assertFalse(win2.lighting_page.zone_mode_bar.isHidden())
        self.assertTrue(win2.lighting_page.kbd_led_card.isHidden())
        # All 4 zones start identical -> clean Whole Keyboard mode; switching to By Zone shows zone pills
        self.assertTrue(win2.lighting_page.zones_widget.isHidden())
        win2.lighting_page.btn_mode_byzone.click()
        self.assertFalse(win2.lighting_page.zones_widget.isHidden())
        self.assertEqual(win2.lighting_page.zone_colors[0], (0, 200, 255))
        win2.close()

        # 3. Nitro ANV15-51 mono backlight without Turbo or WMI RGB
        s3 = self.root / "s3"
        d3 = self.root / "d3"
        d3.mkdir()
        _create_dmi(s3, "Nitro ANV15-51")
        w3 = s3 / "bus/wmi/devices" / f"{WMI_GUID}-8"
        w3.mkdir(parents=True)
        (w3 / "power_mode").write_text("balanced\n")
        (w3 / "available_power_modes").write_text("quiet balanced extreme\n")
        led3 = s3 / "class/leds/acer::kbd_backlight"
        led3.mkdir(parents=True)
        (led3 / "brightness").write_text("50\n")
        (led3 / "max_brightness").write_text("100\n")

        c3 = BackendClient(sysfs_root=str(s3), dev_root=str(d3), prefer_daemon=False)
        win3 = PredatorSenseWindow(backend=c3, sysfs_root=str(s3), auto_start=False)
        win3.refresh_status()
        lt3 = win3.lighting_page.lighting_tabs
        self.assertFalse(lt3.isTabVisible(win3.lighting_page._perkey_tab_idx))
        self.assertFalse(lt3.isTabVisible(win3.lighting_page._lightbar_tab_idx))
        self.assertFalse(win3.lighting_page.kbd_led_card.isHidden())
        self.assertTrue(win3.lighting_page.rgb_card.isHidden())
        self.assertFalse("turbo" in win3.perf_page._power_buttons and not win3.perf_page._power_buttons["turbo"].isHidden())
        win3.close()

    def test_diagnostics_serial_snid_and_animated_widgets(self) -> None:
        from predatorsense.gui import AnimatedTelemetryBar, AnimatedToggle, GuiSnapshot, PredatorSenseWindow, _detect_init_system

        init_name, _, human_cmd = _detect_init_system()
        self.assertIsInstance(init_name, str)
        self.assertTrue(bool(human_cmd))

        tog = AnimatedToggle()
        self.assertFalse(tog.isChecked())
        tog.setChecked(True)
        self.assertTrue(tog.isChecked())

        bar = AnimatedTelemetryBar()
        bar.set_value(0.65, "#10B981")

        _create_dmi(self.sys, "Predator PH16-72")
        c = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), prefer_daemon=False)
        win = PredatorSenseWindow(backend=c, sysfs_root=str(self.sys), auto_start=False)
        snap = GuiSnapshot(
            sys_vendor="Acer",
            product_name="Predator PH16-72",
            serial_number="NHQNXAA001415002033400",
            snid="41500051534",
            driver_loaded=True,
            writable=True,
            diagnostics={
                "Vendor / Model": "Acer Predator PH16-72",
                "Serial Number": "NHQNXAA001415002033400",
                "SNID": "41500051534",
                "Sysfs Permissions": "wmi=True pwm=False leds=False hidraw=True",
            },
        )
        win.diag_page.update_state(snap)
        self.assertEqual(win.diag_page.lbl_serial_val.text(), "NHQNXAA001415002033400")
        self.assertEqual(win.diag_page.lbl_snid_val.text(), "41500051534")
        self.assertTrue(win.diag_page.btn_copy_serial.isEnabled())
        self.assertTrue(win.diag_page.btn_copy_snid.isEnabled())
        self.assertIn("NHQNXAA001415002033400", win.diag_page.txt_raw_report.toPlainText())
        win.close()

    def test_predatorsense_restyle_and_ui_customizability(self) -> None:
        from predatorsense.gui import (
            ChamferedModeButton,
            ChamferedTabButton,
            HexPillButton,
            PredatorSenseWindow,
            RadialArcGauge,
            load_ui_prefs,
        )

        prefs_file = self.root / "ui_prefs.json"
        with patch.dict(os.environ, {"PREDATORSENSE_UI_PREFS": str(prefs_file)}):
            _create_dmi(self.sys, "Predator PH16-72")
            c = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), prefer_daemon=False)
            win = PredatorSenseWindow(backend=c, sysfs_root=str(self.sys), auto_start=False)

            # Topbar & PredatorSense 5.x custom widgets
            self.assertIsInstance(win.nav_buttons[0][0], ChamferedTabButton)
            self.assertIsInstance(win.overview_page.tile_cpu.gauge, RadialArcGauge)
            self.assertIsInstance(win.perf_page.fan_buttons["auto"], HexPillButton)
            self.assertTrue(any(isinstance(b, ChamferedModeButton) for b in win.overview_page._power_buttons.values()))

            # Card reordering persisted to ui_prefs.json
            win.overview_page.btn_customize_layout.setChecked(True)
            self.assertFalse(win.overview_page.btn_reset_layout.isHidden())
            win.overview_page.telem_card.btn_move_down.click()
            saved = load_ui_prefs()
            self.assertEqual(saved["card_orders"]["overview"][0], "power")
            win.overview_page.btn_reset_layout.click()
            self.assertNotIn("overview", load_ui_prefs()["card_orders"])

            # Appearance customization persisted
            win.settings_page._set_accent_pref("#1EFF96")
            self.assertEqual(load_ui_prefs()["accent_color"], "#1EFF96")
            self.assertEqual(win._effective_accent(), "#1EFF96")
            win.settings_page._reset_appearance()
            self.assertIsNone(load_ui_prefs()["accent_color"])
            win._force_quit = True
            win.close()

    def test_system_tray_minimize_on_close_and_login_autostart(self) -> None:
        from unittest.mock import MagicMock
        from PySide6.QtGui import QCloseEvent
        from predatorsense.gui import (
            PredatorSenseWindow,
            is_login_autostart_enabled,
            load_ui_prefs,
            user_autostart_desktop_path,
        )

        prefs_file = self.root / "ui_prefs.json"
        xdg_cfg = self.root / "xdg_config"
        with patch.dict(
            os.environ,
            {
                "PREDATORSENSE_UI_PREFS": str(prefs_file),
                "XDG_CONFIG_HOME": str(xdg_cfg),
            },
        ):
            _create_dmi(self.sys, "Predator PH16-72")
            c = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), prefer_daemon=False)
            win = PredatorSenseWindow(backend=c, sysfs_root=str(self.sys), auto_start=False)

            # Default minimize_to_tray is True
            self.assertTrue(load_ui_prefs()["minimize_to_tray"])
            self.assertTrue(win.settings_page.chk_minimize_tray.isChecked())

            # Simulate available visible tray -> closeEvent hides instead of closing
            mock_tray = MagicMock()
            mock_tray.isVisible.return_value = True
            win.tray_icon = mock_tray
            win.show()
            ev = QCloseEvent()
            win.closeEvent(ev)
            self.assertFalse(ev.isAccepted())
            self.assertTrue(win.isHidden())

            # Toggle minimize_to_tray off -> persisted and closeEvent accepts
            win.settings_page.chk_minimize_tray.setChecked(False)
            self.assertFalse(load_ui_prefs()["minimize_to_tray"])
            ev2 = QCloseEvent()
            win.closeEvent(ev2)
            self.assertTrue(ev2.isAccepted())

            # Login autostart toggle writes XDG autostart .desktop (ensure clean start even if /etc/xdg/autostart exists)
            win.settings_page.chk_login_autostart.setChecked(False)
            win.settings_page.chk_login_autostart.setChecked(True)
            desktop_path = user_autostart_desktop_path()
            self.assertTrue(desktop_path.is_file())
            txt_on = desktop_path.read_text(encoding="utf-8")
            self.assertIn("Exec=predatorsense-gui --minimized", txt_on)
            self.assertIn("Hidden=false", txt_on)
            self.assertTrue(is_login_autostart_enabled())

            win.settings_page.chk_login_autostart.setChecked(False)
            self.assertIn("Hidden=true", desktop_path.read_text(encoding="utf-8"))
            self.assertFalse(is_login_autostart_enabled())

            win._force_quit = True
            win.close()

    def test_gui_bugfixes_and_clean_theme_regressions(self) -> None:
        from PySide6.QtCore import QPropertyAnimation
        from predatorsense import gui as gui_mod
        from predatorsense.gui import (
            AnimatedTelemetryBar,
            AnimatedToggle,
            FanSnapshot,
            GuiSnapshot,
            PerKeyKeyboardWidget,
            PredatorSenseWindow,
            _parse_charge_limit_state,
            build_stylesheet,
        )

        # 1. Charge limit parsing: 0 and 100 -> False; 1 and 80 -> True
        self.assertIs(_parse_charge_limit_state(0), False)
        self.assertIs(_parse_charge_limit_state(100), False)
        self.assertIs(_parse_charge_limit_state(1), True)
        self.assertIs(_parse_charge_limit_state(80), True)
        self.assertIs(_parse_charge_limit_state(60), True)

        # 2. Zero banned neon hex colors in generated stylesheets across all series/surfaces
        banned = ("#00C8EC", "#81ECFF", "#003E46", "#004450", "#0A0A0D", "#071924", "#050507", "#FF3399", "#00B4FF")
        for ser in ("predator", "nitro", "triton"):
            for surf in ("true_black", "obsidian", "gunmetal"):
                qss = build_stylesheet(ser, surface_style=surf).upper()
                for hx in banned:
                    self.assertNotIn(hx, qss, f"Found banned neon color {hx} in {ser}/{surf}")

        # 3. PerKeyKeyboardWidget has zero overlapping key geometries (CAPS/A, SHFT/Z fixed)
        pk = PerKeyKeyboardWidget()
        pk.resize(820, 260)
        pk.show()
        self._app.processEvents()
        geoms = [(btn.text(), btn.geometry()) for btn in pk._key_buttons.values()]
        for i in range(len(geoms)):
            for j in range(i + 1, len(geoms)):
                self.assertFalse(
                    geoms[i][1].intersects(geoms[j][1]),
                    f"Per-key overlap between {geoms[i][0]} and {geoms[j][0]}",
                )
        pk.close()

        # 4. Animations disabled flag honored by AnimatedToggle and AnimatedTelemetryBar
        prev_anim = gui_mod._ANIMATIONS_ENABLED
        try:
            gui_mod._ANIMATIONS_ENABLED = False
            tog = AnimatedToggle()
            tog.setChecked(True)
            self.assertNotEqual(tog._anim.state(), QPropertyAnimation.Running)
            self.assertEqual(tog._thumb_pos, 1.0)
            bar = AnimatedTelemetryBar()
            bar.set_value(0.85)
            self.assertNotEqual(bar._anim.state(), QPropertyAnimation.Running)
            self.assertAlmostEqual(bar._progress, 0.85, places=2)
        finally:
            gui_mod._ANIMATIONS_ENABLED = prev_anim

        # 5. Full window regression checks with recording mock backend
        class _MockRec:
            def __init__(self) -> None:
                self.fan_calls: List[Tuple[str, object]] = []
                self.led_calls: List[int] = []
                self.raise_on_snap = False
                self.presets: dict = {
                    "bad_zone": {"mode": "static", "zones": [[255, 0], [0, 255, 0], [0, 0, 255], [1, 2, 3]], "brightness": "oops", "speed": "bad"}
                }

            def get_full_status(self) -> dict:
                if self.raise_on_snap:
                    raise RuntimeError("D-Bus vanished")
                return {
                    "model": {"sys_vendor": "Acer", "product_name": "Predator PHN16-71", "series": "predator"},
                    "driver_loaded": True,
                    "daemon_connected": True,
                    "writable": True,
                    "capabilities": {
                        "fans": {"cpu": True, "gpu1": True},
                        "thermal": {"profiles": ["balanced", "turbo"]},
                        "lighting": {"devices": [{"role": "keyboard", "transport": "ec_wmi", "label": "4-Zone", "zones": 4}]},
                        "misc": {"gpu_mode": True, "boot_sound_logo": True},
                    },
                    "telemetry": {"cpu_temp_c": 60, "fan_rpms": {"cpu": 2500, "gpu1": 2600}},
                    "state": {
                        "power_mode": "balanced",
                        "fans": {"cpu": {"mode": "auto", "pct": 0}, "gpu1": {"mode": "auto", "pct": 0}},
                        "gpu_mode": 0,
                        "misc": {"boot_sound_logo": False},
                    },
                }

            def set_fan_mode(self, mode: str, speeds=None) -> None:
                self.fan_calls.append((mode, speeds))

            def set_rgb_zones(self, zones, brightness: int = 100) -> None:
                pass

            def set_rgb_effect(self, *args, **kwargs) -> None:
                pass

            def set_power_mode(self, mode: str) -> None:
                pass

            def set_setting(self, key: str, value) -> None:
                pass

            def set_lightbar(self, *args, **kwargs) -> None:
                pass

            def set_kbd_brightness(self, pct: int) -> None:
                self.led_calls.append(pct)

            def load_presets(self) -> dict:
                return self.presets

        prefs_file = self.root / "ui_prefs_fix.json"
        with patch.dict(os.environ, {"PREDATORSENSE_UI_PREFS": str(prefs_file)}):
            rec = _MockRec()
            win = PredatorSenseWindow(backend=rec, sysfs_root=str(self.root), auto_start=False)
            win.resize(980, 640)
            win.show()
            self._app.processEvents()

            # 5a. Topbar fits at 980x640 with zero nav clipping
            self.assertLessEqual(win.topbar.sizeHint().width(), win.topbar.width())
            for btn, _ in win.nav_buttons:
                self.assertGreaterEqual(btn.width(), btn.sizeHint().width())

            # 5b. Clicking CUSTOM fan mode in Auto does NOT send 0% speeds
            win.perf_page.fan_buttons["custom"].click()
            self.assertEqual(rec.fan_calls[-1], ("custom", None))

            # 5c. External custom fan.pct updates slider; mixed modes clear pill exclusivity
            ext_snap = GuiSnapshot(
                driver_loaded=True,
                writable=True,
                fans=[
                    FanSnapshot("cpu", "CPU Fan", 3500, "custom", 77),
                    FanSnapshot("gpu1", "GPU1 Fan", 2200, "auto", 0),
                ],
            )
            win.perf_page.update_state(ext_snap, "#3B82F6")
            self.assertEqual(win.perf_page._fan_sliders["cpu"][0].value(), 77)
            self.assertFalse(win.perf_page.fan_buttons["custom"].isChecked())
            self.assertFalse(win.perf_page.fan_buttons["auto"].isChecked())
            self.assertTrue(win.perf_page._fan_sliders["cpu"][0].isEnabled())
            self.assertFalse(win.perf_page._fan_sliders["gpu1"][0].isEnabled())

            # 5d. Combo dirty state preserved across polling refresh
            win.settings_page.cmb_gpu_mode.setCurrentIndex(2)
            win.settings_page._gpu_mode_dirty = True
            win.refresh_status()
            self.assertEqual(win.settings_page.cmb_gpu_mode.currentIndex(), 2)

            # 5e. Dynamic effect color edit does NOT wipe 4-zone Static colors
            lp = win.lighting_page
            custom_zones = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]
            lp.zone_colors = list(custom_zones)
            lp._select_effect("breathing")
            lp._set_active_target_color((128, 0, 128))
            self.assertEqual(lp._effect_color, (128, 0, 128))
            self.assertEqual(lp.zone_colors, custom_zones)

            # 5f. _sync_from_live_hw does not overwrite _effect_color with (0,0,0) from off/wave
            lp._hw_synced = False
            lp._user_dirty = False
            lp._effect_color = (10, 200, 150)
            lp._sync_from_live_hw(GuiSnapshot(current_rgb_mode="wave", current_rgb_color=(0, 0, 0)))
            self.assertEqual(lp._effect_color, (10, 200, 150))

            # 5g. Mono backlight scaling converts 0..max_brightness -> 0..100%
            lp.sld_led_bright.setRange(0, 3)
            lp.sld_led_bright.setValue(3)
            lp._apply_kbd_led()
            self.assertEqual(rec.led_calls[-1], 100)
            lp.sld_led_bright.setRange(0, 255)
            lp.sld_led_bright.setValue(255)
            lp._apply_kbd_led()
            self.assertEqual(rec.led_calls[-1], 100)

            # 5h. Malformed preset loads safely without crashing
            lp._reload_presets()
            idx_bad = lp.cmb_presets.findData("bad_zone")
            if idx_bad >= 0:
                lp.cmb_presets.setCurrentIndex(idx_bad)
                lp._load_preset()

            # 5i. Direction "none" unchecks both RTL and LTR buttons
            idx_none = lp.cmb_dir.findData("none")
            lp.cmb_dir.setCurrentIndex(idx_none)
            lp._sync_rgb_ui_state()
            self.assertFalse(lp.btn_dir_rtl.isChecked())
            self.assertFalse(lp.btn_dir_ltr.isChecked())

            # 5j. Theme accent propagates to PerformanceFansPage cards/buttons & DiagnosticsPage
            win.settings_page._set_accent_pref("#E5484D")
            self.assertEqual(win.perf_page.power_card._accent.name().upper(), "#E5484D")
            self.assertEqual(win.perf_page.fan_buttons["auto"]._accent.name().upper(), "#E5484D")
            self.assertEqual(win.diag_page.identity_card._accent.name().upper(), "#E5484D")
            self.assertFalse(win.settings_page.btn_custom_accent.isChecked())
            win.settings_page._set_accent_pref("#12AB90")
            self.assertTrue(win.settings_page.btn_custom_accent.isChecked())

            # 5k. refresh_status catches backend errors instead of crashing timer slot
            rec.raise_on_snap = True
            win.refresh_status()
            self.assertFalse(win.overview_page.status_banner.isHidden())
            self.assertEqual(win._raw_transport_text, "Connection Error")

            # 5l. Hide Customize Layout when switching to non-reorderable tab
            win.perf_page.perf_tabs.setCurrentIndex(1)
            self.assertTrue(win.perf_page.btn_customize_layout.isHidden())
            win.settings_page.settings_tabs.setCurrentIndex(2)
            self.assertTrue(win.settings_page.btn_customize_layout.isHidden())

            win._force_quit = True
            win.close()

    def test_oled_theme_fuzzy_search_and_keyboard_navigation(self) -> None:
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from predatorsense.gui import (
            CommandPaletteDialog,
            PredatorSenseWindow,
            SURFACE_STYLES,
            _EASE_FLOW,
            fuzzy_search_entries,
            load_ui_prefs,
        )

        # OLED Pure Black theme exists with true #000000 canvas
        self.assertIn("oled", SURFACE_STYLES)
        self.assertEqual(SURFACE_STYLES["oled"]["canvas"], "#000000")
        self.assertEqual(SURFACE_STYLES["oled"]["rail"], "#000000")
        self.assertIsNotNone(_EASE_FLOW)

        prefs_file = self.root / "ui_prefs_v111.json"
        with patch.dict(os.environ, {"PREDATORSENSE_UI_PREFS": str(prefs_file)}):
            _create_dmi(self.sys, "Predator PHN16-71")
            c = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), prefer_daemon=False)
            win = PredatorSenseWindow(backend=c, sysfs_root=str(self.sys), auto_start=False)
            win.refresh_status()

            # OLED appears in surface style dropdown & persists
            oled_idx = win.settings_page.cmb_surface_style.findData("oled")
            self.assertGreaterEqual(oled_idx, 0)
            win.settings_page.cmb_surface_style.setCurrentIndex(oled_idx)
            self.assertEqual(load_ui_prefs()["surface_style"], "oled")

            # Typo-tolerant fuzzy search resolves heavy spelling mistakes
            entries = win._build_search_entries()
            typo_cases = [
                ("chagr limtr", "set.charge_limit"),
                ("brathng", "rgb.effect.breathing"),
                ("gup mod", "set.gpu_mode"),
                ("oled blck", "theme.oled"),
                ("trubo", "mode.turbo"),
                ("srila", "diag.serial"),
                ("hokey", "desk.hotkey"),
                ("autstrt", "desk.autostart"),
                ("shidting", "rgb.effect.shifting"),
                ("twinkln", "rgb.effect.twinkling"),
            ]
            for query, expected_id in typo_cases:
                matches = fuzzy_search_entries(query, entries, limit=3)
                self.assertTrue(matches, f"No matches for typo query {query!r}")
                top_ids = [m[0].entry_id for m in matches]
                self.assertIn(expected_id, top_ids, f"Expected {expected_id} in {top_ids} for {query!r}")

            # CommandPaletteDialog filters and selects cleanly via keyboard
            dlg = CommandPaletteDialog(entries, accent=win._effective_accent(), parent=win)
            dlg.txt_query.setText("chagr limtr")
            self.assertGreater(dlg.list_results.count(), 0)
            self.assertEqual(dlg._current_matches[0][0].entry_id, "set.charge_limit")
            dlg.close()

            # Arrow keys navigate left icon rail cleanly
            first_btn = win.nav_buttons[0][0]
            down_ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Down, Qt.NoModifier)
            win.eventFilter(first_btn, down_ev)
            self.assertEqual(win.pages.currentIndex(), 1)
            up_ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Up, Qt.NoModifier)
            win.eventFilter(win.nav_buttons[1][0], up_ev)
            self.assertEqual(win.pages.currentIndex(), 0)
            end_ev = QKeyEvent(QEvent.KeyPress, Qt.Key_End, Qt.NoModifier)
            win.eventFilter(first_btn, end_ev)
            self.assertEqual(win.pages.currentIndex(), 4)
            home_ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Home, Qt.NoModifier)
            win.eventFilter(win.nav_buttons[4][0], home_ev)
            self.assertEqual(win.pages.currentIndex(), 0)

            win._force_quit = True
            win.close()


if __name__ == "__main__":
    unittest.main()

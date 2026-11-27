"""Tests for adaptive machine capabilities, Per-Key RGB, MusicalPredator, daemon access control, CLI, and headless GUI."""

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

    def test_music_animation_engine_all_14_modes(self) -> None:
        from predatorsense.gui import AudioFrameState, MUSIC_ANIMATION_MODES, MUSIC_PRESETS, MusicAnimationEngine

        eng = MusicAnimationEngine()
        active = AudioFrameState(
            overall_energy=0.75,
            smoothed_bands=(0.9, 0.6, 0.4, 0.3),
            is_beat=True,
            is_hard_kick=True,
            beat_strength=0.95,
            is_silent=False,
        )
        for mode in MUSIC_ANIMATION_MODES:
            eng.mode = mode
            eng.reset_for_mode(mode)
            cols = eng.step(active, 0.05)
            self.assertEqual(len(cols), 4, f"Mode {mode} must emit 4 zone tuples")
            self.assertTrue(all(len(c) == 3 and all(0 <= ch <= 255 for ch in c) for c in cols))

        # Static zone override lock is respected
        eng.mode = "Dynamic Studio EQ"
        eng.zone_overrides = {0: (255, 0, 0)}
        cols_locked = eng.step(active, 0.05)
        self.assertEqual(cols_locked[0], (255, 0, 0))
        self.assertEqual(len(MUSIC_PRESETS), 6)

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
        self.assertTrue(lt1.isTabVisible(win1.lighting_page._music_tab_idx))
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

        c2 = BackendClient(sysfs_root=str(s2), dev_root=str(d2), prefer_daemon=False)
        win2 = PredatorSenseWindow(backend=c2, sysfs_root=str(s2), auto_start=False)
        win2.refresh_status()
        lt2 = win2.lighting_page.lighting_tabs
        self.assertFalse(lt2.isTabVisible(win2.lighting_page._perkey_tab_idx))
        self.assertFalse(lt2.isTabVisible(win2.lighting_page._lightbar_tab_idx))
        self.assertTrue(lt2.isTabVisible(win2.lighting_page._music_tab_idx))
        self.assertFalse(win2.lighting_page.zones_widget.isHidden())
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

    def test_ambient_light_tab_and_mutual_exclusion(self) -> None:
        from unittest.mock import MagicMock
        from predatorsense.ambient import m3_tonal_spot_palette
        from predatorsense.gui import GuiSnapshot, PredatorSenseWindow

        _create_dmi(self.sys, "Predator PHN16-71")
        c = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), prefer_daemon=False)
        win = PredatorSenseWindow(backend=c, sysfs_root=str(self.sys), auto_start=False)
        lp = win.lighting_page
        self.assertTrue(lp.lighting_tabs.isTabVisible(lp._ambient_tab_idx))

        pal = m3_tonal_spot_palette((0, 180, 255))
        lp.ambient_sampler.sample = MagicMock(return_value=(pal, [[(0, 180, 255)] * 21 for _ in range(6)]))
        lp.adapter = MagicMock()
        lp.update_state(GuiSnapshot(keyboard_mode="4zone", zone_count=4, has_kbd_rgb=True, kbd_backlight_max=100))

        lp.btn_ambient_toggle.setChecked(True)
        lp._toggle_ambient_sync(True)
        self.assertTrue(lp._ambient_active)
        lp.adapter.set_rgb_zones.assert_called()
        self.assertNotEqual(lp._ambient_swatches["seed"][1].text(), "#--")

        # Starting music sync stops ambient sync cleanly
        lp.audio_monitor = MagicMock()
        lp.audio_monitor.start.return_value = True
        lp._toggle_music_sync(True)
        self.assertFalse(lp._ambient_active)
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

    def test_mpris_multi_player_priority_and_user_agent_fetch(self) -> None:
        import io
        from PIL import Image
        from predatorsense.gui import LinuxMprisMonitor

        # 1. Player scoring: Playing+art > Playing(no art) > Paused+art; dedicated player > browser
        sc_browser_no_art = LinuxMprisMonitor._score_player("org.mpris.MediaPlayer2.chromium.instance1", "Playing", "Tab", "")
        sc_spotify_art = LinuxMprisMonitor._score_player("org.mpris.MediaPlayer2.spotify", "Playing", "Song", "https://i.scdn.co/img.jpg")
        sc_paused_art = LinuxMprisMonitor._score_player("org.mpris.MediaPlayer2.vlc", "Paused", "Track", "file:///tmp/a.png")
        sc_browser_art = LinuxMprisMonitor._score_player("org.mpris.MediaPlayer2.firefox.instance2", "Playing", "YT", "https://i.ytimg.com/vi/x/hq.jpg")
        self.assertGreater(sc_spotify_art, sc_browser_art)
        self.assertGreater(sc_browser_art, sc_browser_no_art)
        self.assertGreater(sc_browser_no_art, sc_paused_art)

        # 2. HTTP(S) extraction sends User-Agent header and decodes cleanly
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), (255, 40, 120)).save(buf, format="PNG")
        png_bytes = buf.getvalue()
        captured_headers: dict = {}

        class _Resp:
            def __init__(self, data: bytes) -> None:
                self._data = data
            def read(self) -> bytes:
                return self._data
            def __enter__(self) -> "_Resp":
                return self
            def __exit__(self, *args: object) -> None:
                pass

        def _fake_urlopen(req, timeout=2.5):  # noqa: ANN001
            captured_headers.update(dict(req.header_items()))
            return _Resp(png_bytes)

        mon = LinuxMprisMonitor()
        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            pal = mon._extract_palette("https://i.scdn.co/image/test_cover")
        self.assertIsNotNone(pal)
        self.assertEqual(len(pal), 4)
        self.assertEqual(captured_headers.get("User-agent"), "Mozilla/5.0")


if __name__ == "__main__":
    unittest.main()

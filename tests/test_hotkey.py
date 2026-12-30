"""Tests for Predator key hotkey detection and desktop integration."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from predatorsense.hotkey import (
    EV_KEY,
    KEY_PROG1,
    KEY_PROG2,
    KEY_PROG3,
    SESSION_ENV_VARS,
    find_predator_input_devices,
    is_hotkey_launch_enabled,
    is_predator_key_event,
    launch_or_raise_gui,
    set_hotkey_launch_enabled,
)


class HotkeyTests(unittest.TestCase):
    def test_is_predator_key_event_filtering(self) -> None:
        # KEY_PROG3 / KEY_PROG2 on any Acer/Predator input device triggers predator_key
        self.assertEqual(is_predator_key_event("PredatorSense WMI hotkeys", EV_KEY, KEY_PROG3, 1), "predator_key")
        self.assertEqual(is_predator_key_event("Acer WMI hotkeys", EV_KEY, KEY_PROG2, 1), "predator_key")
        # Release (value=0) or repeat (value=2) does not trigger
        self.assertIsNone(is_predator_key_event("PredatorSense WMI hotkeys", EV_KEY, KEY_PROG3, 0))
        self.assertIsNone(is_predator_key_event("PredatorSense WMI hotkeys", EV_KEY, KEY_PROG3, 2))
        # KEY_PROG1 on PredatorSense WMI hotkeys is Turbo/Mode key, must NOT hijack as app launcher
        self.assertIsNone(is_predator_key_event("PredatorSense WMI hotkeys", EV_KEY, KEY_PROG1, 1))
        # KEY_PROG1 on Acer WMI hotkeys / AT keyboard triggers
        self.assertEqual(is_predator_key_event("Acer WMI hotkeys", EV_KEY, KEY_PROG1, 1), "predator_key")

    def test_find_predator_input_devices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sysfs = root / "sys"
            dev = root / "dev"
            (sysfs / "class/input/event3/device").mkdir(parents=True)
            (sysfs / "class/input/event3/device/name").write_text("PredatorSense WMI hotkeys\n")
            (sysfs / "class/input/event9/device").mkdir(parents=True)
            (sysfs / "class/input/event9/device/name").write_text("Logitech USB Mouse\n")
            (dev / "input").mkdir(parents=True)
            (dev / "input/event3").write_bytes(b"")
            (dev / "input/event9").write_bytes(b"")

            found = find_predator_input_devices(sysfs_root=str(sysfs), dev_root=str(dev))
            self.assertEqual(found, [(str(dev / "input/event3"), "PredatorSense WMI hotkeys")])

    def test_enable_and_disable_hotkey_launch_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmp}
        ), patch("predatorsense.hotkey.shutil.which", side_effect=lambda name: None if name == "systemctl" else f"/usr/bin/{name}"):
            self.assertFalse(is_hotkey_launch_enabled())
            ok, _msg = set_hotkey_launch_enabled(True)
            self.assertTrue(ok)
            self.assertTrue(is_hotkey_launch_enabled())
            self.assertTrue((Path(tmp) / "systemd/user/predatorsense-hotkey.service").exists())
            self.assertTrue((Path(tmp) / "autostart/org.predatorsense.PredatorSense.hotkey.desktop").exists())

            ok2, _msg2 = set_hotkey_launch_enabled(False)
            self.assertTrue(ok2)
            self.assertFalse(is_hotkey_launch_enabled())
            self.assertFalse((Path(tmp) / "systemd/user/predatorsense-hotkey.service").exists())
            self.assertFalse((Path(tmp) / "autostart/org.predatorsense.PredatorSense.hotkey.desktop").exists())

    def test_service_file_passes_x11_and_wayland_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"XDG_CONFIG_HOME": tmp}
        ), patch("predatorsense.hotkey.shutil.which", side_effect=lambda name: None if name == "systemctl" else f"/usr/bin/{name}"):
            ok, _msg = set_hotkey_launch_enabled(True)
            self.assertTrue(ok)
            service_text = (Path(tmp) / "systemd/user/predatorsense-hotkey.service").read_text(encoding="utf-8")
            self.assertIn("WantedBy=default.target", service_text)
            self.assertIn("Restart=always", service_text)
            self.assertIn(f"PassEnvironment={' '.join(SESSION_ENV_VARS)}", service_text)
            for var in (
                "DISPLAY",
                "WAYLAND_DISPLAY",
                "XDG_RUNTIME_DIR",
                "XDG_CURRENT_DESKTOP",
                "XDG_SESSION_TYPE",
                "DBUS_SESSION_BUS_ADDRESS",
            ):
                self.assertIn(var, service_text)

    def test_enable_calls_systemctl_import_environment(self) -> None:
        env = {
            "DISPLAY": ":0",
            "WAYLAND_DISPLAY": "wayland-1",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "XDG_CURRENT_DESKTOP": "Hyprland",
            "XDG_SESSION_TYPE": "wayland",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        }
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {**env, "XDG_CONFIG_HOME": tmp}, clear=True
        ), patch("predatorsense.hotkey.shutil.which", return_value="/usr/bin/systemctl"), patch(
            "predatorsense.hotkey.subprocess.run",
            return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
        ) as mock_run:
            ok, msg = set_hotkey_launch_enabled(True)
            self.assertTrue(ok)
            self.assertIn("systemd user service", msg)
            cmds = [call.args[0] for call in mock_run.call_args_list]
            self.assertEqual(
                cmds[0][:3],
                ["systemctl", "--user", "import-environment"],
            )
            for var in env:
                self.assertIn(var, cmds[0][3:])
            self.assertEqual(cmds[1], ["systemctl", "--user", "daemon-reload"])
            self.assertEqual(cmds[2], ["systemctl", "--user", "enable", "--now", "predatorsense-hotkey.service"])

    def test_launch_or_raise_gui_preserves_x11_env(self) -> None:
        x11_env = {
            "DISPLAY": ":0",
            "XDG_RUNTIME_DIR": "/tmp/nonexistent-runtime-x11",
            "XDG_CURRENT_DESKTOP": "XFCE",
            "XDG_SESSION_TYPE": "x11",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        }
        with patch.dict(os.environ, x11_env, clear=True), patch(
            "predatorsense.hotkey.gui_socket_path", return_value="/tmp/nonexistent-ps-gui.sock"
        ), patch("predatorsense.hotkey.shutil.which", return_value="/usr/bin/predatorsense-gui"), patch(
            "predatorsense.hotkey.subprocess.Popen", return_value=MagicMock()
        ) as mock_popen:
            self.assertTrue(launch_or_raise_gui())
            passed_env = mock_popen.call_args.kwargs["env"]
            self.assertEqual(passed_env["DISPLAY"], ":0")
            self.assertEqual(passed_env["XDG_SESSION_TYPE"], "x11")
            self.assertEqual(passed_env["XDG_CURRENT_DESKTOP"], "XFCE")
            self.assertEqual(passed_env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
            self.assertNotIn("WAYLAND_DISPLAY", passed_env)

    def test_launch_or_raise_gui_preserves_wayland_env(self) -> None:
        wayland_env = {
            "WAYLAND_DISPLAY": "wayland-1",
            "XDG_RUNTIME_DIR": "/tmp/nonexistent-runtime-wl",
            "XDG_CURRENT_DESKTOP": "Hyprland",
            "XDG_SESSION_TYPE": "wayland",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        }
        with patch.dict(os.environ, wayland_env, clear=True), patch(
            "predatorsense.hotkey.gui_socket_path", return_value="/tmp/nonexistent-ps-gui.sock"
        ), patch("predatorsense.hotkey.shutil.which", return_value="/usr/bin/predatorsense-gui"), patch(
            "predatorsense.hotkey.subprocess.Popen", return_value=MagicMock()
        ) as mock_popen:
            self.assertTrue(launch_or_raise_gui())
            passed_env = mock_popen.call_args.kwargs["env"]
            self.assertEqual(passed_env["WAYLAND_DISPLAY"], "wayland-1")
            self.assertEqual(passed_env["XDG_SESSION_TYPE"], "wayland")
            self.assertEqual(passed_env["XDG_CURRENT_DESKTOP"], "Hyprland")
            self.assertEqual(passed_env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")

    def test_launch_or_raise_gui_hydrates_env_from_systemd_when_missing(self) -> None:
        show_env_stdout = (
            "WAYLAND_DISPLAY=wayland-0\n"
            "DISPLAY=:0\n"
            "XDG_SESSION_TYPE=wayland\n"
            "XDG_CURRENT_DESKTOP=sway\n"
            "XDG_RUNTIME_DIR=/run/user/1000\n"
            "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus\n"
        )
        with patch.dict(os.environ, {"PATH": "/usr/bin"}, clear=True), patch(
            "predatorsense.hotkey.gui_socket_path", return_value="/tmp/nonexistent-ps-gui.sock"
        ), patch("predatorsense.hotkey.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"), patch(
            "predatorsense.hotkey.subprocess.run",
            return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout=show_env_stdout, stderr=""),
        ), patch("predatorsense.hotkey.subprocess.Popen", return_value=MagicMock()) as mock_popen:
            self.assertTrue(launch_or_raise_gui())
            passed_env = mock_popen.call_args.kwargs["env"]
            self.assertEqual(passed_env["WAYLAND_DISPLAY"], "wayland-0")
            self.assertEqual(passed_env["DISPLAY"], ":0")
            self.assertEqual(passed_env["XDG_SESSION_TYPE"], "wayland")
            self.assertEqual(passed_env["XDG_CURRENT_DESKTOP"], "sway")
            self.assertEqual(passed_env["XDG_RUNTIME_DIR"], "/run/user/1000")
            self.assertEqual(passed_env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")


    def test_launch_or_raise_gui_wakes_existing_socket_and_falls_back_on_stale(self) -> None:
        import socket as pysocket
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            sock_path = os.path.join(tmp, "predatorsense-gui.sock")
            received = []

            srv = pysocket.socket(pysocket.AF_UNIX, pysocket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(1)

            def _accept_once() -> None:
                conn, _ = srv.accept()
                with conn:
                    received.append(conn.recv(32))
                    conn.sendall(b"OK\n")

            t = threading.Thread(target=_accept_once, daemon=True)
            t.start()
            try:
                with patch("predatorsense.hotkey.gui_socket_path", return_value=sock_path), patch(
                    "predatorsense.hotkey.subprocess.Popen"
                ) as mock_popen:
                    self.assertTrue(launch_or_raise_gui())
                    mock_popen.assert_not_called()
            finally:
                t.join(timeout=1.0)
                srv.close()

            self.assertEqual(received, [b"RAISE\n"])

            # Stale socket file still on disk -> falls back to launching GUI
            with patch("predatorsense.hotkey.gui_socket_path", return_value=sock_path), patch(
                "predatorsense.hotkey.shutil.which", return_value="/usr/bin/predatorsense-gui"
            ), patch("predatorsense.hotkey.subprocess.Popen", return_value=MagicMock()) as mock_popen:
                self.assertTrue(launch_or_raise_gui())
                mock_popen.assert_called_once()

    def test_enable_hotkey_launch_unwritable_config_returns_false(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("chmod 0555 does not block root writes")
        with tempfile.TemporaryDirectory() as tmp:
            ro_cfg = Path(tmp) / "ro_config"
            ro_cfg.mkdir(mode=0o555)
            try:
                with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(ro_cfg)}), patch(
                    "predatorsense.hotkey.shutil.which",
                    side_effect=lambda name: None if name == "systemctl" else f"/usr/bin/{name}",
                ):
                    ok, msg = set_hotkey_launch_enabled(True)
                    self.assertFalse(ok)
                    self.assertIn("Failed to write", msg)
            finally:
                os.chmod(ro_cfg, 0o755)

        # Partial failure: systemd service written, autostart dir unwritable -> cleans up service file
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)
            (cfg / "autostart").mkdir(mode=0o555)
            try:
                with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}), patch(
                    "predatorsense.hotkey.shutil.which",
                    side_effect=lambda name: None if name == "systemctl" else f"/usr/bin/{name}",
                ):
                    ok, msg = set_hotkey_launch_enabled(True)
                    self.assertFalse(ok)
                    self.assertIn("Failed to write", msg)
                    self.assertFalse((cfg / "systemd/user/predatorsense-hotkey.service").exists())
            finally:
                os.chmod(cfg / "autostart", 0o755)


if __name__ == "__main__":
    unittest.main()

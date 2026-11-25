"""Daemon IPC, stress, malformed payload, permission-denied, and D-Bus contract tests."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from predatorsense.client import BackendClient
from predatorsense.daemon import (
    DBUS_INTROSPECTION_XML,
    DaemonDispatcher,
    PredatorSenseDaemon,
    _extract_dbus_params,
    handle_socket_line,
)
from predatorsense.protocol import WMI_GUID, PredatorSenseBackend


class DaemonIpcAndStressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sys = self.root / "sys"
        self.dev = self.root / "dev"
        self.sock_path = str(self.root / "predatorsensed.sock")
        self.wmi = self.sys / "bus/wmi/devices" / f"{WMI_GUID}-8"
        self.hwmon = self.sys / "class/hwmon/hwmon4"
        self.dmi = self.sys / "class/dmi/id"
        self.wmi.mkdir(parents=True)
        self.hwmon.mkdir(parents=True)
        self.dmi.mkdir(parents=True)
        self.dev.mkdir()

        (self.dmi / "sys_vendor").write_text("Acer\n")
        (self.dmi / "product_name").write_text("Predator PHN16-72\n")
        (self.wmi / "power_mode").write_text("balanced\n")
        (self.wmi / "available_power_modes").write_text("eco quiet balanced extreme turbo\n")
        (self.wmi / "fan_mode").write_text("auto\n")
        (self.wmi / "cpu_fan_mode").write_text("auto\n")
        (self.wmi / "gpu_fan_mode").write_text("auto\n")
        (self.wmi / "cpu_fan_speed").write_text("40\n")
        (self.wmi / "gpu_fan_speed").write_text("40\n")
        (self.wmi / "turbo_led").write_text("0\n")
        (self.wmi / "kbd_rgb_effect").write_text("0 5 100 1 0 200 255\n")
        (self.wmi / "kbd_rgb_zones").write_text("100 0 0 0 0 0 0 0 0 0 0 0 0\n")
        (self.hwmon / "name").write_text("predator_sense\n")
        (self.hwmon / "temp1_input").write_text("55000\n")
        (self.hwmon / "temp2_input").write_text("48000\n")
        (self.hwmon / "temp3_input").write_text("41000\n")
        (self.hwmon / "fan1_input").write_text("2100\n")
        (self.hwmon / "fan2_input").write_text("2050\n")

        self.daemon = PredatorSenseDaemon(
            sysfs_root=str(self.sys),
            dev_root=str(self.dev),
            socket_path=self.sock_path,
            socket_mode=0o660,
            enable_dbus=False,
        )
        ready = threading.Event()
        self.thread = threading.Thread(target=self.daemon.run, kwargs={"on_ready": ready.set}, daemon=True)
        self.thread.start()
        self.assertTrue(ready.wait(timeout=3.0), "Daemon socket failed to become ready")

    def tearDown(self) -> None:
        self.daemon.stop()
        # Wake selectors.select() cleanly by connecting once if thread still alive
        if os.path.exists(self.sock_path):
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(0.5)
                s.connect(self.sock_path)
                s.close()
            except OSError:
                pass
        self.thread.join(timeout=2.0)
        self.tmp.cleanup()

    def test_client_uses_socket_and_rapid_switching_stress(self) -> None:
        client = BackendClient(
            sysfs_root=str(self.sys),
            dev_root=str(self.dev),
            socket_path=self.sock_path,
            prefer_daemon=True,
            bus_type="session",
        )
        # Ensure we use socket (not system dbus)
        client._dbus_available = lambda: False  # type: ignore[method-assign]
        self.assertEqual(client.transport, "socket")
        ping = client.ping()
        self.assertTrue(ping["ok"])
        self.assertEqual(ping["transport"], "socket")

        modes = ["quiet", "balanced", "extreme", "turbo", "eco"]
        for i in range(60):
            m = modes[i % len(modes)]
            client.set_power_mode(m)
            client.set_fan_mode("custom", cpu_pct=30 + (i % 70), gpu_pct=40 + (i % 60))
            client.set_rgb_effect("wave", speed=i % 10, brightness=50 + (i % 51), rgb=(i % 255, 100, 200))
            if i % 10 == 0:
                st = client.get_status()
                self.assertEqual(st["power_mode"], m)
                self.assertEqual(st["transport"], "socket")

    def test_concurrent_clients_stress(self) -> None:
        errors: list[Exception] = []

        def _worker(tid: int) -> None:
            try:
                c = BackendClient(
                    sysfs_root=str(self.sys),
                    dev_root=str(self.dev),
                    socket_path=self.sock_path,
                    prefer_daemon=True,
                )
                c._dbus_available = lambda: False  # type: ignore[method-assign]
                for step in range(25):
                    st = c.get_status()
                    self.assertTrue(st["driver_loaded"])
                    c.set_turbo_led((tid + step) % 2 == 0)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        self.assertEqual(errors, [])

    def test_malformed_payloads_and_permission_denied(self) -> None:
        disp = DaemonDispatcher(PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev)))
        for bad in (b"{not-json", b"[1,2,3]", b"{}", b'{"method":"Ping","params":123}', b"x" * 200000):
            resp = json.loads(handle_socket_line(disp, bad).decode("utf-8"))
            self.assertFalse(resp["ok"])
            self.assertEqual(resp["error"]["code"], "ValueError")

        # Permission-denied propagation from sysfs
        os.chmod(self.wmi / "power_mode", 0o444)
        try:
            client = BackendClient(
                sysfs_root=str(self.sys),
                dev_root=str(self.dev),
                socket_path=self.sock_path,
                prefer_daemon=True,
            )
            client._dbus_available = lambda: False  # type: ignore[method-assign]
            if os.geteuid() != 0:
                with self.assertRaises(PermissionError):
                    client.set_power_mode("turbo")
        finally:
            os.chmod(self.wmi / "power_mode", 0o644)

    def test_dbus_introspection_xml_and_param_unpack(self) -> None:
        from gi.repository import Gio, GLib

        node = Gio.DBusNodeInfo.new_for_xml(DBUS_INTROSPECTION_XML)
        iface = node.interfaces[0]
        names = {m.name for m in iface.methods}
        self.assertTrue(
            {"Ping", "AnalyzeHardware", "GetStatus", "SetPowerMode", "SetFanMode", "SetSetting"}.issubset(names)
        )
        p = _extract_dbus_params("SetSingleFan", GLib.Variant("(ssi)", ("gpu2", "custom", 88)))
        self.assertEqual(p, {"fan_name": "gpu2", "mode": "custom", "pct": 88})

    def test_subprocess_sigterm_exits_promptly_and_cleans_socket(self) -> None:
        sock2 = str(self.root / "subproc.sock")
        with subprocess.Popen(
            [
                sys.executable,
                "-m",
                "predatorsense.daemon",
                "--sysfs-root",
                str(self.sys),
                "--dev-root",
                str(self.dev),
                "--socket",
                sock2,
                "--no-dbus",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                deadline = time.monotonic() + 3.0
                while not os.path.exists(sock2) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(os.path.exists(sock2))
                proc.terminate()
                rc = proc.wait(timeout=3.0)
                self.assertEqual(rc, 0)
                self.assertFalse(os.path.exists(sock2))
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)


if __name__ == "__main__":
    unittest.main()

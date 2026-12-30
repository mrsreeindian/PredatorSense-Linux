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
    POLKIT_FLAG_ALLOW_USER_INTERACTION,
    POLKIT_TIMEOUT_INTERACTIVE_MS,
    POLKIT_TIMEOUT_NONINTERACTIVE_MS,
    DaemonDispatcher,
    PredatorSenseDaemon,
    _build_polkit_check_args,
    _check_polkit_async,
    _extract_dbus_params,
    _parse_polkit_reply,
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
        # Exact -1 sentinel maps to None; arbitrary negative ints stay intact and raise ValueError
        self.assertEqual(
            _extract_dbus_params("SetSingleFan", GLib.Variant("(ssi)", ("cpu", "auto", -1))),
            {"fan_name": "cpu", "mode": "auto", "pct": None},
        )
        self.assertEqual(
            _extract_dbus_params("SetSingleFan", GLib.Variant("(ssi)", ("cpu", "custom", -50))),
            {"fan_name": "cpu", "mode": "custom", "pct": -50},
        )

        disp = DaemonDispatcher(PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev)))
        with self.assertRaises(ValueError):
            disp.dispatch("SetSingleFan", {"fan_name": "cpu", "mode": "custom", "pct": -50})
        res_pow = disp.dispatch("SetPowerMode", {"mode": "performance"})
        self.assertEqual(res_pow, {"ok": True, "power_mode": "extreme"})

    def test_client_custom_target_skips_live_dbus_and_timeout_safety(self) -> None:
        from unittest.mock import patch
        from gi.repository import Gio, GLib

        # Custom sysfs_root / dev_root / socket_path without explicit bus_type must NOT probe live D-Bus
        with patch.object(Gio, "bus_get_sync", side_effect=AssertionError("Must not hit live D-Bus")):
            c_custom = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), socket_path=self.sock_path)
            self.assertFalse(c_custom._dbus_available())
            self.assertEqual(c_custom.transport, "socket")
            c_only_sock = BackendClient(socket_path=self.sock_path)
            self.assertFalse(c_only_sock._dbus_available())

        # Positive _dbus_available() result is cached to avoid redundant Ping round-trips
        calls = 0

        class _PingBus:
            def call_sync(self, _bus, _path, _iface, method, _variant, _rtype, _flags, _timeout, _cancellable):
                nonlocal calls
                calls += 1
                if method == "SetPowerMode":
                    raise GLib.Error("GDBus.Error:org.freedesktop.DBus.Error.ServiceUnknown: gone")
                return GLib.Variant("(s)", (json.dumps({"ok": True}),))

        c_explicit = BackendClient(
            sysfs_root=str(self.sys), dev_root=str(self.dev), socket_path=self.sock_path, bus_type="session"
        )
        with patch.object(Gio, "bus_get_sync", return_value=_PingBus()):
            self.assertTrue(c_explicit._dbus_available())
            self.assertTrue(c_explicit._dbus_available())
            self.assertEqual(calls, 1)
            with self.assertRaises(RuntimeError):
                c_explicit._call_dbus("SetPowerMode", {"mode": "turbo"})
            # Cache invalidated on connection error
            self.assertIsNone(c_explicit._dbus_avail_cache)

        # TimeoutError on mutating socket call must NOT silently fall back to duplicate direct write
        c_sock = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), socket_path=self.sock_path)
        direct_called = False

        def _direct_mut() -> dict:
            nonlocal direct_called
            direct_called = True
            return {"ok": True}

        with patch.object(c_sock, "_call_socket", side_effect=TimeoutError("timed out")):
            with self.assertRaises(TimeoutError):
                c_sock._invoke_with_transport("SetPowerMode", {"mode": "turbo"}, _direct_mut)
            self.assertFalse(direct_called)
            # Read methods may still fall back to direct on TimeoutError
            res, transport = c_sock._invoke_with_transport("GetStatus", {}, _direct_mut)
            self.assertEqual(res, {"ok": True})
            self.assertEqual(transport, "direct")
            self.assertTrue(direct_called)

    def test_polkit_variant_signature_reply_and_async(self) -> None:
        from gi.repository import GLib

        args, reply_type, timeout_ms = _build_polkit_check_args(
            GLib, ":1.42", "org.predatorsense.Daemon.control", allow_interaction=True
        )
        self.assertEqual(args.get_type_string(), "((sa{sv})sa{ss}us)")
        self.assertEqual(reply_type.dup_string(), "((bba{ss}))")
        self.assertEqual(timeout_ms, POLKIT_TIMEOUT_INTERACTIVE_MS)
        subject, action_id, details, flags, cancel_id = args.unpack()
        self.assertEqual(subject, ("system-bus-name", {"name": ":1.42"}))
        self.assertEqual(action_id, "org.predatorsense.Daemon.control")
        self.assertEqual(details, {})
        self.assertEqual(flags, POLKIT_FLAG_ALLOW_USER_INTERACTION)
        self.assertEqual(cancel_id, "")

        _, _, ni_timeout = _build_polkit_check_args(
            GLib, ":1.42", "org.predatorsense.Daemon.settings", allow_interaction=False
        )
        self.assertEqual(ni_timeout, POLKIT_TIMEOUT_NONINTERACTIVE_MS)
        self.assertEqual(_parse_polkit_reply(GLib.Variant("((bba{ss}))", ((True, False, {}),))), (True, False))
        self.assertEqual(_parse_polkit_reply(GLib.Variant("(bba{ss})", (False, True, {}))), (False, True))

        class _FakeConn:
            def __init__(self, reply: object = None, err: Exception | None = None) -> None:
                self.reply = reply
                self.err = err
                self.calls = 0

            def call(self, _bus, _path, _iface, _method, _args, _rtype, _flags, _timeout, _cancellable, cb) -> None:
                self.calls += 1
                cb(self, object())

            def call_finish(self, _async_res: object) -> object:
                if self.err is not None:
                    raise self.err
                return self.reply

        read_results: list[tuple[bool, bool]] = []
        read_conn = _FakeConn()
        _check_polkit_async(read_conn, ":1.42", "org.predatorsense.Daemon.read", lambda a, c: read_results.append((a, c)))
        self.assertEqual(read_results, [(True, False)])
        self.assertEqual(read_conn.calls, 0)

        allow_results: list[tuple[bool, bool]] = []
        allow_conn = _FakeConn(reply=GLib.Variant("((bba{ss}))", ((True, False, {}),)))
        _check_polkit_async(allow_conn, ":1.42", "org.predatorsense.Daemon.control", lambda a, c: allow_results.append((a, c)))
        self.assertEqual(allow_results, [(True, False)])
        self.assertEqual(allow_conn.calls, 1)

        chal_results: list[tuple[bool, bool]] = []
        chal_conn = _FakeConn(reply=GLib.Variant("((bba{ss}))", ((False, True, {}),)))
        _check_polkit_async(chal_conn, ":1.42", "org.predatorsense.Daemon.control", lambda a, c: chal_results.append((a, c)))
        self.assertEqual(chal_results, [(False, True)])

        err_results: list[tuple[bool, bool]] = []
        err_conn = _FakeConn(err=RuntimeError("polkitd down"))
        _check_polkit_async(err_conn, ":1.42", "org.predatorsense.Daemon.control", lambda a, c: err_results.append((a, c)))
        self.assertEqual(err_results, [(False, False)])

    def test_dispatcher_missing_required_keys_and_client_dbus_flags(self) -> None:
        from unittest.mock import patch
        from gi.repository import Gio, GLib

        disp = DaemonDispatcher(PredatorSenseBackend(sysfs_root=str(self.sys), dev_root=str(self.dev)))
        for payload in (
            '{"method":"SetKbdBrightness","params":{}}',
            '{"method":"SetRgbEffect","params":{}}',
            '{"method":"SetLightbar","params":{}}',
        ):
            resp = json.loads(handle_socket_line(disp, payload.encode("utf-8")).decode("utf-8"))
            self.assertFalse(resp["ok"])
            self.assertEqual(resp["error"]["code"], "ValueError")

        recorded: list[tuple[str, int, int]] = []

        class _FakeBus:
            def call_sync(self, _bus, _path, _iface, method, _variant, _rtype, flags, timeout_ms, _cancellable):
                recorded.append((method, int(flags), timeout_ms))
                if method == "SetTurboLed":
                    raise GLib.Error("GDBus.Error:org.freedesktop.PolicyKit1.Error.NotAuthorized: denied")
                return GLib.Variant("(s)", (json.dumps({"ok": True}),))

        client = BackendClient(sysfs_root=str(self.sys), dev_root=str(self.dev), timeout_s=3.0)
        with patch.object(Gio, "bus_get_sync", return_value=_FakeBus()):
            client._call_dbus("GetStatus", {})
            client._call_dbus("SetPowerMode", {"mode": "turbo"})
            with self.assertRaises(PermissionError):
                client._call_dbus("SetTurboLed", {"enabled": True})

        expected_interactive = int(
            getattr(Gio.DBusCallFlags, "ALLOW_INTERACTIVE_AUTHORIZATION", Gio.DBusCallFlags.NONE)
        )
        self.assertEqual(recorded[0], ("GetStatus", int(Gio.DBusCallFlags.NONE), 3000))
        self.assertEqual(recorded[1][0], "SetPowerMode")
        self.assertEqual(recorded[1][1], expected_interactive)
        self.assertGreaterEqual(recorded[1][2], 125000)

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

"""Unified BackendClient for PredatorSense CLI and GUI.

Transport priority (real hardware only — NEVER falls back to fake/virtual device):
1. `predatorsensed` over D-Bus (`org.predatorsense.Daemon`)
2. `predatorsensed` over Unix socket (`/run/predatorsensed.sock`)
3. Direct local sysfs / hwmon / hidraw via `PredatorSenseBackend`
"""

from __future__ import annotations

import json
import os
import socket
import time
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .daemon import DBUS_IFACE, DBUS_NAME, DBUS_PATH, DEFAULT_SOCKET_PATH
from .protocol import PredatorSenseBackend


_READ_METHODS = frozenset({"Ping", "AnalyzeHardware", "GetStatus"})
_INTERACTIVE_TIMEOUT_MS = 125000
_DBUS_AVAIL_CACHE_TTL_S = 5.0


class BackendClient:
    """Single client API shared by `cli.py` and `gui.py`."""

    def __init__(
        self,
        sysfs_root: str = "/sys",
        dev_root: str = "/dev",
        socket_path: str = DEFAULT_SOCKET_PATH,
        prefer_daemon: bool = True,
        bus_type: Optional[str] = None,
        timeout_s: float = 3.0,
    ) -> None:
        self.sysfs_root = sysfs_root
        self.dev_root = dev_root
        self.socket_path = socket_path
        self.prefer_daemon = prefer_daemon
        self._explicit_bus_type = bus_type is not None
        self.bus_type = bus_type or "system"
        self.timeout_s = timeout_s
        self._has_custom_target = (
            self.sysfs_root != "/sys"
            or self.dev_root != "/dev"
            or self.socket_path != DEFAULT_SOCKET_PATH
        )
        self._direct = PredatorSenseBackend(sysfs_root=sysfs_root, dev_root=dev_root)
        self._req_seq = 0
        self._dbus_avail_cache: Optional[Tuple[bool, float]] = None

    def _dbus_available(self) -> bool:
        if not self.prefer_daemon:
            return False
        if self._has_custom_target and not self._explicit_bus_type:
            return False
        now = time.monotonic()
        if self._dbus_avail_cache is not None:
            cached_val, expires_at = self._dbus_avail_cache
            if now < expires_at:
                return cached_val
        available = False
        try:
            from gi.repository import Gio, GLib

            g_bus = Gio.BusType.SESSION if self.bus_type == "session" else Gio.BusType.SYSTEM
            conn = Gio.bus_get_sync(g_bus, None)
            res = conn.call_sync(
                DBUS_NAME,
                DBUS_PATH,
                DBUS_IFACE,
                "Ping",
                None,
                GLib.VariantType("(s)"),
                Gio.DBusCallFlags.NO_AUTO_START,
                1000,
                None,
            )
            data = json.loads(res.unpack()[0])
            available = bool(data.get("ok"))
        except Exception:
            available = False
        self._dbus_avail_cache = (available, now + _DBUS_AVAIL_CACHE_TTL_S)
        return available

    def _socket_available(self) -> bool:
        if not self.prefer_daemon or not self.socket_path:
            return False
        if not os.path.exists(self.socket_path):
            return False
        try:
            res = self._call_socket("Ping", {})
            return bool(res.get("ok"))
        except Exception:
            return False

    @property
    def transport(self) -> str:
        """Return active transport: 'dbus', 'socket', or 'direct'."""
        if self._dbus_available():
            return "dbus"
        if self._socket_available():
            return "socket"
        return "direct"

    def _call_dbus(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        from gi.repository import Gio, GLib

        g_bus = Gio.BusType.SESSION if self.bus_type == "session" else Gio.BusType.SYSTEM
        conn = Gio.bus_get_sync(g_bus, None)
        variant = self._encode_dbus_variant(GLib, method, params)
        is_read = method in _READ_METHODS
        flags = (
            Gio.DBusCallFlags.NONE
            if is_read
            else getattr(Gio.DBusCallFlags, "ALLOW_INTERACTIVE_AUTHORIZATION", Gio.DBusCallFlags.NONE)
        )
        timeout_ms = int(self.timeout_s * 1000) if is_read else max(int(self.timeout_s * 1000), _INTERACTIVE_TIMEOUT_MS)
        try:
            res = conn.call_sync(
                DBUS_NAME,
                DBUS_PATH,
                DBUS_IFACE,
                method,
                variant,
                GLib.VariantType("(s)"),
                flags,
                timeout_ms,
                None,
            )
        except GLib.Error as exc:
            msg = str(exc)
            if "PermissionDenied" in msg or "AccessDenied" in msg or "NotAuthorized" in msg:
                raise PermissionError(msg) from exc
            if "InvalidArgs" in msg:
                raise ValueError(msg) from exc
            if "NotSupported" in msg:
                raise NotImplementedError(msg) from exc
            self._dbus_avail_cache = None
            raise RuntimeError(msg) from exc
        return json.loads(res.unpack()[0])

    @staticmethod
    def _encode_dbus_variant(GLib: Any, method: str, params: Dict[str, Any]) -> Any:
        if method in ("Ping", "AnalyzeHardware", "GetStatus"):
            return None
        if method == "SetPowerMode":
            return GLib.Variant("(s)", (str(params["mode"]),))
        if method in ("SetFanMode", "SetRgbEffect", "SetRgbZones", "SetPerkeyRgb", "SetLightbar"):
            return GLib.Variant("(s)", (json.dumps(params),))
        if method == "SetSingleFan":
            pct = params.get("pct")
            return GLib.Variant("(ssi)", (str(params["fan_name"]), str(params["mode"]), -1 if pct is None else int(pct)))
        if method == "SetTurboLed":
            return GLib.Variant("(b)", (bool(params["enabled"]),))
        if method == "SetKbdBrightness":
            return GLib.Variant("(i)", (int(params["brightness"]),))
        if method == "SetSetting":
            return GLib.Variant("(ss)", (str(params["name"]), json.dumps(params.get("value"))))
        raise ValueError(f"Unsupported D-Bus method {method!r}")

    def _call_socket(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        self._req_seq += 1
        req = json.dumps({"id": self._req_seq, "method": method, "params": params}) + "\n"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout_s)
        try:
            sock.connect(self.socket_path)
            sock.sendall(req.encode("utf-8"))
            chunks = bytearray()
            while b"\n" not in chunks:
                part = sock.recv(65536)
                if not part:
                    break
                chunks.extend(part)
        finally:
            sock.close()

        if not chunks:
            raise RuntimeError("Empty response from predatorsensed socket")
        line = bytes(chunks).split(b"\n", 1)[0]
        resp = json.loads(line.decode("utf-8"))
        if not resp.get("ok"):
            err = resp.get("error") or {}
            code = err.get("code", "RuntimeError")
            msg = err.get("message", "Unknown daemon error")
            if code == "PermissionError":
                raise PermissionError(msg)
            if code == "ValueError":
                raise ValueError(msg)
            if code == "NotImplementedError":
                raise NotImplementedError(msg)
            if code == "TypeError":
                raise TypeError(msg)
            raise RuntimeError(msg)
        return resp["result"]

    def _invoke_with_transport(
        self, method: str, params: Optional[Dict[str, Any]], direct_fn: Any
    ) -> Tuple[Any, str]:
        p = params or {}
        if self.prefer_daemon:
            if self._dbus_available():
                return self._call_dbus(method, p), "dbus"
            if self.socket_path and os.path.exists(self.socket_path) and os.access(self.socket_path, os.R_OK | os.W_OK):
                try:
                    return self._call_socket(method, p), "socket"
                except (FileNotFoundError, ConnectionRefusedError):
                    # Fall back to direct if daemon socket isn't reachable
                    pass
                except TimeoutError:
                    # Never silently replay mutating requests directly after a socket timeout
                    if method not in _READ_METHODS:
                        raise
        return direct_fn(), "direct"

    def _invoke(self, method: str, params: Optional[Dict[str, Any]], direct_fn: Any) -> Any:
        result, _ = self._invoke_with_transport(method, params, direct_fn)
        return result

    # ---- Public API shared by GUI & CLI ----

    def ping(self) -> Dict[str, Any]:
        if self._dbus_available():
            res = self._call_dbus("Ping", {})
            res["transport"] = "dbus"
            return res
        if self._socket_available():
            res = self._call_socket("Ping", {})
            res["transport"] = "socket"
            return res
        return {"ok": True, "version": __version__, "pid": None, "transport": "direct"}

    def analyze_hardware(self) -> Dict[str, Any]:
        return self._invoke("AnalyzeHardware", {}, self._direct.analyze_hardware)

    def get_capabilities(self) -> Dict[str, Any]:
        return self.analyze_hardware()

    def get_status(self) -> Dict[str, Any]:
        def _direct() -> Dict[str, Any]:
            st = self._direct.get_status().to_dict()
            st["transport"] = "direct"
            return st

        res, active_transport = self._invoke_with_transport("GetStatus", {}, _direct)
        if "transport" not in res or res["transport"] == "direct":
            res["transport"] = active_transport
        return res

    def set_power_mode(self, mode: str) -> Dict[str, Any]:
        return self._invoke(
            "SetPowerMode",
            {"mode": mode},
            lambda: (self._direct.set_power_mode(mode), {"ok": True, "power_mode": mode})[1],
        )

    def set_fan_mode(
        self,
        mode: str,
        cpu_pct: Optional[int] = None,
        gpu_pct: Optional[int] = None,
        speeds: Optional[Dict[str, int]] = None,
        fan_modes: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"mode": mode}
        if cpu_pct is not None:
            params["cpu_pct"] = cpu_pct
        if gpu_pct is not None:
            params["gpu_pct"] = gpu_pct
        if speeds is not None:
            params["speeds"] = speeds
        if fan_modes is not None:
            params["fan_modes"] = fan_modes
        return self._invoke(
            "SetFanMode",
            params,
            lambda: (
                self._direct.set_fan_mode(mode, cpu_pct=cpu_pct, gpu_pct=gpu_pct, speeds=speeds, fan_modes=fan_modes),
                {"ok": True},
            )[1],
        )

    def set_single_fan(self, fan_name: str, mode: str, pct: Optional[int] = None) -> Dict[str, Any]:
        return self._invoke(
            "SetSingleFan",
            {"fan_name": fan_name, "mode": mode, "pct": pct},
            lambda: (self._direct.set_single_fan(fan_name, mode, pct=pct), {"ok": True})[1],
        )

    def set_turbo_led(self, enabled: bool) -> Dict[str, Any]:
        return self._invoke(
            "SetTurboLed",
            {"enabled": bool(enabled)},
            lambda: (self._direct.set_turbo_led(bool(enabled)), {"ok": True})[1],
        )

    def set_kbd_brightness(self, brightness: int) -> Dict[str, Any]:
        return self._invoke(
            "SetKbdBrightness",
            {"brightness": int(brightness)},
            lambda: (self._direct.set_kbd_brightness(int(brightness)), {"ok": True})[1],
        )

    def set_rgb_effect(
        self,
        mode: str,
        speed: int = 5,
        brightness: int = 100,
        direction: str = "rtl",
        rgb: Tuple[int, int, int] = (0, 200, 255),
        target: str = "auto",
    ) -> Dict[str, Any]:
        params = {
            "mode": mode,
            "speed": speed,
            "brightness": brightness,
            "direction": direction,
            "rgb": list(rgb),
            "target": target,
        }
        return self._invoke(
            "SetRgbEffect",
            params,
            lambda: (
                self._direct.set_rgb_effect(
                    mode, speed=speed, brightness=brightness, direction=direction, rgb=rgb, target=target
                ),
                {"ok": True},
            )[1],
        )

    def set_rgb_zones(
        self,
        zones: List[Tuple[int, int, int]],
        brightness: int = 100,
        target: str = "auto",
    ) -> Dict[str, Any]:
        params = {"zones": [list(z) for z in zones], "brightness": brightness, "target": target}
        return self._invoke(
            "SetRgbZones",
            params,
            lambda: (self._direct.set_rgb_zones(zones, brightness=brightness, target=target), {"ok": True})[1],
        )

    def set_perkey_rgb(
        self,
        matrix_rgb: Optional[bytes] = None,
        layout: str = "matrix",
        colors: Optional[List[Tuple[int, int, int]]] = None,
        fill_rgb: Optional[Tuple[int, int, int]] = None,
        clear: bool = False,
        brightness: int = 100,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"layout": layout, "brightness": int(brightness)}
        if clear:
            params["clear"] = True
        elif colors is not None:
            params["colors"] = [list(c) for c in colors]
        elif fill_rgb is not None:
            params["fill_rgb"] = list(fill_rgb)
        elif matrix_rgb is not None:
            params["matrix_hex"] = matrix_rgb.hex()
        else:
            raise ValueError("Provide matrix_rgb, colors, fill_rgb, or clear")

        effective_fill = (0, 0, 0) if clear else fill_rgb
        effective_bright = 0 if clear else int(brightness)
        return self._invoke(
            "SetPerkeyRgb",
            params,
            lambda: {
                "ok": True,
                "chunks": self._direct.set_perkey_rgb(
                    matrix_rgb=matrix_rgb,
                    layout=layout,
                    colors=colors,
                    fill_rgb=effective_fill,
                    brightness=effective_bright,
                ),
            },
        )

    def set_lightbar(
        self,
        mode: str,
        rgb: Tuple[int, int, int] = (0, 200, 255),
        speed: int = 5,
        brightness: int = 100,
        direction: str = "rtl",
        zones: Optional[List[Tuple[int, int, int]]] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "mode": mode,
            "rgb": list(rgb),
            "speed": speed,
            "brightness": brightness,
            "direction": direction,
        }
        if zones is not None:
            params["zones"] = [list(z) for z in zones]
        return self._invoke(
            "SetLightbar",
            params,
            lambda: (
                self._direct.set_lightbar(
                    mode, rgb=rgb, speed=speed, brightness=brightness, direction=direction, zones=zones
                ),
                {"ok": True},
            )[1],
        )

    def set_setting(self, name: str, value: Any) -> Dict[str, Any]:
        return self._invoke(
            "SetSetting",
            {"name": name, "value": value},
            lambda: (self._direct.set_setting(name, value), {"ok": True, "setting": name})[1],
        )

    @staticmethod
    def load_presets() -> Dict[str, dict]:
        return PredatorSenseBackend.load_presets()

    @staticmethod
    def save_preset(name: str, data: dict) -> None:
        PredatorSenseBackend.save_preset(name, data)

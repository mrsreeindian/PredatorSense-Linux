"""Resource-efficient PredatorSense Linux system daemon (`predatorsensed`).

Exposes:
- System D-Bus service `org.predatorsense.Daemon` at `/org/predatorsense/Daemon` via GLib Gio GDBus
- Unix domain socket `/run/predatorsensed.sock` (0660 root:wheel/video or 0666 fallback)

Zero busy polling: sleeps in GLib/epoll event loop at ~0% CPU when idle and wakes
only on D-Bus calls, Unix socket requests, or termination signals.
"""

from __future__ import annotations

import argparse
import grp
import json
import logging
import os
import pwd
import selectors
import signal
import socket
import struct
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from . import __version__
from .hotkey import _INPUT_EVENT_FMT, _INPUT_EVENT_SIZE, find_predator_input_devices, is_predator_key_event
from .protocol import PredatorSenseBackend, normalize_power_mode

DBUS_NAME = "org.predatorsense.Daemon"
DBUS_PATH = "/org/predatorsense/Daemon"
DBUS_IFACE = "org.predatorsense.Daemon"
DEFAULT_SOCKET_PATH = os.environ.get("PREDATORSENSE_SOCKET", "/run/predatorsensed.sock")
MAX_SOCKET_LINE_BYTES = 131072  # 128 KiB guard against malformed/oversized payloads

LOG = logging.getLogger("predatorsensed")

DBUS_INTROSPECTION_XML = f"""<!DOCTYPE node PUBLIC "-//freedesktop//DTD D-BUS Object Introspection 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/introspect.dtd">
<node>
  <interface name="{DBUS_IFACE}">
    <method name="Ping">
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="AnalyzeHardware">
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="GetStatus">
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetPowerMode">
      <arg type="s" name="mode" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetFanMode">
      <arg type="s" name="payload_json" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetSingleFan">
      <arg type="s" name="fan_name" direction="in"/>
      <arg type="s" name="mode" direction="in"/>
      <arg type="i" name="pct" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetTurboLed">
      <arg type="b" name="enabled" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetKbdBrightness">
      <arg type="i" name="brightness" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetRgbEffect">
      <arg type="s" name="payload_json" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetRgbZones">
      <arg type="s" name="payload_json" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetPerkeyRgb">
      <arg type="s" name="payload_json" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetLightbar">
      <arg type="s" name="payload_json" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <method name="SetSetting">
      <arg type="s" name="name" direction="in"/>
      <arg type="s" name="value_json" direction="in"/>
      <arg type="s" name="result" direction="out"/>
    </method>
    <signal name="HotkeyPressed">
      <arg type="s" name="key"/>
    </signal>
  </interface>
</node>
"""

_POLKIT_ACTION_MAP: Dict[str, str] = {
    "Ping": "org.predatorsense.Daemon.read",
    "AnalyzeHardware": "org.predatorsense.Daemon.read",
    "GetStatus": "org.predatorsense.Daemon.read",
    "SetPowerMode": "org.predatorsense.Daemon.control",
    "SetFanMode": "org.predatorsense.Daemon.control",
    "SetSingleFan": "org.predatorsense.Daemon.control",
    "SetTurboLed": "org.predatorsense.Daemon.control",
    "SetKbdBrightness": "org.predatorsense.Daemon.control",
    "SetRgbEffect": "org.predatorsense.Daemon.control",
    "SetRgbZones": "org.predatorsense.Daemon.control",
    "SetPerkeyRgb": "org.predatorsense.Daemon.control",
    "SetLightbar": "org.predatorsense.Daemon.control",
    "SetSetting": "org.predatorsense.Daemon.settings",
}


class DaemonDispatcher:
    """Stateless JSON/method dispatcher routing requests to PredatorSenseBackend."""

    def __init__(self, backend: PredatorSenseBackend) -> None:
        self.backend = backend

    def dispatch(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        p = params or {}
        if method == "Ping":
            return {"ok": True, "version": __version__, "pid": os.getpid()}
        if method == "AnalyzeHardware":
            return self.backend.analyze_hardware()
        if method == "GetStatus":
            return self.backend.get_status().to_dict()
        if method == "SetPowerMode":
            mode = p.get("mode")
            if not isinstance(mode, str) or not mode:
                raise ValueError("'mode' must be a non-empty string")
            self.backend.set_power_mode(mode)
            wmi_dir = self.backend.find_wmi_dir()
            avail: list[str] = []
            if wmi_dir is not None:
                raw = self.backend._read_str(wmi_dir / "available_power_modes") or ""
                avail = [x.lower() for x in raw.split() if x]
            return {"ok": True, "power_mode": normalize_power_mode(mode, avail or None)}
        if method == "SetFanMode":
            mode = p.get("mode", "auto")
            if not isinstance(mode, str):
                raise ValueError("'mode' must be a string")
            self.backend.set_fan_mode(
                mode=mode,
                cpu_pct=p.get("cpu_pct"),
                gpu_pct=p.get("gpu_pct"),
                speeds=p.get("speeds"),
                fan_modes=p.get("fan_modes"),
            )
            return {"ok": True}
        if method == "SetSingleFan":
            fan_name = p.get("fan_name")
            mode = p.get("mode")
            pct = p.get("pct")
            if not isinstance(fan_name, str) or not isinstance(mode, str):
                raise ValueError("'fan_name' and 'mode' must be strings")
            self.backend.set_single_fan(fan_name, mode, pct=int(pct) if pct is not None else None)
            return {"ok": True}
        if method == "SetTurboLed":
            self.backend.set_turbo_led(bool(p.get("enabled")))
            return {"ok": True}
        if method == "SetKbdBrightness":
            if "brightness" not in p:
                raise ValueError("'brightness' is required")
            self.backend.set_kbd_brightness(int(p["brightness"]))
            return {"ok": True}
        if method == "SetRgbEffect":
            if "mode" not in p:
                raise ValueError("'mode' is required")
            rgb_raw = p.get("rgb", [0, 200, 255])
            if not (isinstance(rgb_raw, (list, tuple)) and len(rgb_raw) == 3):
                raise ValueError("'rgb' must be a 3-element list")
            self.backend.set_rgb_effect(
                mode=str(p["mode"]),
                speed=int(p.get("speed", 5)),
                brightness=int(p.get("brightness", 100)),
                direction=str(p.get("direction", "rtl")),
                rgb=(int(rgb_raw[0]), int(rgb_raw[1]), int(rgb_raw[2])),
                target=str(p.get("target", "auto")),
            )
            return {"ok": True}
        if method == "SetRgbZones":
            zones_raw = p.get("zones")
            if not isinstance(zones_raw, list) or len(zones_raw) != 4:
                raise ValueError("'zones' must be a list of 4 [r, g, b] lists")
            if any(not isinstance(z, (list, tuple)) or len(z) != 3 for z in zones_raw):
                raise ValueError("each zone in 'zones' must be a 3-element [r, g, b] list")
            zones = [(int(z[0]), int(z[1]), int(z[2])) for z in zones_raw]
            self.backend.set_rgb_zones(
                zones=zones,
                brightness=int(p.get("brightness", 100)),
                target=str(p.get("target", "auto")),
            )
            return {"ok": True}
        if method == "SetPerkeyRgb":
            layout = str(p.get("layout", "matrix"))
            brightness = int(p.get("brightness", 100))
            matrix_hex = p.get("matrix_hex")
            colors_raw = p.get("colors")
            fill_raw = p.get("fill_rgb")
            clear = bool(p.get("clear", False))

            if clear:
                fill_raw = [0, 0, 0]

            if colors_raw is not None:
                if not isinstance(colors_raw, list) or any(
                    not isinstance(c, (list, tuple)) or len(c) != 3 for c in colors_raw
                ):
                    raise ValueError("'colors' must be a list of [r, g, b] lists")
                colors = [(int(c[0]), int(c[1]), int(c[2])) for c in colors_raw]
                chunks = self.backend.set_perkey_rgb(
                    layout=layout,
                    colors=colors,
                    brightness=brightness,
                )
            elif fill_raw is not None:
                if not (isinstance(fill_raw, (list, tuple)) and len(fill_raw) == 3):
                    raise ValueError("'fill_rgb' must be a 3-element [r, g, b] list")
                chunks = self.backend.set_perkey_rgb(
                    layout=layout,
                    fill_rgb=(int(fill_raw[0]), int(fill_raw[1]), int(fill_raw[2])),
                    brightness=brightness,
                )
            elif matrix_hex is not None:
                if not isinstance(matrix_hex, str):
                    raise ValueError("'matrix_hex' must be a hex string")
                chunks = self.backend.set_perkey_rgb(
                    bytes.fromhex(matrix_hex),
                    layout=layout,
                    brightness=brightness,
                )
            else:
                raise ValueError("Provide 'matrix_hex', 'colors', 'fill_rgb', or 'clear' for SetPerkeyRgb")
            return {"ok": True, "chunks": chunks}
        if method == "SetLightbar":
            if "mode" not in p:
                raise ValueError("'mode' is required")
            rgb_raw = p.get("rgb", [0, 200, 255])
            if not (isinstance(rgb_raw, (list, tuple)) and len(rgb_raw) == 3):
                raise ValueError("'rgb' must be a 3-element list")
            zones_raw = p.get("zones")
            if zones_raw is not None:
                if not isinstance(zones_raw, list) or any(
                    not isinstance(z, (list, tuple)) or len(z) != 3 for z in zones_raw
                ):
                    raise ValueError("'zones' must be a list of [r, g, b] lists")
            zones = (
                [(int(z[0]), int(z[1]), int(z[2])) for z in zones_raw]
                if isinstance(zones_raw, list)
                else None
            )
            self.backend.set_lightbar(
                mode=str(p["mode"]),
                rgb=(int(rgb_raw[0]), int(rgb_raw[1]), int(rgb_raw[2])),
                speed=int(p.get("speed", 5)),
                brightness=int(p.get("brightness", 100)),
                direction=str(p.get("direction", "rtl")),
                zones=zones,
            )
            return {"ok": True}
        if method == "SetSetting":
            name = p.get("name")
            if not isinstance(name, str) or not name:
                raise ValueError("'name' must be a non-empty string")
            self.backend.set_setting(name, p.get("value"))
            return {"ok": True, "setting": name}
        raise ValueError(f"Unknown RPC method: {method!r}")


def _format_error_payload(req_id: Any, exc: Exception) -> bytes:
    payload = {
        "id": req_id,
        "ok": False,
        "error": {
            "code": type(exc).__name__,
            "message": str(exc),
        },
    }
    return (json.dumps(payload) + "\n").encode("utf-8")


_SOCKET_ADMIN_GROUPS = ("predatorsense", "wheel", "sudo")


def _get_peer_cred(conn: socket.socket) -> Optional[Tuple[int, int, int]]:
    """Return Linux SO_PEERCRED (pid, uid, gid) for a Unix domain socket peer, or None."""
    if not hasattr(socket, "SO_PEERCRED"):
        return None
    try:
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, gid = struct.unpack("3i", raw)
        return int(pid), int(uid), int(gid)
    except OSError:
        return None


def _is_uid_in_admin_groups(uid: int, gid: int, groups: Tuple[str, ...] = _SOCKET_ADMIN_GROUPS) -> bool:
    """Return True if uid/gid belongs to an authorized daemon socket admin group."""
    try:
        pw = pwd.getpwuid(uid)
        username = pw.pw_name
        user_gids = {gid, pw.pw_gid}
    except KeyError:
        username = None
        user_gids = {gid}

    for group_name in groups:
        try:
            gr = grp.getgrnam(group_name)
        except KeyError:
            continue
        if gr.gr_gid in user_gids:
            return True
        if username is not None and username in gr.gr_mem:
            return True
    return False


def _is_socket_peer_authorized(
    peer: Optional[Tuple[int, int, int]],
    action_id: str,
    daemon_euid: int,
    socket_mode: Optional[int],
) -> bool:
    """Authorize a Unix socket peer before executing mutating RPCs."""
    if action_id.endswith(".read") or socket_mode is not None:
        return True
    if peer is None:
        return daemon_euid != 0
    _pid, uid, gid = peer
    if uid == 0 or uid == daemon_euid:
        return True
    return _is_uid_in_admin_groups(uid, gid)


def handle_socket_line(
    dispatcher: DaemonDispatcher,
    raw_line: bytes,
    peer_cred: Optional[Tuple[int, int, int]] = None,
    socket_mode: Optional[int] = None,
    daemon_euid: Optional[int] = None,
) -> bytes:
    """Parse one newline-delimited JSON-RPC request and return serialized response bytes."""
    if len(raw_line) > MAX_SOCKET_LINE_BYTES:
        return _format_error_payload(None, ValueError("Request exceeds maximum size"))
    try:
        req = json.loads(raw_line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _format_error_payload(None, ValueError(f"Malformed JSON payload: {exc}"))
    if not isinstance(req, dict):
        return _format_error_payload(None, ValueError("Request must be a JSON object"))
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params")
    if not isinstance(method, str) or not method:
        return _format_error_payload(req_id, ValueError("'method' must be a non-empty string"))
    if params is not None and not isinstance(params, dict):
        return _format_error_payload(req_id, ValueError("'params' must be a JSON object"))

    euid = os.geteuid() if daemon_euid is None else daemon_euid
    action_id = _POLKIT_ACTION_MAP.get(method, "org.predatorsense.Daemon.control")
    if peer_cred is not None and not _is_socket_peer_authorized(peer_cred, action_id, euid, socket_mode):
        LOG.warning("Unix socket peer uid=%s pid=%s denied for %s (%s)", peer_cred[1], peer_cred[0], method, action_id)
        return _format_error_payload(
            req_id,
            PermissionError(f"Unix socket peer uid={peer_cred[1]} is not authorized for {action_id}"),
        )

    try:
        res = dispatcher.dispatch(method, params)
        return (json.dumps({"id": req_id, "ok": True, "result": res}) + "\n").encode("utf-8")
    except Exception as exc:
        return _format_error_payload(req_id, exc)


def _create_unix_socket(socket_path: str, socket_mode: Optional[int] = None) -> socket.socket:
    path = Path(socket_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(path):
        path.unlink()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(32)
    srv.setblocking(False)

    if socket_mode is not None:
        os.chmod(path, socket_mode)
    elif os.geteuid() == 0:
        applied = False
        for group_name in _SOCKET_ADMIN_GROUPS:
            try:
                gid = grp.getgrnam(group_name).gr_gid
                os.chown(path, 0, gid)
                os.chmod(path, 0o660)
                applied = True
                break
            except (KeyError, OSError):
                continue
        if not applied:
            os.chmod(path, 0o600)
    else:
        os.chmod(path, 0o600)
    return srv


class UnixSocketServer:
    """Event-driven non-blocking Unix domain socket server (0% idle CPU)."""

    def __init__(
        self,
        socket_path: str,
        dispatcher: DaemonDispatcher,
        socket_mode: Optional[int] = None,
    ) -> None:
        self.socket_path = socket_path
        self.dispatcher = dispatcher
        self.socket_mode = socket_mode
        self.server_sock: Optional[socket.socket] = None
        self._buffers: Dict[int, bytearray] = {}
        self._clients: Dict[int, socket.socket] = {}
        self._peer_creds: Dict[int, Optional[Tuple[int, int, int]]] = {}

    def start(self) -> int:
        self.server_sock = _create_unix_socket(self.socket_path, self.socket_mode)
        return self.server_sock.fileno()

    def accept_one(self) -> Optional[socket.socket]:
        if self.server_sock is None:
            return None
        try:
            conn, _ = self.server_sock.accept()
        except BlockingIOError:
            return None
        conn.setblocking(False)
        fd = conn.fileno()
        self._clients[fd] = conn
        self._buffers[fd] = bytearray()
        self._peer_creds[fd] = _get_peer_cred(conn)
        return conn

    def handle_client_readable(self, conn: socket.socket) -> bool:
        """Read available bytes, process complete lines, return False if connection closed."""
        fd = conn.fileno()
        buf = self._buffers.get(fd)
        if buf is None:
            return False
        try:
            chunk = conn.recv(65536)
        except OSError:
            self._close_client(fd)
            return False
        if not chunk:
            self._close_client(fd)
            return False
        buf.extend(chunk)
        if len(buf) > MAX_SOCKET_LINE_BYTES * 2 and b"\n" not in buf:
            try:
                conn.sendall(_format_error_payload(None, ValueError("Line too long")))
            except OSError:
                pass
            self._close_client(fd)
            return False

        peer_cred = self._peer_creds.get(fd)
        while b"\n" in buf:
            idx = buf.index(b"\n")
            line = bytes(buf[:idx]).strip()
            del buf[: idx + 1]
            if not line:
                continue
            resp = handle_socket_line(
                self.dispatcher,
                line,
                peer_cred=peer_cred,
                socket_mode=self.socket_mode,
            )
            try:
                conn.sendall(resp)
            except OSError:
                self._close_client(fd)
                return False
        return True

    def _close_client(self, fd: int) -> None:
        self._buffers.pop(fd, None)
        self._peer_creds.pop(fd, None)
        conn = self._clients.pop(fd, None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        for fd in list(self._clients):
            self._close_client(fd)
        if self.server_sock is not None:
            try:
                self.server_sock.close()
            except OSError:
                pass
            self.server_sock = None
        try:
            p = Path(self.socket_path)
            if os.path.lexists(p):
                p.unlink()
        except OSError:
            pass


POLKIT_BUS_NAME = "org.freedesktop.PolicyKit1"
POLKIT_OBJECT_PATH = "/org/freedesktop/PolicyKit1/Authority"
POLKIT_INTERFACE = "org.freedesktop.PolicyKit1.Authority"
POLKIT_FLAG_ALLOW_USER_INTERACTION = 1
POLKIT_TIMEOUT_INTERACTIVE_MS = 120000
POLKIT_TIMEOUT_NONINTERACTIVE_MS = 5000
POLKIT_CACHE_TTL_S = 15.0


class PolkitAuthCache:
    """Short-TTL cache of positive PolicyKit authorizations to prevent polkitd spam on 15-30 FPS updates."""

    def __init__(self, ttl_s: float = POLKIT_CACHE_TTL_S) -> None:
        self.ttl_s = ttl_s
        self._entries: Dict[Tuple[str, str], float] = {}

    def is_authorized(self, sender: str, action_id: str, now: Optional[float] = None) -> bool:
        key = (sender, action_id)
        expiry = self._entries.get(key)
        if expiry is None:
            return False
        ts = time.monotonic() if now is None else now
        if ts >= expiry:
            self._entries.pop(key, None)
            return False
        return True

    def record(self, sender: str, action_id: str, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else now
        if len(self._entries) > 128:
            expired = [k for k, exp in self._entries.items() if ts >= exp]
            for k in expired:
                self._entries.pop(k, None)
        self._entries[(sender, action_id)] = ts + self.ttl_s

    def invalidate_sender(self, sender: str) -> None:
        if not sender:
            return
        for key in [k for k in self._entries if k[0] == sender]:
            self._entries.pop(key, None)


def _build_polkit_check_args(
    glib: Any,
    sender: str,
    action_id: str,
    allow_interaction: bool = True,
) -> Tuple[Any, Any, int]:
    """Build CheckAuthorization D-Bus arguments, reply VariantType, and timeout."""
    flags = POLKIT_FLAG_ALLOW_USER_INTERACTION if allow_interaction else 0
    timeout_ms = POLKIT_TIMEOUT_INTERACTIVE_MS if allow_interaction else POLKIT_TIMEOUT_NONINTERACTIVE_MS
    args = glib.Variant(
        "((sa{sv})sa{ss}us)",
        (
            ("system-bus-name", {"name": glib.Variant("s", sender)}),
            action_id,
            {},
            flags,
            "",
        ),
    )
    reply_type = glib.VariantType("((bba{ss}))")
    return args, reply_type, timeout_ms


def _parse_polkit_reply(res: Any) -> Tuple[bool, bool]:
    """Unpack CheckAuthorization reply `((bba{ss}))` into (is_authorized, is_challenge)."""
    unpacked = res.unpack()
    inner = unpacked[0] if len(unpacked) == 1 and isinstance(unpacked[0], tuple) else unpacked
    is_authorized, is_challenge, _details = inner
    return bool(is_authorized), bool(is_challenge)


def _check_polkit(
    connection: Any,
    sender: str,
    action_id: str,
    allow_interaction: bool = True,
) -> bool:
    """Verify PolicyKit authorization on System D-Bus synchronously (fails closed on denial)."""
    if action_id.endswith(".read"):
        return True
    try:
        from gi.repository import Gio, GLib

        args, reply_type, timeout_ms = _build_polkit_check_args(
            GLib, sender, action_id, allow_interaction=allow_interaction
        )
        res = connection.call_sync(
            POLKIT_BUS_NAME,
            POLKIT_OBJECT_PATH,
            POLKIT_INTERFACE,
            "CheckAuthorization",
            args,
            reply_type,
            Gio.DBusCallFlags.NONE,
            timeout_ms,
            None,
        )
        is_authorized, is_challenge = _parse_polkit_reply(res)
        if not is_authorized:
            LOG.info("PolicyKit denied %s for %s (is_challenge=%s)", action_id, sender, is_challenge)
        return is_authorized
    except Exception as exc:
        LOG.warning("PolicyKit check failed for %s (%s): %s", sender, action_id, exc)
        return False


def _check_polkit_async(
    connection: Any,
    sender: str,
    action_id: str,
    callback: Callable[[bool, bool], None],
    allow_interaction: bool = True,
) -> None:
    """Verify PolicyKit authorization asynchronously so interactive prompts never block the loop."""
    if action_id.endswith(".read"):
        callback(True, False)
        return
    if not hasattr(connection, "call"):
        callback(_check_polkit(connection, sender, action_id, allow_interaction=allow_interaction), False)
        return
    try:
        from gi.repository import Gio, GLib

        args, reply_type, timeout_ms = _build_polkit_check_args(
            GLib, sender, action_id, allow_interaction=allow_interaction
        )

        def _on_reply(conn: Any, async_res: Any) -> None:
            try:
                res = conn.call_finish(async_res)
                is_authorized, is_challenge = _parse_polkit_reply(res)
                if not is_authorized:
                    LOG.info("PolicyKit denied %s for %s (is_challenge=%s)", action_id, sender, is_challenge)
                callback(is_authorized, is_challenge)
            except Exception as exc:
                LOG.warning("PolicyKit check failed for %s (%s): %s", sender, action_id, exc)
                callback(False, False)

        connection.call(
            POLKIT_BUS_NAME,
            POLKIT_OBJECT_PATH,
            POLKIT_INTERFACE,
            "CheckAuthorization",
            args,
            reply_type,
            Gio.DBusCallFlags.NONE,
            timeout_ms,
            None,
            _on_reply,
        )
    except Exception as exc:
        LOG.warning("PolicyKit async dispatch failed for %s (%s): %s", sender, action_id, exc)
        callback(False, False)


def _extract_dbus_params(method: str, params_variant: Any) -> Dict[str, Any]:
    args = params_variant.unpack()
    if method in ("Ping", "AnalyzeHardware", "GetStatus"):
        return {}
    if method == "SetPowerMode":
        return {"mode": args[0]}
    if method in ("SetFanMode", "SetRgbEffect", "SetRgbZones", "SetPerkeyRgb", "SetLightbar"):
        parsed = json.loads(args[0])
        if not isinstance(parsed, dict):
            raise ValueError("D-Bus JSON payload must decode to an object")
        return parsed
    if method == "SetSingleFan":
        return {"fan_name": args[0], "mode": args[1], "pct": None if args[2] == -1 else args[2]}
    if method == "SetTurboLed":
        return {"enabled": bool(args[0])}
    if method == "SetKbdBrightness":
        return {"brightness": int(args[0])}
    if method == "SetSetting":
        return {"name": args[0], "value": json.loads(args[1])}
    raise ValueError(f"Unsupported D-Bus method {method!r}")


class PredatorSenseDaemon:
    """Combined GLib GDBus + Unix domain socket service with 0% idle CPU."""

    def __init__(
        self,
        sysfs_root: str = "/sys",
        dev_root: str = "/dev",
        socket_path: Optional[str] = DEFAULT_SOCKET_PATH,
        socket_mode: Optional[int] = None,
        enable_dbus: bool = True,
        bus_type: str = "system",
        enable_polkit: bool = True,
    ) -> None:
        self.backend = PredatorSenseBackend(sysfs_root=sysfs_root, dev_root=dev_root)
        self.dispatcher = DaemonDispatcher(self.backend)
        self.socket_path = socket_path
        self.socket_mode = socket_mode
        self.enable_dbus = enable_dbus
        self.bus_type = bus_type
        self.enable_polkit = enable_polkit and bus_type == "system"
        self.unix_server: Optional[UnixSocketServer] = (
            UnixSocketServer(socket_path, self.dispatcher, socket_mode=socket_mode)
            if socket_path
            else None
        )
        self._loop: Any = None
        self._stop_requested = False
        self._bus_owner_id: Optional[int] = None
        self._reg_id: Optional[int] = None
        self._wake_r: Optional[int] = None
        self._wake_w: Optional[int] = None

    def stop(self) -> None:
        self._stop_requested = True
        if self._wake_w is not None:
            try:
                os.write(self._wake_w, b"\x01")
            except OSError:
                pass
        if self._loop is not None:
            try:
                from gi.repository import GLib

                GLib.idle_add(self._loop.quit)
            except Exception:
                self._loop.quit()

    def run_socket_only_loop(self, on_ready: Optional[Callable[[], None]] = None) -> None:
        """Pure-stdlib selectors event loop (used when D-Bus is disabled or Gio unavailable)."""
        if self.unix_server is None:
            raise RuntimeError("Unix socket path must be configured for socket-only mode")
        sel = selectors.DefaultSelector()
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)
        self.unix_server.start()
        assert self.unix_server.server_sock is not None
        sel.register(self.unix_server.server_sock, selectors.EVENT_READ, data=None)
        sel.register(self._wake_r, selectors.EVENT_READ, data="wake")
        if on_ready:
            on_ready()
        try:
            while not self._stop_requested:
                events = sel.select(timeout=None)
                for key, _ in events:
                    if key.data == "wake":
                        try:
                            os.read(self._wake_r, 64)
                        except OSError:
                            pass
                        continue
                    if key.data is None:
                        conn = self.unix_server.accept_one()
                        if conn is not None:
                            sel.register(conn, selectors.EVENT_READ, data=conn)
                    else:
                        conn = key.data
                        alive = self.unix_server.handle_client_readable(conn)
                        if not alive:
                            try:
                                sel.unregister(conn)
                            except Exception:
                                pass
        finally:
            sel.close()
            for fd in (self._wake_r, self._wake_w):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self._wake_r = None
            self._wake_w = None
            self.unix_server.close()

    def run(self, on_ready: Optional[Callable[[], None]] = None) -> None:
        if not self.enable_dbus:
            self.run_socket_only_loop(on_ready=on_ready)
            return

        from gi.repository import Gio, GLib

        node_info = Gio.DBusNodeInfo.new_for_xml(DBUS_INTROSPECTION_XML)
        iface_info = node_info.interfaces[0]
        loop = GLib.MainLoop()
        self._loop = loop
        watches: list[int] = []
        polkit_cache = PolkitAuthCache()
        bus_conn_ref: list[Any] = []
        name_watch_id: list[Optional[int]] = [None]

        if self.unix_server is not None:
            srv_fd = self.unix_server.start()

            def _on_client_io(fd: int, cond: int, conn: socket.socket) -> bool:
                if cond & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
                    self.unix_server._close_client(fd)  # type: ignore[union-attr]
                    return False
                return self.unix_server.handle_client_readable(conn)  # type: ignore[union-attr]

            def _on_accept_io(_fd: int, _cond: int) -> bool:
                conn = self.unix_server.accept_one()  # type: ignore[union-attr]
                if conn is not None:
                    wid = GLib.io_add_watch(
                        conn.fileno(),
                        GLib.PRIORITY_DEFAULT,
                        GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                        _on_client_io,
                        conn,
                    )
                    watches.append(wid)
                return True

            watches.append(
                GLib.io_add_watch(srv_fd, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN, _on_accept_io)
            )

        def _dispatch_invocation(method_name: str, parameters: Any, invocation: Any) -> None:
            try:
                params = _extract_dbus_params(method_name, parameters)
                result = self.dispatcher.dispatch(method_name, params)
                invocation.return_value(GLib.Variant("(s)", (json.dumps(result),)))
            except PermissionError as exc:
                invocation.return_dbus_error(f"{DBUS_IFACE}.Error.PermissionDenied", str(exc))
            except ValueError as exc:
                invocation.return_dbus_error(f"{DBUS_IFACE}.Error.InvalidArgs", str(exc))
            except NotImplementedError as exc:
                invocation.return_dbus_error(f"{DBUS_IFACE}.Error.NotSupported", str(exc))
            except Exception as exc:
                invocation.return_dbus_error(f"{DBUS_IFACE}.Error.Failed", str(exc))

        def _on_method_call(
            connection: Any,
            sender: str,
            _object_path: str,
            _interface_name: str,
            method_name: str,
            parameters: Any,
            invocation: Any,
        ) -> None:
            if not self.enable_polkit:
                _dispatch_invocation(method_name, parameters, invocation)
                return

            action_id = _POLKIT_ACTION_MAP.get(method_name, "org.predatorsense.Daemon.control")
            if action_id.endswith(".read") or polkit_cache.is_authorized(sender, action_id):
                _dispatch_invocation(method_name, parameters, invocation)
                return

            def _on_polkit_done(is_authorized: bool, is_challenge: bool) -> None:
                if not is_authorized:
                    detail = (
                        " (authentication required; ensure an active local session or polkit authentication agent is running)"
                        if is_challenge
                        else ""
                    )
                    invocation.return_dbus_error(
                        f"{DBUS_IFACE}.Error.PermissionDenied",
                        f"PolicyKit denied {action_id}{detail}",
                    )
                    return
                polkit_cache.record(sender, action_id)
                _dispatch_invocation(method_name, parameters, invocation)

            _check_polkit_async(connection, sender, action_id, _on_polkit_done, allow_interaction=True)

        def _on_name_owner_changed(
            _connection: Any,
            _sender: str,
            _object_path: str,
            _interface_name: str,
            _signal_name: str,
            parameters: Any,
        ) -> None:
            try:
                name, old_owner, new_owner = parameters.unpack()
                if old_owner and not new_owner:
                    polkit_cache.invalidate_sender(old_owner)
                elif name == old_owner and not new_owner:
                    polkit_cache.invalidate_sender(name)
            except Exception:
                pass

        def _on_bus_acquired(connection: Any, _name: str) -> None:
            bus_conn_ref.append(connection)
            if self.enable_polkit and hasattr(connection, "signal_subscribe") and name_watch_id[0] is None:
                try:
                    name_watch_id[0] = connection.signal_subscribe(
                        "org.freedesktop.DBus",
                        "org.freedesktop.DBus",
                        "NameOwnerChanged",
                        "/org/freedesktop/DBus",
                        None,
                        Gio.DBusSignalFlags.NONE,
                        _on_name_owner_changed,
                    )
                except Exception as exc:
                    LOG.debug("NameOwnerChanged subscription skipped: %s", exc)
            self._reg_id = connection.register_object(
                DBUS_PATH,
                iface_info,
                _on_method_call,
                None,
                None,
            )

        def _on_name_acquired(connection: Any, _name: str) -> None:
            LOG.info("Acquired D-Bus name %s (%s)", DBUS_NAME, self.bus_type)
            _attach_hotkey_watches(connection)
            if on_ready:
                on_ready()

        hotkey_fds: list[int] = []
        last_hotkey_ts = [0.0]

        def _attach_hotkey_watches(connection: Any) -> None:
            if hotkey_fds:
                return
            for dev_node, dev_name in find_predator_input_devices(
                sysfs_root=self.backend.sysfs_root,
                dev_root=self.backend.dev_root,
            ):
                try:
                    fd = os.open(dev_node, os.O_RDONLY | os.O_NONBLOCK)
                except OSError:
                    continue
                hotkey_fds.append(fd)

                def _on_evdev_ready(
                    _fd: int,
                    _cond: Any,
                    _name: str = dev_name,
                    _conn: Any = connection,
                ) -> bool:
                    try:
                        data = os.read(_fd, _INPUT_EVENT_SIZE * 16)
                    except OSError:
                        return False
                    for off in range(0, len(data) - _INPUT_EVENT_SIZE + 1, _INPUT_EVENT_SIZE):
                        _sec, _usec, ev_type, code, value = struct.unpack(
                            _INPUT_EVENT_FMT, data[off : off + _INPUT_EVENT_SIZE]
                        )
                        key_name = is_predator_key_event(_name, ev_type, code, value)
                        if key_name:
                            now = time.monotonic()
                            if now - last_hotkey_ts[0] >= 0.4:
                                last_hotkey_ts[0] = now
                                try:
                                    _conn.emit_signal(
                                        None,
                                        DBUS_PATH,
                                        DBUS_IFACE,
                                        "HotkeyPressed",
                                        GLib.Variant("(s)", (key_name,)),
                                    )
                                except Exception as exc:
                                    LOG.debug("HotkeyPressed emit failed: %s", exc)
                    return True

                try:
                    wid = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, fd, GLib.IOCondition.IN, _on_evdev_ready)
                    watches.append(wid)
                except Exception:
                    os.close(fd)
                    hotkey_fds.pop()

        def _on_name_lost(_connection: Any, name: str) -> None:
            LOG.warning("Lost/failed D-Bus name %s; Unix socket remains active if enabled", name)
            if self.unix_server is None:
                loop.quit()
            elif on_ready:
                on_ready()

        g_bus_type = Gio.BusType.SESSION if self.bus_type == "session" else Gio.BusType.SYSTEM
        self._bus_owner_id = Gio.bus_own_name(
            g_bus_type,
            DBUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            _on_bus_acquired,
            _on_name_acquired,
            _on_name_lost,
        )

        try:
            loop.run()
        finally:
            if name_watch_id[0] is not None and bus_conn_ref:
                try:
                    bus_conn_ref[0].signal_unsubscribe(name_watch_id[0])
                except Exception:
                    pass
                name_watch_id[0] = None
            for wid in watches:
                try:
                    GLib.source_remove(wid)
                except Exception:
                    pass
            for hfd in hotkey_fds:
                try:
                    os.close(hfd)
                except OSError:
                    pass
            if self._bus_owner_id is not None:
                Gio.bus_unown_name(self._bus_owner_id)
                self._bus_owner_id = None
            if self.unix_server is not None:
                self.unix_server.close()


def _parse_mode(mode_str: Optional[str]) -> Optional[int]:
    if mode_str is None:
        return None
    return int(mode_str, 8)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="predatorsensed", description="PredatorSense Linux System Daemon")
    parser.add_argument("--sysfs-root", default="/sys")
    parser.add_argument("--dev-root", default="/dev")
    parser.add_argument("--socket", default=DEFAULT_SOCKET_PATH, help="Unix socket path (empty to disable)")
    parser.add_argument("--socket-mode", default=None, help="Octal socket permissions (e.g. 0660 or 0666)")
    parser.add_argument("--socket-only", "--no-dbus", action="store_true", help="Disable D-Bus and serve Unix socket only")
    parser.add_argument("--bus", choices=("system", "session"), default="system")
    parser.add_argument("--no-polkit", action="store_true", help="Disable PolicyKit check on D-Bus")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    daemon = PredatorSenseDaemon(
        sysfs_root=args.sysfs_root,
        dev_root=args.dev_root,
        socket_path=args.socket or None,
        socket_mode=_parse_mode(args.socket_mode),
        enable_dbus=not args.socket_only,
        bus_type=args.bus,
        enable_polkit=not args.no_polkit,
    )

    def _handle_sig(_signum: int, _frame: Any) -> None:
        daemon.stop()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    daemon.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())

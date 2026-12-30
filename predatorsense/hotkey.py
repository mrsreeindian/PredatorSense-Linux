"""Predator key (XF86Launch3 / Prog3 / APGeEvent) detection and GUI launcher."""

from __future__ import annotations

import logging
import os
import selectors
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

LOG = logging.getLogger("predatorsense-hotkey")

EV_KEY = 0x01
KEY_PROG1 = 148
KEY_PROG2 = 149
KEY_F13 = 183
KEY_PROG3 = 202
KEY_PROG4 = 203

# struct input_event on 64-bit Linux: timeval (16 bytes) + type (H) + code (H) + value (i) = 24 bytes
_INPUT_EVENT_FMT = "llHHi"
_INPUT_EVENT_SIZE = struct.calcsize(_INPUT_EVENT_FMT)

PREDATOR_INPUT_NAMES = frozenset({
    "PredatorSense WMI hotkeys",
    "Acer WMI hotkeys",
    "AT Translated Set 2 keyboard",
})

HOTKEY_SERVICE_NAME = "predatorsense-hotkey.service"
HOTKEY_DESKTOP_NAME = "org.predatorsense.PredatorSense.hotkey.desktop"
SESSION_ENV_VARS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_TYPE",
    "DBUS_SESSION_BUS_ADDRESS",
)


def gui_socket_path() -> str:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime_dir:
        candidate = f"/run/user/{os.getuid()}"
        if os.path.isdir(candidate):
            runtime_dir = candidate
    if runtime_dir and os.path.isdir(runtime_dir):
        return os.path.join(runtime_dir, "predatorsense-gui.sock")
    return f"/tmp/predatorsense-gui-{os.getuid()}.sock"


def find_predator_input_devices(
    sysfs_root: str = "/sys",
    dev_root: str = "/dev",
) -> List[Tuple[str, str]]:
    """Return [(dev_node_path, device_name), ...] for candidate Predator/Acer hotkey input devices."""
    devices: List[Tuple[str, str]] = []
    input_dir = Path(sysfs_root) / "class" / "input"
    if not input_dir.is_dir():
        return devices
    for entry in sorted(input_dir.iterdir()):
        if not entry.name.startswith("event"):
            continue
        name_file = entry / "device" / "name"
        if not name_file.exists():
            continue
        try:
            name = name_file.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        if name in PREDATOR_INPUT_NAMES:
            dev_node = str(Path(dev_root) / "input" / entry.name)
            if os.path.exists(dev_node):
                devices.append((dev_node, name))
    return devices


def is_predator_key_event(
    device_name: str,
    ev_type: int,
    code: int,
    value: int,
) -> Optional[str]:
    """Return 'predator_key' if an evdev event represents pressing the PredatorSense key."""
    if ev_type != EV_KEY or value != 1:
        return None
    if code in (KEY_PROG3, KEY_PROG2):
        return "predator_key"
    if code == KEY_PROG1 and device_name in ("Acer WMI hotkeys", "AT Translated Set 2 keyboard"):
        return "predator_key"
    return None


def _resolve_session_env() -> Dict[str, str]:
    """Return environment dict preserving active X11/Wayland session variables."""
    env = os.environ.copy()
    if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY") and shutil.which("systemctl"):
        try:
            res = subprocess.run(
                ["systemctl", "--user", "show-environment"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if res.returncode == 0:
                allowed = set(SESSION_ENV_VARS) | {"QT_QPA_PLATFORM"}
                for line in res.stdout.splitlines():
                    if "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    if key in allowed and val and not env.get(key):
                        env[key] = val
        except Exception:
            pass
    return env


def launch_or_raise_gui() -> bool:
    """Raise an existing PredatorSense GUI window or launch a new instance."""
    sock_path = gui_socket_path()
    if os.path.exists(sock_path):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.8)
                sock.connect(sock_path)
                sock.sendall(b"RAISE\n")
                reply = sock.recv(64)
                if reply.startswith(b"OK"):
                    return True
        except OSError:
            pass

    exe = shutil.which("predatorsense-gui")
    cmd = [exe] if exe else [sys.executable, "-m", "predatorsense.gui"]
    env = _resolve_session_env()
    try:
        subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError as exc:
        LOG.warning("Failed to launch predatorsense-gui: %s", exc)
        return False


def _user_service_path() -> Path:
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return cfg / "systemd" / "user" / HOTKEY_SERVICE_NAME


def _user_autostart_path() -> Path:
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return cfg / "autostart" / HOTKEY_DESKTOP_NAME


def _hotkey_exec_cmd() -> str:
    exe = shutil.which("predatorsense-hotkey")
    if exe:
        return exe
    return f"{sys.executable} -m predatorsense.hotkey"


def is_hotkey_launch_enabled() -> bool:
    """Return True if user-session Predator key launcher is enabled."""
    svc = _user_service_path()
    autostart = _user_autostart_path()
    if shutil.which("systemctl"):
        try:
            res = subprocess.run(
                ["systemctl", "--user", "is-enabled", HOTKEY_SERVICE_NAME],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if res.returncode == 0 and res.stdout.strip() in ("enabled", "static", "indirect"):
                return True
        except Exception:
            pass
    return svc.exists() or autostart.exists()


def set_hotkey_launch_enabled(enabled: bool) -> Tuple[bool, str]:
    """Enable or disable launching PredatorSense with the Predator key."""
    svc = _user_service_path()
    autostart = _user_autostart_path()
    has_systemctl = bool(shutil.which("systemctl"))

    if enabled:
        exec_cmd = _hotkey_exec_cmd()
        svc_created = False
        try:
            svc.parent.mkdir(parents=True, exist_ok=True)
            svc.write_text(
                "[Unit]\n"
                "Description=PredatorSense Predator Key Launcher\n"
                "After=graphical-session.target\n"
                "\n"
                "[Service]\n"
                "Type=simple\n"
                f"PassEnvironment={' '.join(SESSION_ENV_VARS)}\n"
                f"ExecStart={exec_cmd}\n"
                "Restart=always\n"
                "RestartSec=2\n"
                "\n"
                "[Install]\n"
                "WantedBy=default.target\n",
                encoding="utf-8",
            )
            svc_created = True
            autostart.parent.mkdir(parents=True, exist_ok=True)
            autostart.write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=PredatorSense Hotkey Listener\n"
                "Comment=Open PredatorSense when the Predator key is pressed\n"
                f"Exec={exec_cmd}\n"
                "Terminal=false\n"
                "X-GNOME-Autostart-enabled=true\n",
                encoding="utf-8",
            )
        except OSError as exc:
            if svc_created:
                try:
                    svc.unlink()
                except OSError:
                    pass
            return False, f"Failed to write hotkey launcher files: {exc}"
        if has_systemctl:
            try:
                import_vars = [k for k in (*SESSION_ENV_VARS, "QT_QPA_PLATFORM") if os.environ.get(k)]
                if import_vars:
                    subprocess.run(
                        ["systemctl", "--user", "import-environment", *import_vars],
                        capture_output=True,
                        timeout=3,
                    )
                subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=3)
                res = subprocess.run(
                    ["systemctl", "--user", "enable", "--now", HOTKEY_SERVICE_NAME],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if res.returncode == 0:
                    return True, "Predator key listener enabled and running (systemd user service)."
            except Exception:
                pass
        return True, "Predator key launcher enabled via XDG autostart."

    # Disable
    if has_systemctl:
        try:
            subprocess.run(
                ["systemctl", "--user", "disable", "--now", HOTKEY_SERVICE_NAME],
                capture_output=True,
                timeout=5,
            )
        except Exception:
            pass
    for path in (svc, autostart):
        try:
            if path.exists():
                path.unlink()
        except OSError as exc:
            return False, f"Failed to remove {path}: {exc}"
    if has_systemctl:
        try:
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=3)
        except Exception:
            pass
    return True, "Predator key launcher disabled."


def _run_dbus_listener() -> bool:
    """Listen for HotkeyPressed D-Bus signals from org.predatorsense.Daemon."""
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        return False

    last_trigger = [0.0]

    def _on_signal(
        _conn: Any,
        _sender: str,
        _path: str,
        _iface: str,
        _signal: str,
        params: Any,
    ) -> None:
        key_name = ""
        try:
            key_name = str(params.unpack()[0])
        except Exception:
            pass
        if key_name == "predator_key":
            now = time.monotonic()
            if now - last_trigger[0] >= 0.4:
                last_trigger[0] = now
                launch_or_raise_gui()

    try:
        conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        conn.signal_subscribe(
            "org.predatorsense.Daemon",
            "org.predatorsense.Daemon",
            "HotkeyPressed",
            "/org/predatorsense/Daemon",
            None,
            Gio.DBusSignalFlags.NONE,
            _on_signal,
        )
        loop = GLib.MainLoop()
        loop.run()
        return True
    except Exception as exc:
        LOG.warning("D-Bus hotkey listener exited: %s", exc)
        return False


def _run_evdev_listener() -> int:
    """Fallback direct /dev/input/event* listener when user has input permissions."""
    sel = selectors.DefaultSelector()
    opened: Dict[int, Tuple[int, str]] = {}
    for dev_node, dev_name in find_predator_input_devices():
        try:
            fd = os.open(dev_node, os.O_RDONLY | os.O_NONBLOCK)
            sel.register(fd, selectors.EVENT_READ)
            opened[fd] = (fd, dev_name)
        except OSError:
            continue
    if not opened:
        LOG.warning("No readable Predator input devices and system D-Bus listener unavailable.")
        return 1

    last_trigger = 0.0
    try:
        while True:
            for key, _ in sel.select():
                fd, dev_name = opened[key.fd]
                try:
                    data = os.read(fd, _INPUT_EVENT_SIZE * 16)
                except OSError:
                    continue
                for off in range(0, len(data) - _INPUT_EVENT_SIZE + 1, _INPUT_EVENT_SIZE):
                    _sec, _usec, ev_type, code, value = struct.unpack(
                        _INPUT_EVENT_FMT, data[off : off + _INPUT_EVENT_SIZE]
                    )
                    if is_predator_key_event(dev_name, ev_type, code, value) == "predator_key":
                        now = time.monotonic()
                        if now - last_trigger >= 0.4:
                            last_trigger = now
                            launch_or_raise_gui()
    except KeyboardInterrupt:
        return 0
    finally:
        for fd, _ in opened.values():
            try:
                sel.unregister(fd)
            except Exception:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    if _run_dbus_listener():
        return 0
    return _run_evdev_listener()


if __name__ == "__main__":
    sys.exit(main())

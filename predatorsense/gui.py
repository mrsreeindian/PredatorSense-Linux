#!/usr/bin/env python3
"""PySide6 desktop GUI for PredatorSense Linux."""

from __future__ import annotations

import importlib.resources
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QByteArray, QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .client import BackendClient
from .protocol import POWER_MODES, RGB_MODES, PredatorSenseBackend

POLL_INTERVAL_MS = 2000

SERIES_ACCENTS: Dict[str, Dict[str, str]] = {
    "predator": {"accent": "#0EA5E9", "tint": "#092230", "label": "PREDATOR"},
    "nitro": {"accent": "#E11D48", "tint": "#2A0912", "label": "NITRO"},
    "triton": {"accent": "#94A3B8", "tint": "#181C22", "label": "TRITON"},
}

FAN_LABELS: Dict[str, str] = {
    "cpu": "CPU Fan",
    "gpu1": "GPU1 Fan",
    "gpu2": "GPU2 Fan",
    "sys1": "System 1 Fan",
    "sys2": "System 2 Fan",
}

POWER_MODE_DESCRIPTIONS: Dict[str, str] = {
    "eco": "Maximum battery efficiency and lowered power ceiling",
    "quiet": "Low acoustics with conservative fan curve",
    "silent": "Low acoustics with conservative fan curve",
    "balanced": "Adaptive performance and acoustics",
    "normal": "Adaptive performance and acoustics",
    "default": "Adaptive performance and acoustics",
    "extreme": "High sustained thermal and power limits",
    "performance": "High sustained thermal and power limits",
    "turbo": "Maximum thermal envelope, fan curve, and GPU clocks",
}

TOGGLE_LABELS: List[Tuple[str, str, str]] = [
    ("battery_charge_limit", "80% Battery Charge Limit", "Cap maximum battery charge at 80% to preserve cell health"),
    ("lcd_overdrive", "LCD Overdrive", "Reduce panel pixel response time for high-refresh displays"),
    ("kbd_timeout_30s", "30s Backlight Timeout", "Automatically turn off keyboard backlight after 30s idle"),
    ("win_key_lock", "Win / Menu Key Lock", "Disable Windows/Super key to prevent accidental focus loss"),
    ("boot_sound_logo", "Boot Sound & Custom Logo", "Enable startup animation and audio cue"),
    ("usb_charging", "USB Power-Off Charging", "Supply power to USB charging port while powered off"),
    ("turbo_led", "Turbo Key LED", "Illuminate dedicated Turbo / Mode hotkey indicator"),
]

GPU_MODE_CHOICES: List[Tuple[int, str]] = [
    (0, "Optimus (Dynamic Hybrid)"),
    (1, "MSHybrid"),
    (2, "Discrete GPU Only"),
]

LIGHTBAR_MODES: List[Tuple[str, str]] = [
    ("off", "Off"),
    ("static", "Static"),
    ("breathing", "Breathing"),
    ("wave", "Wave"),
    ("neon", "Neon"),
    ("shifting", "Shifting"),
]


def _assets_dir() -> Path:
    local = Path(__file__).resolve().parent / "assets"
    if local.is_dir():
        return local
    try:
        ref = importlib.resources.files("predatorsense").joinpath("assets")
        return Path(str(ref))
    except Exception:
        return local


def load_svg_pixmap(name: str, size: int = 20, color: Optional[str] = None) -> QPixmap:
    """Load an SVG asset as a crisp flat-filled QPixmap, optionally recoloring #E4E4E7."""
    svg_path = _assets_dir() / name
    if not svg_path.exists():
        return QPixmap()
    try:
        raw = svg_path.read_text(encoding="utf-8")
    except OSError:
        return QPixmap()
    if color:
        raw = raw.replace("#E4E4E7", color)
    renderer = QSvgRenderer(QByteArray(raw.encode("utf-8")))
    if not renderer.isValid():
        return QPixmap()
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    renderer.render(painter)
    painter.end()
    return pix


def load_svg_icon(name: str, size: int = 20, color: Optional[str] = None) -> QIcon:
    pix = load_svg_pixmap(name, size=size, color=color)
    return QIcon(pix) if not pix.isNull() else QIcon()


def build_stylesheet(series: str) -> str:
    """Return a true-black #000000 QSS stylesheet with flat solid accents."""
    palette = SERIES_ACCENTS.get(series, SERIES_ACCENTS["predator"])
    accent = palette["accent"]
    tint = palette["tint"]
    return f"""
QMainWindow, QWidget#RootCanvas, QScrollArea, QWidget#ScrollContent {{
    background-color: #000000;
    color: #F4F4F5;
    font-family: "Inter", "Noto Sans", "Segoe UI", sans-serif;
    font-size: 13px;
}}
QWidget {{
    color: #F4F4F5;
}}
QFrame#Sidebar {{
    background-color: #050507;
    border-right: 1px solid #1E1E24;
}}
QFrame#Card {{
    background-color: #0A0A0D;
    border: 1px solid #222228;
    border-radius: 6px;
}}
QFrame#MetricTile {{
    background-color: #111115;
    border: 1px solid #222228;
    border-radius: 5px;
}}
QFrame#BannerWarn {{
    background-color: #161006;
    border: 1px solid #854D0E;
    border-radius: 6px;
}}
QFrame#BannerError {{
    background-color: #17090B;
    border: 1px solid #991B1B;
    border-radius: 6px;
}}
QLabel#BrandTitle {{
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 1.2px;
    color: #FAFAFA;
}}
QLabel#PageTitle {{
    font-size: 20px;
    font-weight: 700;
    color: #FAFAFA;
}}
QLabel#SectionTitle {{
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.8px;
    color: #A1A1AA;
}}
QLabel#MutedText {{
    font-size: 12px;
    color: #8E8E98;
}}
QLabel#MonoLabel {{
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 12px;
    color: #D4D4D8;
}}
QLabel#MetricValue {{
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 21px;
    font-weight: 700;
    color: #FAFAFA;
}}
QLabel#SeriesBadge {{
    background-color: {tint};
    color: {accent};
    border: 1px solid {accent};
    border-radius: 3px;
    padding: 2px 6px;
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 10px;
    font-weight: 700;
}}
QPushButton {{
    background-color: #111115;
    border: 1px solid #2E2E36;
    border-radius: 5px;
    padding: 7px 14px;
    font-weight: 600;
    color: #E4E4E7;
}}
QPushButton:hover {{
    background-color: #18181E;
    border-color: #464652;
}}
QPushButton:disabled {{
    background-color: #09090B;
    border-color: #1C1C22;
    color: #52525B;
}}
QPushButton:checked {{
    background-color: {tint};
    border-color: {accent};
    color: #FFFFFF;
}}
QPushButton#PrimaryBtn {{
    background-color: {accent};
    border-color: {accent};
    color: #000000;
    font-weight: 700;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: #FAFAFA;
    border-color: #FAFAFA;
    color: #000000;
}}
QPushButton#TurboBtn:checked {{
    background-color: #2A0912;
    border-color: #E11D48;
    color: #FFFFFF;
}}
QPushButton#NavBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 9px 12px;
    text-align: left;
    font-weight: 600;
    color: #A1A1AA;
}}
QPushButton#NavBtn:hover {{
    background-color: #111115;
    color: #F4F4F5;
}}
QPushButton#NavBtn:checked {{
    background-color: {tint};
    border: 1px solid {accent};
    color: #FFFFFF;
}}
QSlider::groove:horizontal {{
    height: 4px;
    background: #222228;
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {accent};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: #FAFAFA;
    border: 2px solid {accent};
    width: 14px;
    height: 14px;
    margin: -6px 0;
    border-radius: 8px;
}}
QComboBox {{
    background-color: #111115;
    border: 1px solid #2E2E36;
    border-radius: 5px;
    padding: 6px 10px;
    color: #F4F4F5;
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background-color: #0A0A0D;
    border: 1px solid #2E2E36;
    selection-background-color: {tint};
    selection-color: #FFFFFF;
}}
QCheckBox {{
    spacing: 8px;
    color: #E4E4E7;
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border: 1px solid #3F3F46;
    border-radius: 3px;
    background-color: #111115;
}}
QCheckBox::indicator:checked {{
    background-color: {accent};
    border-color: {accent};
}}
QScrollBar:vertical {{
    background: #000000;
    width: 8px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: #27272A;
    min-height: 28px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical:hover {{
    background: #3F3F46;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
"""


@dataclass
class FanSnapshot:
    key: str
    label: str
    rpm: Optional[int] = None
    mode: Optional[str] = None
    pct: Optional[int] = None


@dataclass
class LightingDeviceSnapshot:
    role: str
    transport: str
    label: str
    vid_pid: Optional[str] = None
    zones: int = 0
    supports_effects: bool = True
    supports_per_key: bool = False


@dataclass
class GuiSnapshot:
    # Identity
    sys_vendor: str = "Unknown"
    product_name: str = "Unknown Laptop"
    board_name: str = "Unknown"
    bios_version: str = "Unknown"
    series: str = "predator"
    # Driver / Daemon / Permissions
    driver_loaded: bool = False
    daemon_connected: bool = False
    transport_label: str = "Driver Offline"
    writable: bool = False
    facer_conflict: bool = False
    wmi_path: Optional[str] = None
    hwmon_path: Optional[str] = None
    leds_path: Optional[str] = None
    platform_profile_choices: List[str] = field(default_factory=list)
    # Telemetry
    cpu_temp_c: Optional[int] = None
    gpu_temp_c: Optional[int] = None
    gpu2_temp_c: Optional[int] = None
    sys_temp_c: Optional[int] = None
    gpu_suspended: bool = False
    fans: List[FanSnapshot] = field(default_factory=list)
    # Battery
    battery_present: bool = False
    battery_pct: Optional[int] = None
    battery_status: Optional[str] = None
    ac_online: Optional[bool] = None
    charge_threshold: Optional[int] = None
    # Power
    power_mode: Optional[str] = None
    available_power_modes: List[str] = field(default_factory=list)
    power_mode_labels: Dict[str, str] = field(default_factory=dict)
    oc_gpu_offsets: Dict[str, Tuple[int, int]] = field(default_factory=dict)
    # Lighting
    lighting_devices: List[LightingDeviceSnapshot] = field(default_factory=list)
    has_kbd_rgb: bool = False
    has_lightbar: bool = False
    kbd_backlight_brightness: Optional[int] = None
    kbd_backlight_max: int = 100
    # Toggles / Misc
    supported_toggles: Dict[str, bool] = field(default_factory=dict)
    toggle_states: Dict[str, Optional[bool]] = field(default_factory=dict)
    gpu_mode_supported: bool = False
    gpu_mode: Optional[int] = None
    # Diagnostics
    diagnostics: Dict[str, str] = field(default_factory=dict)
    remediation_hint: Optional[str] = None


def _detect_series(product_name: str, explicit: Optional[str] = None) -> str:
    if explicit and explicit.lower() in SERIES_ACCENTS:
        return explicit.lower()
    upper = product_name.upper()
    if "NITRO" in upper or " AN" in upper or upper.startswith("AN"):
        return "nitro"
    if " PT" in upper or "TRITON" in upper or upper.startswith("PT"):
        return "triton"
    return "predator"


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _read_int(path: Path) -> Optional[int]:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _probe_dmi(sysfs_root: Path) -> Tuple[str, str, str, str]:
    dmi = sysfs_root / "class/dmi/id"
    vendor = _read_text(dmi / "sys_vendor") or "Unknown"
    product = _read_text(dmi / "product_name") or "Unknown Laptop"
    board = _read_text(dmi / "board_name") or "Unknown"
    bios = _read_text(dmi / "bios_version") or "Unknown"
    return vendor, product, board, bios


def _probe_dgpu_rtd3_suspended(sysfs_root: Path) -> bool:
    pci_root = sysfs_root / "bus/pci/devices"
    if not pci_root.exists():
        return False
    for dev in sorted(pci_root.iterdir()):
        cls = _read_text(dev / "class") or ""
        vendor = (_read_text(dev / "vendor") or "").lower()
        if cls.startswith("0x03") and vendor == "0x10de":
            if _read_text(dev / "power/runtime_status") == "suspended":
                return True
    return False


def _probe_leds(sysfs_root: Path) -> Tuple[Optional[str], Optional[int], int]:
    leds_dir = sysfs_root / "class/leds"
    if not leds_dir.exists():
        return None, None, 100
    for candidate in ("predator::kbd_backlight", "acer::kbd_backlight"):
        p = leds_dir / candidate
        if p.exists():
            cur = _read_int(p / "brightness")
            mx = _read_int(p / "max_brightness") or 100
            return str(p), cur, mx
    return None, None, 100


class GuiBackendAdapter:
    """Unified adapter over BackendClient (D-Bus / socket / direct) and test fixtures."""

    def __init__(self, backend: Any = None, sysfs_root: str = "/sys") -> None:
        self.sysfs_root = Path(sysfs_root)
        self._explicit_backend = backend is not None
        self.backend = backend if backend is not None else BackendClient(sysfs_root=str(self.sysfs_root))
        self._caps_cache: Optional[Dict[str, Any]] = None
        self._caps_driver_state: Optional[bool] = None

    def _get_caps(self, force: bool = False) -> Optional[Dict[str, Any]]:
        if not hasattr(self.backend, "analyze_hardware"):
            return None
        if self._caps_cache is None or force:
            self._caps_cache = self.backend.analyze_hardware()
        return self._caps_cache

    def get_snapshot(self) -> GuiSnapshot:
        # 1. BackendClient / rich dict contract
        if hasattr(self.backend, "analyze_hardware"):
            st = self.backend.get_status()
            if isinstance(st, dict):
                driver_loaded = bool(st.get("driver_loaded", False))
                force_caps = self._caps_driver_state != driver_loaded
                caps = self._get_caps(force=force_caps) or {}
                self._caps_driver_state = driver_loaded
                return self._from_backend_client(caps, st)

        # 2. Custom test fixture exposing get_full_status()
        if hasattr(self.backend, "get_full_status"):
            return self._from_full_fixture(self.backend.get_full_status())

        # 3. Direct legacy PredatorSenseBackend fallback
        return self._from_legacy_backend()

    def _from_backend_client(self, caps: Dict[str, Any], st: Dict[str, Any]) -> GuiSnapshot:
        ident = caps.get("identity", {})
        drv = caps.get("driver", {})
        fans_cap = caps.get("fans", {})
        thermal = caps.get("thermal", {})
        lighting = caps.get("lighting", {})
        gpus = caps.get("gpus", [])
        settings_cap = caps.get("settings", {})
        smbios = caps.get("smbios_type172", {})
        perms = drv.get("permissions_summary", {})

        vendor = ident.get("sys_vendor") or "Unknown"
        product = st.get("product_name") or ident.get("product_name") or "Unknown Laptop"
        board = ident.get("board_name") or "Unknown"
        bios = ident.get("bios_version") or "Unknown"
        series = _detect_series(product, st.get("series") or ident.get("series"))

        driver_loaded = bool(st.get("driver_loaded", drv.get("predator_sense_loaded", False)))
        transport = str(st.get("transport") or "direct")
        daemon_conn = transport in ("dbus", "socket")
        wmi_path = st.get("wmi_path") or drv.get("wmi_path")
        hwmon_path = st.get("hwmon_path") or drv.get("hwmon_path")
        leds_path = lighting.get("leds_kbd_backlight")
        pp_choices = list(drv.get("platform_profile_choices") or [])
        facer_loaded = bool(drv.get("facer_loaded", False))
        wmi_writable = bool(drv.get("writable_sysfs", perms.get("wmi_writable", False)))
        writable = daemon_conn or (driver_loaded and wmi_writable)

        if daemon_conn:
            t_label = f"predatorsensed ({'D-Bus' if transport == 'dbus' else 'Unix socket'})"
        elif driver_loaded and wmi_writable:
            t_label = "predator_sense sysfs (RW)"
        elif driver_loaded:
            t_label = "predator_sense sysfs (Read-Only)"
        else:
            t_label = "Driver Offline"

        remediation: Optional[str] = None
        if not driver_loaded:
            remediation = (
                "The `predator_sense` WMI kernel module is not loaded. "
                "Install the DKMS driver and service with `sudo ./install.sh` "
                "(or `sudo ./install.sh --host-only` for Flatpak)."
            )
        elif not writable:
            remediation = (
                "WMI sysfs controls are read-only for this user. "
                "Enable `predatorsensed` (`sudo systemctl enable --now predatorsensed`) "
                "or run `sudo ./install.sh` to apply udev permissions."
            )

        # Fans
        fans: List[FanSnapshot] = []
        raw_fans = st.get("fans") or {}
        supported_fan_keys = list(fans_cap.get("supported") or raw_fans.keys())
        for key in ("cpu", "gpu1", "gpu2", "sys1", "sys2"):
            if key in supported_fan_keys or key in raw_fans:
                info = raw_fans.get(key, {})
                fans.append(FanSnapshot(
                    key=key,
                    label=FAN_LABELS.get(key, key.upper()),
                    rpm=info.get("rpm"),
                    mode=info.get("mode"),
                    pct=info.get("pct"),
                ))

        # dGPU RTD3 status
        dgpu_status = str(st.get("dgpu_status") or "unknown")
        gpu_temp_c = st.get("gpu_temp_c")
        gpu_susp = dgpu_status == "suspended"

        # OC_GPU offsets from dGPU entry
        oc_offsets: Dict[str, Tuple[int, int]] = {}
        for g in gpus:
            if g.get("is_dgpu") and isinstance(g.get("oc_offsets_mhz"), dict):
                for mode_name, vals in g["oc_offsets_mhz"].items():
                    if isinstance(vals, dict):
                        oc_offsets[mode_name] = (int(vals.get("core", 0)), int(vals.get("vram", 0)))
                break

        # Lighting devices
        lighting_devices: List[LightingDeviceSnapshot] = []
        has_kbd_rgb = bool(lighting.get("ec_4zone"))
        has_lightbar = bool(lighting.get("ec_lightbar"))
        if lighting.get("ec_4zone"):
            lighting_devices.append(LightingDeviceSnapshot(
                role="keyboard",
                transport="ec_wmi",
                label="4-Zone EC RGB Keyboard",
                zones=4,
            ))
        if lighting.get("ec_lightbar"):
            lighting_devices.append(LightingDeviceSnapshot(
                role="lightbar",
                transport="ec_wmi",
                label="EC Lightbar (EC\\ACPI2)",
                zones=4,
            ))
        for ud in lighting.get("usb_hid_devices") or []:
            roles = ud.get("roles") or ["keyboard"]
            role = str(roles[0])
            vid = ud.get("vid")
            pid = ud.get("pid")
            vid_pid = f"{vid:04X}:{pid:04X}" if isinstance(vid, int) and isinstance(pid, int) else None
            perkey = vid == 0x05AF
            if any(r in ("keyboard", "global") for r in roles):
                has_kbd_rgb = True
            if any(r in ("lightbar", "lightbar_rear", "cover_logo", "infinite_ring", "logo") for r in roles):
                has_lightbar = True
            lighting_devices.append(LightingDeviceSnapshot(
                role=role,
                transport=str(ud.get("controller") or "usb_hid"),
                label=str(ud.get("driver") or "USB HID RGB"),
                vid_pid=vid_pid,
                zones=0 if perkey else 1,
                supports_per_key=perkey,
            ))

        kbd_bright = st.get("kbd_brightness")
        kbd_max = 100
        if leds_path:
            mx = _read_int(Path(leds_path) / "max_brightness")
            if mx:
                kbd_max = mx

        # Battery
        bat = st.get("battery") or {}
        bat_present = bool(bat.get("present", False))

        # Settings / toggles
        st_settings = st.get("settings") or {}
        supported_toggles: Dict[str, bool] = {}
        toggle_states: Dict[str, Optional[bool]] = {}
        for key, _, _ in TOGGLE_LABELS:
            if settings_cap.get(key):
                supported_toggles[key] = True
                if key == "turbo_led":
                    toggle_states[key] = st.get("turbo_led")
                elif key == "battery_charge_limit":
                    val = st_settings.get("battery_charge_limit", bat.get("charge_control_end_threshold"))
                    toggle_states[key] = (int(val) <= 85) if isinstance(val, int) and not isinstance(val, bool) else (bool(val) if val is not None else None)
                else:
                    val = st_settings.get(key)
                    toggle_states[key] = bool(val) if val is not None else None

        gpu_mode_supported = bool(settings_cap.get("gpu_mode"))
        gpu_mode_raw = st_settings.get("gpu_mode")
        gpu_mode = int(gpu_mode_raw) if isinstance(gpu_mode_raw, int) else None

        avail_modes = list(st.get("available_power_modes") or thermal.get("available_power_modes") or [])
        mode_labels = dict(thermal.get("display_labels") or {})

        usb_summary = ", ".join(
            f"{d.vid_pid or d.transport} ({d.role})" for d in lighting_devices if d.transport != "ec_wmi"
        ) or "None"

        diags = {
            "Vendor / Model": f"{vendor} {product}".strip(),
            "Board / BIOS": f"{board} / {bios}",
            "Series / Generation": f"{series.upper()} / {ident.get('generation', 'unknown')}",
            "Matched Profile": str(ident.get("matched_profile") or "Dynamic sysfs probe"),
            "Driver Loaded": "Yes" if driver_loaded else "No",
            "Transport": t_label,
            "WMI Sysfs Path": str(wmi_path or "Not bound"),
            "APGeAction / Event": f"{drv.get('apge_action_path') or 'None'} | {drv.get('apge_event_path') or 'None'}",
            "HWMON Path": str(hwmon_path or "None"),
            "LED Backlight Path": str(leds_path or "None"),
            "platform_profile": ", ".join(pp_choices) if pp_choices else "Unavailable",
            "USB HID RGB": usb_summary,
            "SMBIOS Type 172": f"Present (len={smbios.get('length')})" if smbios.get("present") else "Absent",
            "Sysfs Permissions": (
                f"wmi={perms.get('wmi_writable')} pwm={perms.get('hwmon_pwm_writable')} "
                f"leds={perms.get('leds_writable')} hidraw={perms.get('hidraw_writable')}"
            ),
            "facer Module": "Loaded (conflicting)" if facer_loaded else "Not loaded",
        }

        return GuiSnapshot(
            sys_vendor=vendor,
            product_name=product,
            board_name=board,
            bios_version=bios,
            series=series,
            driver_loaded=driver_loaded,
            daemon_connected=daemon_conn,
            transport_label=t_label,
            writable=writable,
            facer_conflict=facer_loaded,
            wmi_path=wmi_path,
            hwmon_path=hwmon_path,
            leds_path=leds_path,
            platform_profile_choices=pp_choices,
            cpu_temp_c=st.get("cpu_temp_c"),
            gpu_temp_c=gpu_temp_c,
            gpu2_temp_c=st.get("gpu2_temp_c"),
            sys_temp_c=st.get("sys_temp_c"),
            gpu_suspended=gpu_susp,
            fans=fans,
            battery_present=bat_present,
            battery_pct=bat.get("capacity_pct"),
            battery_status=bat.get("status"),
            ac_online=bat.get("ac_online"),
            charge_threshold=bat.get("charge_control_end_threshold"),
            power_mode=st.get("power_mode"),
            available_power_modes=avail_modes,
            power_mode_labels=mode_labels,
            oc_gpu_offsets=oc_offsets,
            lighting_devices=lighting_devices,
            has_kbd_rgb=has_kbd_rgb,
            has_lightbar=has_lightbar,
            kbd_backlight_brightness=kbd_bright,
            kbd_backlight_max=kbd_max,
            supported_toggles=supported_toggles,
            toggle_states=toggle_states,
            gpu_mode_supported=gpu_mode_supported,
            gpu_mode=gpu_mode,
            diagnostics=diags,
            remediation_hint=remediation,
        )

    def _from_full_fixture(self, raw: Dict[str, Any]) -> GuiSnapshot:
        vendor, product, board, bios = _probe_dmi(self.sysfs_root)
        model = raw.get("model", {})
        caps = raw.get("capabilities", {})
        telem = raw.get("telemetry", {})
        state = raw.get("state", {})
        vendor = model.get("sys_vendor") or vendor
        prod = model.get("product_name") or product
        board = model.get("board_name") or board
        bios = model.get("bios_version") or bios
        series = _detect_series(prod, model.get("series"))
        driver_loaded = bool(raw.get("driver_loaded", False))
        daemon_conn = bool(raw.get("daemon_connected", False))
        facer_loaded = bool(raw.get("facer_conflict", False))
        wmi_path = raw.get("wmi_path")
        hwmon_path = raw.get("hwmon_path")
        writable = daemon_conn or bool(raw.get("writable", False))

        fans: List[FanSnapshot] = []
        fan_caps = caps.get("fans", {})
        fan_state = state.get("fans", {})
        fan_rpms = telem.get("fan_rpms", {})
        for key in ("cpu", "gpu1", "gpu2", "sys1", "sys2"):
            if fan_caps.get(key) or key in fan_state or key in fan_rpms:
                fs = fan_state.get(key, {})
                fans.append(FanSnapshot(
                    key=key,
                    label=FAN_LABELS.get(key, key.upper()),
                    rpm=fan_rpms.get(key),
                    mode=fs.get("mode"),
                    pct=fs.get("pct"),
                ))

        lighting_devices: List[LightingDeviceSnapshot] = []
        has_kbd_rgb = False
        has_lightbar = False
        for ld in caps.get("lighting", {}).get("devices", []):
            role = ld.get("role", "keyboard")
            if role in ("keyboard", "global"):
                has_kbd_rgb = True
            if role in ("lightbar", "lightbar_rear", "cover_logo", "infinite_ring"):
                has_lightbar = True
            lighting_devices.append(LightingDeviceSnapshot(
                role=role,
                transport=ld.get("transport", "ec_wmi"),
                label=ld.get("label", role),
                vid_pid=ld.get("vid_pid"),
                zones=int(ld.get("zones", 4)),
                supports_effects=bool(ld.get("supports_effects", True)),
                supports_per_key=bool(ld.get("supports_per_key", False)),
            ))

        misc_caps = dict(caps.get("misc", {}))
        misc_state = dict(state.get("misc", {}))
        oc_offsets: Dict[str, Tuple[int, int]] = {}
        for k, v in (caps.get("oc", {}).get("gpu_offsets_mhz", {}) or {}).items():
            if isinstance(v, dict):
                oc_offsets[k] = (int(v.get("core", 0)), int(v.get("vram", 0)))

        gpu_t = telem.get("gpu_temp_c")
        gpu_susp = bool(telem.get("gpu_suspended", False))
        t_label = "predatorsensed (D-Bus)" if daemon_conn else ("predator_sense sysfs (RW)" if writable else "Driver Offline")
        remediation = None if (driver_loaded and writable) else "Run `sudo ./install.sh` to enable hardware controls."

        diags = {
            "Vendor / Model": f"{vendor} {prod}".strip(),
            "Board / BIOS": f"{board} / {bios}",
            "Detected Series": series.upper(),
            "Driver Loaded": "Yes" if driver_loaded else "No",
            "Transport": t_label,
            "WMI Sysfs Path": str(wmi_path or "Not bound"),
            "HWMON Path": str(hwmon_path or "None"),
            "facer Module": "Loaded (conflicting)" if facer_loaded else "Not loaded",
        }
        return GuiSnapshot(
            sys_vendor=vendor,
            product_name=prod,
            board_name=board,
            bios_version=bios,
            series=series,
            driver_loaded=driver_loaded,
            daemon_connected=daemon_conn,
            transport_label=t_label,
            writable=writable,
            facer_conflict=facer_loaded,
            wmi_path=wmi_path,
            hwmon_path=hwmon_path,
            cpu_temp_c=telem.get("cpu_temp_c"),
            gpu_temp_c=gpu_t,
            gpu2_temp_c=telem.get("gpu2_temp_c"),
            sys_temp_c=telem.get("sys_temp_c"),
            gpu_suspended=gpu_susp,
            fans=fans,
            power_mode=state.get("power_mode"),
            available_power_modes=list(caps.get("thermal", {}).get("profiles", [])),
            oc_gpu_offsets=oc_offsets,
            lighting_devices=lighting_devices,
            has_kbd_rgb=has_kbd_rgb,
            has_lightbar=has_lightbar,
            supported_toggles=misc_caps,
            toggle_states=misc_state,
            gpu_mode_supported=bool(misc_caps.get("gpu_mux") or misc_caps.get("gpu_mode")),
            gpu_mode=state.get("gpu_mode") if isinstance(state.get("gpu_mode"), int) else None,
            diagnostics=diags,
            remediation_hint=remediation,
        )

    def _from_legacy_backend(self) -> GuiSnapshot:
        vendor, product, board, bios = _probe_dmi(self.sysfs_root)
        leds_path, kbd_br, kbd_max = _probe_leds(self.sysfs_root)
        rtd3 = _probe_dgpu_rtd3_suspended(self.sysfs_root)
        st = self.backend.get_status()
        series = _detect_series(product)
        wmi_path = getattr(st, "wmi_path", None)
        driver_loaded = bool(getattr(st, "driver_loaded", False))
        writable = bool(wmi_path and os.access(Path(wmi_path) / "power_mode", os.W_OK))
        fans: List[FanSnapshot] = []
        if driver_loaded:
            fans.append(FanSnapshot("cpu", "CPU Fan", st.cpu_fan_rpm, st.cpu_fan_mode, st.cpu_fan_pct))
            fans.append(FanSnapshot("gpu1", "GPU1 Fan", st.gpu_fan_rpm, st.gpu_fan_mode, st.gpu_fan_pct))
        return GuiSnapshot(
            sys_vendor=vendor,
            product_name=product,
            board_name=board,
            bios_version=bios,
            series=series,
            driver_loaded=driver_loaded,
            transport_label="predator_sense sysfs (RW)" if writable else "Driver Offline",
            writable=writable,
            wmi_path=wmi_path,
            hwmon_path=getattr(st, "hwmon_path", None),
            leds_path=leds_path,
            cpu_temp_c=st.cpu_temp_c,
            gpu_temp_c=st.gpu_temp_c,
            sys_temp_c=st.sys_temp_c,
            gpu_suspended=rtd3 and (st.gpu_temp_c is None or st.gpu_temp_c == 0),
            fans=fans,
            power_mode=st.power_mode,
            available_power_modes=list(st.available_power_modes or []),
            kbd_backlight_brightness=kbd_br,
            kbd_backlight_max=kbd_max,
            diagnostics={"Vendor / Model": f"{vendor} {product}", "Driver Loaded": str(driver_loaded)},
            remediation_hint=None if writable else "Install predator_sense or run predatorsensed.",
        )

    def set_power_mode(self, mode: str) -> None:
        self.backend.set_power_mode(mode)

    def set_fan_mode(self, mode: str, speeds: Optional[Dict[str, int]] = None) -> None:
        if speeds:
            self.backend.set_fan_mode(mode, speeds=speeds)
        else:
            self.backend.set_fan_mode(mode)

    def set_rgb_zones(self, zones: List[Tuple[int, int, int]], brightness: int) -> None:
        self.backend.set_rgb_zones(zones, brightness=brightness)

    def set_rgb_effect(
        self, mode: str, speed: int, brightness: int, direction: str, rgb: Tuple[int, int, int]
    ) -> None:
        self.backend.set_rgb_effect(mode, speed=speed, brightness=brightness, direction=direction, rgb=rgb)

    def set_lightbar(
        self, mode: str, rgb: Tuple[int, int, int], speed: int, brightness: int, direction: str
    ) -> None:
        if hasattr(self.backend, "set_lightbar"):
            self.backend.set_lightbar(mode, rgb=rgb, speed=speed, brightness=brightness, direction=direction)
            return
        raise NotImplementedError("Lightbar control is not supported by this backend")

    def set_setting(self, key: str, value: Any) -> None:
        if hasattr(self.backend, "set_setting"):
            self.backend.set_setting(key, value)
            return
        if hasattr(self.backend, "set_misc_setting"):
            self.backend.set_misc_setting(key, value)
            return
        if key == "turbo_led" and hasattr(self.backend, "set_turbo_led"):
            self.backend.set_turbo_led(bool(value))
            return
        raise NotImplementedError(f"Setting '{key}' is not supported by this backend")

    def set_kbd_backlight_brightness(self, val: int, leds_path: Optional[str]) -> None:
        if hasattr(self.backend, "set_kbd_brightness"):
            self.backend.set_kbd_brightness(val)
            return
        if leds_path:
            Path(leds_path, "brightness").write_text(f"{val}\n", encoding="utf-8")

    def load_presets(self) -> Dict[str, dict]:
        if hasattr(self.backend, "load_presets"):
            return self.backend.load_presets()
        return PredatorSenseBackend.load_presets()

    def save_preset(self, name: str, data: dict) -> None:
        if hasattr(self.backend, "save_preset"):
            self.backend.save_preset(name, data)
            return
        PredatorSenseBackend.save_preset(name, data)


class SectionCard(QFrame):
    """Consistent flat dark card container."""

    def __init__(self, title: Optional[str] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(16, 14, 16, 14)
        self.vbox.setSpacing(12)
        if title:
            hdr = QLabel(title.upper())
            hdr.setObjectName("SectionTitle")
            self.vbox.addWidget(hdr)


class TelemetryTile(QFrame):
    """Compact metric readout tile with SVG icon and monospace value."""

    def __init__(self, title: str, icon_name: str, accent: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MetricTile")
        self.setMinimumWidth(160)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(18, 18)
        self._icon_name = icon_name
        self.set_accent(accent)
        title_lbl = QLabel(title.upper())
        title_lbl.setObjectName("SectionTitle")
        top.addWidget(self.icon_lbl)
        top.addWidget(title_lbl)
        top.addStretch()
        layout.addLayout(top)

        self.value_lbl = QLabel("--")
        self.value_lbl.setObjectName("MetricValue")
        layout.addWidget(self.value_lbl)

        self.sub_lbl = QLabel("")
        self.sub_lbl.setObjectName("MutedText")
        layout.addWidget(self.sub_lbl)

    def set_accent(self, color: str) -> None:
        pix = load_svg_pixmap(self._icon_name, size=18, color=color)
        if not pix.isNull():
            self.icon_lbl.setPixmap(pix)

    def set_reading(self, value: str, subtitle: str = "", value_color: Optional[str] = None) -> None:
        self.value_lbl.setText(value)
        self.value_lbl.setStyleSheet(f"color: {value_color};" if value_color else "")
        self.sub_lbl.setText(subtitle)
        self.sub_lbl.setVisible(bool(subtitle))


def _make_scroll_page(widget: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    widget.setObjectName("ScrollContent")
    scroll.setWidget(widget)
    return scroll


class OverviewPage(QWidget):
    """Overview page showing hardware status, telemetry, quick power mode, and system summary."""

    def __init__(
        self,
        on_power_mode: Callable[[str], None],
        on_setup_pkexec: Callable[[], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._on_power_mode = on_power_mode
        self._on_setup_pkexec = on_setup_pkexec
        self._accent = SERIES_ACCENTS["predator"]["accent"]
        self._power_buttons: Dict[str, QPushButton] = {}
        self._rendered_power_sig: Optional[Tuple[Tuple[str, str], ...]] = None
        self._fan_tiles: Dict[str, TelemetryTile] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        hdr_row = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.lbl_page_title = QLabel("Overview")
        self.lbl_page_title.setObjectName("PageTitle")
        self.lbl_model_sub = QLabel("Detecting hardware...")
        self.lbl_model_sub.setObjectName("MutedText")
        title_box.addWidget(self.lbl_page_title)
        title_box.addWidget(self.lbl_model_sub)
        hdr_row.addLayout(title_box)
        hdr_row.addStretch()
        root.addLayout(hdr_row)

        # Honest Hardware Status Banner
        self.status_banner = QFrame()
        self.status_banner.setObjectName("BannerWarn")
        b_lay = QHBoxLayout(self.status_banner)
        b_lay.setContentsMargins(14, 12, 14, 12)
        b_lay.setSpacing(12)
        b_text = QVBoxLayout()
        b_text.setSpacing(4)
        self.lbl_banner_title = QLabel("Hardware Driver Notice")
        self.lbl_banner_title.setStyleSheet("font-weight: 700; color: #FBBF24;")
        self.lbl_banner_body = QLabel("")
        self.lbl_banner_body.setWordWrap(True)
        self.lbl_banner_body.setObjectName("MonoLabel")
        b_text.addWidget(self.lbl_banner_title)
        b_text.addWidget(self.lbl_banner_body)
        b_lay.addLayout(b_text, 1)
        self.btn_pkexec_setup = QPushButton("Enable Service")
        self.btn_pkexec_setup.clicked.connect(self._on_setup_pkexec)
        b_lay.addWidget(self.btn_pkexec_setup)
        self.status_banner.hide()
        root.addWidget(self.status_banner)

        # Telemetry Grid
        self.telem_card = SectionCard("Live Telemetry")
        self.telem_grid = QGridLayout()
        self.telem_grid.setSpacing(10)
        self.tile_cpu = TelemetryTile("CPU Temp", "status-cpu.svg", self._accent)
        self.tile_gpu = TelemetryTile("dGPU Temp", "status-gpu.svg", self._accent)
        self.tile_sys = TelemetryTile("System Temp", "status-cpu.svg", self._accent)
        self.tile_bat = TelemetryTile("Battery", "status-battery.svg", self._accent)
        self.telem_grid.addWidget(self.tile_cpu, 0, 0)
        self.telem_grid.addWidget(self.tile_gpu, 0, 1)
        self.telem_grid.addWidget(self.tile_sys, 0, 2)
        self.telem_grid.addWidget(self.tile_bat, 0, 3)
        self.telem_card.vbox.addLayout(self.telem_grid)

        self.fan_grid = QGridLayout()
        self.fan_grid.setSpacing(10)
        self.telem_card.vbox.addLayout(self.fan_grid)
        root.addWidget(self.telem_card)

        # Quick Operating Mode Card
        self.power_card = SectionCard("Operating Profile")
        self.power_btn_layout = QHBoxLayout()
        self.power_btn_layout.setSpacing(8)
        self.power_group = QButtonGroup(self)
        self.power_card.vbox.addLayout(self.power_btn_layout)
        self.lbl_power_hint = QLabel("Select an active thermal profile.")
        self.lbl_power_hint.setObjectName("MutedText")
        self.power_card.vbox.addWidget(self.lbl_power_hint)
        root.addWidget(self.power_card)

        # Summary Capabilities Card
        self.summary_card = SectionCard("Detected Hardware Capabilities")
        self.summary_grid = QGridLayout()
        self.summary_grid.setHorizontalSpacing(24)
        self.summary_grid.setVerticalSpacing(8)
        self.summary_card.vbox.addLayout(self.summary_grid)
        root.addWidget(self.summary_card)

        root.addStretch()

    def update_state(self, snap: GuiSnapshot, accent: str) -> None:
        self._accent = accent
        self.lbl_model_sub.setText(
            f"{snap.sys_vendor} {snap.product_name}  •  Board {snap.board_name}  •  BIOS {snap.bios_version}"
        )

        # Banner
        if snap.remediation_hint or snap.facer_conflict:
            self.status_banner.setObjectName("BannerError" if not snap.driver_loaded else "BannerWarn")
            self.status_banner.style().unpolish(self.status_banner)
            self.status_banner.style().polish(self.status_banner)
            msg = snap.remediation_hint or ""
            if snap.facer_conflict:
                msg = (msg + "\n" if msg else "") + "Conflicting `facer` module is loaded. Blacklist `facer` and reload `predator_sense`."
            self.lbl_banner_title.setText("Driver Offline" if not snap.driver_loaded else "Permissions / Service Notice")
            self.lbl_banner_title.setStyleSheet(
                f"font-weight: 700; color: {'#F87171' if not snap.driver_loaded else '#FBBF24'};"
            )
            self.lbl_banner_body.setText(msg)
            self.btn_pkexec_setup.setVisible(bool(shutil.which("pkexec")) and snap.driver_loaded and not snap.daemon_connected)
            self.status_banner.show()
        else:
            self.status_banner.hide()

        # Telemetry tiles
        for tile in (self.tile_cpu, self.tile_gpu, self.tile_sys, self.tile_bat):
            tile.set_accent(accent)

        self.tile_cpu.set_reading(
            f"{snap.cpu_temp_c}°C" if snap.cpu_temp_c is not None else "--",
            "Package sensor" if snap.cpu_temp_c is not None else "Sensor unavailable",
        )
        if snap.gpu_suspended:
            self.tile_gpu.set_reading("Suspended (RTD3)", "Runtime D3 idle", value_color="#F59E0B")
        elif snap.gpu_temp_c is not None:
            self.tile_gpu.set_reading(f"{snap.gpu_temp_c}°C", "Discrete GPU active")
        else:
            self.tile_gpu.set_reading("--", "Sensor unavailable")

        if snap.sys_temp_c is not None:
            self.tile_sys.show()
            self.tile_sys.set_reading(f"{snap.sys_temp_c}°C", "Chassis / EC sensor")
        else:
            self.tile_sys.hide()

        if snap.battery_present and snap.battery_pct is not None:
            self.tile_bat.show()
            ac_txt = "AC Online" if snap.ac_online else ("On Battery" if snap.ac_online is False else (snap.battery_status or ""))
            lim_txt = f" • Cap {snap.charge_threshold}%" if snap.charge_threshold and snap.charge_threshold < 100 else ""
            self.tile_bat.set_reading(f"{snap.battery_pct}%", f"{ac_txt}{lim_txt}".strip(" •"))
        else:
            self.tile_bat.hide()

        # Dynamic fan tiles
        desired_keys = [f.key for f in snap.fans]
        if list(self._fan_tiles.keys()) != desired_keys:
            while self.fan_grid.count():
                item = self.fan_grid.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            self._fan_tiles.clear()
            for col, fan in enumerate(snap.fans):
                tile = TelemetryTile(fan.label, "status-fan.svg", accent)
                self._fan_tiles[fan.key] = tile
                self.fan_grid.addWidget(tile, col // 3, col % 3)

        for fan in snap.fans:
            tile = self._fan_tiles[fan.key]
            tile.set_accent(accent)
            rpm_txt = f"{fan.rpm} RPM" if fan.rpm is not None else "--"
            mode_txt = (fan.mode or "unknown").upper()
            pct_txt = f" ({fan.pct}%)" if fan.pct is not None and fan.mode == "custom" else ""
            tile.set_reading(rpm_txt, f"Mode: {mode_txt}{pct_txt}")

        # Quick power buttons
        modes = snap.available_power_modes or (list(POWER_MODES) if snap.driver_loaded else [])
        sig = tuple((m, snap.power_mode_labels.get(m, m).upper()) for m in modes)
        if sig != self._rendered_power_sig:
            for btn in self._power_buttons.values():
                self.power_group.removeButton(btn)
                btn.deleteLater()
            self._power_buttons.clear()
            while self.power_btn_layout.count():
                self.power_btn_layout.takeAt(0)
            for m, lbl in sig:
                btn = QPushButton(lbl)
                btn.setCheckable(True)
                if m == "turbo":
                    btn.setObjectName("TurboBtn")
                btn.clicked.connect(lambda checked, mode=m: self._on_power_mode(mode))
                self.power_group.addButton(btn)
                self._power_buttons[m] = btn
                self.power_btn_layout.addWidget(btn)
            self._rendered_power_sig = sig

        self.power_card.setVisible(bool(modes) or snap.driver_loaded)
        for m, btn in self._power_buttons.items():
            btn.setEnabled(snap.writable)
            btn.setChecked(m == snap.power_mode)
        if snap.power_mode:
            self.lbl_power_hint.setText(POWER_MODE_DESCRIPTIONS.get(snap.power_mode, f"Active profile: {snap.power_mode}"))
        else:
            self.lbl_power_hint.setText("Profile state unavailable" if not snap.driver_loaded else "Select an active thermal profile.")

        # Summary grid
        while self.summary_grid.count():
            item = self.summary_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        summary_rows: List[Tuple[str, str]] = [
            ("Transport", snap.transport_label),
            ("Detected Fans", ", ".join(f.label for f in snap.fans) if snap.fans else "None reported"),
            ("Lighting Controllers", ", ".join(d.label for d in snap.lighting_devices) if snap.lighting_devices else ("Kernel LED only" if snap.leds_path else "None detected")),
        ]
        if snap.oc_gpu_offsets:
            oc_str = ", ".join(f"{k}: +{c} MHz / +{v} VRAM" for k, (c, v) in snap.oc_gpu_offsets.items() if c or v)
            summary_rows.append(("GPU OC Profiles", oc_str or "Stock clocks"))
        enabled_toggles = [k for k, v in snap.supported_toggles.items() if v]
        summary_rows.append(("Hardware Controls", f"{len(enabled_toggles)} supported" if enabled_toggles else "Standard telemetry"))

        for row_idx, (k, v) in enumerate(summary_rows):
            kl = QLabel(k)
            kl.setObjectName("MutedText")
            vl = QLabel(v)
            vl.setObjectName("MonoLabel")
            vl.setWordWrap(True)
            self.summary_grid.addWidget(kl, row_idx, 0)
            self.summary_grid.addWidget(vl, row_idx, 1)
        self.summary_grid.setColumnStretch(1, 1)


class PerformanceFansPage(QWidget):
    """Performance & Fans page: operating profiles, [OC_GPU] table, and per-fan sliders."""

    def __init__(
        self,
        on_power_mode: Callable[[str], None],
        on_fan_mode: Callable[[str, Optional[Dict[str, int]]], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._on_power_mode = on_power_mode
        self._on_fan_mode = on_fan_mode
        self._power_buttons: Dict[str, QPushButton] = {}
        self._rendered_sig: Optional[Tuple[Tuple[str, str], ...]] = None
        self._fan_sliders: Dict[str, Tuple[QSlider, QLabel, QLabel]] = {}
        self._rendered_fans: List[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        title = QLabel("Performance & Fans")
        title.setObjectName("PageTitle")
        root.addWidget(title)

        # Operating Modes
        self.power_card = SectionCard("Operating & Thermal Modes")
        self.power_grid = QGridLayout()
        self.power_grid.setSpacing(8)
        self.power_group = QButtonGroup(self)
        self.power_card.vbox.addLayout(self.power_grid)
        root.addWidget(self.power_card)

        # [OC_GPU] Table Card (dynamic)
        self.oc_card = SectionCard("Factory GPU Overclock Offsets ([OC_GPU])")
        self.oc_grid = QGridLayout()
        self.oc_grid.setHorizontalSpacing(24)
        self.oc_grid.setVerticalSpacing(6)
        self.oc_card.vbox.addLayout(self.oc_grid)
        self.oc_card.hide()
        root.addWidget(self.oc_card)

        # Fan Control Card
        self.fan_card = SectionCard("Fan Mode & Speed Control")
        f_btn_row = QHBoxLayout()
        f_btn_row.setSpacing(8)
        self.fan_group = QButtonGroup(self)
        self.fan_buttons: Dict[str, QPushButton] = {}
        for fmode, label in (("auto", "AUTO"), ("turbo", "MAX / TURBO"), ("custom", "CUSTOM")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, fm=fmode: self._handle_fan_mode(fm))
            self.fan_group.addButton(btn)
            self.fan_buttons[fmode] = btn
            f_btn_row.addWidget(btn)
        self.fan_card.vbox.addLayout(f_btn_row)

        self.sliders_grid = QGridLayout()
        self.sliders_grid.setHorizontalSpacing(14)
        self.sliders_grid.setVerticalSpacing(10)
        self.fan_card.vbox.addLayout(self.sliders_grid)

        self.lbl_no_fans = QLabel("No controllable fans detected by driver.")
        self.lbl_no_fans.setObjectName("MutedText")
        self.lbl_no_fans.hide()
        self.fan_card.vbox.addWidget(self.lbl_no_fans)

        apply_row = QHBoxLayout()
        apply_row.addStretch()
        self.btn_apply_fans = QPushButton("Apply Custom Fan Speeds")
        self.btn_apply_fans.setObjectName("PrimaryBtn")
        self.btn_apply_fans.clicked.connect(lambda: self._handle_fan_mode("custom"))
        apply_row.addWidget(self.btn_apply_fans)
        self.fan_card.vbox.addLayout(apply_row)
        root.addWidget(self.fan_card)

        root.addStretch()

    def _handle_fan_mode(self, mode: str) -> None:
        if mode == "custom":
            speeds = {k: sld.value() for k, (sld, _, _) in self._fan_sliders.items()}
            self._on_fan_mode("custom", speeds)
        else:
            self._on_fan_mode(mode, None)

    def update_state(self, snap: GuiSnapshot) -> None:
        modes = snap.available_power_modes or (list(POWER_MODES) if snap.driver_loaded else [])
        sig = tuple((m, snap.power_mode_labels.get(m, m).upper()) for m in modes)
        if sig != self._rendered_sig:
            for btn in self._power_buttons.values():
                self.power_group.removeButton(btn)
                btn.deleteLater()
            self._power_buttons.clear()
            while self.power_grid.count():
                self.power_grid.takeAt(0)
            for idx, (m, lbl) in enumerate(sig):
                btn = QPushButton(lbl)
                btn.setCheckable(True)
                if m == "turbo":
                    btn.setObjectName("TurboBtn")
                btn.clicked.connect(lambda checked, mode=m: self._on_power_mode(mode))
                self.power_group.addButton(btn)
                self._power_buttons[m] = btn
                self.power_grid.addWidget(btn, idx // 5, idx % 5)
            self._rendered_sig = sig

        self.power_card.setVisible(bool(modes) or snap.driver_loaded)
        for m, btn in self._power_buttons.items():
            btn.setEnabled(snap.writable)
            btn.setChecked(m == snap.power_mode)

        # OC_GPU table
        if snap.oc_gpu_offsets:
            while self.oc_grid.count():
                item = self.oc_grid.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            for r, (prof, (core, vram)) in enumerate(snap.oc_gpu_offsets.items()):
                pl = QLabel(prof.upper())
                pl.setObjectName("MutedText")
                vl = QLabel(f"Core {core:+d} MHz   |   VRAM {vram:+d} MHz")
                vl.setObjectName("MonoLabel")
                self.oc_grid.addWidget(pl, r, 0)
                self.oc_grid.addWidget(vl, r, 1)
            self.oc_grid.setColumnStretch(1, 1)
            self.oc_card.show()
        else:
            self.oc_card.hide()

        # Dynamic fans
        fan_keys = [f.key for f in snap.fans]
        if fan_keys != self._rendered_fans:
            while self.sliders_grid.count():
                item = self.sliders_grid.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            self._fan_sliders.clear()
            for row, fan in enumerate(snap.fans):
                name_lbl = QLabel(fan.label)
                sld = QSlider(Qt.Horizontal)
                sld.setRange(0, 100)
                sld.setValue(fan.pct if fan.pct is not None else 50)
                pct_lbl = QLabel(f"{sld.value()}%")
                pct_lbl.setObjectName("MonoLabel")
                pct_lbl.setMinimumWidth(46)
                rpm_lbl = QLabel("-- RPM")
                rpm_lbl.setObjectName("MonoLabel")
                rpm_lbl.setMinimumWidth(86)
                sld.valueChanged.connect(lambda v, l=pct_lbl: l.setText(f"{v}%"))
                self.sliders_grid.addWidget(name_lbl, row, 0)
                self.sliders_grid.addWidget(sld, row, 1)
                self.sliders_grid.addWidget(pct_lbl, row, 2)
                self.sliders_grid.addWidget(rpm_lbl, row, 3)
                self._fan_sliders[fan.key] = (sld, pct_lbl, rpm_lbl)
            self._rendered_fans = fan_keys

        has_fans = bool(snap.fans) and snap.driver_loaded
        self.lbl_no_fans.setVisible(not has_fans)
        for btn in self.fan_buttons.values():
            btn.setEnabled(has_fans and snap.writable)
        self.btn_apply_fans.setEnabled(has_fans and snap.writable)

        modes_present = {f.mode for f in snap.fans if f.mode}
        if len(modes_present) == 1:
            only = next(iter(modes_present))
            if only in self.fan_buttons:
                self.fan_buttons[only].setChecked(True)
        for fan in snap.fans:
            if fan.key in self._fan_sliders:
                sld, _, rpm_lbl = self._fan_sliders[fan.key]
                sld.setEnabled(snap.writable)
                rpm_lbl.setText(f"{fan.rpm} RPM" if fan.rpm is not None else "-- RPM")


class LightingPage(QWidget):
    """Lighting page adapting to EC 4-Zone, USB HID Per-Key, EC Lightbar, and kernel LED."""

    def __init__(self, adapter: GuiBackendAdapter, on_error: Callable[[Exception], None], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.adapter = adapter
        self._on_error = on_error
        self.zone_colors: List[Tuple[int, int, int]] = [(14, 165, 233)] * 4
        self.lightbar_color: Tuple[int, int, int] = (14, 165, 233)
        self._leds_path: Optional[str] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        title = QLabel("Lighting")
        title.setObjectName("PageTitle")
        root.addWidget(title)

        # Hardware inventory card
        self.dev_card = SectionCard("Detected Lighting Hardware")
        self.lbl_devices = QLabel("Probing lighting interfaces...")
        self.lbl_devices.setObjectName("MonoLabel")
        self.lbl_devices.setWordWrap(True)
        self.dev_card.vbox.addWidget(self.lbl_devices)
        root.addWidget(self.dev_card)

        # Kernel Backlight brightness
        self.kbd_led_card = SectionCard("Keyboard Backlight Brightness (sysfs LED)")
        led_row = QHBoxLayout()
        self.sld_led_bright = QSlider(Qt.Horizontal)
        self.sld_led_bright.setRange(0, 100)
        self.lbl_led_bright = QLabel("--")
        self.lbl_led_bright.setObjectName("MonoLabel")
        self.lbl_led_bright.setMinimumWidth(64)
        self.sld_led_bright.valueChanged.connect(lambda v: self.lbl_led_bright.setText(f"{v}"))
        self.btn_apply_led = QPushButton("Set Brightness")
        self.btn_apply_led.clicked.connect(self._apply_kbd_led)
        led_row.addWidget(self.sld_led_bright, 1)
        led_row.addWidget(self.lbl_led_bright)
        led_row.addWidget(self.btn_apply_led)
        self.kbd_led_card.vbox.addLayout(led_row)
        self.kbd_led_card.hide()
        root.addWidget(self.kbd_led_card)

        # Keyboard RGB Controller Card
        self.rgb_card = SectionCard("Keyboard RGB Controller")
        top_row = QHBoxLayout()
        top_row.setSpacing(12)
        top_row.addWidget(QLabel("Effect:"))
        self.cmb_mode = QComboBox()
        for m in RGB_MODES:
            self.cmb_mode.addItem(m.capitalize(), m)
        self.cmb_mode.currentIndexChanged.connect(self._sync_rgb_ui_state)
        top_row.addWidget(self.cmb_mode)

        top_row.addWidget(QLabel("Direction:"))
        self.cmb_dir = QComboBox()
        self.cmb_dir.addItem("Right to Left", "rtl")
        self.cmb_dir.addItem("Left to Right", "ltr")
        top_row.addWidget(self.cmb_dir)

        self.chk_sync = QCheckBox("Sync All Zones")
        self.chk_sync.setChecked(True)
        top_row.addWidget(self.chk_sync)
        top_row.addStretch()
        self.rgb_card.vbox.addLayout(top_row)

        zones_row = QHBoxLayout()
        zones_row.setSpacing(8)
        self.zone_btns: List[QPushButton] = []
        for idx in range(4):
            zb = QPushButton(f"Zone {idx + 1}")
            zb.clicked.connect(lambda checked, i=idx: self._pick_color(i))
            self.zone_btns.append(zb)
            zones_row.addWidget(zb)
        self.rgb_card.vbox.addLayout(zones_row)
        self._refresh_swatches()

        sl_grid = QGridLayout()
        sl_grid.setHorizontalSpacing(14)
        sl_grid.setVerticalSpacing(10)
        sl_grid.addWidget(QLabel("Brightness"), 0, 0)
        self.sld_bright = QSlider(Qt.Horizontal)
        self.sld_bright.setRange(0, 100)
        self.sld_bright.setValue(100)
        self.lbl_bright = QLabel("100%")
        self.lbl_bright.setObjectName("MonoLabel")
        self.lbl_bright.setMinimumWidth(48)
        self.sld_bright.valueChanged.connect(lambda v: self.lbl_bright.setText(f"{v}%"))
        sl_grid.addWidget(self.sld_bright, 0, 1)
        sl_grid.addWidget(self.lbl_bright, 0, 2)

        sl_grid.addWidget(QLabel("Speed"), 1, 0)
        self.sld_speed = QSlider(Qt.Horizontal)
        self.sld_speed.setRange(0, 9)
        self.sld_speed.setValue(5)
        self.lbl_speed = QLabel("5")
        self.lbl_speed.setObjectName("MonoLabel")
        self.lbl_speed.setMinimumWidth(48)
        self.sld_speed.valueChanged.connect(lambda v: self.lbl_speed.setText(f"{v}"))
        sl_grid.addWidget(self.sld_speed, 1, 1)
        sl_grid.addWidget(self.lbl_speed, 1, 2)
        self.rgb_card.vbox.addLayout(sl_grid)

        act_row = QHBoxLayout()
        self.cmb_presets = QComboBox()
        self.cmb_presets.setMinimumWidth(160)
        self.btn_load_preset = QPushButton("Load Preset")
        self.btn_load_preset.clicked.connect(self._load_preset)
        self.btn_save_preset = QPushButton("Save Preset")
        self.btn_save_preset.clicked.connect(self._save_preset)
        self.btn_apply_rgb = QPushButton("Apply Lighting")
        self.btn_apply_rgb.setObjectName("PrimaryBtn")
        self.btn_apply_rgb.clicked.connect(self._apply_rgb)
        act_row.addWidget(self.cmb_presets)
        act_row.addWidget(self.btn_load_preset)
        act_row.addWidget(self.btn_save_preset)
        act_row.addStretch()
        act_row.addWidget(self.btn_apply_rgb)
        self.rgb_card.vbox.addLayout(act_row)
        root.addWidget(self.rgb_card)

        # Lightbar / Chassis Accent Card (EC\ACPI2 & USB Lightbar)
        self.lb_card = SectionCard("Chassis Lightbar & Logo (EC\\ACPI2 / USB)")
        lb_row = QHBoxLayout()
        lb_row.setSpacing(10)
        lb_row.addWidget(QLabel("Mode:"))
        self.cmb_lb_mode = QComboBox()
        for val, lbl in LIGHTBAR_MODES:
            self.cmb_lb_mode.addItem(lbl, val)
        self.cmb_lb_mode.setCurrentIndex(1)
        lb_row.addWidget(self.cmb_lb_mode)

        self.btn_lb_color = QPushButton("Lightbar Color")
        self.btn_lb_color.clicked.connect(self._pick_lb_color)
        lb_row.addWidget(self.btn_lb_color)

        lb_row.addWidget(QLabel("Brightness:"))
        self.sld_lb_bright = QSlider(Qt.Horizontal)
        self.sld_lb_bright.setRange(0, 100)
        self.sld_lb_bright.setValue(100)
        lb_row.addWidget(self.sld_lb_bright, 1)

        self.btn_apply_lb = QPushButton("Apply Lightbar")
        self.btn_apply_lb.setObjectName("PrimaryBtn")
        self.btn_apply_lb.clicked.connect(self._apply_lightbar)
        lb_row.addWidget(self.btn_apply_lb)
        self.lb_card.vbox.addLayout(lb_row)
        self.lb_card.hide()
        root.addWidget(self.lb_card)

        self._refresh_lb_swatch()
        self._reload_presets()
        self._sync_rgb_ui_state()
        root.addStretch()

    def _refresh_swatches(self) -> None:
        for idx, btn in enumerate(self.zone_btns):
            r, g, b = self.zone_colors[idx]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            fg = "#000000" if lum > 140 else "#FFFFFF"
            btn.setStyleSheet(
                f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid #3F3F4A;"
            )

    def _refresh_lb_swatch(self) -> None:
        r, g, b = self.lightbar_color
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        fg = "#000000" if lum > 140 else "#FFFFFF"
        self.btn_lb_color.setStyleSheet(
            f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid #3F3F4A;"
        )

    def _sync_rgb_ui_state(self) -> None:
        is_static = self.cmb_mode.currentData() == "static"
        self.sld_speed.setEnabled(not is_static)
        self.cmb_dir.setEnabled(not is_static)
        self.chk_sync.setEnabled(is_static)
        for i, btn in enumerate(self.zone_btns):
            btn.setEnabled(is_static or i == 0)

    def _pick_color(self, idx: int) -> None:
        r, g, b = self.zone_colors[idx]
        c = QColorDialog.getColor(QColor(r, g, b), self, f"Select Zone {idx + 1} Color")
        if not c.isValid():
            return
        rgb = (c.red(), c.green(), c.blue())
        if self.chk_sync.isChecked() or self.cmb_mode.currentData() != "static":
            self.zone_colors = [rgb] * 4
        else:
            self.zone_colors[idx] = rgb
        self._refresh_swatches()

    def _pick_lb_color(self) -> None:
        r, g, b = self.lightbar_color
        c = QColorDialog.getColor(QColor(r, g, b), self, "Select Lightbar Color")
        if not c.isValid():
            return
        self.lightbar_color = (c.red(), c.green(), c.blue())
        self._refresh_lb_swatch()

    def _apply_kbd_led(self) -> None:
        try:
            self.adapter.set_kbd_backlight_brightness(self.sld_led_bright.value(), self._leds_path)
        except Exception as exc:
            self._on_error(exc)

    def _apply_rgb(self) -> None:
        try:
            mode = self.cmb_mode.currentData()
            br = self.sld_bright.value()
            if mode == "static":
                self.adapter.set_rgb_zones(self.zone_colors, brightness=br)
            else:
                self.adapter.set_rgb_effect(
                    mode,
                    speed=self.sld_speed.value(),
                    brightness=br,
                    direction=self.cmb_dir.currentData(),
                    rgb=self.zone_colors[0],
                )
        except Exception as exc:
            self._on_error(exc)

    def _apply_lightbar(self) -> None:
        try:
            self.adapter.set_lightbar(
                self.cmb_lb_mode.currentData(),
                rgb=self.lightbar_color,
                speed=5,
                brightness=self.sld_lb_bright.value(),
                direction="rtl",
            )
        except Exception as exc:
            self._on_error(exc)

    def _reload_presets(self) -> None:
        self.cmb_presets.clear()
        presets = self.adapter.load_presets()
        if not presets:
            self.cmb_presets.addItem("No saved presets", "")
        else:
            for name in sorted(presets):
                self.cmb_presets.addItem(name, name)

    def _save_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "Save Lighting Preset", "Preset name:")
        if not ok or not name.strip():
            return
        data = {
            "mode": self.cmb_mode.currentData(),
            "direction": self.cmb_dir.currentData(),
            "brightness": self.sld_bright.value(),
            "speed": self.sld_speed.value(),
            "zones": [list(c) for c in self.zone_colors],
        }
        try:
            self.adapter.save_preset(name.strip(), data)
            self._reload_presets()
        except Exception as exc:
            self._on_error(exc)

    def _load_preset(self) -> None:
        name = self.cmb_presets.currentData()
        if not name:
            return
        presets = self.adapter.load_presets()
        p = presets.get(name)
        if not isinstance(p, dict):
            return
        idx = self.cmb_mode.findData(p.get("mode", "static"))
        if idx >= 0:
            self.cmb_mode.setCurrentIndex(idx)
        d_idx = self.cmb_dir.findData(p.get("direction", "rtl"))
        if d_idx >= 0:
            self.cmb_dir.setCurrentIndex(d_idx)
        self.sld_bright.setValue(int(p.get("brightness", 100)))
        self.sld_speed.setValue(int(p.get("speed", 5)))
        zones = p.get("zones")
        if isinstance(zones, list) and len(zones) == 4:
            self.zone_colors = [(int(z[0]), int(z[1]), int(z[2])) for z in zones]
            self._refresh_swatches()
        self._apply_rgb()

    def update_state(self, snap: GuiSnapshot) -> None:
        self._leds_path = snap.leds_path
        if snap.lighting_devices:
            lines = []
            for d in snap.lighting_devices:
                vp = f" [{d.vid_pid}]" if d.vid_pid else ""
                lines.append(f"{d.label}{vp}  •  transport={d.transport}  •  role={d.role}")
            self.lbl_devices.setText("\n".join(lines))
        else:
            self.lbl_devices.setText("No WMI/USB RGB lighting controller detected on this host.")

        self.rgb_card.setVisible(snap.has_kbd_rgb)
        self.btn_apply_rgb.setEnabled(snap.writable)

        self.lb_card.setVisible(snap.has_lightbar)
        self.btn_apply_lb.setEnabled(snap.writable)

        if snap.leds_path and snap.kbd_backlight_brightness is not None:
            self.sld_led_bright.blockSignals(True)
            self.sld_led_bright.setRange(0, snap.kbd_backlight_max)
            self.sld_led_bright.setValue(snap.kbd_backlight_brightness)
            self.sld_led_bright.blockSignals(False)
            self.lbl_led_bright.setText(f"{snap.kbd_backlight_brightness}/{snap.kbd_backlight_max}")
            self.kbd_led_card.show()
        else:
            self.kbd_led_card.hide()


class SystemSettingsPage(QWidget):
    """System Settings page exposing only hardware-supported toggles and GPU MUX."""

    def __init__(
        self,
        on_toggle: Callable[[str, bool], None],
        on_gpu_mode: Callable[[int], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._on_toggle = on_toggle
        self._on_gpu_mode = on_gpu_mode
        self._checkboxes: Dict[str, QCheckBox] = {}
        self._toggle_rows: Dict[str, QFrame] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        title = QLabel("System Settings")
        title.setObjectName("PageTitle")
        root.addWidget(title)

        self.toggles_card = SectionCard("Hardware Feature Toggles")
        self.toggles_layout = QVBoxLayout()
        self.toggles_layout.setSpacing(8)
        for key, label, desc in TOGGLE_LABELS:
            row = QFrame()
            row.setObjectName("MetricTile")
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(14, 10, 14, 10)
            txt = QVBoxLayout()
            txt.setSpacing(2)
            l_title = QLabel(label)
            l_title.setStyleSheet("font-weight: 600;")
            l_desc = QLabel(desc)
            l_desc.setObjectName("MutedText")
            l_desc.setWordWrap(True)
            txt.addWidget(l_title)
            txt.addWidget(l_desc)
            chk = QCheckBox()
            chk.toggled.connect(lambda checked, k=key: self._on_toggle(k, checked))
            r_lay.addLayout(txt, 1)
            r_lay.addWidget(chk)
            row.hide()
            self.toggles_layout.addWidget(row)
            self._checkboxes[key] = chk
            self._toggle_rows[key] = row

        self.lbl_no_toggles = QLabel("No optional firmware toggles exposed by the active driver/hardware.")
        self.lbl_no_toggles.setObjectName("MutedText")
        self.toggles_card.vbox.addLayout(self.toggles_layout)
        self.toggles_card.vbox.addWidget(self.lbl_no_toggles)
        root.addWidget(self.toggles_card)

        # GPU Mode card (dynamic)
        self.gpu_card = SectionCard("Graphics Mode (GPU MUX)")
        g_row = QHBoxLayout()
        self.cmb_gpu_mode = QComboBox()
        for val, lbl in GPU_MODE_CHOICES:
            self.cmb_gpu_mode.addItem(lbl, val)
        self.btn_apply_gpu = QPushButton("Apply GPU Mode")
        self.btn_apply_gpu.setObjectName("PrimaryBtn")
        self.btn_apply_gpu.clicked.connect(lambda: self._on_gpu_mode(int(self.cmb_gpu_mode.currentData())))
        g_row.addWidget(self.cmb_gpu_mode, 1)
        g_row.addWidget(self.btn_apply_gpu)
        self.gpu_card.vbox.addLayout(g_row)
        self.gpu_card.hide()
        root.addWidget(self.gpu_card)

        root.addStretch()

    def update_state(self, snap: GuiSnapshot) -> None:
        any_visible = False
        for key, _, _ in TOGGLE_LABELS:
            supported = bool(snap.supported_toggles.get(key, False))
            self._toggle_rows[key].setVisible(supported)
            if supported:
                any_visible = True
                chk = self._checkboxes[key]
                state = snap.toggle_states.get(key)
                chk.blockSignals(True)
                chk.setChecked(bool(state) if state is not None else False)
                chk.setEnabled(snap.writable or key == "battery_charge_limit")
                chk.blockSignals(False)
        self.lbl_no_toggles.setVisible(not any_visible)

        if snap.gpu_mode_supported:
            self.gpu_card.show()
            if snap.gpu_mode is not None:
                idx = self.cmb_gpu_mode.findData(snap.gpu_mode)
                if idx >= 0:
                    self.cmb_gpu_mode.setCurrentIndex(idx)
            self.btn_apply_gpu.setEnabled(snap.writable)
        else:
            self.gpu_card.hide()


class DiagnosticsPage(QWidget):
    """Diagnostics page showing real sysfs/DMI/WMI/daemon state and copyable report."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._last_report = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        hdr = QHBoxLayout()
        title = QLabel("Diagnostics")
        title.setObjectName("PageTitle")
        self.btn_copy = QPushButton("Copy Report")
        self.btn_copy.clicked.connect(self._copy_report)
        hdr.addWidget(title)
        hdr.addStretch()
        hdr.addWidget(self.btn_copy)
        root.addLayout(hdr)

        self.diag_card = SectionCard("Host, Kernel Driver & Service Inspection")
        self.diag_grid = QGridLayout()
        self.diag_grid.setHorizontalSpacing(24)
        self.diag_grid.setVerticalSpacing(8)
        self.diag_card.vbox.addLayout(self.diag_grid)
        root.addWidget(self.diag_card)

        root.addStretch()

    def _copy_report(self) -> None:
        cb = QApplication.clipboard()
        if cb and self._last_report:
            cb.setText(self._last_report)

    def update_state(self, snap: GuiSnapshot) -> None:
        while self.diag_grid.count():
            item = self.diag_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        lines: List[str] = []
        for row_idx, (key, val) in enumerate(snap.diagnostics.items()):
            kl = QLabel(key)
            kl.setObjectName("MutedText")
            vl = QLabel(val)
            vl.setObjectName("MonoLabel")
            vl.setWordWrap(True)
            vl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.diag_grid.addWidget(kl, row_idx, 0)
            self.diag_grid.addWidget(vl, row_idx, 1)
            lines.append(f"{key}: {val}")
        self.diag_grid.setColumnStretch(1, 1)
        self._last_report = "\n".join(lines)


class PredatorSenseWindow(QMainWindow):
    """Main responsive true-black PredatorSense Linux window."""

    def __init__(
        self,
        backend: Any = None,
        sysfs_root: str = "/sys",
        auto_start: bool = True,
    ) -> None:
        super().__init__()
        self.adapter = GuiBackendAdapter(backend=backend, sysfs_root=sysfs_root)
        self._current_series: Optional[str] = None
        self._auto_start = auto_start

        self.setMinimumSize(920, 620)
        self.resize(1120, 740)
        self.setWindowTitle("PredatorSense")
        icon = load_svg_icon("org.predatorsense.PredatorSense.svg", size=64)
        if not icon.isNull():
            self.setWindowIcon(icon)

        central = QWidget()
        central.setObjectName("RootCanvas")
        self.setCentralWidget(central)
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # Sidebar
        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(220)
        sb_lay = QVBoxLayout(self.sidebar)
        sb_lay.setContentsMargins(14, 18, 14, 16)
        sb_lay.setSpacing(14)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        self.lbl_logo = QLabel()
        self.lbl_logo.setFixedSize(28, 28)
        logo_pix = load_svg_pixmap("org.predatorsense.PredatorSense.svg", size=28)
        if not logo_pix.isNull():
            self.lbl_logo.setPixmap(logo_pix)
        brand_col = QVBoxLayout()
        brand_col.setSpacing(2)
        brand_title = QLabel("PREDATORSENSE")
        brand_title.setObjectName("BrandTitle")
        self.lbl_series_badge = QLabel("PREDATOR")
        self.lbl_series_badge.setObjectName("SeriesBadge")
        self.lbl_series_badge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        brand_col.addWidget(brand_title)
        brand_col.addWidget(self.lbl_series_badge)
        brand_row.addWidget(self.lbl_logo)
        brand_row.addLayout(brand_col)
        brand_row.addStretch()
        sb_lay.addLayout(brand_row)

        self.lbl_sidebar_model = QLabel("Detecting...")
        self.lbl_sidebar_model.setObjectName("MutedText")
        self.lbl_sidebar_model.setWordWrap(True)
        sb_lay.addWidget(self.lbl_sidebar_model)

        self.nav_group = QButtonGroup(self)
        self.nav_buttons: List[Tuple[QPushButton, str]] = []
        nav_specs = [
            ("Overview", "nav-overview.svg"),
            ("Performance && Fans", "nav-performance.svg"),
            ("Lighting", "nav-lighting.svg"),
            ("System Settings", "nav-settings.svg"),
            ("Diagnostics", "nav-diagnostics.svg"),
        ]
        nav_box = QVBoxLayout()
        nav_box.setSpacing(4)
        for idx, (label, icon_name) in enumerate(nav_specs):
            btn = QPushButton(f"  {label}")
            btn.setObjectName("NavBtn")
            btn.setCheckable(True)
            btn.setIconSize(QSize(18, 18))
            btn.clicked.connect(lambda checked, i=idx: self._select_page(i))
            self.nav_group.addButton(btn, idx)
            self.nav_buttons.append((btn, icon_name))
            nav_box.addWidget(btn)
        sb_lay.addLayout(nav_box)
        sb_lay.addStretch()

        self.lbl_transport = QLabel("Status: Initializing")
        self.lbl_transport.setObjectName("MonoLabel")
        self.lbl_transport.setWordWrap(True)
        sb_lay.addWidget(self.lbl_transport)

        shell.addWidget(self.sidebar)

        # Stacked Pages
        self.pages = QStackedWidget()
        self.overview_page = OverviewPage(self._on_power_mode, self._on_setup_pkexec)
        self.perf_page = PerformanceFansPage(self._on_power_mode, self._on_fan_mode)
        self.lighting_page = LightingPage(self.adapter, self._show_error)
        self.settings_page = SystemSettingsPage(self._on_toggle, self._on_gpu_mode)
        self.diag_page = DiagnosticsPage()

        for page in (
            self.overview_page,
            self.perf_page,
            self.lighting_page,
            self.settings_page,
            self.diag_page,
        ):
            self.pages.addWidget(_make_scroll_page(page))
        shell.addWidget(self.pages, 1)

        # Resource-efficient timer (runs ONLY while visible & unminimized)
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_INTERVAL_MS)
        self.timer.timeout.connect(self.refresh_status)

        self._select_page(0)
        self.refresh_status()

    def _select_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        if 0 <= index < len(self.nav_buttons):
            self.nav_buttons[index][0].setChecked(True)
        self._refresh_nav_icons()

    def _refresh_nav_icons(self) -> None:
        series = self._current_series or "predator"
        accent = SERIES_ACCENTS[series]["accent"]
        active_idx = self.pages.currentIndex()
        for idx, (btn, icon_name) in enumerate(self.nav_buttons):
            color = accent if idx == active_idx else "#8E8E98"
            btn.setIcon(load_svg_icon(icon_name, size=18, color=color))

    def _apply_series_theme(self, series: str) -> None:
        if series == self._current_series:
            return
        self._current_series = series
        palette = SERIES_ACCENTS.get(series, SERIES_ACCENTS["predator"])
        self.lbl_series_badge.setText(palette["label"])
        self.setStyleSheet(build_stylesheet(series))
        self._refresh_nav_icons()

    def _show_error(self, exc: Exception) -> None:
        QMessageBox.warning(self, "PredatorSense", str(exc))

    def _on_power_mode(self, mode: str) -> None:
        try:
            self.adapter.set_power_mode(mode)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)

    def _on_fan_mode(self, mode: str, speeds: Optional[Dict[str, int]]) -> None:
        try:
            self.adapter.set_fan_mode(mode, speeds=speeds)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)

    def _on_toggle(self, key: str, enabled: bool) -> None:
        try:
            val: Any = (80 if enabled else 100) if key == "battery_charge_limit" else enabled
            self.adapter.set_setting(key, val)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)
            self.refresh_status()

    def _on_gpu_mode(self, mode: int) -> None:
        try:
            self.adapter.set_setting("gpu_mode", mode)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)

    def _on_setup_pkexec(self) -> None:
        pkexec = shutil.which("pkexec")
        if not pkexec:
            self._show_error(RuntimeError("pkexec not found. Run `sudo systemctl enable --now predatorsensed`."))
            return
        try:
            subprocess.Popen([pkexec, "systemctl", "enable", "--now", "predatorsensed"])
        except Exception as exc:
            self._show_error(exc)

    def refresh_status(self) -> None:
        snap = self.adapter.get_snapshot()
        self._apply_series_theme(snap.series)
        accent = SERIES_ACCENTS[snap.series]["accent"]

        self.setWindowTitle(f"PredatorSense — {snap.product_name}")
        self.lbl_sidebar_model.setText(snap.product_name)
        self.lbl_transport.setText(snap.transport_label)

        self.overview_page.update_state(snap, accent)
        self.perf_page.update_state(snap)
        self.lighting_page.update_state(snap)
        self.settings_page.update_state(snap)
        self.diag_page.update_state(snap)

    def showEvent(self, event: QEvent) -> None:  # noqa: N802
        super().showEvent(event)
        if self._auto_start and not self.isMinimized() and not self.timer.isActive():
            self.timer.start(POLL_INTERVAL_MS)

    def hideEvent(self, event: QEvent) -> None:  # noqa: N802
        super().hideEvent(event)
        if self.timer.isActive():
            self.timer.stop()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            if self.isMinimized():
                if self.timer.isActive():
                    self.timer.stop()
            elif self._auto_start and self.isVisible() and not self.timer.isActive():
                self.timer.start(POLL_INTERVAL_MS)


def launch_gui() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("PredatorSense")
    app.setDesktopFileName("org.predatorsense.PredatorSense")
    win = PredatorSenseWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(launch_gui())

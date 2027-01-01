#!/usr/bin/env python3
"""PySide6 desktop GUI for PredatorSense Linux."""

from __future__ import annotations

import difflib
import importlib.resources
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import (
    Property,
    QByteArray,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    QSocketNotifier,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .client import BackendClient
from .fan_curve import (
    CRITICAL_CPU_C,
    CRITICAL_GPU_C,
    MIN_FAN_PCT,
    MAX_TEMP_C,
    MIN_TEMP_C,
    SMART_FAN_PRESETS,
    CurvePoint,
    SmartFanController,
    SmartFanDecision,
    interpolate_curve,
    normalize_curve,
    probe_trusted_cpu_temp,
    reconcile_cpu_temp,
)
from .hotkey import gui_socket_path, is_hotkey_launch_enabled, set_hotkey_launch_enabled
from .protocol import POWER_MODES, RGB_MODES, PredatorSenseBackend
from .usb_hid import USB_RGB_EFFECTS, map_4zone_to_grid

POLL_INTERVAL_MS = 2000

SERIES_ACCENTS: Dict[str, Dict[str, str]] = {
    "predator": {"accent": "#D7FEFA", "tint": "#213231", "highlight": "#ECFFFD", "label": "PREDATOR"},
    "nitro": {"accent": "#E5484D", "tint": "#3A1C1D", "highlight": "#FCA5A5", "label": "NITRO"},
    "triton": {"accent": "#99F6E4", "tint": "#1D322F", "highlight": "#CCFBF1", "label": "TRITON"},
}

SURFACE_STYLES: Dict[str, Dict[str, str]] = {
    "true_black": {
        "label": "Matte Ice",
        "canvas": "#121414",
        "rail": "#141616",
        "card": "#1A1D1D",
        "tile": "#2B2E2E",
        "tile_hover": "#343838",
        "topbar": "#141616",
        "topbar_border": "#232727",
        "border": "#2A2E2E",
        "border_strong": "#3E4343",
        "input_bg": "#232626",
        "track": "#2B2E2E",
    },
    "obsidian": {
        "label": "Deep Slate",
        "canvas": "#101316",
        "rail": "#12161A",
        "card": "#181C21",
        "tile": "#252B33",
        "tile_hover": "#2E353F",
        "topbar": "#12161A",
        "topbar_border": "#22272E",
        "border": "#272E37",
        "border_strong": "#3A434F",
        "input_bg": "#1F242B",
        "track": "#252B33",
    },
    "gunmetal": {
        "label": "Warm Matte",
        "canvas": "#141413",
        "rail": "#161615",
        "card": "#1D1D1C",
        "tile": "#2C2C2A",
        "tile_hover": "#363633",
        "topbar": "#161615",
        "topbar_border": "#262624",
        "border": "#2D2D2B",
        "border_strong": "#42423E",
        "input_bg": "#242422",
        "track": "#2C2C2A",
    },
    "oled": {
        "label": "OLED Pure Black",
        "canvas": "#000000",
        "rail": "#000000",
        "card": "#050606",
        "tile": "#0D1010",
        "tile_hover": "#161B1B",
        "topbar": "#000000",
        "topbar_border": "#171B1B",
        "border": "#1C2121",
        "border_strong": "#303838",
        "input_bg": "#0A0D0D",
        "track": "#1A1E1E",
    },
}

ACCENT_PRESETS: List[Tuple[str, Optional[str]]] = [
    ("Series Default", None),
    ("Ice Mint", "#D7FEFA"),
    ("Crimson", "#E5484D"),
    ("Soft Teal", "#99F6E4"),
    ("Slate Blue", "#60A5FA"),
    ("Violet", "#A78BFA"),
    ("Amber", "#F5C46B"),
]

_TURBO_ACCENT = "#EF6B6B"
_TURBO_DARK = "#DC2626"
_TURBO_TINT = "#3A1C1D"
_COLOR_GREEN = "#8CE99A"
_COLOR_AMBER = "#F5C46B"
_COLOR_RED = "#EF6B6B"
_TEXT_PRIMARY = "#FFFFFF"
_TEXT_SECONDARY = "#D0D6D6"
_TEXT_MUTED = "#9FA7A7"
_TEXT_DISABLED = "#7E8686"

_FONT_UI_FAMILY = '"Poppins", "Inter", "Noto Sans", "Liberation Sans", "Segoe UI", sans-serif'
_FONT_MONO_FAMILY = '"JetBrainsMono NF", "JetBrains Mono", "Fira Code", "Liberation Mono", monospace'

# Unified motion design tokens (synced flowy curves across every widget)
_MOTION_FAST = 170
_MOTION_BASE = 240
_MOTION_SLOW = 360
_EASE_FLOW = QEasingCurve.OutQuart
_EASE_SYNC = QEasingCurve.InOutCubic

_ANIMATIONS_ENABLED: bool = True
_CURRENT_SURFACE: Dict[str, str] = dict(SURFACE_STYLES["true_black"])


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    tt = max(0.0, min(1.0, t))
    return QColor(
        round(c1.red() + (c2.red() - c1.red()) * tt),
        round(c1.green() + (c2.green() - c1.green()) * tt),
        round(c1.blue() + (c2.blue() - c1.blue()) * tt),
        round(c1.alpha() + (c2.alpha() - c1.alpha()) * tt),
    )


def _relative_luminance(col: QColor) -> float:
    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(col.redF()) + 0.7152 * _lin(col.greenF()) + 0.0722 * _lin(col.blueF())


def _contrast_ratio(l1: float, l2: float) -> float:
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _contrast_fg(bg: Any) -> str:
    """Return #1A1D1D or #FFFFFF choosing whichever gives higher WCAG contrast ratio."""
    col = bg if isinstance(bg, QColor) else QColor(bg)
    if not col.isValid():
        return "#FFFFFF"
    lum = _relative_luminance(col)
    c_dark = _contrast_ratio(lum, _relative_luminance(QColor("#1A1D1D")))
    c_white = _contrast_ratio(lum, 1.0)
    return "#1A1D1D" if c_dark >= c_white else "#FFFFFF"


def _blend_hex(a: str, b: str, t: float) -> str:
    ca, cb = QColor(a), QColor(b)
    if not ca.isValid():
        return b
    if not cb.isValid():
        return a
    t = max(0.0, min(1.0, t))
    r = round(ca.red() + (cb.red() - ca.red()) * t)
    g = round(ca.green() + (cb.green() - ca.green()) * t)
    bl = round(ca.blue() + (cb.blue() - ca.blue()) * t)
    return f"#{r:02X}{g:02X}{bl:02X}"


def _density_tokens(density: str) -> Dict[str, int]:
    if density == "compact":
        return {
            "page_mx": 16,
            "page_my": 12,
            "page_gap": 10,
            "card_mx": 12,
            "card_my": 10,
            "card_gap": 8,
            "tile_mx": 10,
            "tile_my": 7,
            "btn_px": 10,
            "btn_py": 4,
            "tab_px": 12,
            "tab_py": 6,
            "combo_px": 8,
            "combo_py": 4,
            "topbar_my": 5,
        }
    return {
        "page_mx": 22,
        "page_my": 18,
        "page_gap": 14,
        "card_mx": 16,
        "card_my": 13,
        "card_gap": 11,
        "tile_mx": 12,
        "tile_my": 9,
        "btn_px": 13,
        "btn_py": 6,
        "tab_px": 14,
        "tab_py": 7,
        "combo_px": 10,
        "combo_py": 6,
        "topbar_my": 7,
    }


def _clear_layout_widgets(layout: Any) -> None:
    """Safely hide, detach, and schedule deletion of all widgets in a QLayout to prevent ghosts."""
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        sub = item.layout()
        if sub is not None:
            _clear_layout_widgets(sub)


def _surface_dict(surface_style: str = "true_black") -> Dict[str, str]:
    return SURFACE_STYLES.get(surface_style, SURFACE_STYLES["true_black"])


def _get_surface() -> Dict[str, str]:
    return _CURRENT_SURFACE


def _parse_charge_limit_state(val: Any) -> Optional[bool]:
    """Parse battery_charge_limit values accurately: 80|1 -> True, 100|0 -> False, else <= 85."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        if val in (1, 80):
            return True
        if val in (0, 100):
            return False
        return val <= 85
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("80", "1", "true", "on", "yes"):
            return True
        if s in ("100", "0", "false", "off", "no"):
            return False
        try:
            iv = int(s)
            return iv <= 85 if iv not in (0, 1) else bool(iv)
        except ValueError:
            return None
    return None


def _ui_prefs_path() -> Path:
    override = os.environ.get("PREDATORSENSE_UI_PREFS")
    if override:
        return Path(override)
    return Path.home() / ".config" / "predatorsense" / "ui_prefs.json"


def _default_smart_fan_prefs() -> Dict[str, Any]:
    return {
        "enabled": False,
        "preset": "balanced",
        "cpu_points": [list(pt) for pt in SMART_FAN_PRESETS["balanced"]["cpu"]],
        "gpu_points": [list(pt) for pt in SMART_FAN_PRESETS["balanced"]["gpu"]],
    }


def _sanitize_smart_fan_prefs(raw: Any) -> Dict[str, Any]:
    cfg = _default_smart_fan_prefs()
    if not isinstance(raw, dict):
        return cfg
    cfg["enabled"] = bool(raw.get("enabled", False))
    preset = str(raw.get("preset", "balanced")).lower()
    if preset not in ("silent", "balanced", "performance", "custom"):
        preset = "balanced"
    cfg["preset"] = preset
    cpu_pts = raw.get("cpu_points")
    gpu_pts = raw.get("gpu_points")
    if isinstance(cpu_pts, list) and len(cpu_pts) >= 2:
        cfg["cpu_points"] = [list(pt) for pt in normalize_curve(cpu_pts)]
    elif preset in SMART_FAN_PRESETS:
        cfg["cpu_points"] = [list(pt) for pt in SMART_FAN_PRESETS[preset]["cpu"]]
    if isinstance(gpu_pts, list) and len(gpu_pts) >= 2:
        cfg["gpu_points"] = [list(pt) for pt in normalize_curve(gpu_pts)]
    elif preset in SMART_FAN_PRESETS:
        cfg["gpu_points"] = [list(pt) for pt in SMART_FAN_PRESETS[preset]["gpu"]]
    return cfg


def default_ui_prefs() -> Dict[str, Any]:
    return {
        "accent_color": None,
        "surface_style": "true_black",
        "animations_enabled": True,
        "density": "comfortable",
        "minimize_to_tray": True,
        "card_orders": {},
        "smart_fan": _default_smart_fan_prefs(),
    }


def user_autostart_desktop_path() -> Path:
    cfg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(cfg) if cfg else (Path.home() / ".config")
    return base / "autostart" / "org.predatorsense.PredatorSense.desktop"


def is_login_autostart_enabled() -> bool:
    """Return True if PredatorSense is configured to autostart on user login."""
    user_file = user_autostart_desktop_path()
    candidates = [user_file, Path("/etc/xdg/autostart/org.predatorsense.PredatorSense.desktop")]
    for path in candidates:
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            hidden = False
            enabled = True
            for line in text.splitlines():
                s = line.strip()
                if s.startswith("Hidden="):
                    hidden = s.split("=", 1)[1].strip().lower() == "true"
                elif s.startswith("X-GNOME-Autostart-enabled="):
                    enabled = s.split("=", 1)[1].strip().lower() != "false"
            return (not hidden) and enabled
    return False


def set_login_autostart_enabled(enabled: bool) -> Tuple[bool, str]:
    """Enable or disable XDG login autostart via ~/.config/autostart/org.predatorsense.PredatorSense.desktop."""
    user_file = user_autostart_desktop_path()
    try:
        user_file.parent.mkdir(parents=True, exist_ok=True)
        content = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=PredatorSense\n"
            "Comment=PredatorSense hardware and lighting control\n"
            "Exec=predatorsense-gui --minimized\n"
            "Icon=org.predatorsense.PredatorSense\n"
            "Terminal=false\n"
            "Categories=System;Utility;\n"
            f"Hidden={'false' if enabled else 'true'}\n"
            f"X-GNOME-Autostart-enabled={'true' if enabled else 'false'}\n"
        )
        user_file.write_text(content, encoding="utf-8")
        return True, (
            f"Login autostart enabled ({user_file})."
            if enabled
            else f"Login autostart disabled ({user_file})."
        )
    except OSError as exc:
        return False, f"Failed to update autostart entry: {exc}"


_UI_PREFS_CACHE: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}


def load_ui_prefs() -> Dict[str, Any]:
    path = _ui_prefs_path()
    key = str(path)
    try:
        st = path.stat()
        hit = _UI_PREFS_CACHE.get(key)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return json.loads(json.dumps(hit[2]))
    except OSError:
        _UI_PREFS_CACHE.pop(key, None)
        return default_ui_prefs()
    base = default_ui_prefs()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            base.update({k: v for k, v in raw.items() if k in base})
            if not isinstance(base.get("card_orders"), dict):
                base["card_orders"] = {}
            base["smart_fan"] = _sanitize_smart_fan_prefs(base.get("smart_fan"))
        if len(_UI_PREFS_CACHE) > 8:
            _UI_PREFS_CACHE.clear()
        _UI_PREFS_CACHE[key] = (st.st_mtime_ns, st.st_size, json.loads(json.dumps(base)))
    except Exception:
        pass
    return base


def save_ui_prefs(prefs: Dict[str, Any]) -> None:
    path = _ui_prefs_path()
    _UI_PREFS_CACHE.pop(str(path), None)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(prefs, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass

FAN_LABELS: Dict[str, str] = {
    "cpu": "CPU Fan",
    "gpu1": "GPU1 Fan",
    "gpu2": "GPU2 Fan",
    "sys1": "System 1 Fan",
    "sys2": "System 2 Fan",
}

POWER_MODE_DESCRIPTIONS: Dict[str, str] = {
    "eco": "Maximum battery life — lowest power use and quietest fans",
    "quiet": "Whisper-quiet fans and lower heat for light work",
    "silent": "Whisper-quiet fans and lower heat for light work",
    "balanced": "Smart balance of performance, noise, and battery life",
    "normal": "Smart balance of performance, noise, and battery life",
    "default": "Smart balance of performance, noise, and battery life",
    "extreme": "High performance for gaming and heavy workloads",
    "performance": "High performance for gaming and heavy workloads",
    "turbo": "Maximum CPU/GPU performance and fan cooling (plug in charger)",
}

TOGGLE_LABELS: List[Tuple[str, str, str]] = [
    ("battery_charge_limit", "80% Battery Charge Limit", "Stops charging at 80% to extend long-term battery health"),
    ("lcd_overdrive", "LCD Overdrive", "Speeds up screen pixel response to reduce motion blur in games"),
    ("kbd_timeout_30s", "Auto-Dim Keyboard Backlight", "Turns off keyboard lighting automatically after 30 seconds of idle"),
    ("win_key_lock", "Disable Windows / Super Key", "Prevents accidental Start menu or desktop switches while gaming"),
    ("boot_sound_logo", "Startup Sound & Logo", "Choose whether the Predator startup sound and logo play on power-on"),
    ("usb_charging", "Power-Off USB Charging", "Lets you charge phones and accessories via USB even when the laptop is off"),
    ("turbo_led", "Turbo Button Light", "Controls the indicator light on the dedicated Turbo / Mode key"),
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

RGBTuple = Tuple[int, int, int]

KEYBOARD_MODE_LABELS: Dict[str, str] = {
    "per_key": "Per-Key RGB",
    "4zone": "4-Zone RGB",
    "3zone": "3-Zone RGB",
    "mono": "Single-Color Backlight",
    "none": "None",
}

PREDATOR_COLOR_SWATCHES: List[Tuple[str, RGBTuple]] = [
    ("Predator Cyan", (0, 200, 255)),
    ("Crimson Red", (225, 29, 72)),
    ("Electric Amber", (245, 158, 11)),
    ("Toxic Green", (16, 185, 129)),
    ("Cyber Violet", (168, 85, 247)),
    ("Pure White", (244, 244, 245)),
]

# Extended visual swatch row for the redesigned Lighting Studio
RGB_QUICK_SWATCHES: List[Tuple[str, RGBTuple]] = [
    ("Predator Cyan", (0, 200, 255)),
    ("Ice Blue", (56, 189, 248)),
    ("Deep Blue", (37, 99, 235)),
    ("Cyber Violet", (168, 85, 247)),
    ("Hot Pink", (236, 72, 153)),
    ("Crimson Red", (225, 29, 72)),
    ("Lava Orange", (249, 115, 22)),
    ("Amber Gold", (245, 158, 11)),
    ("Toxic Green", (16, 185, 129)),
    ("Neon Mint", (30, 255, 150)),
    ("Pure White", (244, 244, 245)),
]

# Human-friendly metadata for each keyboard RGB effect:
#   title, subtitle, uses_color, uses_zones, uses_speed, uses_direction
EFFECT_METADATA: Dict[str, Dict[str, Any]] = {
    "static": {
        "title": "Static",
        "subtitle": "Solid color",
        "uses_color": True,
        "uses_zones": True,
        "uses_speed": False,
        "uses_direction": False,
    },
    "breathing": {
        "title": "Breathing",
        "subtitle": "Gentle pulse",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "neon": {
        "title": "Neon",
        "subtitle": "Color cycle",
        "uses_color": False,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "wave": {
        "title": "Wave",
        "subtitle": "Rainbow sweep",
        "uses_color": False,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": True,
    },
    "shifting": {
        "title": "Shifting",
        "subtitle": "Sliding bar",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": True,
    },
    "zoom": {
        "title": "Zoom",
        "subtitle": "Center ripple",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "meteor": {
        "title": "Meteor",
        "subtitle": "Light trail",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": True,
    },
    "twinkling": {
        "title": "Twinkling",
        "subtitle": "Soft sparkle",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "snake": {
        "title": "Snake",
        "subtitle": "Chasing ribbon",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": True,
    },
    "ripple": {
        "title": "Ripple",
        "subtitle": "Keypress wave",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "rain_drop": {
        "title": "Rain Drop",
        "subtitle": "Falling drops",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "lightning": {
        "title": "Lightning",
        "subtitle": "Flash pulse",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "spot": {
        "title": "Spot",
        "subtitle": "Key spotlight",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "star": {
        "title": "Star",
        "subtitle": "Starfield glow",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "fireball": {
        "title": "Fireball",
        "subtitle": "Radiant burst",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "snow": {
        "title": "Snow",
        "subtitle": "Drifting flakes",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "heartbeat": {
        "title": "Heartbeat",
        "subtitle": "Double pulse",
        "uses_color": True,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": False,
    },
    "rainbow": {
        "title": "Rainbow",
        "subtitle": "Full spectrum",
        "uses_color": False,
        "uses_zones": False,
        "uses_speed": True,
        "uses_direction": True,
    },
    "dynamic_lighting": {
        "title": "Dynamic",
        "subtitle": "System lighting",
        "uses_color": False,
        "uses_zones": False,
        "uses_speed": False,
        "uses_direction": False,
    },
    "off": {
        "title": "Off",
        "subtitle": "Lights out",
        "uses_color": False,
        "uses_zones": False,
        "uses_speed": False,
        "uses_direction": False,
    },
}

# Built-in one-click color looks for zoned/static keyboards
BUILTIN_LIGHTING_PRESETS: List[Dict[str, Any]] = [
    {
        "name": "Cyber",
        "mode": "static",
        "zones": [(0, 200, 255), (56, 120, 255), (168, 85, 247), (236, 72, 153)],
        "brightness": 100,
    },
    {
        "name": "Ice",
        "mode": "static",
        "zones": [(224, 247, 255), (125, 211, 252), (56, 189, 248), (0, 150, 220)],
        "brightness": 100,
    },
    {
        "name": "Lava",
        "mode": "static",
        "zones": [(225, 29, 72), (249, 115, 22), (245, 158, 11), (225, 29, 72)],
        "brightness": 100,
    },
    {
        "name": "Emerald",
        "mode": "static",
        "zones": [(16, 185, 129), (30, 255, 150), (0, 200, 180), (16, 185, 129)],
        "brightness": 100,
    },
    {
        "name": "White",
        "mode": "static",
        "zones": [(244, 244, 245), (244, 244, 245), (244, 244, 245), (244, 244, 245)],
        "brightness": 100,
    },
]

# 6-row x 21-col keyboard key labels mapped to Sunrex 512B matrix slots (row * 21 + col)
PERKEY_KEY_ROWS: List[List[Tuple[int, str, str]]] = [
    [
        (0, "ESC", "fn"), (1, "F1", "fn"), (2, "F2", "fn"), (3, "F3", "fn"), (4, "F4", "fn"),
        (5, "F5", "fn"), (6, "F6", "fn"), (7, "F7", "fn"), (8, "F8", "fn"), (9, "F9", "fn"),
        (10, "F10", "fn"), (11, "F11", "fn"), (12, "F12", "fn"), (13, "PRT", "fn"), (14, "DEL", "fn"),
        (17, "HOM", "num"), (18, "PGU", "num"), (19, "PGD", "num"), (20, "END", "num"),
    ],
    [
        (0, "~", "main"), (1, "1", "main"), (2, "2", "main"), (3, "3", "main"), (4, "4", "main"),
        (5, "5", "main"), (6, "6", "main"), (7, "7", "main"), (8, "8", "main"), (9, "9", "main"),
        (10, "0", "main"), (11, "-", "main"), (12, "=", "main"), (13, "BKSP", "main"),
        (17, "NUM", "num"), (18, "/", "num"), (19, "*", "num"), (20, "-", "num"),
    ],
    [
        (0, "TAB", "main"), (1, "Q", "main"), (2, "W", "wasd"), (3, "E", "main"), (4, "R", "main"),
        (5, "T", "main"), (6, "Y", "main"), (7, "U", "main"), (8, "I", "main"), (9, "O", "main"),
        (10, "P", "main"), (11, "[", "main"), (12, "]", "main"), (13, "\\", "main"),
        (17, "7", "num"), (18, "8", "num"), (19, "9", "num"), (20, "+", "num"),
    ],
    [
        (0, "CAPS", "main"), (1, "A", "wasd"), (2, "S", "wasd"), (3, "D", "wasd"), (4, "F", "main"),
        (5, "G", "main"), (6, "H", "main"), (7, "J", "main"), (8, "K", "main"), (9, "L", "main"),
        (10, ";", "main"), (11, "'", "main"), (13, "ENTR", "main"),
        (17, "4", "num"), (18, "5", "num"), (19, "6", "num"),
    ],
    [
        (0, "SHFT", "main"), (1, "Z", "main"), (2, "X", "main"), (3, "C", "main"), (4, "V", "main"),
        (5, "B", "main"), (6, "N", "main"), (7, "M", "main"), (8, ",", "main"), (9, ".", "main"),
        (10, "/", "main"), (13, "RSHF", "main"), (15, "UP", "arrow"),
        (17, "1", "num"), (18, "2", "num"), (19, "3", "num"), (20, "ENT", "num"),
    ],
    [
        (0, "CTRL", "main"), (1, "FN", "main"), (2, "WIN", "main"), (3, "ALT", "main"),
        (6, "SPACE", "main"), (9, "RALT", "main"), (11, "RCTL", "main"),
        (14, "LFT", "arrow"), (15, "DWN", "arrow"), (16, "RGT", "arrow"),
        (17, "0", "num"), (19, ".", "num"),
    ],
]


_SVG_PIXMAP_CACHE: Dict[Tuple[str, int, Optional[str]], QPixmap] = {}
_ASSETS_DIR_CACHE: Optional[Path] = None


def _assets_dir() -> Path:
    global _ASSETS_DIR_CACHE
    if _ASSETS_DIR_CACHE is not None:
        return _ASSETS_DIR_CACHE
    local = Path(__file__).resolve().parent / "assets"
    if local.is_dir():
        _ASSETS_DIR_CACHE = local
        return local
    try:
        ref = importlib.resources.files("predatorsense").joinpath("assets")
        resolved = Path(str(ref))
        _ASSETS_DIR_CACHE = resolved
        return resolved
    except Exception:
        return local


def load_svg_pixmap(name: str, size: int = 20, color: Optional[str] = None) -> QPixmap:
    """Load an SVG asset as a crisp flat-filled QPixmap, cached by (name, size, color)."""
    key = (name, size, color)
    cached = _SVG_PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached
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
    if len(_SVG_PIXMAP_CACHE) >= 128:
        _SVG_PIXMAP_CACHE.clear()
    _SVG_PIXMAP_CACHE[key] = pix
    return pix


def load_svg_icon(name: str, size: int = 20, color: Optional[str] = None) -> QIcon:
    pix = load_svg_pixmap(name, size=size, color=color)
    return QIcon(pix) if not pix.isNull() else QIcon()


def _hex_to_tint(hex_col: str, card_bg: Optional[str] = None) -> str:
    c = QColor(hex_col)
    if not c.isValid():
        return "#1E293B"
    base = card_bg or _get_surface()["card"]
    return _blend_hex(base, hex_col, 0.16)


def _hex_to_highlight(hex_col: str) -> str:
    c = QColor(hex_col)
    if not c.isValid():
        return "#93C5FD"
    return _blend_hex(hex_col, "#FFFFFF", 0.35)


def build_stylesheet(
    series: str,
    accent_override: Optional[str] = None,
    surface_style: str = "true_black",
    density: str = "comfortable",
) -> str:
    """Return a clean, restrained dark hardware-utility QSS stylesheet."""
    palette = SERIES_ACCENTS.get(series, SERIES_ACCENTS["predator"])
    accent = accent_override if (accent_override and QColor(accent_override).isValid()) else palette["accent"]
    surf = _surface_dict(surface_style)
    canvas_bg = surf["canvas"]
    rail_bg = surf.get("rail", surf["topbar"])
    card_bg = surf["card"]
    tile_bg = surf["tile"]
    tile_hover = surf["tile_hover"]
    topbar_bg = surf["topbar"]
    topbar_border = surf["topbar_border"]
    border = surf["border"]
    border_strong = surf["border_strong"]
    input_bg = surf["input_bg"]
    track_bg = surf["track"]

    tint = _hex_to_tint(accent, card_bg) if accent_override else palette["tint"]
    highlight = _hex_to_highlight(accent) if accent_override else palette["highlight"]
    primary_fg = _contrast_fg(accent)
    primary_hover_fg = _contrast_fg(highlight)
    badge_fg = highlight if _contrast_ratio(_relative_luminance(QColor(highlight)), _relative_luminance(QColor(tint))) >= 4.5 else _contrast_fg(tint)
    pill_fg = primary_fg if _contrast_ratio(_relative_luminance(QColor(accent)), _relative_luminance(QColor(card_bg))) >= 4.5 else badge_fg

    dt = _density_tokens(density)
    btn_pad = f"{dt['btn_py']}px {dt['btn_px'] + 2}px"
    tab_pad = f"{dt['tab_py']}px {dt['tab_px']}px"
    combo_pad = f"{dt['combo_py']}px 28px {dt['combo_py']}px {dt['combo_px'] + 2}px"
    check_svg = (_assets_dir() / "checkbox-check.svg").as_posix()
    chevron_svg = (_assets_dir() / "chevron-down.svg").as_posix()
    return f"""
QMainWindow, QWidget#RootCanvas, QScrollArea, QWidget#ScrollContent {{
    background-color: {canvas_bg};
    color: {_TEXT_PRIMARY};
    font-family: {_FONT_UI_FAMILY};
    font-size: 9.5pt;
}}
QWidget {{
    color: {_TEXT_PRIMARY};
    background-color: transparent;
}}
QWidget#RootCanvas, QMainWindow, QDialog {{
    background-color: {canvas_bg};
}}
QAbstractScrollArea {{
    background-color: {canvas_bg};
}}
QDoubleSpinBox, QSpinBox {{
    background-color: {input_bg};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 4px 10px;
    color: {_TEXT_PRIMARY};
}}
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button,
QSpinBox::up-button, QSpinBox::down-button {{
    background-color: {tile_bg};
    border: none;
    width: 16px;
}}
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover,
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background-color: {tile_hover};
}}
QGroupBox {{
    background-color: {card_bg};
    border: 1px solid {border};
    border-radius: 18px;
    margin-top: 8px;
    padding-top: 10px;
    color: {_TEXT_SECONDARY};
    font-weight: 600;
    font-size: 8.5pt;
    letter-spacing: 0.4px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 14px;
    color: {_TEXT_SECONDARY};
}}
QFrame#Topbar {{
    background-color: {canvas_bg};
    border-bottom: 1px solid {topbar_border};
}}
QFrame#Sidebar {{
    background-color: {rail_bg};
    border-right: 1px solid {topbar_border};
}}
QFrame#Card {{
    background-color: transparent;
    border: none;
}}
QFrame#HeroCard {{
    background-color: transparent;
    border: none;
}}
QFrame#MetricTile {{
    background-color: {tile_bg};
    border: 1px solid {border};
    border-radius: 14px;
}}
QFrame#MetricTile:hover {{
    border-color: {border_strong};
    background-color: {tile_hover};
}}
QFrame#SerialBadgeBox {{
    background-color: {tile_bg};
    border: 1px solid {border};
    border-radius: 14px;
}}
QFrame#SerialBadgeBox:hover {{
    border-color: {border_strong};
}}
QLabel#SerialValue {{
    font-family: {_FONT_MONO_FAMILY};
    font-size: 11.5pt;
    font-weight: 700;
    letter-spacing: 0.5px;
    color: {_TEXT_PRIMARY};
}}
QFrame#HealthPill {{
    background-color: {card_bg};
    border: 1px solid {border};
    border-radius: 14px;
}}
QLabel#StatusPill {{
    background-color: {accent};
    color: {pill_fg};
    border: none;
    border-radius: 12px;
    padding: 5px 14px;
    font-family: {_FONT_UI_FAMILY};
    font-size: 8pt;
    font-weight: 700;
    letter-spacing: 0.4px;
}}
QFrame#BannerWarn {{
    background-color: #262015;
    border: 1px solid #6E5830;
    border-radius: 16px;
}}
QFrame#BannerError {{
    background-color: #291819;
    border: 1px solid #753437;
    border-radius: 16px;
}}
QLabel#BrandTitle {{
    font-size: 11pt;
    font-weight: 700;
    letter-spacing: 0.4px;
    color: {_TEXT_PRIMARY};
}}
QLabel#PageTitle {{
    font-size: 16pt;
    font-weight: 700;
    letter-spacing: -0.3px;
    color: {_TEXT_PRIMARY};
}}
QLabel#SectionTitle {{
    font-size: 8pt;
    font-weight: 600;
    letter-spacing: 0.5px;
    color: {_TEXT_MUTED};
}}
QLabel#MutedText {{
    font-size: 8.75pt;
    color: {_TEXT_MUTED};
}}
QLabel#MonoLabel {{
    font-family: {_FONT_MONO_FAMILY};
    font-size: 8.75pt;
    color: {_TEXT_SECONDARY};
}}
QLabel#MetricValue {{
    font-family: {_FONT_MONO_FAMILY};
    font-size: 15pt;
    font-weight: 700;
    color: {_TEXT_PRIMARY};
}}
QLabel#SeriesBadge {{
    background-color: {tile_bg};
    color: {accent};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 2px 9px;
    font-family: {_FONT_UI_FAMILY};
    font-size: 7pt;
    font-weight: 700;
    letter-spacing: 0.6px;
}}
QPushButton {{
    background-color: {tile_bg};
    border: 1px solid {border_strong};
    border-radius: 15px;
    padding: {btn_pad};
    font-weight: 600;
    color: {_TEXT_PRIMARY};
}}
QPushButton:hover {{
    background-color: {tile_hover};
    border-color: {_TEXT_MUTED};
    color: #FFFFFF;
}}
QPushButton:focus {{
    border: 1.5px solid {accent};
    outline: none;
}}
QComboBox:focus, QLineEdit:focus, QPlainTextEdit:focus, QSlider:focus {{
    border: 1.5px solid {accent};
    outline: none;
}}
QListWidget#PaletteList {{
    background-color: transparent;
    border: none;
    outline: none;
}}
QListWidget#PaletteList::item {{
    border-radius: 12px;
    padding: 2px 4px;
    margin: 2px 0px;
    color: {_TEXT_PRIMARY};
}}
QListWidget#PaletteList::item:hover {{
    background-color: {tile_hover};
}}
QListWidget#PaletteList::item:selected {{
    background-color: {tint};
    color: #FFFFFF;
}}
QPushButton:disabled {{
    background-color: {card_bg};
    border-color: {border};
    color: {_TEXT_DISABLED};
}}
QPushButton:checked {{
    background-color: {tint};
    border-color: {accent};
    color: #FFFFFF;
}}
QPushButton#PrimaryBtn {{
    background-color: {accent};
    border: 1px solid {accent};
    border-radius: 16px;
    color: {primary_fg};
    font-weight: 700;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: {highlight};
    border-color: {highlight};
    color: {primary_hover_fg};
}}
QPushButton#PrimaryBtn:disabled {{
    background-color: {tile_bg};
    border-color: {border};
    color: {_TEXT_DISABLED};
}}
QPushButton#TurboBtn:checked {{
    background-color: {_TURBO_TINT};
    border-color: {_TURBO_ACCENT};
    color: #FFFFFF;
}}
QPushButton#NavBtn {{
    background-color: transparent;
    border: none;
    padding: 0px;
    font-size: 8.5pt;
    font-weight: 600;
    color: {_TEXT_MUTED};
}}
QPushButton#NavBtn:hover {{
    color: {_TEXT_PRIMARY};
}}
QPushButton#NavBtn:checked {{
    color: #FFFFFF;
}}
QSlider::groove:horizontal {{
    height: 6px;
    background: {track_bg};
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background: {accent};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background: #FFFFFF;
    border: 2px solid {accent};
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}
QSlider::groove:horizontal:disabled {{
    background: {card_bg};
}}
QSlider::sub-page:horizontal:disabled {{
    background: {border_strong};
}}
QSlider::handle:horizontal:disabled {{
    background: {_TEXT_DISABLED};
    border-color: {border_strong};
}}
QComboBox {{
    background-color: {input_bg};
    border: 1px solid {border_strong};
    border-radius: 12px;
    padding: {combo_pad};
    color: {_TEXT_PRIMARY};
}}
QComboBox:hover {{
    border-color: {_TEXT_MUTED};
}}
QComboBox:disabled {{
    background-color: {card_bg};
    color: {_TEXT_DISABLED};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    border: none;
    width: 26px;
}}
QComboBox::down-arrow {{
    image: url("{chevron_svg}");
    width: 13px;
    height: 13px;
}}
QComboBox QAbstractItemView {{
    background-color: {card_bg};
    color: {_TEXT_PRIMARY};
    border: 1px solid {border_strong};
    border-radius: 10px;
    selection-background-color: {tint};
    selection-color: #FFFFFF;
    outline: none;
}}
QComboBox QAbstractItemView::item {{
    background-color: {card_bg};
    color: {_TEXT_PRIMARY};
    padding: 6px 12px;
}}
QComboBox QAbstractItemView::item:selected,
QComboBox QAbstractItemView::item:hover {{
    background-color: {tint};
    color: #FFFFFF;
}}
QCheckBox {{
    spacing: 8px;
    color: {_TEXT_PRIMARY};
    background-color: transparent;
}}
QCheckBox:disabled {{
    color: {_TEXT_DISABLED};
}}
QCheckBox::indicator {{
    width: 17px;
    height: 17px;
    border: 1px solid {border_strong};
    border-radius: 5px;
    background-color: {input_bg};
}}
QCheckBox::indicator:hover {{
    border-color: {accent};
    background-color: {tile_bg};
}}
QCheckBox::indicator:checked {{
    background-color: {accent};
    border: 1px solid {accent};
    image: url("{check_svg}");
}}
QCheckBox::indicator:checked:hover {{
    background-color: {highlight};
    border-color: {highlight};
    image: url("{check_svg}");
}}
QCheckBox::indicator:disabled {{
    background-color: {card_bg};
    border-color: {border};
}}
QCheckBox::indicator:checked:disabled {{
    background-color: {border_strong};
    border-color: {border_strong};
    image: url("{check_svg}");
}}
QLineEdit, QTextEdit, QPlainTextEdit {{
    background-color: {input_bg};
    border: 1px solid {border};
    border-radius: 12px;
    padding: 8px 12px;
    color: {_TEXT_PRIMARY};
    selection-background-color: {accent};
    selection-color: {primary_fg};
}}
QMessageBox, QDialog {{
    background-color: {card_bg};
    color: {_TEXT_PRIMARY};
}}
QMessageBox QLabel, QDialog QLabel {{
    color: {_TEXT_PRIMARY};
    background-color: transparent;
}}
QToolTip {{
    background-color: {tile_bg};
    color: {_TEXT_PRIMARY};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 5px 10px;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 4px 0;
}}
QScrollBar::handle:vertical {{
    background: {border_strong};
    min-height: 32px;
    border-radius: 3px;
}}
QScrollBar::handle:vertical:hover {{
    background: {_TEXT_MUTED};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 0 4px;
}}
QScrollBar::handle:horizontal {{
    background: {border_strong};
    min-width: 32px;
    border-radius: 3px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {_TEXT_MUTED};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}
QTabWidget::pane {{
    border: none;
    background-color: transparent;
    padding-top: 8px;
}}
QTabBar::tab {{
    background-color: {card_bg};
    border: 1px solid {border};
    border-radius: 14px;
    padding: {tab_pad};
    margin-right: 6px;
    color: {_TEXT_MUTED};
    font-weight: 600;
}}
QTabBar::tab:selected {{
    background-color: {accent};
    border-color: {accent};
    color: {primary_fg};
    font-weight: 700;
}}
QTabBar::tab:hover:!selected {{
    background-color: {tile_hover};
    color: {_TEXT_PRIMARY};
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
    serial_number: Optional[str] = None
    snid: Optional[str] = None
    serial_source: Optional[str] = None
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
    cpu_temp_source: Optional[str] = None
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
    keyboard_mode: str = "4zone"
    zone_count: int = 4
    perkey_rgb: bool = False
    perkey_hid_ready: bool = False
    perkey_hid_writable: bool = False
    lightbar_writable: bool = False
    leds_writable: bool = False
    supported_effects: List[str] = field(default_factory=list)
    has_kbd_rgb: bool = False
    has_lightbar: bool = False
    lightbar_transport: Optional[str] = None
    supported_lightbar_effects: List[str] = field(default_factory=list)
    kbd_backlight_brightness: Optional[int] = None
    kbd_backlight_max: int = 100
    current_rgb_mode: Optional[str] = None
    current_rgb_speed: Optional[int] = None
    current_rgb_brightness: Optional[int] = None
    current_rgb_direction: Optional[str] = None
    current_rgb_color: Optional[RGBTuple] = None
    current_rgb_zones: Optional[List[RGBTuple]] = None
    has_magkey: bool = False
    has_dynamic_lighting: bool = False
    # OC & GPUs
    oc_gpu_supported: bool = False
    oc_cpu_supported: bool = False
    oc_pl_cpu_supported: bool = False
    gpus: List[Dict[str, Any]] = field(default_factory=list)
    # Toggles / Misc / Utilities
    supported_toggles: Dict[str, bool] = field(default_factory=dict)
    toggle_states: Dict[str, Optional[bool]] = field(default_factory=dict)
    setting_values: Dict[str, Any] = field(default_factory=dict)
    utilities: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    gpu_mode_supported: bool = False
    gpu_mode: Optional[int] = None
    generation: str = "unknown"
    matched_profile: Optional[str] = None
    # Diagnostics
    diagnostics: Dict[str, str] = field(default_factory=dict)
    remediation_hint: Optional[str] = None


def _clamp_rgb(rgb: Sequence[int]) -> RGBTuple:
    return (
        max(0, min(255, int(rgb[0]))),
        max(0, min(255, int(rgb[1]))),
        max(0, min(255, int(rgb[2]))),
    )


class PerKeyKeyboardWidget(QFrame):
    """Interactive 6x21 Per-Key RGB matrix keyboard widget."""

    def __init__(self, on_key_clicked: Optional[Callable[[int], None]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MetricTile")
        self._on_key_clicked = on_key_clicked
        self.colors: List[RGBTuple] = [(215, 254, 250)] * 126
        self._key_buttons: Dict[int, QPushButton] = {}
        self._key_groups: Dict[str, List[int]] = {"fn": [], "wasd": [], "arrow": [], "num": [], "main": []}
        self.setMaximumWidth(1060)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        grid = QGridLayout(self)
        grid.setContentsMargins(14, 14, 14, 14)
        grid.setSpacing(4)
        for row_idx, row_keys in enumerate(PERKEY_KEY_ROWS):
            for col_idx, label, group in row_keys:
                slot = row_idx * 21 + col_idx
                btn = QPushButton(label)
                btn.setMinimumHeight(34)
                btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                span = 3 if label == "SPACE" else (2 if label in ("BKSP", "ENTR", "RSHF") else 1)
                btn.clicked.connect(lambda _chk=False, idx=slot: self._handle_click(idx))
                grid.addWidget(btn, row_idx, col_idx, 1, span)
                self._key_buttons[slot] = btn
                self._key_groups.setdefault(group, []).append(slot)
        self.refresh_colors()

    def _handle_click(self, slot: int) -> None:
        if self._on_key_clicked:
            self._on_key_clicked(slot)

    def group_slots(self, group: str) -> List[int]:
        return list(self._key_groups.get(group, []))

    def set_all(self, rgb: RGBTuple) -> None:
        self.colors = [rgb] * 126
        self.refresh_colors()

    def set_group(self, group: str, rgb: RGBTuple) -> None:
        for slot in self.group_slots(group):
            self.colors[slot] = rgb
        self.refresh_colors()

    def set_slot(self, slot: int, rgb: RGBTuple) -> None:
        if 0 <= slot < len(self.colors):
            self.colors[slot] = rgb
            self.refresh_colors()

    def apply_4zone_gradient(self, zones: Sequence[RGBTuple]) -> None:
        self.colors = map_4zone_to_grid(zones, rows=6, cols=21)
        self.refresh_colors()

    def refresh_colors(self) -> None:
        border_col = _get_surface()["border_strong"]
        for slot, btn in self._key_buttons.items():
            r, g, b = self.colors[slot]
            fg = _contrast_fg(QColor(r, g, b))
            btn.setStyleSheet(
                f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid {border_col}; "
                "border-radius: 6px; padding: 2px 3px; font-size: 7.5pt; font-weight: 700;"
            )


def _detect_init_system() -> Tuple[str, List[str], str]:
    """Detect the active Linux init system and return (name, pkexec_cmd, human_cmd)."""
    if Path("/run/systemd/system").is_dir():
        return ("systemd", ["systemctl", "enable", "--now", "predatorsensed"], "sudo systemctl enable --now predatorsensed")
    if Path("/run/openrc").is_dir():
        return ("openrc", ["rc-service", "predatorsensed", "start"], "sudo rc-update add predatorsensed default && sudo rc-service predatorsensed start")
    if Path("/run/runit").is_dir():
        return ("runit", ["sv", "start", "predatorsensed"], "sudo sv start predatorsensed")
    if Path("/run/s6").exists() or Path("/etc/s6/sv/predatorsensed").exists():
        return ("s6", ["s6-rc", "-u", "change", "predatorsensed"], "sudo s6-rc -u change predatorsensed")
    if Path("/run/dinit").exists() or Path("/run/dinitctl").exists():
        return ("dinit", ["dinitctl", "enable", "predatorsensed"], "sudo dinitctl enable predatorsensed && sudo dinitctl start predatorsensed")
    if Path("/etc/init.d/predatorsensed").exists():
        return ("sysvinit", ["service", "predatorsensed", "start"], "sudo service predatorsensed start")
    return ("unknown", [], "sudo predatorsensed")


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


_MODE_CODE_TO_NAME: Dict[int, str] = {v: k for k, v in RGB_MODES.items()}
_DIR_CODE_TO_NAME: Dict[int, str] = {0: "none", 1: "rtl", 2: "ltr"}


def _probe_current_rgb(wmi_path: Optional[str]) -> Dict[str, Any]:
    """Read current EC RGB effect and 4-zone colors from sysfs so the UI starts in sync."""
    out: Dict[str, Any] = {}
    if not wmi_path:
        return out
    wdir = Path(wmi_path)
    eff_txt = _read_text(wdir / "kbd_rgb_effect")
    if eff_txt:
        parts = eff_txt.split()
        if len(parts) >= 7:
            try:
                m_code, speed, bright, d_code, r, g, b = (int(x) for x in parts[:7])
                if m_code == 0 and bright == 0:
                    out["mode"] = "off"
                else:
                    out["mode"] = _MODE_CODE_TO_NAME.get(m_code, "static")
                out["speed"] = max(0, min(9, speed))
                out["brightness"] = max(0, min(100, bright))
                out["direction"] = _DIR_CODE_TO_NAME.get(d_code, "rtl")
                out["color"] = _clamp_rgb((r, g, b))
            except ValueError:
                pass
    z_txt = _read_text(wdir / "kbd_rgb_zones")
    if z_txt:
        parts = z_txt.split()
        if len(parts) >= 13:
            try:
                br = int(parts[0])
                zones = [
                    _clamp_rgb((int(parts[1 + i * 3]), int(parts[2 + i * 3]), int(parts[3 + i * 3])))
                    for i in range(4)
                ]
                out["zones"] = zones
                if "brightness" not in out or out.get("mode") == "static":
                    out["brightness"] = max(0, min(100, br))
            except ValueError:
                pass
    return out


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
        serial_number = st.get("serial_number") or ident.get("serial_number")
        snid = st.get("snid") or ident.get("snid")
        serial_source = st.get("serial_source") or ident.get("serial_source")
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
            t_label = "Service Connected"
        elif driver_loaded and wmi_writable:
            t_label = "Direct Control"
        elif driver_loaded:
            t_label = "Read-Only Mode"
        else:
            t_label = "Driver Offline"

        remediation: Optional[str] = None
        if not driver_loaded:
            remediation = (
                "The PredatorSense hardware driver is not loaded yet. "
                "Run `sudo ./install.sh` to install and enable hardware controls."
            )
        elif not writable:
            _, _, svc_cmd = _detect_init_system()
            remediation = (
                "Hardware controls are currently read-only. "
                f"Start the background service (`{svc_cmd}`) or click Enable Service."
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

        # OC_GPU offsets from dGPU entry (supports both [core, vram] list and {"core", "vram"} dict)
        oc_offsets: Dict[str, Tuple[int, int]] = {}
        for g in gpus:
            if g.get("is_dgpu") and isinstance(g.get("oc_offsets_mhz"), dict):
                for mode_name, vals in g["oc_offsets_mhz"].items():
                    if isinstance(vals, (list, tuple)) and len(vals) >= 2:
                        oc_offsets[mode_name] = (int(vals[0]), int(vals[1]))
                    elif isinstance(vals, dict):
                        oc_offsets[mode_name] = (int(vals.get("core", 0)), int(vals.get("vram", 0)))
                break

        oc_caps = caps.get("oc", {})

        # Lighting devices & adaptive capability flags
        lighting_devices: List[LightingDeviceSnapshot] = []
        has_kbd_rgb = bool(lighting.get("ec_4zone"))
        has_lightbar = bool(lighting.get("has_lightbar") or lighting.get("ec_lightbar"))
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
            vid_pid = f"{int(vid, 16) if isinstance(vid, str) else vid:04X}:{int(pid, 16) if isinstance(pid, str) else pid:04X}" if vid is not None and pid is not None else None
            perkey = (str(vid).lower() == "05af") or (vid == 0x05AF)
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

        perkey_rgb = bool(lighting.get("perkey_rgb") or any(d.supports_per_key for d in lighting_devices))
        perkey_hid_raw = bool(lighting.get("perkey_hid_ready") or any(d.supports_per_key for d in lighting_devices))
        hidraw_writable = bool(perms.get("hidraw_writable", False))
        # Check actual usb_hid_devices writable flag if present
        usb_devs = lighting.get("usb_hid_devices") or []
        perkey_devs = [ud for ud in usb_devs if (str(ud.get("vid", "")).lower() == "05af") or (ud.get("vid") == 0x05AF)]
        if perkey_devs:
            perkey_hid_writable = daemon_conn or any(bool(ud.get("writable", hidraw_writable)) for ud in perkey_devs)
        else:
            perkey_hid_writable = daemon_conn or (perkey_hid_raw and hidraw_writable)
        perkey_hid_ready = perkey_hid_raw
        keyboard_mode = str(
            lighting.get("keyboard_mode")
            or ("per_key" if perkey_rgb else ("4zone" if has_kbd_rgb else ("mono" if leds_path else "none")))
        )
        zone_count = int(lighting.get("zone_count", 0 if keyboard_mode in ("per_key", "none") else (4 if keyboard_mode == "4zone" else (3 if keyboard_mode == "3zone" else 1))))
        if keyboard_mode in ("per_key", "4zone", "3zone"):
            has_kbd_rgb = True
        supported_effects = list(lighting.get("supported_effects") or [])
        if not supported_effects and has_kbd_rgb:
            supported_effects = list(USB_RGB_EFFECTS.keys()) if perkey_rgb else ["off", *RGB_MODES.keys()]
        lightbar_transport = lighting.get("lightbar_transport") or ("ec_wmi" if lighting.get("ec_lightbar") else ("usb_hid" if has_lightbar else None))
        lb_usb_devs = [ud for ud in usb_devs if any(r in (ud.get("roles") or []) for r in ("lightbar", "lightbar_rear", "cover_logo", "infinite_ring", "logo"))]
        if lightbar_transport == "usb_hid" and lb_usb_devs:
            lightbar_writable = daemon_conn or any(bool(ud.get("writable", hidraw_writable)) for ud in lb_usb_devs)
        elif lightbar_transport == "usb_hid":
            lightbar_writable = daemon_conn or hidraw_writable
        else:
            lightbar_writable = writable
        leds_writable = daemon_conn or bool(perms.get("leds_writable", False)) or (bool(leds_path) and os.access(Path(leds_path) / "brightness", os.W_OK))
        supported_lb_effects = list(lighting.get("supported_lightbar_effects") or (["off", *RGB_MODES.keys()] if has_lightbar else []))

        kbd_bright = st.get("kbd_brightness")
        kbd_max = int(lighting.get("kbd_max_brightness") or 100)
        if leds_path:
            mx = _read_int(Path(leds_path) / "max_brightness")
            if mx:
                kbd_max = mx

        # Battery
        bat = st.get("battery") or {}
        bat_present = bool(bat.get("present", False))

        # Settings / toggles / structured utilities
        st_settings = st.get("settings") or {}
        raw_utilities = caps.get("utilities") if isinstance(caps.get("utilities"), dict) else {}
        utilities: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in raw_utilities.items() if isinstance(v, dict)}
        supported_toggles: Dict[str, bool] = {}
        toggle_states: Dict[str, Optional[bool]] = {}
        setting_values: Dict[str, Any] = dict(st_settings)
        if st.get("turbo_led") is not None:
            setting_values["turbo_led"] = st.get("turbo_led")
        if "battery_charge_limit" not in setting_values and bat.get("charge_control_end_threshold") is not None:
            setting_values["battery_charge_limit"] = bat.get("charge_control_end_threshold")

        for key, label, desc in TOGGLE_LABELS:
            u_meta = utilities.get(key)
            is_sup = bool(u_meta.get("supported")) if u_meta is not None else bool(settings_cap.get(key))
            if is_sup:
                supported_toggles[key] = True
                if key == "turbo_led":
                    toggle_states[key] = st.get("turbo_led")
                elif key == "battery_charge_limit":
                    val = setting_values.get("battery_charge_limit")
                    toggle_states[key] = _parse_charge_limit_state(val)
                else:
                    val = setting_values.get(key)
                    toggle_states[key] = bool(val) if val is not None else None
                if key not in utilities:
                    utilities[key] = {
                        "key": key,
                        "supported": True,
                        "kind": "bool_threshold" if key == "battery_charge_limit" else "bool",
                        "label": label,
                        "description": desc,
                        "writable": writable,
                    }

        gpu_mode_meta = utilities.get("gpu_mode")
        gpu_mode_supported = bool(gpu_mode_meta.get("supported")) if gpu_mode_meta is not None else bool(settings_cap.get("gpu_mode"))
        gpu_mode_raw = st_settings.get("gpu_mode")
        gpu_mode = int(gpu_mode_raw) if (isinstance(gpu_mode_raw, int) and not isinstance(gpu_mode_raw, bool)) else None
        if gpu_mode_supported and "gpu_mode" not in utilities:
            utilities["gpu_mode"] = {
                "key": "gpu_mode",
                "supported": True,
                "kind": "enum",
                "label": "Graphics Mode (GPU MUX)",
                "description": "Select display routing mode between integrated and discrete GPU",
                "options": [{"value": v, "label": l} for v, l in GPU_MODE_CHOICES],
                "writable": writable,
            }

        avail_modes = list(st.get("available_power_modes") or thermal.get("available_power_modes") or [])
        mode_labels = dict(thermal.get("display_labels") or {})

        usb_summary = ", ".join(
            f"{d.vid_pid or d.transport} ({d.role})" for d in lighting_devices if d.transport != "ec_wmi"
        ) or "None"

        diags = {
            "Vendor / Model": f"{vendor} {product}".strip(),
            "Board / BIOS": f"{board} / {bios}",
            "Serial Number": str(serial_number or "Unavailable (root/daemon required)"),
            "SNID": str(snid or "Unavailable"),
            "Series / Generation": f"{series.upper()} / {ident.get('generation', 'unknown')}",
            "Matched Profile": str(ident.get("matched_profile") or "Dynamic sysfs probe"),
            "Driver Loaded": "Yes" if driver_loaded else "No",
            "Init System": _detect_init_system()[0],
            "Transport": t_label,
            "Keyboard Lighting": f"{KEYBOARD_MODE_LABELS.get(keyboard_mode, keyboard_mode)} (perkey_hid={perkey_hid_ready})",
            "Lightbar": f"{lightbar_transport}" if has_lightbar else "None",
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

        rgb_live = _probe_current_rgb(wmi_path) if (wmi_path and os.path.isdir(wmi_path)) else {}

        cpu_temp_c = st.get("cpu_temp_c")
        cpu_temp_source = st.get("cpu_temp_source")
        if (not cpu_temp_source) and ((not self._explicit_backend) or self.sysfs_root != Path("/sys")):
            trusted_c, trusted_src = probe_trusted_cpu_temp(self.sysfs_root)
            cpu_temp_c, cpu_temp_source = reconcile_cpu_temp(
                cpu_temp_c, trusted_c, trusted_src, sys_temp_c=st.get("sys_temp_c")
            )

        diags["CPU Temp Sensor"] = str(cpu_temp_source or "Unavailable")

        return GuiSnapshot(
            sys_vendor=vendor,
            product_name=product,
            board_name=board,
            bios_version=bios,
            series=series,
            serial_number=serial_number,
            snid=snid,
            serial_source=serial_source,
            driver_loaded=driver_loaded,
            daemon_connected=daemon_conn,
            transport_label=t_label,
            writable=writable,
            facer_conflict=facer_loaded,
            wmi_path=wmi_path,
            hwmon_path=hwmon_path,
            leds_path=leds_path,
            platform_profile_choices=pp_choices,
            cpu_temp_c=cpu_temp_c,
            cpu_temp_source=cpu_temp_source,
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
            keyboard_mode=keyboard_mode,
            zone_count=zone_count,
            perkey_rgb=perkey_rgb,
            perkey_hid_ready=perkey_hid_ready,
            perkey_hid_writable=perkey_hid_writable,
            lightbar_writable=lightbar_writable,
            leds_writable=leds_writable,
            supported_effects=supported_effects,
            has_kbd_rgb=has_kbd_rgb,
            has_lightbar=has_lightbar,
            lightbar_transport=lightbar_transport,
            supported_lightbar_effects=supported_lb_effects,
            kbd_backlight_brightness=kbd_bright,
            kbd_backlight_max=kbd_max,
            current_rgb_mode=rgb_live.get("mode"),
            current_rgb_speed=rgb_live.get("speed"),
            current_rgb_brightness=rgb_live.get("brightness"),
            current_rgb_direction=rgb_live.get("direction"),
            current_rgb_color=rgb_live.get("color"),
            current_rgb_zones=rgb_live.get("zones"),
            has_magkey=bool(lighting.get("has_magkey", False)),
            has_dynamic_lighting=bool(lighting.get("has_dynamic_lighting", False)),
            oc_gpu_supported=bool(oc_caps.get("gpu_supported", bool(oc_offsets))),
            oc_cpu_supported=bool(oc_caps.get("cpu_supported", False)),
            oc_pl_cpu_supported=bool(oc_caps.get("pl_cpu_supported", False)),
            gpus=list(gpus),
            supported_toggles=supported_toggles,
            toggle_states=toggle_states,
            setting_values=setting_values,
            utilities=utilities,
            gpu_mode_supported=gpu_mode_supported,
            gpu_mode=gpu_mode,
            generation=str(ident.get("generation") or "unknown"),
            matched_profile=ident.get("matched_profile"),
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
            "Init System": _detect_init_system()[0],
            "Transport": t_label,
            "WMI Sysfs Path": str(wmi_path or "Not bound"),
            "HWMON Path": str(hwmon_path or "None"),
            "facer Module": "Loaded (conflicting)" if facer_loaded else "Not loaded",
        }
        perkey_fixture = any(d.supports_per_key for d in lighting_devices)
        kbd_mode_fix = "per_key" if perkey_fixture else ("4zone" if has_kbd_rgb else "none")
        return GuiSnapshot(
            sys_vendor=vendor,
            product_name=prod,
            board_name=board,
            bios_version=bios,
            series=series,
            serial_number=model.get("serial_number"),
            snid=model.get("snid"),
            driver_loaded=driver_loaded,
            daemon_connected=daemon_conn,
            transport_label=t_label,
            writable=writable,
            facer_conflict=facer_loaded,
            wmi_path=wmi_path,
            hwmon_path=hwmon_path,
            cpu_temp_c=telem.get("cpu_temp_c"),
            cpu_temp_source=telem.get("cpu_temp_source"),
            gpu_temp_c=gpu_t,
            gpu2_temp_c=telem.get("gpu2_temp_c"),
            sys_temp_c=telem.get("sys_temp_c"),
            gpu_suspended=gpu_susp,
            fans=fans,
            power_mode=state.get("power_mode"),
            available_power_modes=list(caps.get("thermal", {}).get("profiles", [])),
            oc_gpu_offsets=oc_offsets,
            lighting_devices=lighting_devices,
            keyboard_mode=kbd_mode_fix,
            zone_count=0 if perkey_fixture else (4 if has_kbd_rgb else 0),
            perkey_rgb=perkey_fixture,
            perkey_hid_ready=perkey_fixture,
            perkey_hid_writable=perkey_fixture and writable,
            lightbar_writable=has_lightbar and writable,
            leds_writable=writable,
            supported_effects=(list(USB_RGB_EFFECTS.keys()) if perkey_fixture else (["off", *RGB_MODES.keys()] if has_kbd_rgb else [])),
            has_kbd_rgb=has_kbd_rgb,
            has_lightbar=has_lightbar,
            supported_lightbar_effects=["off", *RGB_MODES.keys()] if has_lightbar else [],
            supported_toggles=misc_caps,
            toggle_states=misc_state,
            gpu_mode_supported=bool(misc_caps.get("gpu_mux") or misc_caps.get("gpu_mode")),
            gpu_mode=state.get("gpu_mode") if (isinstance(state.get("gpu_mode"), int) and not isinstance(state.get("gpu_mode"), bool)) else None,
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
            cpu_temp_source=getattr(st, "cpu_temp_source", None),
            gpu_temp_c=st.gpu_temp_c,
            sys_temp_c=st.sys_temp_c,
            gpu_suspended=rtd3 and (st.gpu_temp_c is None or st.gpu_temp_c == 0),
            fans=fans,
            power_mode=st.power_mode,
            available_power_modes=list(st.available_power_modes or []),
            kbd_backlight_brightness=kbd_br,
            kbd_backlight_max=kbd_max,
            leds_writable=bool(leds_path and os.access(Path(leds_path) / "brightness", os.W_OK)),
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

    def set_perkey_rgb(
        self,
        colors: Optional[List[RGBTuple]] = None,
        fill_rgb: Optional[RGBTuple] = None,
        clear: bool = False,
        brightness: int = 100,
        layout: str = "matrix",
    ) -> None:
        if hasattr(self.backend, "set_perkey_rgb"):
            try:
                self.backend.set_perkey_rgb(
                    layout=layout,
                    colors=colors,
                    fill_rgb=fill_rgb,
                    clear=clear,
                    brightness=brightness,
                )
            except TypeError:
                from .usb_hid import build_perkey_matrix, build_perkey_solid_matrix
                if clear:
                    frame = build_perkey_solid_matrix((0, 0, 0), brightness=0, layout=layout)
                elif colors is not None:
                    frame = build_perkey_matrix(colors, brightness=brightness, layout=layout)
                elif fill_rgb is not None:
                    frame = build_perkey_solid_matrix(fill_rgb, brightness=brightness, layout=layout)
                else:
                    raise ValueError("Provide colors, fill_rgb, or clear")
                self.backend.set_perkey_rgb(frame, layout=layout)
            return
        raise NotImplementedError("Per-key RGB control is not supported by this backend")

    def set_lightbar(
        self,
        mode: str,
        rgb: Tuple[int, int, int],
        speed: int,
        brightness: int,
        direction: str,
        zones: Optional[List[RGBTuple]] = None,
    ) -> None:
        if hasattr(self.backend, "set_lightbar"):
            self.backend.set_lightbar(mode, rgb=rgb, speed=speed, brightness=brightness, direction=direction, zones=zones)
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

    def set_kbd_backlight_brightness(self, pct: int, leds_path: Optional[str]) -> None:
        pct_clamped = max(0, min(100, int(pct)))
        if hasattr(self.backend, "set_kbd_brightness"):
            self.backend.set_kbd_brightness(pct_clamped)
            return
        if leds_path:
            mx = _read_int(Path(leds_path) / "max_brightness") or 100
            raw = round((pct_clamped / 100.0) * mx)
            Path(leds_path, "brightness").write_text(f"{raw}\n", encoding="utf-8")

    def load_presets(self) -> Dict[str, dict]:
        if hasattr(self.backend, "load_presets"):
            raw = self.backend.load_presets()
        else:
            raw = PredatorSenseBackend.load_presets()
        return raw if isinstance(raw, dict) else {}

    def save_preset(self, name: str, data: dict) -> None:
        if hasattr(self.backend, "save_preset"):
            self.backend.save_preset(name, data)
            return
        PredatorSenseBackend.save_preset(name, data)

    def delete_preset(self, name: str) -> None:
        if hasattr(self.backend, "delete_preset"):
            self.backend.delete_preset(name)
            return
        p = PredatorSenseBackend.presets_path()
        presets = self.load_presets()
        if name in presets:
            presets.pop(name, None)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(presets, indent=2), encoding="utf-8")


def fade_in_widget(widget: Optional[QWidget], duration_ms: int = _MOTION_BASE, slide_px: int = 8) -> None:
    """Smoothly fade (and gently settle vertically) a page or tab with synced OutQuart easing."""
    if widget is None:
        return
    prev = getattr(widget, "_fade_anim", None)
    if prev is not None and prev.state() == QPropertyAnimation.Running:
        prev.stop()
    prev_s = getattr(widget, "_slide_anim", None)
    if prev_s is not None and prev_s.state() == QPropertyAnimation.Running:
        prev_s.stop()
    if not _ANIMATIONS_ENABLED or not widget.isVisible():
        widget.setGraphicsEffect(None)
        return
    eff = QGraphicsOpacityEffect(widget)
    eff.setOpacity(0.18)
    widget.setGraphicsEffect(eff)
    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(duration_ms)
    anim.setStartValue(0.18)
    anim.setEndValue(1.0)
    anim.setEasingCurve(_EASE_FLOW)
    anim.finished.connect(lambda: widget.setGraphicsEffect(None))
    widget._fade_anim = anim  # type: ignore[attr-defined]
    anim.start()

    # Optional subtle vertical settle on inner scroll content so layout geometry stays rock solid
    inner = widget.widget() if isinstance(widget, QScrollArea) else None
    if inner is not None and slide_px > 0:
        base_pos = getattr(inner, "_rest_pos", None)
        if base_pos is None:
            base_pos = inner.pos()
            inner._rest_pos = base_pos  # type: ignore[attr-defined]
        s_anim = QPropertyAnimation(inner, b"pos", widget)
        s_anim.setDuration(duration_ms)
        s_anim.setStartValue(QPoint(base_pos.x(), base_pos.y() + slide_px))
        s_anim.setEndValue(base_pos)
        s_anim.setEasingCurve(_EASE_FLOW)
        s_anim.finished.connect(lambda: inner.move(base_pos))
        widget._slide_anim = s_anim  # type: ignore[attr-defined]
        s_anim.start()


def _wire_tab_fade(tabs: QTabWidget, duration_ms: int = 200) -> None:
    """Attach a smooth synced fade-in transition whenever the active tab changes."""
    tabs.currentChanged.connect(lambda idx: fade_in_widget(tabs.widget(idx), duration_ms=duration_ms, slide_px=0))


class _FocusPulseOverlay(QWidget):
    """Temporary soft glowing rounded border that pulses over a searched target widget."""

    def __init__(self, target: QWidget, accent: str) -> None:
        super().__init__(target)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._accent = QColor(accent)
        self._alpha = 0.0
        self.setGeometry(target.rect())
        self.raise_()
        self.show()

        self._anim = QPropertyAnimation(self, b"pulseAlpha", self)
        self._anim.setDuration(920)
        self._anim.setKeyValueAt(0.0, 0.0)
        self._anim.setKeyValueAt(0.18, 0.95)
        self._anim.setKeyValueAt(0.45, 0.25)
        self._anim.setKeyValueAt(0.68, 0.85)
        self._anim.setKeyValueAt(1.0, 0.0)
        self._anim.setEasingCurve(_EASE_SYNC)
        self._anim.finished.connect(self.deleteLater)
        self._anim.start()

    def _get_alpha(self) -> float:
        return self._alpha

    def _set_alpha(self, val: float) -> None:
        self._alpha = max(0.0, min(1.0, val))
        self.update()

    pulseAlpha = Property(float, _get_alpha, _set_alpha)  # type: ignore[arg-type]

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
        fill = QColor(self._accent)
        fill.setAlphaF(0.10 * self._alpha)
        pen_col = QColor(self._accent)
        pen_col.setAlphaF(0.92 * self._alpha)
        p.setBrush(QBrush(fill))
        p.setPen(QPen(pen_col, 2.2))
        p.drawRoundedRect(r, 12.0, 12.0)
        p.end()


def pulse_highlight_widget(widget: Optional[QWidget], accent: str = "#D7FEFA", scroll_area: Optional[QScrollArea] = None) -> None:
    """Scroll target widget into view and briefly highlight it so Ctrl+K jumps feel effortless."""
    if widget is None:
        return
    if scroll_area is not None:
        try:
            scroll_area.ensureWidgetVisible(widget, 48, 64)
        except Exception:
            pass
    if _ANIMATIONS_ENABLED and widget.isVisible():
        _FocusPulseOverlay(widget, accent)


@dataclass(frozen=True)
class SearchEntry:
    """Single searchable setting, page, theme, or quick action for the Ctrl+K Command Palette."""

    entry_id: str
    title: str
    subtitle: str
    category: str  # "Page" | "Setting" | "Lighting" | "Performance" | "Theme" | "Action"
    keywords: Tuple[str, ...]
    action: Callable[[], None] = field(repr=False, compare=False)
    shortcut_hint: str = ""


def _damerau_levenshtein(a: str, b: str) -> int:
    """Pure-stdlib optimal string alignment distance (handles insertions, deletions, swaps)."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    if abs(la - lb) > 4:
        return abs(la - lb) + 1
    prev2: List[int] = list(range(lb + 1))
    prev: List[int] = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cb = b[j - 1]
            cost = 0 if ca == cb else 1
            best = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                best = min(best, prev2[j - 2] + 1)
            cur[j] = best
        prev2, prev = prev, cur
    return prev[lb]


def _normalize_search_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _is_subsequence(needle: str, haystack: str) -> bool:
    it = iter(haystack)
    return all(ch in it for ch in needle)


def fuzzy_score_entry(query: str, entry: SearchEntry) -> Tuple[float, Optional[str]]:
    """Score a SearchEntry against a potentially misspelled query.

    Returns (score, matched_correction_word_or_None). Score == 0 means no match.
    """
    q_norm = _normalize_search_text(query)
    if not q_norm:
        return 1.0, None

    title_norm = _normalize_search_text(entry.title)
    sub_norm = _normalize_search_text(entry.subtitle)
    kw_norms = [_normalize_search_text(k) for k in entry.keywords]
    title_words = [w for w in title_norm.split() if w]
    all_words = list(dict.fromkeys(
        title_words
        + [w for kw in kw_norms for w in kw.split() if w]
        + [w for w in sub_norm.split() if len(w) >= 3]
    ))

    # Fast exact / prefix / substring boosts
    base_bonus = 0.0
    if q_norm == title_norm:
        return 1000.0, None
    if title_norm.startswith(q_norm):
        base_bonus = max(base_bonus, 360.0)
    elif q_norm in title_norm:
        base_bonus = max(base_bonus, 260.0)
    for kw in kw_norms:
        if q_norm == kw:
            base_bonus = max(base_bonus, 320.0)
        elif kw.startswith(q_norm):
            base_bonus = max(base_bonus, 240.0)
        elif q_norm in kw:
            base_bonus = max(base_bonus, 180.0)
    if q_norm in sub_norm:
        base_bonus = max(base_bonus, 120.0)

    q_tokens = q_norm.split()
    total_token_score = 0.0
    correction_hint: Optional[str] = None
    matched_tokens = 0

    for qt in q_tokens:
        best_tok = 0.0
        best_word = ""
        exact_hit = False
        for word in all_words:
            if qt == word:
                best_tok = 100.0
                best_word = word
                exact_hit = True
                break
            if word.startswith(qt):
                sc = 88.0 - min(12.0, (len(word) - len(qt)) * 1.2)
                if sc > best_tok:
                    best_tok = sc
                    best_word = word
                    exact_hit = True
            elif len(qt) >= 2 and qt in word:
                sc = 68.0
                if sc > best_tok:
                    best_tok = sc
                    best_word = word
                    exact_hit = True
            else:
                # Typo-tolerant edit distance + SequenceMatcher ratio
                dist = _damerau_levenshtein(qt, word)
                max_len = max(len(qt), len(word))
                max_allowed = 1 if len(qt) <= 3 else (2 if len(qt) <= 6 else 3)
                if dist <= max_allowed:
                    sc = 72.0 - dist * 16.0 - (abs(len(qt) - len(word)) * 2.0)
                    if sc > best_tok:
                        best_tok = sc
                        best_word = word
                ratio = difflib.SequenceMatcher(None, qt, word).ratio()
                if ratio >= 0.56:
                    sc = ratio * 66.0
                    if sc > best_tok:
                        best_tok = sc
                        best_word = word
                elif len(qt) >= 3 and len(word) >= 4 and word.startswith(qt[:2]) and _is_subsequence(qt, word):
                    sc = 40.0
                    if sc > best_tok:
                        best_tok = sc
                        best_word = word

        # Also try subsequence match for short abbreviations like "cl" or "kb"
        if best_tok < 30.0 and len(qt) >= 2:
            if _is_subsequence(qt, title_norm.replace(" ", "")):
                best_tok = max(best_tok, 34.0)
                best_word = entry.title
            initials = "".join(w[0] for w in title_words)
            if initials.startswith(qt):
                best_tok = max(best_tok, 64.0)
                best_word = entry.title

        if best_tok >= 32.0:
            matched_tokens += 1
            total_token_score += best_tok
            if not exact_hit and best_word and best_word != entry.title and correction_hint is None:
                correction_hint = best_word

    # Whole-query fuzzy similarity against title (catches merged/split typos like "chargelimit" or "breea thing")
    whole_ratio = difflib.SequenceMatcher(None, q_norm.replace(" ", ""), title_norm.replace(" ", "")).ratio()
    if whole_ratio >= 0.58:
        total_token_score = max(total_token_score, whole_ratio * 95.0)
        if matched_tokens == 0 and correction_hint is None:
            correction_hint = entry.title

    if base_bonus == 0.0 and matched_tokens == 0 and whole_ratio < 0.58:
        return 0.0, None

    coverage = matched_tokens / max(1, len(q_tokens))
    # Require decent coverage on multi-word queries unless strong base substring/whole match
    if len(q_tokens) >= 2 and coverage < 0.5 and base_bonus == 0.0 and whole_ratio < 0.65:
        return 0.0, None

    score = base_bonus + total_token_score * (0.65 + 0.35 * coverage)
    # Slight boost when query matches title directly rather than only secondary keyword
    if whole_ratio >= 0.45:
        score += whole_ratio * 24.0
    if base_bonus >= 180.0:
        correction_hint = None
    return score, correction_hint


def fuzzy_search_entries(
    query: str,
    entries: Sequence[SearchEntry],
    limit: int = 12,
) -> List[Tuple[SearchEntry, float, Optional[str]]]:
    """Return top fuzzy-matched SearchEntry tuples sorted by descending relevance."""
    q = query.strip()
    if not q:
        return [(e, 1.0, None) for e in entries[:limit]]
    scored: List[Tuple[SearchEntry, float, Optional[str]]] = []
    for entry in entries:
        sc, hint = fuzzy_score_entry(q, entry)
        if sc > 0.0:
            scored.append((entry, sc, hint))
    scored.sort(key=lambda item: (-item[1], item[0].title.lower()))
    return scored[:limit]


class CommandPaletteDialog(QDialog):
    """Sleek Ctrl+K floating fuzzy search palette for pages, settings, lighting, themes, and actions."""

    def __init__(
        self,
        entries: Sequence[SearchEntry],
        accent: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._entries = list(entries)
        self._accent = accent
        self._current_matches: List[Tuple[SearchEntry, float, Optional[str]]] = []
        self._selected_entry: Optional[SearchEntry] = None

        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)
        self.setFixedWidth(580)

        surf = _get_surface()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.card = QFrame()
        self.card.setObjectName("PaletteCard")
        self.card.setStyleSheet(
            f"QFrame#PaletteCard {{ background-color: {surf['card']}; "
            f"border: 1.5px solid {surf['border_strong']}; border-radius: 18px; }}"
        )
        c_lay = QVBoxLayout(self.card)
        c_lay.setContentsMargins(16, 14, 16, 12)
        c_lay.setSpacing(10)

        # Search input row
        in_row = QHBoxLayout()
        in_row.setSpacing(10)
        lbl_icon = QLabel("⌕")
        lbl_icon.setStyleSheet(f"font-size: 16pt; color: {accent}; background: transparent; padding-bottom: 2px;")
        self.txt_query = QLineEdit()
        self.txt_query.setPlaceholderText("Search settings, lighting, themes, actions…  (typo-tolerant)")
        self.txt_query.setStyleSheet(
            f"QLineEdit {{ background-color: transparent; border: none; color: {_TEXT_PRIMARY}; "
            "font-size: 11.5pt; font-weight: 500; padding: 6px 2px; }"
            "QLineEdit:focus { border: none; }"
        )
        self.txt_query.textChanged.connect(self._refresh_results)
        self.txt_query.installEventFilter(self)

        esc_badge = QLabel("ESC")
        esc_badge.setStyleSheet(
            f"background-color: {surf['tile']}; color: {_TEXT_MUTED}; border: 1px solid {surf['border']}; "
            "border-radius: 6px; padding: 3px 7px; font-size: 7.5pt; font-weight: 700;"
        )
        in_row.addWidget(lbl_icon)
        in_row.addWidget(self.txt_query, 1)
        in_row.addWidget(esc_badge)
        c_lay.addLayout(in_row)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background-color: {surf['border']};")
        c_lay.addWidget(sep)

        # Optional fuzzy correction banner ("Showing closest matches for...")
        self.lbl_did_you_mean = QLabel("")
        self.lbl_did_you_mean.setStyleSheet(
            f"color: {accent}; font-size: 8.25pt; font-weight: 600; padding: 2px 6px; background: transparent;"
        )
        self.lbl_did_you_mean.hide()
        c_lay.addWidget(self.lbl_did_you_mean)

        # Results list
        self.list_results = QListWidget()
        self.list_results.setObjectName("PaletteList")
        self.list_results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_results.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list_results.setMaximumHeight(390)
        self.list_results.setMinimumHeight(190)
        self.list_results.itemActivated.connect(self._activate_current)
        self.list_results.itemClicked.connect(lambda _it: self._activate_current())
        c_lay.addWidget(self.list_results)

        self.lbl_empty = QLabel("No matching settings found — try another word.")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        self.lbl_empty.setStyleSheet(f"color: {_TEXT_MUTED}; font-size: 9pt; padding: 28px 0;")
        self.lbl_empty.hide()
        c_lay.addWidget(self.lbl_empty)

        # Footer keyboard hint bar
        sep2 = QFrame()
        sep2.setFixedHeight(1)
        sep2.setStyleSheet(f"background-color: {surf['border']};")
        c_lay.addWidget(sep2)

        foot = QHBoxLayout()
        foot.setSpacing(14)
        for hint in ("↑↓  Navigate", "↵  Open / Apply", "Esc  Close"):
            hl = QLabel(hint)
            hl.setStyleSheet(f"color: {_TEXT_MUTED}; font-size: 7.75pt; font-weight: 500;")
            foot.addWidget(hl)
        foot.addStretch(1)
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet(f"color: {_TEXT_DISABLED}; font-size: 7.75pt;")
        foot.addWidget(self.lbl_count)
        c_lay.addLayout(foot)

        outer.addWidget(self.card)
        self._refresh_results("")

    def _refresh_results(self, query: str) -> None:
        self._current_matches = fuzzy_search_entries(query, self._entries, limit=10)
        self.list_results.clear()
        surf = _get_surface()
        fg_accent = _contrast_fg(QColor(self._accent))

        if not self._current_matches:
            self.list_results.hide()
            self.lbl_empty.show()
            self.lbl_did_you_mean.hide()
            self.lbl_count.setText("0 results")
            self.adjustSize()
            return

        self.lbl_empty.hide()
        self.list_results.show()

        top_hint = self._current_matches[0][2]
        if query.strip() and top_hint:
            self.lbl_did_you_mean.setText(f"Auto-corrected match  →  {top_hint}")
            self.lbl_did_you_mean.show()
        else:
            self.lbl_did_you_mean.hide()

        for entry, _sc, _hint in self._current_matches:
            item = QListWidgetItem(self.list_results)
            row = QWidget()
            row.setStyleSheet("background: transparent;")
            row.setMinimumHeight(54)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(12, 8, 12, 8)
            rl.setSpacing(12)

            badge = QLabel(entry.category.upper())
            badge.setFixedWidth(96)
            badge.setAlignment(Qt.AlignCenter)
            if entry.category in ("Lighting", "Theme"):
                b_bg, b_fg = self._accent, fg_accent
            else:
                b_bg, b_fg = surf["tile_hover"], _TEXT_SECONDARY
            badge.setStyleSheet(
                f"background-color: {b_bg}; color: {b_fg}; border-radius: 8px; "
                "padding: 4px 6px; font-size: 7pt; font-weight: 700; letter-spacing: 0.4px;"
            )
            rl.addWidget(badge)

            txt_col = QVBoxLayout()
            txt_col.setContentsMargins(0, 1, 0, 1)
            txt_col.setSpacing(3)
            t_lbl = QLabel(entry.title)
            t_lbl.setMinimumHeight(20)
            t_lbl.setStyleSheet(f"color: {_TEXT_PRIMARY}; font-size: 9.5pt; font-weight: 600; background: transparent;")
            s_lbl = QLabel(entry.subtitle)
            s_lbl.setMinimumHeight(17)
            s_lbl.setStyleSheet(f"color: {_TEXT_MUTED}; font-size: 7.75pt; background: transparent;")
            txt_col.addWidget(t_lbl)
            txt_col.addWidget(s_lbl)
            rl.addLayout(txt_col, 1)

            if entry.shortcut_hint:
                sc_lbl = QLabel(entry.shortcut_hint)
                sc_lbl.setStyleSheet(
                    f"background-color: {surf['input_bg']}; color: {_TEXT_MUTED}; border: 1px solid {surf['border']}; "
                    "border-radius: 6px; padding: 3px 8px; font-size: 7.5pt; font-weight: 600;"
                )
                rl.addWidget(sc_lbl)

            hint_sz = row.sizeHint()
            item.setSizeHint(QSize(hint_sz.width(), max(58, hint_sz.height() + 4)))
            self.list_results.addItem(item)
            self.list_results.setItemWidget(item, row)

        self.list_results.setCurrentRow(0)
        self.lbl_count.setText(f"{len(self._current_matches)} match{'es' if len(self._current_matches) != 1 else ''}")
        self.adjustSize()

    def _activate_current(self) -> None:
        row = self.list_results.currentRow()
        if 0 <= row < len(self._current_matches):
            self._selected_entry = self._current_matches[row][0]
            self.accept()

    def selected_entry(self) -> Optional[SearchEntry]:
        return self._selected_entry

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        if obj is self.txt_query and event.type() == QEvent.KeyPress:
            key = event.key()
            count = self.list_results.count()
            cur = self.list_results.currentRow()
            if key == Qt.Key_Down:
                if count > 0:
                    self.list_results.setCurrentRow((cur + 1) % count)
                return True
            if key == Qt.Key_Up:
                if count > 0:
                    self.list_results.setCurrentRow((cur - 1) % count)
                return True
            if key == Qt.Key_Home and count > 0:
                self.list_results.setCurrentRow(0)
                return True
            if key == Qt.Key_End and count > 0:
                self.list_results.setCurrentRow(count - 1)
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._activate_current()
                return True
            if key == Qt.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(obj, event)

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is not None:
            pg = parent.geometry()
            x = pg.x() + (pg.width() - self.width()) // 2
            y = pg.y() + max(56, int(pg.height() * 0.14))
            self.move(x, y)
            end_pos = QPoint(x, y)
        else:
            end_pos = self.pos()
        self.txt_query.setFocus()
        if _ANIMATIONS_ENABLED:
            eff = QGraphicsOpacityEffect(self.card)
            eff.setOpacity(0.0)
            self.card.setGraphicsEffect(eff)
            fade = QPropertyAnimation(eff, b"opacity", self)
            fade.setDuration(190)
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.setEasingCurve(_EASE_FLOW)
            fade.finished.connect(lambda: self.card.setGraphicsEffect(None))
            self._open_fade = fade
            fade.start()

            slide = QPropertyAnimation(self, b"pos", self)
            slide.setDuration(190)
            slide.setStartValue(QPoint(end_pos.x(), end_pos.y() - 12))
            slide.setEndValue(end_pos)
            slide.setEasingCurve(_EASE_FLOW)
            self._open_slide = slide
            slide.start()


def _flash_copy_feedback(btn: QPushButton, text_to_copy: str, default_label: str, copied_label: str = "Copied ✓") -> None:
    """Copy text to clipboard and show brief inline feedback on the button."""
    if not text_to_copy:
        return
    cb = QApplication.clipboard()
    if cb is not None:
        cb.setText(text_to_copy)
    btn.setText(copied_label)
    btn.setProperty("copied", True)
    btn.style().unpolish(btn)
    btn.style().polish(btn)

    def _restore() -> None:
        try:
            import shiboken6
            if not shiboken6.isValid(btn):
                return
        except Exception:
            pass
        try:
            btn.setText(default_label)
            btn.setProperty("copied", False)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        except RuntimeError:
            pass

    prev = getattr(btn, "_copy_timer", None)
    if prev is not None:
        try:
            prev.stop()
        except RuntimeError:
            pass
    t = QTimer(btn)
    t.setSingleShot(True)
    t.setInterval(1400)
    t.timeout.connect(_restore)
    btn._copy_timer = t  # type: ignore[attr-defined]
    t.start()


class AnimatedToggle(QCheckBox):
    """Sleek pill toggle switch with smooth QPropertyAnimation thumb slide."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._thumb_pos = 1.0 if self.isChecked() else 0.0
        self._accent_color = QColor("#D7FEFA")
        self._anim = QPropertyAnimation(self, b"thumbPos", self)
        self._anim.setDuration(_MOTION_FAST + 20)
        self._anim.setEasingCurve(_EASE_FLOW)
        self.setFixedSize(46, 24)
        self.setCursor(Qt.PointingHandCursor)
        self.toggled.connect(self._animate_to)

    def _get_thumb_pos(self) -> float:
        return self._thumb_pos

    def _set_thumb_pos(self, val: float) -> None:
        self._thumb_pos = val
        self.update()

    thumbPos = Property(float, _get_thumb_pos, _set_thumb_pos)  # type: ignore[arg-type]

    def set_accent(self, hex_color: str) -> None:
        self._accent_color = QColor(hex_color)
        self.update()

    def _animate_to(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        self._anim.stop()
        if not _ANIMATIONS_ENABLED:
            self._thumb_pos = target
            self.update()
            return
        self._anim.setStartValue(self._thumb_pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        if self.signalsBlocked():
            self._anim.stop()
            self._thumb_pos = 1.0 if checked else 0.0
            self.update()

    def hitButton(self, pos: Any) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        radius = r.height() / 2.0

        surf = _get_surface()
        if not self.isEnabled():
            track_bg = QColor(surf["card"])
            track_border = QColor(surf["border"])
            thumb_col = QColor(_TEXT_DISABLED)
        else:
            t = max(0.0, min(1.0, self._thumb_pos))
            track_bg = _lerp_color(QColor(surf["track"]), self._accent_color, t)
            track_border = _lerp_color(QColor(surf["border_strong"]), self._accent_color, t)
            thumb_col = _lerp_color(QColor(_TEXT_MUTED), QColor(_contrast_fg(self._accent_color)), t)

        painter.setPen(QPen(track_border, 1.2))
        painter.setBrush(QBrush(track_bg))
        painter.drawRoundedRect(r, radius, radius)

        margin = 3.5
        d = r.height() - 2 * margin
        x = r.left() + margin + self._thumb_pos * (r.width() - 2 * margin - d)
        y = r.top() + margin
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(thumb_col))
        painter.drawEllipse(QRectF(x, y, d, d))
        painter.end()


class AnimatedTelemetryBar(QWidget):
    """Thin animated horizontal bar for thermal, RPM, or battery gauges."""

    def __init__(self, accent: str = "#D7FEFA", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._progress = 0.0
        self._bar_color = QColor(accent)
        self._anim = QPropertyAnimation(self, b"progress", self)
        self._anim.setDuration(_MOTION_SLOW - 60)
        self._anim.setEasingCurve(_EASE_FLOW)
        self.setFixedHeight(5)

    def _get_progress(self) -> float:
        return self._progress

    def _set_progress(self, val: float) -> None:
        self._progress = max(0.0, min(1.0, val))
        self.update()

    progress = Property(float, _get_progress, _set_progress)  # type: ignore[arg-type]

    def set_value(self, fraction: float, color: Optional[str] = None) -> None:
        target = max(0.0, min(1.0, fraction))
        if color:
            self._bar_color = QColor(color)
        self._anim.stop()
        if not _ANIMATIONS_ENABLED or abs(target - self._progress) < 0.01:
            self._progress = target
            self.update()
            return
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(target)
        self._anim.start()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor(_get_surface()["track"])))
        painter.drawRoundedRect(QRectF(0.0, 0.0, w, h), h / 2.0, h / 2.0)
        if self._progress > 0.0:
            fill_w = max(h, w * self._progress)
            painter.setBrush(QBrush(self._bar_color))
            painter.drawRoundedRect(QRectF(0.0, 0.0, fill_w, h), h / 2.0, h / 2.0)
        painter.end()


def _chamfer_path(rect: QRectF, tl: float = 0.0, tr: float = 0.0, br: float = 0.0, bl: float = 0.0) -> QPainterPath:
    """Build a clean rounded QPainterPath (legacy name retained for compatibility)."""
    rad = max(0.0, min(18.0, max(tl, tr, br, bl))) if max(tl, tr, br, bl) > 0 else 12.0
    p = QPainterPath()
    p.addRoundedRect(rect, rad, rad)
    return p


class ChamferedTabButton(QPushButton):
    """Expandable sidebar navigation button with smooth icon/label morph and hover/check transitions."""

    def __init__(self, text: str, shortcut_hint: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(text.strip(), parent)
        self.setObjectName("NavBtn")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(text.strip())
        self.setAccessibleName(text.strip())
        self._shortcut_hint = shortcut_hint
        self._accent = QColor("#D7FEFA")
        self._hover_t = 0.0
        self._check_t = 1.0 if self.isChecked() else 0.0
        self._expand_t = 0.0
        self._hover_anim = QPropertyAnimation(self, b"hoverT", self)
        self._hover_anim.setDuration(_MOTION_FAST)
        self._hover_anim.setEasingCurve(_EASE_FLOW)
        self._check_anim = QPropertyAnimation(self, b"checkT", self)
        self._check_anim.setDuration(_MOTION_BASE)
        self._check_anim.setEasingCurve(_EASE_FLOW)
        self.toggled.connect(self._on_toggled_anim)
        self.setFixedHeight(44)
        self.setMinimumWidth(44)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def _get_hover_t(self) -> float:
        return self._hover_t

    def _set_hover_t(self, val: float) -> None:
        self._hover_t = max(0.0, min(1.0, val))
        self.update()

    hoverT = Property(float, _get_hover_t, _set_hover_t)  # type: ignore[arg-type]

    def _get_check_t(self) -> float:
        return self._check_t

    def _set_check_t(self, val: float) -> None:
        self._check_t = max(0.0, min(1.0, val))
        self.update()

    checkT = Property(float, _get_check_t, _set_check_t)  # type: ignore[arg-type]

    def set_expand_progress(self, t: float) -> None:
        self._expand_t = max(0.0, min(1.0, float(t)))
        self.update()

    def _anim_float(self, anim: QPropertyAnimation, cur: float, target: float) -> None:
        anim.stop()
        if not _ANIMATIONS_ENABLED:
            if anim is self._hover_anim:
                self._hover_t = target
            else:
                self._check_t = target
            self.update()
            return
        anim.setStartValue(cur)
        anim.setEndValue(target)
        anim.start()

    def _on_toggled_anim(self, checked: bool) -> None:
        self._anim_float(self._check_anim, self._check_t, 1.0 if checked else 0.0)

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        if self.signalsBlocked() or not _ANIMATIONS_ENABLED:
            self._check_anim.stop()
            self._check_t = 1.0 if checked else 0.0
            self.update()

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(max(44, round(44 + 152 * self._expand_t)), 44)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(44, 44)

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._anim_float(self._hover_anim, self._hover_t, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._anim_float(self._hover_anim, self._hover_t, 0.0)
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(2.0, 2.0, self.width() - 4.0, self.height() - 4.0)
        surf = _get_surface()
        hover_fill = QColor(surf["tile"])
        hover_fill.setAlpha(round(145 * self._hover_t))
        active_fill = QColor(surf["tile"])
        active_fill.setAlpha(round(255 * self._check_t))
        fill = _lerp_color(hover_fill, active_fill, self._check_t)
        if fill.alpha() > 2:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(fill))
            painter.drawRoundedRect(r, 12.0, 12.0)

        # Interpolate icon x from centered (collapsed) -> left-aligned (expanded)
        iw = max(18, self.iconSize().width())
        ih = max(18, self.iconSize().height())
        if not self.icon().isNull():
            pix = self.icon().pixmap(iw, ih)
            ix_collapsed = r.center().x() - iw / 2.0
            ix_expanded = r.left() + 12.0
            ix = ix_collapsed + (ix_expanded - ix_collapsed) * self._expand_t
            iy = r.center().y() - ih / 2.0
            painter.drawPixmap(round(ix), round(iy), pix)

        # Smoothly fade in label & shortcut hint as sidebar expands
        label_alpha = max(0.0, min(1.0, (self._expand_t - 0.18) / 0.65))
        if label_alpha > 0.02 and self.width() > 96:
            txt_col = _lerp_color(QColor(_TEXT_MUTED), QColor(_TEXT_PRIMARY), max(self._check_t, self._hover_t * 0.7))
            txt_col.setAlphaF(label_alpha)
            painter.setPen(QPen(txt_col))
            font = QFont(self.font())
            font.setPointSizeF(9.25)
            font.setWeight(QFont.Weight.DemiBold if self._check_t > 0.4 else QFont.Weight.Medium)
            painter.setFont(font)
            tx = r.left() + 12.0 + iw + 12.0
            tw = max(0.0, r.right() - tx - 28.0)
            painter.drawText(QRectF(tx, r.top(), tw, r.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text())

            if self._shortcut_hint and label_alpha > 0.35 and self.width() > 155:
                sc_col = QColor(_TEXT_DISABLED)
                sc_col.setAlphaF(label_alpha * 0.85)
                painter.setPen(QPen(sc_col))
                sc_font = QFont(self.font())
                sc_font.setPointSizeF(7.25)
                sc_font.setBold(True)
                painter.setFont(sc_font)
                painter.drawText(
                    QRectF(r.right() - 26.0, r.top(), 18.0, r.height()),
                    Qt.AlignVCenter | Qt.AlignRight,
                    self._shortcut_hint,
                )
        painter.end()


class ChamferedModeButton(QPushButton):
    """Matte pill operating mode button with smooth hover/selection interpolation."""

    def __init__(self, text: str, is_turbo: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self._is_turbo = is_turbo
        self._accent = QColor(_TURBO_ACCENT if is_turbo else "#D7FEFA")
        self._hover_t = 0.0
        self._check_t = 1.0 if self.isChecked() else 0.0
        self._hover_anim = QPropertyAnimation(self, b"hoverT", self)
        self._hover_anim.setDuration(_MOTION_FAST)
        self._hover_anim.setEasingCurve(_EASE_FLOW)
        self._check_anim = QPropertyAnimation(self, b"checkT", self)
        self._check_anim.setDuration(_MOTION_BASE)
        self._check_anim.setEasingCurve(_EASE_FLOW)
        self.toggled.connect(lambda ch: self._anim_float(self._check_anim, self._check_t, 1.0 if ch else 0.0))
        self.setMinimumHeight(42)
        if is_turbo:
            self.setObjectName("TurboBtn")

    def _get_hover_t(self) -> float:
        return self._hover_t

    def _set_hover_t(self, val: float) -> None:
        self._hover_t = max(0.0, min(1.0, val))
        self.update()

    hoverT = Property(float, _get_hover_t, _set_hover_t)  # type: ignore[arg-type]

    def _get_check_t(self) -> float:
        return self._check_t

    def _set_check_t(self, val: float) -> None:
        self._check_t = max(0.0, min(1.0, val))
        self.update()

    checkT = Property(float, _get_check_t, _set_check_t)  # type: ignore[arg-type]

    def _anim_float(self, anim: QPropertyAnimation, cur: float, target: float) -> None:
        anim.stop()
        if not _ANIMATIONS_ENABLED:
            if anim is self._hover_anim:
                self._hover_t = target
            else:
                self._check_t = target
            self.update()
            return
        anim.setStartValue(cur)
        anim.setEndValue(target)
        anim.start()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        if self.signalsBlocked() or not _ANIMATIONS_ENABLED:
            self._check_anim.stop()
            self._check_t = 1.0 if checked else 0.0
            self.update()

    def set_accent(self, hex_color: str) -> None:
        if not self._is_turbo:
            self._accent = QColor(hex_color)
            self.update()

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._anim_float(self._hover_anim, self._hover_t, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._anim_float(self._hover_anim, self._hover_t, 0.0)
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        surf = _get_surface()
        active_col = QColor(_TURBO_ACCENT) if self._is_turbo else self._accent

        base_fill = _lerp_color(QColor(surf["tile"]), QColor(surf["tile_hover"]), self._hover_t)
        fill = _lerp_color(base_fill, active_col, self._check_t)
        base_border = _lerp_color(QColor(surf["border"]), QColor(surf["border_strong"]), self._hover_t)
        border = _lerp_color(base_border, active_col, self._check_t)
        painter.setBrush(QBrush(fill))
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(r, 14.0, 14.0)

        if not self.isEnabled():
            txt_col = QColor(_TEXT_DISABLED)
        else:
            active_fg = QColor(_contrast_fg(active_col))
            txt_col = _lerp_color(QColor(_TEXT_PRIMARY), active_fg, self._check_t)
        painter.setPen(QPen(txt_col))
        font = painter.font()
        font.setBold(True)
        font.setPointSizeF(8.75)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.35)
        painter.setFont(font)
        painter.drawText(r, Qt.AlignCenter, self.text())
        painter.end()


class HexPillButton(QPushButton):
    """Matte capsule pill button for Fan Auto/Max/Custom with smooth state transitions."""

    def __init__(self, text: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self._accent = QColor("#D7FEFA")
        self._hover_t = 0.0
        self._check_t = 1.0 if self.isChecked() else 0.0
        self._hover_anim = QPropertyAnimation(self, b"hoverT", self)
        self._hover_anim.setDuration(_MOTION_FAST)
        self._hover_anim.setEasingCurve(_EASE_FLOW)
        self._check_anim = QPropertyAnimation(self, b"checkT", self)
        self._check_anim.setDuration(_MOTION_BASE)
        self._check_anim.setEasingCurve(_EASE_FLOW)
        self.toggled.connect(lambda ch: self._anim_float(self._check_anim, self._check_t, 1.0 if ch else 0.0))
        self.setMinimumHeight(36)

    def _get_hover_t(self) -> float:
        return self._hover_t

    def _set_hover_t(self, val: float) -> None:
        self._hover_t = max(0.0, min(1.0, val))
        self.update()

    hoverT = Property(float, _get_hover_t, _set_hover_t)  # type: ignore[arg-type]

    def _get_check_t(self) -> float:
        return self._check_t

    def _set_check_t(self, val: float) -> None:
        self._check_t = max(0.0, min(1.0, val))
        self.update()

    checkT = Property(float, _get_check_t, _set_check_t)  # type: ignore[arg-type]

    def _anim_float(self, anim: QPropertyAnimation, cur: float, target: float) -> None:
        anim.stop()
        if not _ANIMATIONS_ENABLED:
            if anim is self._hover_anim:
                self._hover_t = target
            else:
                self._check_t = target
            self.update()
            return
        anim.setStartValue(cur)
        anim.setEndValue(target)
        anim.start()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        if self.signalsBlocked() or not _ANIMATIONS_ENABLED:
            self._check_anim.stop()
            self._check_t = 1.0 if checked else 0.0
            self.update()

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._anim_float(self._hover_anim, self._hover_t, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._anim_float(self._hover_anim, self._hover_t, 0.0)
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        surf = _get_surface()

        base_fill = _lerp_color(QColor(surf["tile"]), QColor(surf["tile_hover"]), self._hover_t)
        fill = _lerp_color(base_fill, self._accent, self._check_t)
        base_border = _lerp_color(QColor(surf["border"]), QColor(surf["border_strong"]), self._hover_t)
        border = _lerp_color(base_border, self._accent, self._check_t)
        painter.setBrush(QBrush(fill))
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(r, 15.0, 15.0)

        if not self.isEnabled():
            txt_col = QColor(_TEXT_DISABLED)
        else:
            txt_col = _lerp_color(QColor(_TEXT_PRIMARY), QColor(_contrast_fg(self._accent)), self._check_t)
        painter.setPen(QPen(txt_col))
        font = painter.font()
        font.setBold(True)
        font.setPointSizeF(8.5)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.35)
        painter.setFont(font)
        painter.drawText(r, Qt.AlignCenter, self.text())
        painter.end()


class RadialArcGauge(QWidget):
    """Sleek rounded-cap ring gauge with smooth arc sweep and numeric interpolation."""

    def __init__(self, accent: str = "#D7FEFA", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._progress = 0.0
        self._value_text = "--"
        self._accent = QColor(accent)
        self._arc_color = QColor(accent)
        self._num_start: Optional[float] = None
        self._num_target: Optional[float] = None
        self._num_disp: Optional[float] = None
        self._num_suffix = ""
        self._anim = QPropertyAnimation(self, b"progress", self)
        self._anim.setDuration(_MOTION_SLOW)
        self._anim.setEasingCurve(_EASE_FLOW)
        self._anim_t = 1.0
        self._t_start = 0.0
        self.setMinimumSize(108, 94)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        h = max(98, fm.height() * 5 + 18)
        return QSize(max(116, h + 16), h)

    def _get_progress(self) -> float:
        return self._progress

    def _set_progress(self, val: float) -> None:
        prev_span = self._target_progress - self._t_start if hasattr(self, "_target_progress") else 0.0
        self._progress = max(0.0, min(1.0, val))
        if self._num_start is not None and self._num_target is not None:
            if abs(prev_span) > 1e-4:
                frac = max(0.0, min(1.0, (self._progress - self._t_start) / prev_span))
            else:
                frac = 1.0
            self._num_disp = self._num_start + (self._num_target - self._num_start) * frac
            self._value_text = f"{round(self._num_disp)}{self._num_suffix}"
        self.update()

    progress = Property(float, _get_progress, _set_progress)  # type: ignore[arg-type]

    def _parse_numeric_label(self, text: str) -> Tuple[Optional[float], str]:
        import re
        m = re.match(r"^(-?\d+)([\s\S]*)$", text.strip())
        if m:
            try:
                return float(m.group(1)), m.group(2)
            except ValueError:
                return None, ""
        return None, ""

    def set_value(self, fraction: float, text: str, color: Optional[str] = None) -> None:
        if color:
            self._arc_color = QColor(color)
        target = max(0.0, min(1.0, fraction))
        num_val, suffix = self._parse_numeric_label(text)
        self._anim.stop()
        if not _ANIMATIONS_ENABLED or not self.isVisible() or abs(target - self._progress) < 0.01:
            self._progress = target
            self._num_start = num_val
            self._num_target = num_val
            self._num_disp = num_val
            self._num_suffix = suffix
            self._value_text = text
            self.update()
            return
        self._t_start = self._progress
        self._target_progress = target
        if num_val is not None:
            self._num_start = self._num_disp if (self._num_disp is not None and self._num_suffix == suffix) else 0.0
            self._num_target = num_val
            self._num_suffix = suffix
        else:
            self._num_start = None
            self._num_target = None
            self._num_disp = None
            self._value_text = text
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(target)
        self._anim.start()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        size = min(self.width(), self.height()) - 16.0
        cx, cy = self.width() / 2.0, self.height() / 2.0 + 2.0
        arc_rect = QRectF(cx - size / 2.0, cy - size / 2.0, size, size)

        # Sleek matte rounded-cap track
        track_pen = QPen(QColor(_get_surface()["track"]), 7.5, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(track_pen)
        painter.drawArc(arc_rect, 225 * 16, -270 * 16)

        # Smooth active arc
        if self._progress > 0.005:
            span = -270.0 * self._progress
            val_pen = QPen(self._arc_color, 7.5, Qt.SolidLine, Qt.RoundCap)
            painter.setPen(val_pen)
            painter.drawArc(arc_rect, 225 * 16, int(span * 16))

        # Center numeric readout (supports optional "VALUE\nUNIT" two-line display e.g. "2840\nRPM")
        lines = self._value_text.split("\n", 1)
        if len(lines) == 2:
            main_txt, unit_txt = lines
            main_font = QFont(self.font())
            main_font.setFamily("JetBrainsMono NF")
            main_font.setBold(True)
            main_font.setPointSizeF(11.5 if len(main_txt) <= 5 else 9.5)
            unit_font = QFont(self.font())
            unit_font.setFamily("Poppins")
            unit_font.setBold(False)
            unit_font.setPointSizeF(7.25)
            m_fm = QFontMetrics(main_font)
            u_fm = QFontMetrics(unit_font)
            total_h = m_fm.height() + u_fm.height() - 3
            top_y = arc_rect.center().y() - total_h / 2.0
            painter.setPen(QPen(QColor(_TEXT_PRIMARY)))
            painter.setFont(main_font)
            painter.drawText(QRectF(arc_rect.left(), top_y, arc_rect.width(), m_fm.height()), Qt.AlignCenter, main_txt)
            painter.setPen(QPen(QColor(_TEXT_MUTED)))
            painter.setFont(unit_font)
            painter.drawText(QRectF(arc_rect.left(), top_y + m_fm.height() - 3, arc_rect.width(), u_fm.height()), Qt.AlignCenter, unit_txt)
        else:
            painter.setPen(QPen(QColor(_TEXT_PRIMARY)))
            font = QFont(self.font())
            font.setFamily("JetBrainsMono NF")
            font.setBold(True)
            font.setPointSizeF(12.0 if len(self._value_text) <= 6 else 9.5)
            painter.setFont(font)
            painter.drawText(arc_rect, Qt.AlignCenter, self._value_text)
        painter.end()


class SectionCard(QFrame):
    """Matte #1A1D1D card with generous 18px rounded corners and optional reorder buttons."""

    def __init__(
        self,
        title: Optional[str] = None,
        parent: Optional[QWidget] = None,
        object_name: str = "Card",
        card_id: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.card_id = card_id
        self._accent = QColor("#D7FEFA")
        self._is_hero = object_name == "HeroCard"
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(18, 15, 18, 15)
        self.vbox.setSpacing(12)
        self.btn_move_up: Optional[QPushButton] = None
        self.btn_move_down: Optional[QPushButton] = None
        if title:
            hdr_row = QHBoxLayout()
            hdr_row.setSpacing(6)
            hdr = QLabel(title.upper())
            hdr.setObjectName("SectionTitle")
            hdr_row.addWidget(hdr)
            hdr_row.addStretch()
            if card_id:
                self.btn_move_up = QPushButton("▲")
                self.btn_move_up.setFixedSize(26, 22)
                self.btn_move_up.setToolTip("Move panel up")
                self.btn_move_up.hide()
                self.btn_move_down = QPushButton("▼")
                self.btn_move_down.setFixedSize(26, 22)
                self.btn_move_down.setToolTip("Move panel down")
                self.btn_move_down.hide()
                hdr_row.addWidget(self.btn_move_up)
                hdr_row.addWidget(self.btn_move_down)
            self.vbox.addLayout(hdr_row)

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def apply_density(self, density: str) -> None:
        dt = _density_tokens(density)
        self.vbox.setContentsMargins(dt["card_mx"], dt["card_my"], dt["card_mx"], dt["card_my"])
        self.vbox.setSpacing(dt["card_gap"])

    def set_reorder_visible(self, visible: bool) -> None:
        if self.btn_move_up is not None:
            self.btn_move_up.setVisible(visible)
        if self.btn_move_down is not None:
            self.btn_move_down.setVisible(visible)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        surf = _get_surface()
        painter.setBrush(QBrush(QColor(surf["card"])))
        border_col = QColor(surf["border_strong"] if self._is_hero else surf["border"])
        painter.setPen(QPen(border_col, 1.0))
        painter.drawRoundedRect(r, 18.0, 18.0)
        painter.end()


class TelemetryTile(QFrame):
    """Clean telemetry tile featuring a radial arc gauge and live status dot."""

    def __init__(self, title: str, icon_name: str, accent: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MetricTile")
        self.setMinimumWidth(150)
        self._accent = accent
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 9, 12, 9)
        self._layout.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(16, 16)
        self._icon_name = icon_name
        title_lbl = QLabel(title.upper())
        title_lbl.setObjectName("SectionTitle")
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet(f"font-size: 7.5pt; color: {_TEXT_DISABLED};")
        top.addWidget(self.icon_lbl)
        top.addWidget(title_lbl)
        top.addStretch()
        top.addWidget(self.status_dot)
        self._layout.addLayout(top)

        self.gauge = RadialArcGauge(accent)
        self._layout.addWidget(self.gauge)

        self.value_lbl = QLabel("--")
        self.value_lbl.hide()

        self.sub_lbl = QLabel("")
        self.sub_lbl.setObjectName("MutedText")
        self.sub_lbl.setAlignment(Qt.AlignCenter)
        self.sub_lbl.setWordWrap(True)
        self._layout.addWidget(self.sub_lbl)

        self.progress_bar = AnimatedTelemetryBar(accent)
        self.progress_bar.hide()

        self.set_accent(accent)

    def apply_density(self, density: str) -> None:
        dt = _density_tokens(density)
        self._layout.setContentsMargins(dt["tile_mx"], dt["tile_my"], dt["tile_mx"], dt["tile_my"])

    def set_accent(self, color: str) -> None:
        if color == getattr(self, "_rendered_accent", None):
            return
        self._rendered_accent = color
        self._accent = color
        self.gauge._accent = QColor(color)
        pix = load_svg_pixmap(self._icon_name, size=16, color=color)
        if not pix.isNull():
            self.icon_lbl.setPixmap(pix)

    def set_reading(
        self,
        value: str,
        subtitle: str = "",
        value_color: Optional[str] = None,
        progress: Optional[float] = None,
        bar_color: Optional[str] = None,
    ) -> None:
        if self.value_lbl.text() != value:
            self.value_lbl.setText(value)
        if self.sub_lbl.text() != subtitle:
            self.sub_lbl.setText(subtitle)
        want_sub = bool(subtitle)
        if self.sub_lbl.isHidden() == want_sub:
            self.sub_lbl.setVisible(want_sub)
        dot_col = bar_color or value_color or (self._accent if value != "--" else _TEXT_DISABLED)
        if dot_col != getattr(self, "_last_dot_col", None):
            self._last_dot_col = dot_col
            self.status_dot.setStyleSheet(f"font-size: 7.5pt; color: {dot_col};")
        short_val = value.replace(" RPM", "\nRPM").replace("Sleeping", "IDLE")
        self.gauge.set_value(progress if progress is not None else 0.0, short_val, bar_color or value_color or self._accent)


def _make_scroll_page(widget: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    widget.setObjectName("ScrollContent")
    scroll.setWidget(widget)
    return scroll


def _temp_color(temp_c: Optional[int], accent: str) -> str:
    if temp_c is None:
        return accent
    if temp_c >= 85:
        return _COLOR_RED
    if temp_c >= 68:
        return _COLOR_AMBER
    return _COLOR_GREEN


def _apply_card_order(layout: QVBoxLayout, cards: Dict[str, SectionCard], order: List[str]) -> None:
    """Reorder SectionCard widgets inside a QVBoxLayout according to `order` (preserving stretch at end)."""
    valid = [cid for cid in order if cid in cards]
    for cid in cards:
        if cid not in valid:
            valid.append(cid)
    for cid in valid:
        layout.removeWidget(cards[cid])
    insert_at = max(0, layout.count() - 1) if layout.count() > 0 else 0
    for offset, cid in enumerate(valid):
        layout.insertWidget(insert_at + offset, cards[cid])


def _wire_card_reorder(
    page_key: str,
    layout: QVBoxLayout,
    cards: Dict[str, SectionCard],
    default_order: List[str],
    hdr_row: QHBoxLayout,
) -> Tuple[QPushButton, QPushButton]:
    """Attach Customize Layout & Reset Order buttons to a page header and wire ▲/▼ card buttons."""
    btn_cust = QPushButton("Customize Layout")
    btn_cust.setCheckable(True)
    btn_reset = QPushButton("Reset Order")
    btn_reset.hide()
    hdr_row.addWidget(btn_cust)
    hdr_row.addWidget(btn_reset)

    def _current_order() -> List[str]:
        found: List[str] = []
        for i in range(layout.count()):
            w = layout.itemAt(i).widget()
            if isinstance(w, SectionCard) and w.card_id:
                found.append(w.card_id)
        return found or list(default_order)

    def _sync_edges() -> None:
        cur = _current_order()
        for i, cid in enumerate(cur):
            c = cards.get(cid)
            if c is None:
                continue
            if c.btn_move_up is not None:
                c.btn_move_up.setEnabled(i > 0)
            if c.btn_move_down is not None:
                c.btn_move_down.setEnabled(i < len(cur) - 1)

    def _move(cid: str, delta: int) -> None:
        cur = _current_order()
        if cid not in cur:
            return
        idx = cur.index(cid)
        nxt = idx + delta
        if 0 <= nxt < len(cur):
            cur[idx], cur[nxt] = cur[nxt], cur[idx]
            _apply_card_order(layout, cards, cur)
            _sync_edges()
            prefs = load_ui_prefs()
            prefs.setdefault("card_orders", {})[page_key] = cur
            save_ui_prefs(prefs)

    for cid, card in cards.items():
        if card.btn_move_up is not None:
            card.btn_move_up.clicked.connect(lambda _c=False, c=cid: _move(c, -1))
        if card.btn_move_down is not None:
            card.btn_move_down.clicked.connect(lambda _c=False, c=cid: _move(c, 1))

    def _toggle_cust(checked: bool) -> None:
        btn_reset.setVisible(checked)
        for card in cards.values():
            card.set_reorder_visible(checked)
        if checked:
            _sync_edges()

    def _reset_order() -> None:
        _apply_card_order(layout, cards, list(default_order))
        _sync_edges()
        prefs = load_ui_prefs()
        prefs.setdefault("card_orders", {}).pop(page_key, None)
        save_ui_prefs(prefs)

    btn_cust.toggled.connect(_toggle_cust)
    btn_reset.clicked.connect(_reset_order)

    saved_order = load_ui_prefs().get("card_orders", {}).get(page_key)
    if isinstance(saved_order, list) and saved_order:
        _apply_card_order(layout, cards, saved_order)
    _sync_edges()
    return btn_cust, btn_reset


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
        self._rendered_hw_sig: Optional[Tuple[Tuple[str, str], ...]] = None
        self._rendered_cap_sig: Optional[Tuple[Tuple[str, str], ...]] = None
        self._fan_tiles: Dict[str, TelemetryTile] = {}

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(22, 18, 22, 18)
        self._root_layout.setSpacing(14)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.lbl_page_title = QLabel("Overview")
        self.lbl_page_title.setObjectName("PageTitle")
        self.lbl_model_sub = QLabel("Detecting hardware...")
        self.lbl_model_sub.setObjectName("MutedText")
        self.lbl_model_sub.setWordWrap(True)
        title_box.addWidget(self.lbl_page_title)
        title_box.addWidget(self.lbl_model_sub)
        hdr_row.addLayout(title_box, 1)

        self.lbl_active_mode_pill = QLabel("PROFILE: --")
        self.lbl_active_mode_pill.setObjectName("StatusPill")
        self.lbl_active_mode_pill.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        hdr_row.addWidget(self.lbl_active_mode_pill)
        self._root_layout.addLayout(hdr_row)

        # Honest Hardware Status Banner
        self.status_banner = QFrame()
        self.status_banner.setObjectName("BannerWarn")
        b_lay = QHBoxLayout(self.status_banner)
        b_lay.setContentsMargins(14, 11, 14, 11)
        b_lay.setSpacing(12)
        b_text = QVBoxLayout()
        b_text.setSpacing(4)
        self.lbl_banner_title = QLabel("Hardware Driver Notice")
        self.lbl_banner_title.setStyleSheet(f"font-weight: 700; color: {_COLOR_AMBER};")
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
        self._root_layout.addWidget(self.status_banner)

        # Telemetry Grid
        self.telem_card = SectionCard("Live Telemetry", card_id="telem")
        self.telem_grid = QGridLayout()
        self.telem_grid.setSpacing(10)
        self.tile_cpu = TelemetryTile("CPU Temp", "status-cpu.svg", self._accent)
        self.tile_gpu = TelemetryTile("Graphics (GPU)", "status-gpu.svg", self._accent)
        self.tile_sys = TelemetryTile("Chassis Temp", "status-cpu.svg", self._accent)
        self.tile_bat = TelemetryTile("Battery", "status-battery.svg", self._accent)
        self.telem_grid.addWidget(self.tile_cpu, 0, 0)
        self.telem_grid.addWidget(self.tile_gpu, 0, 1)
        self.telem_grid.addWidget(self.tile_sys, 0, 2)
        self.telem_grid.addWidget(self.tile_bat, 0, 3)
        self.telem_card.vbox.addLayout(self.telem_grid)

        self.fan_grid = QGridLayout()
        self.fan_grid.setSpacing(10)
        self.telem_card.vbox.addLayout(self.fan_grid)
        self._root_layout.addWidget(self.telem_card)

        # Quick Operating Mode Card
        self.power_card = SectionCard("Operating Profile", card_id="power")
        self.power_btn_layout = QHBoxLayout()
        self.power_btn_layout.setSpacing(8)
        self.power_group = QButtonGroup(self)
        self.power_card.vbox.addLayout(self.power_btn_layout)
        self.lbl_power_hint = QLabel("Select an active thermal profile.")
        self.lbl_power_hint.setObjectName("MutedText")
        self.lbl_power_hint.setWordWrap(True)
        self.power_card.vbox.addWidget(self.lbl_power_hint)
        self._root_layout.addWidget(self.power_card)

        # Tabbed Summary Capabilities Card
        self.summary_card = SectionCard("System & Lighting Summary", card_id="summary")
        self.summary_tabs = QTabWidget()
        _wire_tab_fade(self.summary_tabs)

        self.tab_hw_summary = QWidget()
        self.summary_grid = QGridLayout(self.tab_hw_summary)
        self.summary_grid.setContentsMargins(10, 12, 10, 10)
        self.summary_grid.setHorizontalSpacing(24)
        self.summary_grid.setVerticalSpacing(10)
        self.summary_tabs.addTab(self.tab_hw_summary, "Hardware && Lighting")

        self.tab_cap_summary = QWidget()
        self.cap_grid = QGridLayout(self.tab_cap_summary)
        self.cap_grid.setContentsMargins(10, 12, 10, 10)
        self.cap_grid.setHorizontalSpacing(24)
        self.cap_grid.setVerticalSpacing(10)
        self.summary_tabs.addTab(self.tab_cap_summary, "Capabilities && Profiles")

        self.summary_card.vbox.addWidget(self.summary_tabs)
        self._root_layout.addWidget(self.summary_card)

        self._root_layout.addStretch()
        self._reorder_cards = {
            "telem": self.telem_card,
            "power": self.power_card,
            "summary": self.summary_card,
        }
        self.btn_customize_layout, self.btn_reset_layout = _wire_card_reorder(
            "overview", self._root_layout, self._reorder_cards, ["telem", "power", "summary"], hdr_row
        )

    def apply_density(self, density: str) -> None:
        dt = _density_tokens(density)
        self._root_layout.setContentsMargins(dt["page_mx"], dt["page_my"], dt["page_mx"], dt["page_my"])
        self._root_layout.setSpacing(dt["page_gap"])
        for card in self._reorder_cards.values():
            card.apply_density(density)
        for tile in (self.tile_cpu, self.tile_gpu, self.tile_sys, self.tile_bat, *self._fan_tiles.values()):
            tile.apply_density(density)

    def show_connection_error(self, message: str) -> None:
        self.status_banner.setObjectName("BannerError")
        self.status_banner.style().unpolish(self.status_banner)
        self.status_banner.style().polish(self.status_banner)
        self.lbl_banner_title.setText("Backend Connection Error")
        self.lbl_banner_title.setStyleSheet(f"font-weight: 700; color: {_COLOR_RED};")
        self.lbl_banner_body.setText(message)
        self.btn_pkexec_setup.hide()
        self.status_banner.show()

    def update_state(self, snap: GuiSnapshot, accent: str) -> None:
        self._accent = accent
        self.lbl_model_sub.setText(
            f"{snap.sys_vendor} {snap.product_name}  •  Board {snap.board_name}  •  BIOS {snap.bios_version}"
        )
        mode_lbl = (snap.power_mode_labels.get(snap.power_mode or "", snap.power_mode or "--") if snap.power_mode else "OFFLINE").upper()
        self.lbl_active_mode_pill.setText(f"PROFILE: {mode_lbl}")

        # Banner
        if snap.remediation_hint or snap.facer_conflict:
            is_err = (not snap.driver_loaded) or snap.facer_conflict
            self.status_banner.setObjectName("BannerError" if not snap.driver_loaded else "BannerWarn")
            self.status_banner.style().unpolish(self.status_banner)
            self.status_banner.style().polish(self.status_banner)
            msg = snap.remediation_hint or ""
            if snap.facer_conflict:
                msg = (msg + "\n" if msg else "") + "Conflicting `facer` module is loaded. Blacklist `facer` and reload `predator_sense`."
            if not snap.driver_loaded:
                b_title = "Driver Offline"
            elif snap.facer_conflict and not snap.remediation_hint:
                b_title = "Driver Conflict"
            elif snap.facer_conflict:
                b_title = "Driver Conflict / Service Notice"
            else:
                b_title = "Permissions / Service Notice"
            self.lbl_banner_title.setText(b_title)
            self.lbl_banner_title.setStyleSheet(
                f"font-weight: 700; color: {_COLOR_RED if is_err and not snap.driver_loaded else _COLOR_AMBER};"
            )
            self.lbl_banner_body.setText(msg)
            self.btn_pkexec_setup.setVisible(
                bool(shutil.which("pkexec")) and snap.driver_loaded and not snap.daemon_connected and not snap.writable
            )
            self.status_banner.show()
        else:
            self.status_banner.hide()

        # Telemetry tiles
        for tile in (self.tile_cpu, self.tile_gpu, self.tile_sys, self.tile_bat):
            tile.set_accent(accent)

        if snap.cpu_temp_c is not None:
            c_col = _temp_color(snap.cpu_temp_c, accent)
            src = snap.cpu_temp_source or ""
            if "WMI glitch" in src:
                cpu_sub = "EC glitch filtered"
            elif src:
                cpu_sub = src.split("(")[0].strip() or "Processor package"
            else:
                cpu_sub = "Processor package"
            self.tile_cpu.set_reading(
                f"{snap.cpu_temp_c}°C",
                cpu_sub,
                progress=min(1.0, max(0.0, snap.cpu_temp_c / 100.0)),
                bar_color=c_col,
            )
            self.tile_cpu.setToolTip(f"CPU temperature source: {src}" if src else "")
        else:
            self.tile_cpu.set_reading("--", "Sensor unavailable")
            self.tile_cpu.setToolTip("")

        if snap.gpu_suspended:
            self.tile_gpu.set_reading("Sleeping", "Power-saving idle", value_color="#F59E0B", progress=0.05, bar_color="#F59E0B")
        elif snap.gpu_temp_c is not None:
            g_col = _temp_color(snap.gpu_temp_c, accent)
            self.tile_gpu.set_reading(
                f"{snap.gpu_temp_c}°C",
                "Dedicated graphics active",
                progress=min(1.0, max(0.0, snap.gpu_temp_c / 100.0)),
                bar_color=g_col,
            )
        else:
            self.tile_gpu.set_reading("--", "Sensor unavailable")

        if snap.sys_temp_c is not None:
            self.tile_sys.show()
            s_col = _temp_color(snap.sys_temp_c, accent)
            self.tile_sys.set_reading(
                f"{snap.sys_temp_c}°C",
                "Internal chassis sensor",
                progress=min(1.0, max(0.0, snap.sys_temp_c / 100.0)),
                bar_color=s_col,
            )
        else:
            self.tile_sys.hide()

        if snap.battery_present and snap.battery_pct is not None:
            self.tile_bat.show()
            ac_txt = "AC Online" if snap.ac_online else ("On Battery" if snap.ac_online is False else (snap.battery_status or ""))
            lim_txt = f" • Cap {snap.charge_threshold}%" if snap.charge_threshold and snap.charge_threshold < 100 else ""
            b_col = _COLOR_GREEN if snap.battery_pct >= 30 else _COLOR_AMBER
            self.tile_bat.set_reading(
                f"{snap.battery_pct}%",
                f"{ac_txt}{lim_txt}".strip(" •"),
                progress=min(1.0, max(0.0, snap.battery_pct / 100.0)),
                bar_color=b_col,
            )
        else:
            self.tile_bat.hide()

        # Dynamic fan tiles (ghost-free rebuild)
        desired_keys = [f.key for f in snap.fans]
        if list(self._fan_tiles.keys()) != desired_keys:
            _clear_layout_widgets(self.fan_grid)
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
            fan_prog = min(1.0, max(0.0, (fan.rpm or 0) / 6000.0)) if fan.rpm is not None else None
            tile.set_reading(rpm_txt, f"Mode: {mode_txt}{pct_txt}", progress=fan_prog, bar_color=accent)

        # Quick power buttons (ghost-free rebuild)
        modes = snap.available_power_modes or (list(POWER_MODES) if snap.driver_loaded else [])
        sig = tuple((m, snap.power_mode_labels.get(m, m).upper()) for m in modes)
        if sig != self._rendered_power_sig:
            for btn in self._power_buttons.values():
                self.power_group.removeButton(btn)
                btn.hide()
                btn.setParent(None)
                btn.deleteLater()
            self._power_buttons.clear()
            _clear_layout_widgets(self.power_btn_layout)
            for m, lbl in sig:
                btn = ChamferedModeButton(lbl, is_turbo=(m == "turbo"))
                btn.set_accent(accent)
                btn.clicked.connect(lambda checked, mode=m: self._on_power_mode(mode))
                self.power_group.addButton(btn)
                self._power_buttons[m] = btn
                self.power_btn_layout.addWidget(btn)
            self._rendered_power_sig = sig

        for card in self._reorder_cards.values():
            card.set_accent(accent)
        self.power_card.setVisible(bool(modes) or snap.driver_loaded)
        for m, btn in self._power_buttons.items():
            if isinstance(btn, ChamferedModeButton):
                btn.set_accent(accent)
            btn.setEnabled(snap.writable)
            btn.setChecked(m == snap.power_mode)
        if snap.power_mode:
            self.lbl_power_hint.setText(POWER_MODE_DESCRIPTIONS.get(snap.power_mode, f"Active profile: {snap.power_mode}"))
        else:
            self.lbl_power_hint.setText("Profile state unavailable" if not snap.driver_loaded else "Select an active thermal profile.")

        # Summary grids (avoid unnecessary widget churn when unchanged)
        kbd_label = KEYBOARD_MODE_LABELS.get(snap.keyboard_mode, snap.keyboard_mode)
        if snap.perkey_rgb and not snap.perkey_hid_ready:
            kbd_label += " (waiting for USB permission)"
        lb_label = "Supported" if snap.has_lightbar else "None"
        cap_flags: List[str] = []
        if snap.has_magkey:
            cap_flags.append("MagKey")
        if snap.has_dynamic_lighting:
            cap_flags.append("Dynamic Lighting")
        if snap.oc_cpu_supported:
            cap_flags.append("CPU Overclock")
        if snap.gpu_mode_supported:
            cap_flags.append("GPU Switcher")

        hw_rows: List[Tuple[str, str]] = [
            ("Control Status", snap.transport_label),
            ("Laptop Model", f"{snap.matched_profile or snap.product_name}"),
            ("Keyboard Lighting", kbd_label),
            ("Chassis Lightbar", lb_label),
            ("Lighting Devices", ", ".join(d.label for d in snap.lighting_devices) if snap.lighting_devices else ("Standard Backlight" if snap.leds_path else "None detected")),
        ]
        cap_rows: List[Tuple[str, str]] = [
            ("Detected Fans", ", ".join(f.label for f in snap.fans) if snap.fans else "None reported"),
        ]
        if snap.oc_gpu_offsets:
            oc_str = ", ".join(f"{k}: +{c} MHz / +{v} VRAM" for k, (c, v) in snap.oc_gpu_offsets.items() if c or v)
            cap_rows.append(("GPU OC Profiles", oc_str or "Stock clocks"))
        enabled_utils = [k for k, v in snap.utilities.items() if v.get("supported")] or [k for k, v in snap.supported_toggles.items() if v]
        ctrl_summary = ", ".join(enabled_utils) if enabled_utils else "Standard telemetry"
        if cap_flags:
            ctrl_summary = f"{ctrl_summary}  •  [{', '.join(cap_flags)}]"
        cap_rows.append(("Machine Utilities", ctrl_summary))

        hw_sig = tuple(hw_rows)
        if hw_sig != self._rendered_hw_sig:
            _clear_layout_widgets(self.summary_grid)
            for row_idx, (k, v) in enumerate(hw_rows):
                kl = QLabel(k)
                kl.setObjectName("MutedText")
                kl.setMinimumHeight(20)
                vl = QLabel(v)
                vl.setObjectName("MonoLabel")
                vl.setWordWrap(True)
                vl.setMinimumHeight(20)
                self.summary_grid.addWidget(kl, row_idx, 0)
                self.summary_grid.addWidget(vl, row_idx, 1)
            self.summary_grid.setColumnStretch(1, 1)
            self._rendered_hw_sig = hw_sig

        cap_sig = tuple(cap_rows)
        if cap_sig != self._rendered_cap_sig:
            _clear_layout_widgets(self.cap_grid)
            for row_idx, (k, v) in enumerate(cap_rows):
                kl = QLabel(k)
                kl.setObjectName("MutedText")
                kl.setMinimumHeight(20)
                vl = QLabel(v)
                vl.setObjectName("MonoLabel")
                vl.setWordWrap(True)
                vl.setMinimumHeight(20)
                self.cap_grid.addWidget(kl, row_idx, 0)
                self.cap_grid.addWidget(vl, row_idx, 1)
            self.cap_grid.setColumnStretch(1, 1)
            self._rendered_cap_sig = cap_sig


class FanCurveWidget(QWidget):
    """Interactive QPainter fan curve editor with live temperature crosshair."""

    def __init__(
        self,
        on_change: Optional[Callable[[List[CurvePoint]], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._on_change = on_change
        self._points: List[CurvePoint] = list(SMART_FAN_PRESETS["balanced"]["cpu"])
        self._critical_c: int = CRITICAL_CPU_C
        self._live_temp_c: Optional[float] = None
        self._live_target_pct: Optional[int] = None
        self._accent = QColor(SERIES_ACCENTS["predator"]["accent"])
        self._editable: bool = True
        self._drag_idx: Optional[int] = None
        self._hover_idx: Optional[int] = None
        self.setMinimumHeight(210)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)

    def set_accent(self, accent: str) -> None:
        self._accent = QColor(accent)
        self.update()

    def set_editable(self, editable: bool) -> None:
        self._editable = editable
        self.setCursor(Qt.PointingHandCursor if editable else Qt.ArrowCursor)
        self.update()

    def set_curve(self, points: Sequence[Sequence[float]], critical_c: int = CRITICAL_CPU_C) -> None:
        self._points = normalize_curve(points)
        self._critical_c = critical_c
        self._drag_idx = None
        self.update()

    def get_curve(self) -> List[CurvePoint]:
        return list(self._points)

    def set_live_temp(self, temp_c: Optional[float], target_pct: Optional[int] = None) -> None:
        if self._live_temp_c == temp_c and self._live_target_pct == target_pct:
            return
        self._live_temp_c = temp_c
        self._live_target_pct = target_pct
        self.update()

    def _plot_rect(self) -> QRectF:
        return QRectF(46.0, 22.0, max(120.0, self.width() - 68.0), max(90.0, self.height() - 52.0))

    def _to_screen(self, temp_c: float, pct: float, rect: QRectF) -> QPointF:
        tx = (max(MIN_TEMP_C, min(MAX_TEMP_C, temp_c)) - MIN_TEMP_C) / float(MAX_TEMP_C - MIN_TEMP_C)
        py = max(0.0, min(100.0, pct)) / 100.0
        return QPointF(rect.left() + tx * rect.width(), rect.bottom() - py * rect.height())

    def _from_screen(self, pos: QPointF, rect: QRectF) -> Tuple[int, int]:
        tx = max(0.0, min(1.0, (pos.x() - rect.left()) / max(1.0, rect.width())))
        py = max(0.0, min(1.0, (rect.bottom() - pos.y()) / max(1.0, rect.height())))
        temp_c = int(round(MIN_TEMP_C + tx * (MAX_TEMP_C - MIN_TEMP_C)))
        pct = int(round(py * 100.0))
        return temp_c, max(MIN_FAN_PCT, min(100, pct))

    def _hit_test(self, pos: QPointF) -> Optional[int]:
        rect = self._plot_rect()
        best_idx: Optional[int] = None
        best_d2 = 16.0 * 16.0
        for idx, (t, p) in enumerate(self._points):
            sp = self._to_screen(t, p, rect)
            dx = pos.x() - sp.x()
            dy = pos.y() - sp.y()
            d2 = dx * dx + dy * dy
            if d2 <= best_d2:
                best_d2 = d2
                best_idx = idx
        return best_idx

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if self._editable and event.button() == Qt.LeftButton:
            idx = self._hit_test(event.position())
            if idx is not None:
                self._drag_idx = idx
                self._hover_idx = idx
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        pos = event.position()
        if self._drag_idx is not None and self._editable:
            rect = self._plot_rect()
            t, p = self._from_screen(pos, rect)
            idx = self._drag_idx
            lo = MIN_TEMP_C if idx == 0 else (self._points[idx - 1][0] + 2)
            hi = MAX_TEMP_C if idx == len(self._points) - 1 else (self._points[idx + 1][0] - 2)
            t = max(lo, min(hi, t))
            self._points[idx] = (t, p)
            self.update()
            event.accept()
            return
        hit = self._hit_test(pos)
        if hit != self._hover_idx:
            self._hover_idx = hit
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._drag_idx is not None:
            self._drag_idx = None
            self.update()
            if self._on_change is not None:
                self._on_change(list(self._points))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        if not self._editable or event.button() != Qt.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        pos = event.position()
        hit = self._hit_test(pos)
        if hit is not None:
            if len(self._points) > 2:
                self._points.pop(hit)
                self._hover_idx = None
                self.update()
                if self._on_change is not None:
                    self._on_change(list(self._points))
            event.accept()
            return
        rect = self._plot_rect()
        if rect.contains(pos) and len(self._points) < 8:
            t, p = self._from_screen(pos, rect)
            if all(abs(t - pt[0]) >= 2 for pt in self._points):
                self._points = normalize_curve([*self._points, (t, p)])
                self.update()
                if self._on_change is not None:
                    self._on_change(list(self._points))
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        surf = _get_surface()
        rect = self._plot_rect()

        # Plot surface container
        bg = QColor(surf["input_bg"])
        border = QColor(surf["border"])
        p.setPen(QPen(border, 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(rect, 10.0, 10.0)

        # Critical thermal zone highlight (100% emergency override)
        crit_x = self._to_screen(self._critical_c, 0, rect).x()
        if crit_x < rect.right():
            crit_rect = QRectF(crit_x, rect.top() + 1.0, rect.right() - crit_x - 1.0, rect.height() - 2.0)
            crit_col = QColor(_COLOR_RED)
            crit_col.setAlpha(24)
            p.setPen(Qt.NoPen)
            p.setBrush(crit_col)
            p.drawRect(crit_rect)
            p.setPen(QPen(QColor(239, 107, 107, 105), 1.0, Qt.DashLine))
            p.drawLine(QPointF(crit_x, rect.top() + 2.0), QPointF(crit_x, rect.bottom() - 2.0))
            p.setPen(QColor(239, 107, 107, 190))
            f_crit = QFont(p.font())
            f_crit.setPointSizeF(7.0)
            f_crit.setBold(True)
            p.setFont(f_crit)
            p.drawText(QRectF(crit_x - 4, rect.top() - 16, rect.right() - crit_x + 12, 14), Qt.AlignCenter, f"MAX {self._critical_c}°")

        # Grid lines + axis labels
        grid_pen = QPen(QColor(surf["border"]), 1.0, Qt.DotLine)
        lbl_font = QFont(p.font())
        lbl_font.setPointSizeF(7.25)
        p.setFont(lbl_font)
        muted = QColor(_TEXT_MUTED)
        for pct in (0, 25, 50, 75, 100):
            y = self._to_screen(MIN_TEMP_C, pct, rect).y()
            if 0 < pct < 100:
                p.setPen(grid_pen)
                p.drawLine(QPointF(rect.left() + 1, y), QPointF(rect.right() - 1, y))
            p.setPen(muted)
            p.drawText(QRectF(2.0, y - 8.0, 38.0, 16.0), Qt.AlignRight | Qt.AlignVCenter, f"{pct}%")

        for temp in (30, 45, 60, 75, 90, 100):
            x = self._to_screen(temp, 0, rect).x()
            if MIN_TEMP_C < temp < MAX_TEMP_C:
                p.setPen(grid_pen)
                p.drawLine(QPointF(x, rect.top() + 1), QPointF(x, rect.bottom() - 1))
            p.setPen(muted)
            p.drawText(QRectF(x - 18.0, rect.bottom() + 6.0, 36.0, 16.0), Qt.AlignCenter, f"{temp}°")

        # Build curve path (clamped horizontally to full plot width)
        pts = normalize_curve(self._points)
        screen_pts: List[QPointF] = []
        screen_pts.append(self._to_screen(MIN_TEMP_C, pts[0][1], rect))
        for t, pct in pts:
            screen_pts.append(self._to_screen(t, pct, rect))
        screen_pts.append(self._to_screen(MAX_TEMP_C, pts[-1][1], rect))

        line_path = QPainterPath(screen_pts[0])
        for sp in screen_pts[1:]:
            line_path.lineTo(sp)

        fill_path = QPainterPath(line_path)
        fill_path.lineTo(QPointF(rect.right(), rect.bottom()))
        fill_path.lineTo(QPointF(rect.left(), rect.bottom()))
        fill_path.closeSubpath()

        grad = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
        top_fill = QColor(self._accent)
        top_fill.setAlpha(68)
        bot_fill = QColor(self._accent)
        bot_fill.setAlpha(6)
        grad.setColorAt(0.0, top_fill)
        grad.setColorAt(1.0, bot_fill)
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawPath(fill_path)

        stroke_col = QColor(self._accent)
        if not self._editable:
            stroke_col.setAlpha(155)
        p.setPen(QPen(stroke_col, 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(line_path)

        # Live temperature crosshair marker
        if self._live_temp_c is not None and 5.0 <= self._live_temp_c <= 120.0:
            lt = max(float(MIN_TEMP_C), min(float(MAX_TEMP_C), self._live_temp_c))
            lp = self._live_target_pct if self._live_target_pct is not None else interpolate_curve(lt, pts)
            mp = self._to_screen(lt, lp, rect)
            guide = QColor(self._accent)
            guide.setAlpha(105)
            p.setPen(QPen(guide, 1.0, Qt.DashLine))
            p.drawLine(QPointF(mp.x(), rect.bottom()), mp)
            p.drawLine(QPointF(rect.left(), mp.y()), mp)
            halo = QColor(_COLOR_GREEN if lp < 75 else (_COLOR_AMBER if lp < 92 else _COLOR_RED))
            dot_col = QColor(halo)
            halo.setAlpha(60)
            p.setPen(Qt.NoPen)
            p.setBrush(halo)
            p.drawEllipse(mp, 10.5, 10.5)
            p.setBrush(dot_col)
            p.setPen(QPen(QColor(surf["card"]), 1.5))
            p.drawEllipse(mp, 4.8, 4.8)

        # Control points
        active_idx = self._drag_idx if self._drag_idx is not None else self._hover_idx
        for idx, (t, pct) in enumerate(pts):
            sp = self._to_screen(t, pct, rect)
            is_active = idx == active_idx
            if is_active:
                glow = QColor(self._accent)
                glow.setAlpha(65)
                p.setPen(Qt.NoPen)
                p.setBrush(glow)
                p.drawEllipse(sp, 11.0, 11.0)
            r = 6.2 if is_active else 5.0
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(stroke_col, 2.2))
            p.drawEllipse(sp, r, r)

            if is_active:
                badge = f"{t}°C → {pct}%"
                bx = max(rect.left() + 4.0, min(rect.right() - 78.0, sp.x() - 37.0))
                by = max(2.0, sp.y() - 28.0)
                brect = QRectF(bx, by, 74.0, 20.0)
                p.setBrush(QColor(surf["tile"]))
                p.setPen(QPen(stroke_col, 1.0))
                p.drawRoundedRect(brect, 6.0, 6.0)
                p.setPen(QColor(_TEXT_PRIMARY))
                bf = QFont(p.font())
                bf.setPointSizeF(7.25)
                bf.setBold(True)
                p.setFont(bf)
                p.drawText(brect, Qt.AlignCenter, badge)


class PerformanceFansPage(QWidget):
    """Performance & Fans page: tabbed operating profiles, smart fan curves, and [OC_GPU] tuning."""

    def __init__(
        self,
        on_power_mode: Callable[[str], None],
        on_fan_mode: Callable[[str, Optional[Dict[str, int]]], None],
        on_smart_fan_config: Optional[Callable[[bool, str, List[CurvePoint], List[CurvePoint]], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._on_power_mode = on_power_mode
        self._on_fan_mode = on_fan_mode
        self._on_smart_fan_config = on_smart_fan_config
        self._power_buttons: Dict[str, QPushButton] = {}
        self._rendered_sig: Optional[Tuple[Tuple[str, str], ...]] = None
        self._rendered_oc_sig: Optional[Tuple[Tuple[str, str], ...]] = None
        self._fan_sliders: Dict[str, Tuple[QSlider, QLabel, QLabel, AnimatedTelemetryBar]] = {}
        self._rendered_fans: List[str] = []
        self._dirty_fans: set[str] = set()
        self._last_fan_modes: Dict[str, Optional[str]] = {}
        self._accent = SERIES_ACCENTS["predator"]["accent"]

        # Smart fan curve state
        sf_cfg = _sanitize_smart_fan_prefs(load_ui_prefs().get("smart_fan"))
        self._smart_active: bool = bool(sf_cfg["enabled"])
        self._smart_preset: str = str(sf_cfg["preset"])
        self._smart_cpu_curve: List[CurvePoint] = normalize_curve(sf_cfg["cpu_points"])
        self._smart_gpu_curve: List[CurvePoint] = normalize_curve(sf_cfg["gpu_points"])
        self._curve_channel: str = "cpu"
        self._last_smart_decision: Optional[SmartFanDecision] = None
        self._last_cpu_source: Optional[str] = None
        self._last_gpu_temp: Optional[int] = None
        self._last_cpu_temp: Optional[int] = None

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(22, 18, 22, 18)
        self._root_layout.setSpacing(14)

        hdr_row = QHBoxLayout()
        hdr = QVBoxLayout()
        hdr.setSpacing(2)
        title = QLabel("Performance & Fans")
        title.setObjectName("PageTitle")
        sub = QLabel("Configure thermal power limits, custom fan targets, and GPU overclocking.")
        sub.setObjectName("MutedText")
        sub.setWordWrap(True)
        hdr.addWidget(title)
        hdr.addWidget(sub)
        hdr_row.addLayout(hdr, 1)
        self._root_layout.addLayout(hdr_row)

        self.perf_tabs = QTabWidget()
        _wire_tab_fade(self.perf_tabs)
        self._root_layout.addWidget(self.perf_tabs, 1)

        # Tab 0: Power & Fans
        self.tab_thermal = QWidget()
        therm_lay = QVBoxLayout(self.tab_thermal)
        therm_lay.setContentsMargins(6, 10, 6, 6)
        therm_lay.setSpacing(14)

        # Operating Modes
        self.power_card = SectionCard("Operating & Thermal Modes", card_id="power")
        self.power_grid = QGridLayout()
        self.power_grid.setSpacing(8)
        self.power_group = QButtonGroup(self)
        self.power_card.vbox.addLayout(self.power_grid)
        therm_lay.addWidget(self.power_card)

        # Fan Control Card
        self.fan_card = SectionCard("Fan Speed Control", card_id="fans")
        f_btn_row = QHBoxLayout()
        f_btn_row.setSpacing(8)
        self.fan_group = QButtonGroup(self)
        self.fan_buttons: Dict[str, QPushButton] = {}
        for fmode, label in (("auto", "AUTO"), ("turbo", "MAX / TURBO"), ("custom", "CUSTOM"), ("smart", "SMART")):
            btn = HexPillButton(label)
            btn.clicked.connect(lambda checked, fm=fmode: self._handle_fan_mode(fm))
            self.fan_group.addButton(btn)
            self.fan_buttons[fmode] = btn
            f_btn_row.addWidget(btn)
        self.fan_card.vbox.addLayout(f_btn_row)

        # Smart Fan Curve panel (auto-adjusting EMA + hysteresis + critical override)
        self.smart_panel = QFrame()
        self.smart_panel.setObjectName("SubPanel")
        sp_lay = QVBoxLayout(self.smart_panel)
        sp_lay.setContentsMargins(12, 10, 12, 10)
        sp_lay.setSpacing(10)

        sp_top = QHBoxLayout()
        sp_top.setSpacing(6)
        self.btn_curve_cpu = QPushButton("CPU Curve")
        self.btn_curve_cpu.setCheckable(True)
        self.btn_curve_cpu.setChecked(True)
        self.btn_curve_cpu.clicked.connect(lambda: self._switch_curve_channel("cpu"))
        self.btn_curve_gpu = QPushButton("GPU Curve")
        self.btn_curve_gpu.setCheckable(True)
        self.btn_curve_gpu.clicked.connect(lambda: self._switch_curve_channel("gpu"))
        self._curve_ch_group = QButtonGroup(self)
        self._curve_ch_group.addButton(self.btn_curve_cpu)
        self._curve_ch_group.addButton(self.btn_curve_gpu)
        sp_top.addWidget(self.btn_curve_cpu)
        sp_top.addWidget(self.btn_curve_gpu)
        sp_top.addSpacing(8)

        self.smart_preset_group = QButtonGroup(self)
        self.smart_preset_btns: Dict[str, QPushButton] = {}
        for pkey, plbl in (("silent", "Silent"), ("balanced", "Balanced"), ("performance", "Performance"), ("custom", "Custom")):
            pb = QPushButton(plbl)
            pb.setCheckable(True)
            pb.setChecked(pkey == self._smart_preset)
            if pkey == "custom":
                pb.setEnabled(False)
            else:
                pb.clicked.connect(lambda checked, k=pkey: self._apply_smart_preset(k))
            self.smart_preset_group.addButton(pb)
            self.smart_preset_btns[pkey] = pb
            sp_top.addWidget(pb)
        sp_top.addStretch(1)
        self.btn_reset_curve = QPushButton("Reset")
        self.btn_reset_curve.clicked.connect(self._reset_smart_curve)
        sp_top.addWidget(self.btn_reset_curve)
        sp_lay.addLayout(sp_top)

        self.curve_editor = FanCurveWidget(on_change=self._on_curve_edited)
        self.curve_editor.set_curve(self._smart_cpu_curve, critical_c=CRITICAL_CPU_C)
        sp_lay.addWidget(self.curve_editor)

        sp_foot = QHBoxLayout()
        sp_foot.setSpacing(10)
        self.lbl_smart_status = QLabel("Drag nodes to customize • Double-click plot to add or node to remove.")
        self.lbl_smart_status.setObjectName("MutedText")
        self.lbl_smart_status.setWordWrap(True)
        sp_foot.addWidget(self.lbl_smart_status, 1)
        sp_lay.addLayout(sp_foot)
        self.smart_panel.setVisible(self._smart_active)
        self.fan_card.vbox.addWidget(self.smart_panel)

        self.sliders_grid = QGridLayout()
        self.sliders_grid.setHorizontalSpacing(14)
        self.sliders_grid.setVerticalSpacing(10)
        self.fan_card.vbox.addLayout(self.sliders_grid)

        self.lbl_no_fans = QLabel("No controllable fans detected by driver.")
        self.lbl_no_fans.setObjectName("MutedText")
        self.lbl_no_fans.hide()
        self.fan_card.vbox.addWidget(self.lbl_no_fans)

        self.lbl_temp_source = QLabel("")
        self.lbl_temp_source.setObjectName("MutedText")
        self.lbl_temp_source.setWordWrap(True)
        self.lbl_temp_source.hide()
        self.fan_card.vbox.addWidget(self.lbl_temp_source)

        apply_row = QHBoxLayout()
        self.lbl_fan_hint = QLabel("Switch to Custom to adjust individual fan speeds.")
        self.lbl_fan_hint.setObjectName("MutedText")
        self.lbl_fan_hint.setWordWrap(True)
        apply_row.addWidget(self.lbl_fan_hint, 1)
        self.btn_apply_fans = QPushButton("Apply Fan Speeds")
        self.btn_apply_fans.setObjectName("PrimaryBtn")
        self.btn_apply_fans.clicked.connect(self._apply_custom_fan_speeds)
        apply_row.addWidget(self.btn_apply_fans)
        self.fan_card.vbox.addLayout(apply_row)
        therm_lay.addWidget(self.fan_card)
        therm_lay.addStretch()
        self.perf_tabs.addTab(self.tab_thermal, "Power && Fans")

        self._reorder_cards = {"power": self.power_card, "fans": self.fan_card}
        self.btn_customize_layout, self.btn_reset_layout = _wire_card_reorder(
            "performance", therm_lay, self._reorder_cards, ["power", "fans"], hdr_row
        )
        self.perf_tabs.currentChanged.connect(self._sync_reorder_visibility)

        # Tab 1: Graphics & Tuning
        self.tab_oc = QWidget()
        oc_lay = QVBoxLayout(self.tab_oc)
        oc_lay.setContentsMargins(6, 10, 6, 6)
        oc_lay.setSpacing(14)

        self.oc_card = SectionCard("Graphics & Factory Overclock Profiles")
        self.oc_grid = QGridLayout()
        self.oc_grid.setHorizontalSpacing(28)
        self.oc_grid.setVerticalSpacing(8)
        self.oc_card.vbox.addLayout(self.oc_grid)
        self.oc_card.hide()
        oc_lay.addWidget(self.oc_card)

        self.oc_empty_card = SectionCard("Graphics & Tuning Status")
        self.lbl_oc_empty = QLabel("Your laptop uses standard factory graphics clocks.")
        self.lbl_oc_empty.setObjectName("MutedText")
        self.lbl_oc_empty.setWordWrap(True)
        self.oc_empty_card.vbox.addWidget(self.lbl_oc_empty)
        oc_lay.addWidget(self.oc_empty_card)
        oc_lay.addStretch()
        self.perf_tabs.addTab(self.tab_oc, "Graphics && Tuning")

    def _sync_reorder_visibility(self, tab_idx: int) -> None:
        is_first = tab_idx == 0
        self.btn_customize_layout.setVisible(is_first)
        self.btn_reset_layout.setVisible(is_first and self.btn_customize_layout.isChecked())

    def apply_density(self, density: str) -> None:
        dt = _density_tokens(density)
        self._root_layout.setContentsMargins(dt["page_mx"], dt["page_my"], dt["page_mx"], dt["page_my"])
        self._root_layout.setSpacing(dt["page_gap"])
        for card in (self.power_card, self.fan_card, self.oc_card, self.oc_empty_card):
            card.apply_density(density)

    def _emit_smart_config(self) -> None:
        if self._on_smart_fan_config is not None:
            self._on_smart_fan_config(
                self._smart_active,
                self._smart_preset,
                list(self._smart_cpu_curve),
                list(self._smart_gpu_curve),
            )

    def _switch_curve_channel(self, channel: str) -> None:
        self._curve_channel = "gpu" if channel == "gpu" else "cpu"
        self.btn_curve_cpu.setChecked(self._curve_channel == "cpu")
        self.btn_curve_gpu.setChecked(self._curve_channel == "gpu")
        if self._curve_channel == "gpu":
            self.curve_editor.set_curve(self._smart_gpu_curve, critical_c=CRITICAL_GPU_C)
        else:
            self.curve_editor.set_curve(self._smart_cpu_curve, critical_c=CRITICAL_CPU_C)
        self._refresh_curve_marker()

    def _apply_smart_preset(self, preset: str) -> None:
        if preset not in SMART_FAN_PRESETS:
            return
        self._smart_preset = preset
        self._smart_cpu_curve = [tuple(pt) for pt in SMART_FAN_PRESETS[preset]["cpu"]]
        self._smart_gpu_curve = [tuple(pt) for pt in SMART_FAN_PRESETS[preset]["gpu"]]
        self.smart_preset_btns[preset].setChecked(True)
        self._switch_curve_channel(self._curve_channel)
        self._emit_smart_config()

    def _reset_smart_curve(self) -> None:
        target_preset = self._smart_preset if self._smart_preset in SMART_FAN_PRESETS else "balanced"
        self._apply_smart_preset(target_preset)

    def _on_curve_edited(self, pts: List[CurvePoint]) -> None:
        norm = normalize_curve(pts)
        if self._curve_channel == "gpu":
            self._smart_gpu_curve = norm
        else:
            self._smart_cpu_curve = norm
        self._smart_preset = "custom"
        self.smart_preset_btns["custom"].setChecked(True)
        self._refresh_curve_marker()
        self._emit_smart_config()

    def _refresh_curve_marker(self) -> None:
        dec = self._last_smart_decision
        if self._curve_channel == "gpu":
            lt = dec.smoothed_gpu_c if (dec and dec.smoothed_gpu_c is not None) else (
                float(self._last_gpu_temp) if self._last_gpu_temp is not None else None
            )
            tp = dec.targets.get("gpu1") if dec else None
        else:
            lt = dec.smoothed_cpu_c if (dec and dec.smoothed_cpu_c is not None) else (
                float(self._last_cpu_temp) if self._last_cpu_temp is not None else None
            )
            tp = dec.targets.get("cpu") if dec else None
        self.curve_editor.set_live_temp(lt, tp)

    def set_smart_fan_state(
        self,
        enabled: bool,
        decision: Optional[SmartFanDecision] = None,
        *,
        error: Optional[str] = None,
    ) -> None:
        self._smart_active = enabled
        self._last_smart_decision = decision
        if self.smart_preset_btns:
            for pk, pb in self.smart_preset_btns.items():
                pb.setChecked(pk == self._smart_preset)
        self.smart_panel.setVisible(enabled)
        self._refresh_curve_marker()
        if not enabled:
            return
        if error:
            self.lbl_smart_status.setText(f"Smart fan paused: {error}")
            return
        if decision is None:
            self.lbl_smart_status.setText("Smart Curve active — drag points to tune • Double-click plot to add or node to remove.")
            return
        parts: List[str] = []
        if decision.smoothed_cpu_c is not None:
            c_tgt = decision.targets.get("cpu")
            parts.append(f"CPU {decision.smoothed_cpu_c:.0f}°C → {c_tgt}%" if c_tgt is not None else f"CPU {decision.smoothed_cpu_c:.0f}°C")
        if decision.smoothed_gpu_c is not None:
            g_tgt = decision.targets.get("gpu1")
            parts.append(f"GPU {decision.smoothed_gpu_c:.0f}°C → {g_tgt}%" if g_tgt is not None else f"GPU {decision.smoothed_gpu_c:.0f}°C")
        parts.append(decision.reason)
        if self._last_cpu_source:
            parts.append(f"Sensor: {self._last_cpu_source}")
        self.lbl_smart_status.setText("  •  ".join(parts))

    def _apply_custom_fan_speeds(self) -> None:
        speeds = {k: sld.value() for k, (sld, _, _, _) in self._fan_sliders.items()}
        self._dirty_fans.clear()
        self._smart_active = False
        self.smart_panel.hide()
        self._on_fan_mode("custom", speeds)

    def _handle_fan_mode(self, mode: str) -> None:
        # Switching to custom via pill must NOT send 0% speeds — only switch mode!
        # Users adjust sliders and click "Apply Fan Speeds" to write explicit percentages.
        self._dirty_fans.clear()
        self._smart_active = (mode == "smart")
        self.smart_panel.setVisible(self._smart_active)
        self._on_fan_mode(mode, None)

    def _on_fan_slider_moved(self, key: str, val: int, pct_lbl: QLabel) -> None:
        self._dirty_fans.add(key)
        pct_lbl.setText(f"{val}%")

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        for card in (self.power_card, self.fan_card, self.oc_card, self.oc_empty_card):
            card.set_accent(accent)
        for btn in self._power_buttons.values():
            if isinstance(btn, ChamferedModeButton):
                btn.set_accent(accent)
        for btn in self.fan_buttons.values():
            if isinstance(btn, HexPillButton):
                btn.set_accent(accent)
        self.curve_editor.set_accent(accent)

    def update_state(self, snap: GuiSnapshot, accent: Optional[str] = None) -> None:
        eff_accent = accent or self._accent or SERIES_ACCENTS.get(snap.series, SERIES_ACCENTS["predator"])["accent"]
        self.set_accent(eff_accent)

        modes = snap.available_power_modes or (list(POWER_MODES) if snap.driver_loaded else [])
        sig = tuple((m, snap.power_mode_labels.get(m, m).upper()) for m in modes)
        if sig != self._rendered_sig:
            for btn in self._power_buttons.values():
                self.power_group.removeButton(btn)
                btn.hide()
                btn.setParent(None)
                btn.deleteLater()
            self._power_buttons.clear()
            _clear_layout_widgets(self.power_grid)
            for idx, (m, lbl) in enumerate(sig):
                btn = ChamferedModeButton(lbl, is_turbo=(m == "turbo"))
                btn.set_accent(eff_accent)
                btn.clicked.connect(lambda checked, mode=m: self._on_power_mode(mode))
                self.power_group.addButton(btn)
                self._power_buttons[m] = btn
                self.power_grid.addWidget(btn, idx // 5, idx % 5)
            self._rendered_sig = sig

        self.power_card.setVisible(bool(modes) or snap.driver_loaded)
        for m, btn in self._power_buttons.items():
            if isinstance(btn, ChamferedModeButton):
                btn.set_accent(eff_accent)
            btn.setEnabled(snap.writable)
            btn.setChecked(m == snap.power_mode)

        # OC_GPU & Detected GPU table (signature-cached, ghost-free)
        has_oc = bool(snap.oc_gpu_offsets or snap.gpus or snap.oc_cpu_supported or snap.oc_pl_cpu_supported)
        if has_oc:
            oc_rows: List[Tuple[str, str]] = []
            for g in snap.gpus:
                role_tag = "dGPU" if g.get("is_dgpu") else "iGPU"
                oc_rows.append((
                    f"GPU ({g.get('card', 'drm')})",
                    f"{role_tag}  •  {g.get('vendor_id')}:{g.get('device_id')}  •  "
                    f"status={g.get('runtime_status', 'unknown')}",
                ))
            for prof, (core, vram) in snap.oc_gpu_offsets.items():
                oc_rows.append((f"OC [{prof.upper()}]", f"Core {core:+d} MHz   |   VRAM {vram:+d} MHz"))
            if snap.oc_cpu_supported or snap.oc_pl_cpu_supported:
                oc_rows.append(("CPU Tuning", f"CPU OC={snap.oc_cpu_supported}  |  Power Limit={snap.oc_pl_cpu_supported}"))
            oc_sig = tuple(oc_rows)
            if oc_sig != self._rendered_oc_sig:
                _clear_layout_widgets(self.oc_grid)
                for row_idx, (k, v) in enumerate(oc_rows):
                    kl = QLabel(k)
                    kl.setObjectName("MutedText")
                    kl.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
                    kl.setMinimumWidth(104)
                    vl = QLabel(v)
                    vl.setObjectName("MonoLabel")
                    vl.setWordWrap(True)
                    self.oc_grid.addWidget(kl, row_idx, 0)
                    self.oc_grid.addWidget(vl, row_idx, 1)
                self.oc_grid.setColumnStretch(1, 1)
                self._rendered_oc_sig = oc_sig
            self.oc_card.show()
            self.oc_empty_card.hide()
        else:
            self.oc_card.hide()
            self.oc_empty_card.show()

        # Dynamic fans (ghost-free rebuild)
        fan_keys = [f.key for f in snap.fans]
        if fan_keys != self._rendered_fans:
            _clear_layout_widgets(self.sliders_grid)
            self._fan_sliders.clear()
            self._dirty_fans.clear()
            self._last_fan_modes.clear()
            for row, fan in enumerate(snap.fans):
                name_lbl = QLabel(fan.label)
                sld = QSlider(Qt.Horizontal)
                sld.setRange(0, 100)
                init_pct = fan.pct if (fan.mode == "custom" and fan.pct is not None) else (fan.pct if (fan.pct is not None and fan.pct > 0) else 50)
                sld.setValue(max(0, min(100, init_pct)))
                pct_lbl = QLabel(f"{sld.value()}%")
                pct_lbl.setObjectName("MonoLabel")
                pct_lbl.setMinimumWidth(48)
                rpm_lbl = QLabel("-- RPM")
                rpm_lbl.setObjectName("MonoLabel")
                rpm_lbl.setMinimumWidth(86)
                bar = AnimatedTelemetryBar(eff_accent)
                bar.setFixedWidth(72)
                sld.valueChanged.connect(lambda v, k=fan.key, l=pct_lbl: self._on_fan_slider_moved(k, v, l))
                self.sliders_grid.addWidget(name_lbl, row, 0)
                self.sliders_grid.addWidget(sld, row, 1)
                self.sliders_grid.addWidget(pct_lbl, row, 2)
                self.sliders_grid.addWidget(rpm_lbl, row, 3)
                self.sliders_grid.addWidget(bar, row, 4)
                self._fan_sliders[fan.key] = (sld, pct_lbl, rpm_lbl, bar)
            self._rendered_fans = fan_keys

        self._last_cpu_source = snap.cpu_temp_source
        self._last_cpu_temp = snap.cpu_temp_c
        self._last_gpu_temp = snap.gpu_temp_c
        if snap.cpu_temp_source:
            self.lbl_temp_source.setText(f"Verified CPU Sensor: {snap.cpu_temp_source}")
            self.lbl_temp_source.show()
        else:
            self.lbl_temp_source.hide()

        has_fans = bool(snap.fans) and snap.driver_loaded
        self.lbl_no_fans.setVisible(not has_fans)
        for fm, btn in self.fan_buttons.items():
            # Allow viewing/editing the Smart Curve preview even before driver writes are enabled
            btn.setEnabled(has_fans and (snap.writable or fm == "smart"))

        modes_present = {f.mode for f in snap.fans if f.mode}
        any_custom = ("custom" in modes_present)
        if self._smart_active:
            self.fan_group.setExclusive(False)
            for fm, btn in self.fan_buttons.items():
                btn.setChecked(fm == "smart")
            self.fan_group.setExclusive(True)
        elif len(modes_present) == 1:
            only = next(iter(modes_present))
            self.fan_group.setExclusive(False)
            for fm, btn in self.fan_buttons.items():
                btn.setChecked(fm == only)
            self.fan_group.setExclusive(True)
        else:
            self.fan_group.setExclusive(False)
            for btn in self.fan_buttons.values():
                btn.setChecked(False)
            self.fan_group.setExclusive(True)

        self.smart_panel.setVisible(self._smart_active)
        self.curve_editor.set_editable(True)
        self.btn_apply_fans.setEnabled(has_fans and snap.writable and any_custom and (not self._smart_active))
        self.btn_apply_fans.setVisible(not self._smart_active)
        if not has_fans:
            self.lbl_fan_hint.hide()
        elif self._smart_active:
            self.lbl_fan_hint.setText(
                "Smart Curve auto-adjusts fans using EMA smoothing, hysteresis, and 100% thermal override."
            )
            self.lbl_fan_hint.show()
        elif any_custom:
            self.lbl_fan_hint.setText("Adjust sliders and click Apply Fan Speeds.")
            self.lbl_fan_hint.show()
        else:
            mode_name = next(iter(modes_present)).upper() if len(modes_present) == 1 else "MIXED" if modes_present else "AUTOMATIC"
            self.lbl_fan_hint.setText(f"Fans are managed by {mode_name} mode — click Custom or Smart to adjust speeds.")
            self.lbl_fan_hint.show()

        self._refresh_curve_marker()

        for fan in snap.fans:
            if fan.key in self._fan_sliders:
                sld, pct_lbl, rpm_lbl, bar = self._fan_sliders[fan.key]
                is_fan_custom = fan.mode == "custom"
                prev_mode = self._last_fan_modes.get(fan.key)
                if not is_fan_custom and prev_mode == "custom":
                    self._dirty_fans.discard(fan.key)
                self._last_fan_modes[fan.key] = fan.mode

                sld.setEnabled(snap.writable and is_fan_custom and (not self._smart_active))
                # Sync slider from external custom speed changes unless user is actively dragging/dirty
                if is_fan_custom and fan.pct is not None and not sld.isSliderDown() and fan.key not in self._dirty_fans:
                    if sld.value() != fan.pct:
                        sld.blockSignals(True)
                        sld.setValue(max(0, min(100, int(fan.pct))))
                        sld.blockSignals(False)
                elif (not is_fan_custom) and prev_mode != fan.mode and sld.value() == 0:
                    sld.blockSignals(True)
                    sld.setValue(50)
                    sld.blockSignals(False)

                if is_fan_custom:
                    pct_lbl.setText(f"{sld.value()}%")
                elif fan.mode == "auto":
                    pct_lbl.setText("Auto")
                elif fan.mode in ("turbo", "max"):
                    pct_lbl.setText("Max")
                else:
                    pct_lbl.setText("--")
                rpm_lbl.setText(f"{fan.rpm} RPM" if fan.rpm is not None else "-- RPM")
                bar.set_value(min(1.0, max(0.0, (fan.rpm or 0) / 6000.0)), eff_accent)


# Exact Predator PHN16-71 physical keyboard layout (label, width_units, row_span, flags)
# flags: "" normal | "rim" thick glowing border (WASD, Arrows, PS) | "space" bottom lightbar | "gap" spacer
# Total width per row = 19.35 units (main deck 14.95 + gap 0.40 + numpad 4.00)
# Row 0 is compact half-height (0.62x normal row height)
_PREVIEW_ROW_WEIGHTS: Tuple[float, ...] = (0.62, 1.0, 1.0, 1.0, 1.0, 1.0)
_PREVIEW_KEY_ROWS: List[List[Tuple[Optional[str], float, int, str]]] = [
    # Row 0: 20 tight half-height keys (Esc, F1-F12, PrtSc, Del, Home, PgUp, PgDn, End, Power)
    [
        ("ESC", 1.0, 1, ""), ("F1", 0.96, 1, ""), ("F2", 0.96, 1, ""), ("F3", 0.96, 1, ""),
        ("F4", 0.96, 1, ""), ("F5", 0.96, 1, ""), ("F6", 0.96, 1, ""), ("F7", 0.96, 1, ""),
        ("F8", 0.96, 1, ""), ("F9", 0.96, 1, ""), ("F10", 0.96, 1, ""), ("F11", 0.96, 1, ""),
        ("F12", 0.96, 1, ""), ("PRT", 0.98, 1, ""), ("DEL", 0.98, 1, ""),
        (None, 0.38, 1, "gap"),
        ("HOM", 0.80, 1, ""), ("PGU", 0.80, 1, ""), ("PGD", 0.80, 1, ""), ("END", 0.80, 1, ""), ("⏻", 0.80, 1, ""),
    ],
    # Row 1: Number row + BKSP + PS (PredatorSense key) + NUM / * -
    [
        ("`", 1.0, 1, ""), ("1", 1.0, 1, ""), ("2", 1.0, 1, ""), ("3", 1.0, 1, ""), ("4", 1.0, 1, ""),
        ("5", 1.0, 1, ""), ("6", 1.0, 1, ""), ("7", 1.0, 1, ""), ("8", 1.0, 1, ""), ("9", 1.0, 1, ""),
        ("0", 1.0, 1, ""), ("-", 1.0, 1, ""), ("=", 1.0, 1, ""), ("BKSP", 1.95, 1, ""),
        (None, 0.40, 1, "gap"),
        ("PS", 0.80, 1, "rim"), ("NUM", 0.80, 1, ""), ("/", 0.80, 1, ""), ("*", 0.80, 1, ""), ("-", 0.80, 1, ""),
    ],
    # Row 2: QWERTY + numpad 7 8 9 + tall '+' (spans Row 2 + Row 3)
    [
        ("TAB", 1.45, 1, ""), ("Q", 1.0, 1, ""), ("W", 1.0, 1, "rim"), ("E", 1.0, 1, ""), ("R", 1.0, 1, ""),
        ("T", 1.0, 1, ""), ("Y", 1.0, 1, ""), ("U", 1.0, 1, ""), ("I", 1.0, 1, ""), ("O", 1.0, 1, ""),
        ("P", 1.0, 1, ""), ("[", 1.0, 1, ""), ("]", 1.0, 1, ""), ("\\", 1.50, 1, ""),
        (None, 0.40, 1, "gap"),
        ("7", 1.0, 1, ""), ("8", 1.0, 1, ""), ("9", 1.0, 1, ""), ("+", 1.0, 2, ""),
    ],
    # Row 3: ASDF + numpad 4 5 6 (+ continues from Row 2)
    [
        ("CAPS", 1.75, 1, ""), ("A", 1.0, 1, "rim"), ("S", 1.0, 1, "rim"), ("D", 1.0, 1, "rim"), ("F", 1.0, 1, ""),
        ("G", 1.0, 1, ""), ("H", 1.0, 1, ""), ("J", 1.0, 1, ""), ("K", 1.0, 1, ""), ("L", 1.0, 1, ""),
        (";", 1.0, 1, ""), ("'", 1.0, 1, ""), ("ENTER", 2.20, 1, ""),
        (None, 0.40, 1, "gap"),
        ("4", 1.0, 1, ""), ("5", 1.0, 1, ""), ("6", 1.0, 1, ""), (None, 1.0, 1, "gap"),
    ],
    # Row 4: ZXCV + Up arrow + numpad 1 2 3 + tall 'ENT' (spans Row 4 + Row 5)
    [
        ("SHIFT", 2.25, 1, ""), ("Z", 1.0, 1, ""), ("X", 1.0, 1, ""), ("C", 1.0, 1, ""), ("V", 1.0, 1, ""),
        ("B", 1.0, 1, ""), ("N", 1.0, 1, ""), ("M", 1.0, 1, ""), (",", 1.0, 1, ""), (".", 1.0, 1, ""),
        ("/", 1.0, 1, ""), ("SHIFT", 1.70, 1, ""), ("▲", 1.0, 1, "rim"),
        (None, 0.40, 1, "gap"),
        ("1", 1.0, 1, ""), ("2", 1.0, 1, ""), ("3", 1.0, 1, ""), ("ENT", 1.0, 2, ""),
    ],
    # Row 5: Bottom row + Arrows (Left/Down/Right) + numpad 0 . (ENT continues from Row 4)
    [
        ("CTRL", 1.20, 1, ""), ("FN", 0.95, 1, ""), ("WIN", 0.95, 1, ""), ("ALT", 1.0, 1, ""),
        ("SPACE", 4.90, 1, "space"), ("ALT", 0.95, 1, ""), ("☰", 0.95, 1, ""), ("CTRL", 1.05, 1, ""),
        ("◄", 1.0, 1, "rim"), ("▼", 1.0, 1, "rim"), ("►", 1.0, 1, "rim"),
        (None, 0.40, 1, "gap"),
        ("0", 1.50, 1, ""), (".", 1.50, 1, ""), (None, 1.0, 1, "gap"),
    ],
]

# Horizontal zone boundaries (fractions of total keyboard width)
_ZONE_BOUNDS_4: Tuple[float, ...] = (0.0, 0.222, 0.495, 0.778, 1.0)
_ZONE_BOUNDS_3: Tuple[float, ...] = (0.0, 0.33, 0.67, 1.0)
_ZONE_NAMES: Tuple[str, ...] = ("ZONE 1", "ZONE 2", "ZONE 3", "ZONE 4")


def _hsv_to_rgb_tuple(h: float, s: float = 1.0, v: float = 1.0) -> RGBTuple:
    c = QColor.fromHsvF(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return (c.red(), c.green(), c.blue())


def _scale_rgb(rgb: RGBTuple, factor: float) -> QColor:
    f = max(0.0, min(1.0, factor))
    return QColor(int(rgb[0] * f), int(rgb[1] * f), int(rgb[2] * f))


class ZoneKeyboardPreviewWidget(QWidget):
    """Interactive, live-animated laptop keyboard preview locked to ~3.05:1 proportions."""

    def __init__(
        self,
        on_zone_clicked: Optional[Callable[[int], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._on_zone_clicked = on_zone_clicked
        self._zone_count = 4
        self._zone_colors: List[RGBTuple] = [(215, 254, 250)] * 4
        self._disp_zones: List[List[float]] = [[215.0, 254.0, 250.0] for _ in range(4)]
        self._effect_mode = "static"
        self._effect_color: RGBTuple = (215, 254, 250)
        self._disp_effect_color: List[float] = [215.0, 254.0, 250.0]
        self._brightness = 100
        self._disp_brightness = 100.0
        self._speed = 5
        self._direction = "rtl"
        self._selected_zone: Optional[int] = 0
        self._hovered_zone: Optional[int] = None
        self._zone_interactive = True
        self._phase = 0.0
        self._last_tick = time.monotonic()
        self._accent = QColor("#D7FEFA")
        self._crossfading = False

        # Deterministic starfield hashes for Twinkling preview
        self._twinkle_seeds: Dict[Tuple[int, int], float] = {}
        for r_i, row in enumerate(_PREVIEW_KEY_ROWS):
            for c_i in range(len(row)):
                h = ((r_i * 73 + c_i * 197 + 17) * 2654435761) & 0xFFFF
                self._twinkle_seeds[(r_i, c_i)] = (h / 65535.0) * math.tau

        # 60 FPS smooth animation & color crossfade timer
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._on_tick)

        self.setMinimumHeight(290)
        self.setMaximumHeight(360)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)

    def _bounds(self) -> Tuple[float, ...]:
        return _ZONE_BOUNDS_3 if self._zone_count == 3 else _ZONE_BOUNDS_4

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def _snap_display_colors(self) -> None:
        self._disp_zones = [[float(c[0]), float(c[1]), float(c[2])] for c in self._zone_colors]
        self._disp_effect_color = [float(self._effect_color[0]), float(self._effect_color[1]), float(self._effect_color[2])]
        self._disp_brightness = float(self._brightness)
        self._crossfading = False

    def _needs_crossfade(self) -> bool:
        if abs(self._disp_brightness - self._brightness) > 0.4:
            return True
        for i in range(4):
            for ch in range(3):
                if abs(self._disp_zones[i][ch] - self._zone_colors[i][ch]) > 0.8:
                    return True
        for ch in range(3):
            if abs(self._disp_effect_color[ch] - self._effect_color[ch]) > 0.8:
                return True
        return False

    def set_state(
        self,
        *,
        zone_count: int = 4,
        zone_colors: Optional[Sequence[RGBTuple]] = None,
        effect_mode: str = "static",
        effect_color: Optional[RGBTuple] = None,
        brightness: int = 100,
        speed: int = 5,
        direction: str = "rtl",
        selected_zone: Optional[int] = 0,
        zone_interactive: bool = True,
    ) -> None:
        self._zone_count = 3 if zone_count == 3 else 4
        if zone_colors is not None:
            self._zone_colors = [_clamp_rgb(z) for z in zone_colors[:4]]
            while len(self._zone_colors) < 4:
                self._zone_colors.append(self._zone_colors[-1] if self._zone_colors else (215, 254, 250))
        self._effect_mode = effect_mode
        if effect_color is not None:
            self._effect_color = _clamp_rgb(effect_color)
        self._brightness = max(0, min(100, int(brightness)))
        self._speed = max(0, min(9, int(speed)))
        self._direction = direction
        self._selected_zone = selected_zone
        self._zone_interactive = zone_interactive
        self.setCursor(Qt.PointingHandCursor if zone_interactive else Qt.ArrowCursor)
        if not _ANIMATIONS_ENABLED or not self.isVisible():
            self._snap_display_colors()
        else:
            self._crossfading = self._needs_crossfade()
        self._sync_timer()
        self.update()

    def _sync_timer(self) -> None:
        anim_effect = self._effect_mode not in ("static", "off") and self._brightness > 0
        should_run = _ANIMATIONS_ENABLED and self.isVisible() and (anim_effect or self._crossfading)
        if should_run and not self._anim_timer.isActive():
            self._last_tick = time.monotonic()
            self._anim_timer.start()
        elif not should_run and self._anim_timer.isActive():
            self._anim_timer.stop()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        if self._anim_timer.isActive():
            self._anim_timer.stop()

    def _on_tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_tick))
        self._last_tick = now
        rate = 0.28 + (self._speed / 9.0) * 1.45
        self._phase += dt * rate
        # Smooth ~220ms exponential crossfade for color/brightness changes
        if self._crossfading:
            alpha = 1.0 - math.exp(-dt * 14.0)
            self._disp_brightness += (self._brightness - self._disp_brightness) * alpha
            for i in range(4):
                for ch in range(3):
                    self._disp_zones[i][ch] += (self._zone_colors[i][ch] - self._disp_zones[i][ch]) * alpha
            for ch in range(3):
                self._disp_effect_color[ch] += (self._effect_color[ch] - self._disp_effect_color[ch]) * alpha
            if not self._needs_crossfade():
                self._snap_display_colors()
                self._sync_timer()
        self.update()

    def _deck_rect(self) -> QRectF:
        """Return a horizontally centered deck locked to realistic ~3.32:1 PHN16-71 proportions."""
        avail_w = max(240.0, self.width() - 16.0)
        avail_h = max(160.0, self.height() - 40.0)
        target_ratio = 3.32
        if avail_w / avail_h > target_ratio:
            deck_h = avail_h
            deck_w = deck_h * target_ratio
        else:
            deck_w = avail_w
            deck_h = deck_w / target_ratio
        left = (self.width() - deck_w) / 2.0
        top = 4.0 + (avail_h - deck_h) / 2.0
        return QRectF(left, top, deck_w, deck_h)

    def _zone_at_x(self, x: float) -> Optional[int]:
        deck = self._deck_rect().adjusted(12.0, 10.0, -12.0, -10.0)
        if x < deck.left() or x > deck.right():
            return None
        frac = (x - deck.left()) / max(1.0, deck.width())
        b = self._bounds()
        for idx in range(self._zone_count):
            if b[idx] <= frac <= b[idx + 1]:
                return idx
        return self._zone_count - 1

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if not self._zone_interactive:
            if self._hovered_zone is not None:
                self._hovered_zone = None
                self.update()
            return
        z = self._zone_at_x(event.position().x())
        if z != self._hovered_zone:
            self._hovered_zone = z
            self.update()

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        if self._hovered_zone is not None:
            self._hovered_zone = None
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if self._zone_interactive and event.button() == Qt.LeftButton:
            z = self._zone_at_x(event.position().x())
            if z is not None and self._on_zone_clicked:
                self._on_zone_clicked(z)
        super().mousePressEvent(event)

    def _key_color(self, norm_x: float, norm_y: float, row_i: int, col_i: int) -> QColor:
        br = self._disp_brightness / 100.0
        mode = self._effect_mode
        if mode == "off" or br <= 0.001:
            return QColor(0, 0, 0)

        disp_eff: RGBTuple = (
            round(self._disp_effect_color[0]),
            round(self._disp_effect_color[1]),
            round(self._disp_effect_color[2]),
        )

        if mode == "static":
            b = self._bounds()
            z_idx = self._zone_count - 1
            for i in range(self._zone_count):
                if b[i] <= norm_x <= b[i + 1]:
                    z_idx = i
                    break
            zc = self._disp_zones[z_idx]
            return _scale_rgb((round(zc[0]), round(zc[1]), round(zc[2])), br)

        sign = 1.0 if self._direction == "rtl" else -1.0
        if mode == "breathing":
            pulse = 0.20 + 0.80 * (0.5 + 0.5 * math.sin(self._phase * math.pi * 1.4))
            return _scale_rgb(disp_eff, br * pulse)

        if mode == "neon":
            return _scale_rgb(_hsv_to_rgb_tuple(self._phase * 0.35), br)

        if mode == "wave":
            hue = norm_x * 0.85 + self._phase * 0.55 * sign
            return _scale_rgb(_hsv_to_rgb_tuple(hue), br)

        if mode == "shifting":
            pos = (self._phase * 0.75 * sign) % 1.0
            dist = abs(((norm_x - pos + 0.5) % 1.0) - 0.5)
            glow = max(0.08, math.exp(-(dist * dist) / 0.018))
            return _scale_rgb(disp_eff, br * glow)

        if mode == "zoom":
            dx = (norm_x - 0.5) * 1.6
            dy = (norm_y - 0.5)
            dist = math.sqrt(dx * dx + dy * dy)
            wave = 0.5 + 0.5 * math.sin(dist * 7.5 - self._phase * 5.0)
            intensity = 0.14 + 0.86 * (wave ** 2)
            return _scale_rgb(disp_eff, br * intensity)

        if mode == "meteor":
            head = (self._phase * 0.9 * sign) % 1.0
            delta = (norm_x - head) * sign
            if delta < 0:
                delta += 1.0
            # Head bright, long smooth trail behind it
            tail = max(0.06, math.exp(-delta * 6.5))
            return _scale_rgb(disp_eff, br * tail)

        if mode == "twinkling":
            seed = self._twinkle_seeds.get((row_i, col_i), 0.0)
            s = 0.5 + 0.5 * math.sin(self._phase * 3.1 + seed)
            intensity = 0.15 + 0.85 * (s ** 4)
            return _scale_rgb(disp_eff, br * intensity)

        return _scale_rgb(disp_eff, br)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        deck = self._deck_rect()
        surf = _get_surface()
        # Clean rounded matte chassis frame centered at ~3.05:1 aspect ratio
        painter.setBrush(QBrush(QColor(surf["canvas"])))
        painter.setPen(QPen(QColor(surf["border_strong"]), 1.1))
        painter.drawRoundedRect(deck, 14.0, 14.0)

        inner = deck.adjusted(12.0, 10.0, -12.0, -10.0)
        b = self._bounds()

        # Recessed keyboard well
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#0C0E0E"))
        painter.drawRoundedRect(inner.adjusted(-4, -3, 4, 3), 10.0, 10.0)

        # Draw soft ambient underglow per zone behind keycaps
        if self._effect_mode != "off" and self._brightness > 0:
            for z_idx in range(self._zone_count):
                zx1 = inner.left() + inner.width() * b[z_idx]
                zx2 = inner.left() + inner.width() * b[z_idx + 1]
                z_col = self._key_color((b[z_idx] + b[z_idx + 1]) * 0.5, 0.5, 2, z_idx * 4)
                z_col.setAlpha(int(42 * (self._brightness / 100.0)))
                z_grad = QRadialGradient(QPointF((zx1 + zx2) * 0.5, inner.center().y()), (zx2 - zx1) * 0.85)
                z_grad.setColorAt(0.0, z_col)
                z_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
                painter.fillRect(QRectF(zx1, inner.top(), zx2 - zx1, inner.height()), QBrush(z_grad))

        # Subtle zone selection/hover wash BEHIND keycaps so staggered legends are never bisected
        if self._effect_mode == "static" and self._zone_interactive:
            for z_idx in range(self._zone_count):
                zx1 = inner.left() + inner.width() * b[z_idx]
                zx2 = inner.left() + inner.width() * b[z_idx + 1]
                z_rect = QRectF(zx1 + 1.0, inner.top() - 3.0, (zx2 - zx1) - 2.0, inner.height() + 6.0)
                is_sel = (self._selected_zone == z_idx)
                is_hov = (self._hovered_zone == z_idx)
                if is_sel:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 26))
                    painter.drawRoundedRect(z_rect, 5.0, 5.0)
                    painter.setPen(QPen(self._accent, 2.0))
                    painter.drawLine(int(z_rect.left() + 4), int(z_rect.top()), int(z_rect.right() - 4), int(z_rect.top()))
                    painter.drawLine(int(z_rect.left() + 4), int(z_rect.bottom()), int(z_rect.right() - 4), int(z_rect.bottom()))
                elif is_hov:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(255, 255, 255, 12))
                    painter.drawRoundedRect(z_rect, 5.0, 5.0)

        # Draw exact PHN16-71 keycaps with half-height F-row, 2-row tall +/ENT, and glowing rim keys
        n_rows = len(_PREVIEW_KEY_ROWS)
        gap = max(3.6, min(5.0, inner.width() / 200.0))
        total_wt = sum(_PREVIEW_ROW_WEIGHTS)
        usable_h = inner.height() - gap * (n_rows - 1)
        row_hs = [usable_h * (wt / total_wt) for wt in _PREVIEW_ROW_WEIGHTS]
        row_ys: List[float] = []
        acc_y = inner.top()
        for rh in row_hs:
            row_ys.append(acc_y)
            acc_y += rh + gap

        key_font = QFont(self.font())
        key_font.setBold(True)
        key_font.setPointSizeF(max(6.8, min(9.5, row_hs[1] * 0.24)))
        fn_font = QFont(key_font)
        fn_font.setPointSizeF(max(6.0, key_font.pointSizeF() - 1.1))

        for r_idx, row in enumerate(_PREVIEW_KEY_ROWS):
            total_u = sum(u for _, u, _, _ in row)
            unit_w = (inner.width() - gap * (len(row) - 1)) / total_u
            cur_x = inner.left()
            y = row_ys[r_idx]
            norm_y = (r_idx + 0.5) / n_rows
            painter.setFont(fn_font if r_idx == 0 else key_font)

            for c_idx, (label, u, row_span, flags) in enumerate(row):
                kw = unit_w * u
                if not label or flags == "gap":
                    cur_x += kw + gap
                    continue
                if row_span > 1 and r_idx + row_span - 1 < n_rows:
                    kh = (row_ys[r_idx + row_span - 1] + row_hs[r_idx + row_span - 1]) - y
                else:
                    kh = row_hs[r_idx]
                rect = QRectF(cur_x, y, kw, kh)
                norm_x = max(0.0, min(1.0, (rect.center().x() - inner.left()) / max(1.0, inner.width())))
                led_col = self._key_color(norm_x, norm_y, r_idx, c_idx)
                has_light = (led_col.red() + led_col.green() + led_col.blue()) > 6
                is_rim = flags == "rim"

                # Outer underglow bleed ring
                if has_light:
                    glow = QColor(led_col)
                    glow.setAlpha(155 if is_rim else 95)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(glow)
                    painter.drawRoundedRect(rect.adjusted(-1.2, -1.2, 1.2, 1.3), 5.0, 5.0)

                # Matte dark keycap body
                cap_fill = QColor(30, 33, 33) if is_rim else QColor(25, 28, 28)
                painter.setBrush(cap_fill)
                if has_light:
                    edge = QColor(led_col)
                    edge.setAlpha(255 if is_rim else 205)
                    painter.setPen(QPen(edge, 2.0 if is_rim else 1.0))
                else:
                    painter.setPen(QPen(QColor("#484E4E" if is_rim else "#2E3232"), 1.6 if is_rim else 0.9))
                painter.drawRoundedRect(rect, 4.5, 4.5)

                # Subtle bottom lightbar line inside the Spacebar (matching real PHN16-71)
                if flags == "space":
                    sb_w = max(24.0, rect.width() * 0.36)
                    sb_rect = QRectF(rect.center().x() - sb_w / 2.0, rect.bottom() - 4.2, sb_w, 2.0)
                    painter.setPen(Qt.NoPen)
                    sb_col = QColor(led_col) if has_light else QColor("#4A5050")
                    painter.setBrush(sb_col)
                    painter.drawRoundedRect(sb_rect, 1.0, 1.0)

                # Keycap legend
                if has_light:
                    txt_col = QColor(
                        min(255, int(led_col.red() * 0.65 + (115 if is_rim else 90))),
                        min(255, int(led_col.green() * 0.65 + (115 if is_rim else 90))),
                        min(255, int(led_col.blue() * 0.65 + (115 if is_rim else 90))),
                    )
                else:
                    txt_col = QColor("#6E7777" if is_rim else "#4D5555")
                painter.setPen(txt_col)
                show_txt = label if (kw >= 24 or len(label) <= 3 or flags == "rim") else label[:3]
                painter.drawText(rect, Qt.AlignCenter, show_txt)

                cur_x += kw + gap

        # Zone pill footer strip (aligned precisely with centered deck width!)
        lbl_font = QFont(self.font())
        lbl_font.setBold(True)
        lbl_font.setPointSizeF(7.5)
        lbl_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.5)
        painter.setFont(lbl_font)
        label_y = deck.bottom() + 8.0
        label_h = 22.0

        if self._effect_mode == "off":
            off_rect = QRectF(inner.left(), label_y, inner.width(), label_h)
            painter.setPen(QColor(_TEXT_MUTED))
            painter.drawText(off_rect, Qt.AlignCenter, "LIGHTS OFF — SELECT AN EFFECT ABOVE TO TURN ON")
        elif self._effect_mode == "static":
            fm = QFontMetrics(lbl_font)
            for z_idx in range(self._zone_count):
                zx1 = inner.left() + inner.width() * b[z_idx] + 3.0
                zx2 = inner.left() + inner.width() * b[z_idx + 1] - 3.0
                zr = QRectF(zx1, label_y, zx2 - zx1, label_h)
                is_sel = self._zone_interactive and (self._selected_zone == z_idx)
                zc = self._disp_zones[z_idx]
                dot_col = QColor(round(zc[0]), round(zc[1]), round(zc[2]))
                pill_bg = QColor(surf["tile_hover"] if is_sel else surf["tile"])
                painter.setPen(QPen(self._accent if is_sel else QColor(surf["border"]), 1.4 if is_sel else 1.0))
                painter.setBrush(pill_bg)
                painter.drawRoundedRect(zr, 10.0, 10.0)
                # Font-metrics-centered color indicator dot + label
                z_label = _ZONE_NAMES[z_idx]
                tw = fm.horizontalAdvance(z_label)
                dot_d = 8.0
                gap = 5.0
                total_w = dot_d + gap + tw
                cx = zr.center().x() - total_w / 2.0
                painter.setPen(Qt.NoPen)
                painter.setBrush(dot_col)
                painter.drawEllipse(QRectF(cx, zr.center().y() - dot_d / 2.0, dot_d, dot_d))
                painter.setPen(QColor("#FFFFFF" if is_sel else _TEXT_MUTED))
                painter.drawText(QRectF(cx + dot_d + gap, zr.top(), tw + 6.0, zr.height()), Qt.AlignVCenter | Qt.AlignLeft, z_label)
        else:
            meta = EFFECT_METADATA.get(self._effect_mode, {})
            status_txt = f"LIVE PREVIEW: {meta.get('title', self._effect_mode).upper()}"
            if meta.get("uses_direction"):
                status_txt += "  •  ← RIGHT TO LEFT" if self._direction == "rtl" else "  •  → LEFT TO RIGHT"
            status_txt += f"  •  BRIGHTNESS {self._brightness}%"
            sr = QRectF(inner.left(), label_y, inner.width(), label_h)
            painter.setPen(QColor("#94A3B8"))
            painter.drawText(sr, Qt.AlignCenter, status_txt)

        painter.end()


class LightbarPreviewWidget(QWidget):
    """Animated preview bar for EC/USB chassis lightbars."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._mode = "static"
        self._left: RGBTuple = (0, 200, 255)
        self._right: RGBTuple = (0, 200, 255)
        self._brightness = 100
        self._speed = 5
        self._direction = "rtl"
        self._phase = 0.0
        self._last = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(48)

    def set_state(
        self,
        mode: str,
        left: RGBTuple,
        right: RGBTuple,
        brightness: int,
        speed: int,
        direction: str,
    ) -> None:
        self._mode = mode
        self._left = _clamp_rgb(left)
        self._right = _clamp_rgb(right)
        self._brightness = max(0, min(100, brightness))
        self._speed = max(0, min(9, speed))
        self._direction = direction
        should_run = _ANIMATIONS_ENABLED and self.isVisible() and mode not in ("static", "off") and brightness > 0
        if should_run and not self._timer.isActive():
            self._last = time.monotonic()
            self._timer.start()
        elif not should_run and self._timer.isActive():
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.1, max(0.001, now - self._last))
        self._last = now
        self._phase += dt * (0.3 + self._speed / 9.0 * 1.4)
        self.update()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        surf = _get_surface()
        outer = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        p.setBrush(QColor(surf["card"]))
        p.setPen(QPen(QColor(surf["border"]), 1.0))
        p.drawRoundedRect(outer, 7.0, 7.0)

        bar = outer.adjusted(18.0, 14.0, -18.0, -14.0)
        br = self._brightness / 100.0
        sign = 1.0 if self._direction == "rtl" else -1.0
        if self._mode == "off" or br <= 0.01:
            p.setBrush(QColor(surf["track"]))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(bar, 6.0, 6.0)
        elif self._mode == "wave":
            grad = QLinearGradient(bar.topLeft(), bar.topRight())
            for step in range(7):
                t = step / 6.0
                grad.setColorAt(t, _scale_rgb(_hsv_to_rgb_tuple(t * 0.85 + self._phase * 0.55 * sign), br))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(bar, 6.0, 6.0)
        elif self._mode == "neon":
            col = _scale_rgb(_hsv_to_rgb_tuple(self._phase * 0.35), br)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(bar, 6.0, 6.0)
        elif self._mode == "breathing":
            pulse = 0.2 + 0.8 * (0.5 + 0.5 * math.sin(self._phase * math.pi * 1.4))
            grad = QLinearGradient(bar.topLeft(), bar.topRight())
            grad.setColorAt(0.0, _scale_rgb(self._left, br * pulse))
            grad.setColorAt(1.0, _scale_rgb(self._right, br * pulse))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(bar, 6.0, 6.0)
        elif self._mode == "shifting":
            pos = (self._phase * 0.75 * sign) % 1.0
            grad = QLinearGradient(bar.topLeft(), bar.topRight())
            for step in range(13):
                t = step / 12.0
                dist = abs(((t - pos + 0.5) % 1.0) - 0.5)
                glow = max(0.08, math.exp(-(dist * dist) / 0.02))
                grad.setColorAt(t, _scale_rgb(self._left, br * glow))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(bar, 6.0, 6.0)
        elif self._mode == "zoom":
            grad = QLinearGradient(bar.topLeft(), bar.topRight())
            for step in range(13):
                t = step / 12.0
                dist = abs(t - 0.5) * 2.0
                wave = 0.5 + 0.5 * math.sin(dist * 6.0 - self._phase * 5.0)
                glow = 0.14 + 0.86 * (wave ** 2)
                grad.setColorAt(t, _scale_rgb(self._left, br * glow))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(bar, 6.0, 6.0)
        elif self._mode == "meteor":
            head = (self._phase * 0.9 * sign) % 1.0
            grad = QLinearGradient(bar.topLeft(), bar.topRight())
            for step in range(13):
                t = step / 12.0
                delta = (t - head) * sign
                if delta < 0:
                    delta += 1.0
                tail = max(0.06, math.exp(-delta * 6.5))
                grad.setColorAt(t, _scale_rgb(self._left, br * tail))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(bar, 6.0, 6.0)
        elif self._mode == "twinkling":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(surf["track"]))
            p.drawRoundedRect(bar, 6.0, 6.0)
            segs = 14
            seg_w = bar.width() / segs
            for i in range(segs):
                seed = ((i * 197 + 17) * 2654435761) & 0xFFFF
                s = 0.5 + 0.5 * math.sin(self._phase * 3.1 + (seed / 65535.0) * math.tau)
                glow = 0.12 + 0.88 * (s ** 4)
                p.setBrush(_scale_rgb(self._left, br * glow))
                p.drawRoundedRect(QRectF(bar.left() + i * seg_w + 1.0, bar.top(), max(2.0, seg_w - 2.0), bar.height()), 3.0, 3.0)
        else:
            grad = QLinearGradient(bar.topLeft(), bar.topRight())
            grad.setColorAt(0.0, _scale_rgb(self._left, br))
            grad.setColorAt(1.0, _scale_rgb(self._right, br))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(bar, 6.0, 6.0)
        p.end()


class EffectTileButton(QPushButton):
    """Matte rounded lighting effect tile with smooth hover/selection transitions."""

    def __init__(self, effect_id: str, title: str, subtitle: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.effect_id = effect_id
        self.title = title
        self.subtitle = subtitle
        self._accent = QColor("#D7FEFA")
        self._hover_t = 0.0
        self._check_t = 1.0 if self.isChecked() else 0.0
        self._hover_anim = QPropertyAnimation(self, b"hoverT", self)
        self._hover_anim.setDuration(_MOTION_FAST)
        self._hover_anim.setEasingCurve(_EASE_FLOW)
        self._check_anim = QPropertyAnimation(self, b"checkT", self)
        self._check_anim.setDuration(_MOTION_BASE)
        self._check_anim.setEasingCurve(_EASE_FLOW)
        self.toggled.connect(lambda ch: self._anim_float(self._check_anim, self._check_t, 1.0 if ch else 0.0))
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(46)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def _get_hover_t(self) -> float:
        return self._hover_t

    def _set_hover_t(self, val: float) -> None:
        self._hover_t = max(0.0, min(1.0, val))
        self.update()

    hoverT = Property(float, _get_hover_t, _set_hover_t)  # type: ignore[arg-type]

    def _get_check_t(self) -> float:
        return self._check_t

    def _set_check_t(self, val: float) -> None:
        self._check_t = max(0.0, min(1.0, val))
        self.update()

    checkT = Property(float, _get_check_t, _set_check_t)  # type: ignore[arg-type]

    def _anim_float(self, anim: QPropertyAnimation, cur: float, target: float) -> None:
        anim.stop()
        if not _ANIMATIONS_ENABLED:
            if anim is self._hover_anim:
                self._hover_t = target
            else:
                self._check_t = target
            self.update()
            return
        anim.setStartValue(cur)
        anim.setEndValue(target)
        anim.start()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        if self.signalsBlocked() or not _ANIMATIONS_ENABLED:
            self._check_anim.stop()
            self._check_t = 1.0 if checked else 0.0
            self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        t_font = QFont(self.font())
        t_font.setBold(True)
        t_font.setPointSizeF(8.75)
        s_font = QFont(self.font())
        s_font.setPointSizeF(7.75)
        h = QFontMetrics(t_font).height() + QFontMetrics(s_font).height() + 12
        w = max(124, max(QFontMetrics(t_font).horizontalAdvance(self.title), QFontMetrics(s_font).horizontalAdvance(self.subtitle)) + 54)
        return QSize(w, max(46, h))

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._anim_float(self._hover_anim, self._hover_t, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._anim_float(self._hover_anim, self._hover_t, 0.0)
        super().leaveEvent(event)

    def _draw_glyph(self, p: QPainter, cx: float, cy: float, col: QColor) -> None:
        eid = self.effect_id
        if eid == "static":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(cx, cy), 6.0, 6.0)
        elif eid == "breathing":
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 110), 1.6))
            p.drawEllipse(QPointF(cx, cy), 9.0, 9.0)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(cx, cy), 4.5, 4.5)
        elif eid in ("wave", "neon"):
            grad = QLinearGradient(cx - 10, cy, cx + 10, cy)
            grad.setColorAt(0.0, QColor("#00C8FF"))
            grad.setColorAt(0.35, QColor("#10B981"))
            grad.setColorAt(0.7, QColor("#F59E0B"))
            grad.setColorAt(1.0, QColor("#EC4899"))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(QRectF(cx - 10, cy - 4.5, 20, 9), 4.5, 4.5)
        elif eid == "shifting":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(col.red(), col.green(), col.blue(), 80))
            p.drawRoundedRect(QRectF(cx - 10, cy - 3.5, 20, 7), 3.5, 3.5)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(cx - 3, cy - 4.5, 8, 9), 3.5, 3.5)
        elif eid == "zoom":
            p.setBrush(Qt.NoBrush)
            for rad, alpha in ((9.5, 80), (6.0, 150), (2.5, 255)):
                p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), alpha), 1.6))
                p.drawEllipse(QPointF(cx, cy), rad, rad)
        elif eid == "meteor":
            grad = QLinearGradient(cx - 10, cy + 4, cx + 10, cy - 4)
            grad.setColorAt(0.0, QColor(col.red(), col.green(), col.blue(), 15))
            grad.setColorAt(1.0, col)
            p.setPen(QPen(QBrush(grad), 3.2, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(cx - 9, cy + 4), QPointF(cx + 8, cy - 4))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#FFFFFF"))
            p.drawEllipse(QPointF(cx + 8, cy - 4), 2.5, 2.5)
        elif eid == "twinkling":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            for ox, oy, rad in ((-6, -4, 2.3), (5, -5, 1.8), (1, 2, 3.0), (7, 5, 1.6), (-5, 5, 1.5)):
                p.drawEllipse(QPointF(cx + ox, cy + oy), rad, rad)
        elif eid == "off":
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#64748B"), 1.8))
            p.drawArc(QRectF(cx - 7, cy - 7, 14, 14), 125 * 16, 290 * 16)
            p.drawLine(QPointF(cx, cy - 9), QPointF(cx, cy - 1))
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(cx, cy), 5.5, 5.5)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5)
        surf = _get_surface()

        base_fill = _lerp_color(QColor(surf["tile"]), QColor(surf["tile_hover"]), self._hover_t)
        checked_fill = QColor(_hex_to_tint(self._accent.name(), surf["card"]))
        fill = _lerp_color(base_fill, checked_fill, self._check_t)
        base_border = _lerp_color(QColor(surf["border"]), QColor(surf["border_strong"]), self._hover_t)
        border = _lerp_color(base_border, self._accent, self._check_t)

        p.setBrush(fill)
        p.setPen(QPen(border, 1.0 + 0.5 * self._check_t))
        p.drawRoundedRect(r, 14.0, 14.0)

        glyph_col = _lerp_color(QColor(_TEXT_SECONDARY), self._accent, self._check_t)
        self._draw_glyph(p, r.left() + 22.0, r.center().y(), glyph_col)

        t_font = QFont(self.font())
        t_font.setBold(True)
        t_font.setPointSizeF(8.75)
        t_fm = QFontMetrics(t_font)
        s_font = QFont(self.font())
        s_font.setPointSizeF(7.75)
        s_fm = QFontMetrics(s_font)

        total_h = t_fm.height() + s_fm.height() + 1
        top_y = r.center().y() - total_h / 2.0

        p.setFont(t_font)
        p.setPen(_lerp_color(QColor(_TEXT_PRIMARY), QColor("#FFFFFF"), self._check_t))
        p.drawText(QRectF(r.left() + 42.0, top_y, r.width() - 48.0, t_fm.height()), Qt.AlignVCenter | Qt.AlignLeft, self.title)

        p.setFont(s_font)
        sub_col = _lerp_color(QColor(_TEXT_MUTED), QColor(_hex_to_highlight(self._accent.name())), self._check_t)
        p.setPen(sub_col)
        p.drawText(QRectF(r.left() + 42.0, top_y + t_fm.height() + 1, r.width() - 48.0, s_fm.height()), Qt.AlignVCenter | Qt.AlignLeft, self.subtitle)
        p.end()


class ColorSwatchDot(QPushButton):
    """Crisp circular RGB color chip with smooth animated selection ring."""

    def __init__(self, name: str, rgb: RGBTuple, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.swatch_name = name
        self.rgb = rgb
        self._selected = False
        self._ring_t = 0.0
        self._ring_anim = QPropertyAnimation(self, b"ringT", self)
        self._ring_anim.setDuration(_MOTION_FAST)
        self._ring_anim.setEasingCurve(_EASE_FLOW)
        self._hovered = False
        self.setFixedSize(32, 32)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(f"{name}  (#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X})")

    def _get_ring_t(self) -> float:
        return self._ring_t

    def _set_ring_t(self, val: float) -> None:
        self._ring_t = max(0.0, min(1.0, val))
        self.update()

    ringT = Property(float, _get_ring_t, _set_ring_t)  # type: ignore[arg-type]

    def _anim_ring(self) -> None:
        target = 1.0 if self._selected else (0.55 if self._hovered else 0.0)
        self._ring_anim.stop()
        if not _ANIMATIONS_ENABLED:
            self._ring_t = target
            self.update()
            return
        self._ring_anim.setStartValue(self._ring_t)
        self._ring_anim.setEndValue(target)
        self._ring_anim.start()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._anim_ring()

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._hovered = True
        self._anim_ring()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._hovered = False
        self._anim_ring()
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        outer = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
        if self._ring_t > 0.02:
            ring_col = QColor(255, 255, 255, round(240 * self._ring_t))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(ring_col, 1.8))
            p.drawEllipse(outer)
        inset = 3.5 + (1.0 - self._ring_t) * 0.8
        inner = outer.adjusted(inset, inset, -inset, -inset)
        r, g, b = self.rgb
        p.setBrush(QColor(r, g, b))
        p.setPen(QPen(QColor(255, 255, 255, 45), 0.8))
        p.drawEllipse(inner)
        p.end()


class LightingPage(QWidget):
    """Intuitive Lighting Studio adapting to Per-Key RGB, 4/3-Zone RGB, Mono LED, and Lightbar."""

    def __init__(self, adapter: GuiBackendAdapter, on_error: Callable[[Exception], None], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.adapter = adapter
        self._on_error = on_error
        self._accent = SERIES_ACCENTS["predator"]["accent"]
        self.zone_colors: List[RGBTuple] = [(215, 254, 250)] * 4
        self._effect_color: RGBTuple = (215, 254, 250)
        self._selected_zone: int = 0
        self._zone_mode_custom: bool = False  # False = Whole Keyboard, True = By Zone
        self.perkey_paint_color: RGBTuple = (215, 254, 250)
        self.lightbar_color: RGBTuple = (215, 254, 250)
        self.lightbar_zones: List[RGBTuple] = [(0, 200, 255), (168, 85, 247)]
        self._leds_path: Optional[str] = None
        self._snap: Optional[GuiSnapshot] = None
        self._hw_synced: bool = False
        self._user_dirty: bool = False
        self._rendered_effects_sig: Tuple[str, ...] = ()
        self._rendered_lb_effects_sig: Tuple[str, ...] = ()
        self._effect_tiles: Dict[str, EffectTileButton] = {}
        self._swatch_dots: List[ColorSwatchDot] = []
        self._lb_swatch_dots: List[ColorSwatchDot] = []
        self._led_quick_btns: List[QPushButton] = []
        self._auto_apply_timer = QTimer(self)
        self._auto_apply_timer.setSingleShot(True)
        self._auto_apply_timer.setInterval(180)
        self._auto_apply_timer.timeout.connect(lambda: self._apply_rgb(show_feedback=False))

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(20, 14, 20, 14)
        self._root_layout.setSpacing(10)

        # Clean single-row header with compact hardware badge
        hdr = QHBoxLayout()
        hdr.setSpacing(12)
        hdr_txt = QVBoxLayout()
        hdr_txt.setSpacing(2)
        title = QLabel("Lighting")
        title.setObjectName("PageTitle")
        self.lbl_lighting_sub = QLabel("Pick an effect, choose your colors, and see it live before applying.")
        self.lbl_lighting_sub.setObjectName("MutedText")
        self.lbl_lighting_sub.setWordWrap(True)
        hdr_txt.addWidget(title)
        hdr_txt.addWidget(self.lbl_lighting_sub)
        hdr.addLayout(hdr_txt, 1)

        self.lbl_hw_badge = QLabel("DETECTING")
        self.lbl_hw_badge.setObjectName("StatusPill")
        self.lbl_hw_badge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        hdr.addWidget(self.lbl_hw_badge)
        self._root_layout.addLayout(hdr)

        # Kept for backwards compatibility (hidden; header pill replaces verbose card)
        self.dev_card = SectionCard()
        self.lbl_devices = QLabel("")
        self.dev_card.hide()

        self.lighting_tabs = QTabWidget()
        _wire_tab_fade(self.lighting_tabs)
        self._root_layout.addWidget(self.lighting_tabs, 1)

        # ── Tab 0: Effects & Zones Studio ──
        self.tab_effects = QWidget()
        tab_eff_lay = QVBoxLayout(self.tab_effects)
        tab_eff_lay.setContentsMargins(0, 2, 0, 0)
        tab_eff_lay.setSpacing(8)

        # Mono-only keyboard backlight brightness card (hidden when RGB lighting is present)
        self.kbd_led_card = SectionCard("Keyboard Backlight Brightness")
        led_row = QHBoxLayout()
        led_row.setSpacing(10)
        self.sld_led_bright = QSlider(Qt.Horizontal)
        self.sld_led_bright.setRange(0, 100)
        self.lbl_led_bright = QLabel("--")
        self.lbl_led_bright.setObjectName("MonoLabel")
        self.lbl_led_bright.setMinimumWidth(68)
        self.sld_led_bright.valueChanged.connect(self._on_led_slider_changed)
        self.btn_apply_led = QPushButton("Set Brightness")
        self.btn_apply_led.setObjectName("PrimaryBtn")
        self.btn_apply_led.clicked.connect(self._apply_kbd_led)
        led_row.addWidget(self.sld_led_bright, 1)
        led_row.addWidget(self.lbl_led_bright)
        led_row.addWidget(self.btn_apply_led)
        self.kbd_led_card.vbox.addLayout(led_row)

        led_quick = QHBoxLayout()
        led_quick.setSpacing(6)
        for pct_q in (0, 25, 50, 75, 100):
            qb = QPushButton("Off" if pct_q == 0 else f"{pct_q}%")
            qb.clicked.connect(lambda _c=False, p=pct_q: self._apply_kbd_led_pct(p))
            self._led_quick_btns.append(qb)
            led_quick.addWidget(qb)
        led_quick.addStretch()
        self.kbd_led_card.vbox.addLayout(led_quick)
        self.kbd_led_card.hide()
        tab_eff_lay.addWidget(self.kbd_led_card)

        # Empty-state card shown when no RGB, mono LED, per-key, or lightbar controller exists
        self.no_lighting_card = SectionCard("Lighting Not Available")
        self.lbl_no_lighting = QLabel(
            "No keyboard lighting controller was detected on this laptop. "
            "If your model includes a backlit keyboard, ensure the predator_sense driver is loaded "
            "and check Diagnostics for USB HID permissions."
        )
        self.lbl_no_lighting.setObjectName("MutedText")
        self.lbl_no_lighting.setWordWrap(True)
        self.no_lighting_card.vbox.addWidget(self.lbl_no_lighting)
        self.no_lighting_card.hide()
        tab_eff_lay.addWidget(self.no_lighting_card)

        # Hero Live Keyboard Preview Card (visible for 4-zone / 3-zone)
        self.preview_card = SectionCard(object_name="HeroCard")
        self.preview_card.vbox.setContentsMargins(12, 9, 12, 9)
        self.preview_card.vbox.setSpacing(6)

        prev_hdr = QHBoxLayout()
        prev_hdr.setSpacing(8)
        prev_title = QLabel("LIVE KEYBOARD PREVIEW")
        prev_title.setObjectName("SectionTitle")
        prev_hdr.addWidget(prev_title)

        self.lbl_preview_hint = QLabel("Click a zone below to edit its color")
        self.lbl_preview_hint.setObjectName("MutedText")
        prev_hdr.addWidget(self.lbl_preview_hint)
        prev_hdr.addStretch()

        # Clear Whole Keyboard vs By Zone segmented switch
        self.zone_mode_bar = QWidget()
        zm_lay = QHBoxLayout(self.zone_mode_bar)
        zm_lay.setContentsMargins(0, 0, 0, 0)
        zm_lay.setSpacing(4)
        self.btn_mode_whole = QPushButton("Whole Keyboard")
        self.btn_mode_whole.setCheckable(True)
        self.btn_mode_whole.setChecked(True)
        self.btn_mode_whole.setCursor(Qt.PointingHandCursor)
        self.btn_mode_byzone = QPushButton("By Zone")
        self.btn_mode_byzone.setCheckable(True)
        self.btn_mode_byzone.setCursor(Qt.PointingHandCursor)
        self._zone_mode_group = QButtonGroup(self)
        self._zone_mode_group.addButton(self.btn_mode_whole)
        self._zone_mode_group.addButton(self.btn_mode_byzone)
        self.btn_mode_whole.clicked.connect(lambda: self._set_zone_edit_mode(False))
        self.btn_mode_byzone.clicked.connect(lambda: self._set_zone_edit_mode(True))
        zm_lay.addWidget(self.btn_mode_whole)
        zm_lay.addWidget(self.btn_mode_byzone)

        self.btn_zone_all_same = QPushButton("Copy to All")
        self.btn_zone_all_same.setToolTip("Apply the selected zone's color to every zone")
        self.btn_zone_all_same.clicked.connect(self._copy_selected_zone_to_all)
        self.btn_zone_all_same.hide()
        zm_lay.addWidget(self.btn_zone_all_same)

        prev_hdr.addWidget(self.zone_mode_bar)
        self.preview_card.vbox.addLayout(prev_hdr)

        self.kbd_preview = ZoneKeyboardPreviewWidget(on_zone_clicked=self._on_preview_zone_clicked)
        self.preview_card.vbox.addWidget(self.kbd_preview)
        tab_eff_lay.addWidget(self.preview_card)

        # Hidden legacy sync controls kept wired for compatibility
        self.cmb_mode = QComboBox()
        self.cmb_mode.hide()
        for m in ("off", *RGB_MODES.keys()):
            self.cmb_mode.addItem(m.replace("_", " ").title(), m)
        idx_st = self.cmb_mode.findData("static")
        if idx_st >= 0:
            self.cmb_mode.setCurrentIndex(idx_st)
        self.cmb_mode.currentIndexChanged.connect(self._sync_rgb_ui_state)

        self.cmb_dir = QComboBox()
        self.cmb_dir.hide()
        self.cmb_dir.addItem("Right to Left", "rtl")
        self.cmb_dir.addItem("Left to Right", "ltr")
        self.cmb_dir.addItem("None", "none")

        self.chk_sync = QCheckBox("Sync All Zones")
        self.chk_sync.setChecked(True)
        self.chk_sync.hide()
        self.chk_sync.toggled.connect(lambda ch: self._set_zone_edit_mode(not ch))

        # Main Controls Card: 1. Effect -> 2. Color -> 3. Brightness/Speed/Direction -> Apply
        self.rgb_card = SectionCard()
        self.rgb_card.vbox.setContentsMargins(12, 8, 12, 8)
        self.rgb_card.vbox.setSpacing(6)

        # Step 1: Visual Effect Tiles
        eff_hdr = QHBoxLayout()
        eff_lbl = QLabel("1.  CHOOSE EFFECT")
        eff_lbl.setObjectName("SectionTitle")
        eff_hdr.addWidget(eff_lbl)
        eff_hdr.addStretch()
        self.rgb_card.vbox.addLayout(eff_hdr)

        self.effect_grid = QGridLayout()
        self.effect_grid.setSpacing(5)
        self._effect_group = QButtonGroup(self)
        self.rgb_card.vbox.addLayout(self.effect_grid)

        # Step 2: Color & Zone Selection (contextual!)
        self.color_section = QWidget()
        col_lay = QVBoxLayout(self.color_section)
        col_lay.setContentsMargins(0, 0, 0, 0)
        col_lay.setSpacing(8)

        col_hdr_row = QHBoxLayout()
        col_hdr_row.setSpacing(10)
        self.lbl_color_step = QLabel("2.  PICK COLOR")
        self.lbl_color_step.setObjectName("SectionTitle")
        col_hdr_row.addWidget(self.lbl_color_step)
        self.lbl_color_context = QLabel("")
        self.lbl_color_context.setObjectName("MutedText")
        col_hdr_row.addWidget(self.lbl_color_context)
        col_hdr_row.addStretch()
        col_lay.addLayout(col_hdr_row)

        # Friendly note shown for Rainbow / Off modes instead of disabled buttons
        self.lbl_color_note = QLabel("")
        self.lbl_color_note.setObjectName("MutedText")
        self.lbl_color_note.setWordWrap(True)
        surf_init = _get_surface()
        self.lbl_color_note.setStyleSheet(
            f"background-color: {surf_init['tile']}; border: 1px solid {surf_init['border']}; border-radius: 6px; "
            f"padding: 9px 12px; color: {_TEXT_MUTED}; font-size: 8.75pt;"
        )
        self.lbl_color_note.hide()
        col_lay.addWidget(self.lbl_color_note)

        # Controls wrapper shown when effect actually accepts color
        self.color_controls_wrap = QWidget()
        cc_lay = QVBoxLayout(self.color_controls_wrap)
        cc_lay.setContentsMargins(0, 0, 0, 0)
        cc_lay.setSpacing(10)

        # Zone buttons row (kept as self.zones_widget for test compatibility)
        self.zones_widget = QWidget()
        zones_row = QHBoxLayout(self.zones_widget)
        zones_row.setContentsMargins(0, 0, 0, 0)
        zones_row.setSpacing(8)
        self.zone_btns: List[QPushButton] = []
        for idx in range(4):
            zb = QPushButton(f"Zone {idx + 1}")
            zb.setCursor(Qt.PointingHandCursor)
            zb.setMinimumHeight(34)
            zb.clicked.connect(lambda _c=False, i=idx: self._on_zone_pill_clicked(i))
            self.zone_btns.append(zb)
            zones_row.addWidget(zb)
        cc_lay.addWidget(self.zones_widget)

        # Visual Swatch Dots + Custom Color Picker button
        sw_row = QHBoxLayout()
        sw_row.setSpacing(8)
        sw_lbl = QLabel("Swatches:")
        sw_lbl.setObjectName("MutedText")
        sw_row.addWidget(sw_lbl)
        for sname, srgb in RGB_QUICK_SWATCHES:
            dot = ColorSwatchDot(sname, srgb)
            dot.clicked.connect(lambda _c=False, c=srgb: self._apply_quick_swatch(c))
            self._swatch_dots.append(dot)
            sw_row.addWidget(dot)
        sw_row.addSpacing(6)
        self.btn_custom_color = QPushButton("Custom Color...")
        self.btn_custom_color.setCursor(Qt.PointingHandCursor)
        self.btn_custom_color.setMinimumHeight(32)
        self.btn_custom_color.clicked.connect(self._pick_active_color)
        sw_row.addWidget(self.btn_custom_color)
        sw_row.addStretch()
        cc_lay.addLayout(sw_row)

        col_lay.addWidget(self.color_controls_wrap)
        self.rgb_card.vbox.addWidget(self.color_section)

        # Step 3: Brightness, Speed & Direction (clean grid, only relevant controls visible)
        tune_hdr = QLabel("3.  BRIGHTNESS & MOTION")
        tune_hdr.setObjectName("SectionTitle")
        self.rgb_card.vbox.addWidget(tune_hdr)

        tune_grid = QGridLayout()
        tune_grid.setHorizontalSpacing(14)
        tune_grid.setVerticalSpacing(10)

        # Brightness row (always shown for RGB)
        lbl_br_title = QLabel("Brightness")
        lbl_br_title.setMinimumWidth(82)
        tune_grid.addWidget(lbl_br_title, 0, 0)
        self.sld_bright = QSlider(Qt.Horizontal)
        self.sld_bright.setRange(0, 100)
        self.sld_bright.setValue(100)
        self.sld_bright.valueChanged.connect(self._on_brightness_changed)
        self.lbl_bright = QLabel("100%")
        self.lbl_bright.setObjectName("MonoLabel")
        self.lbl_bright.setMinimumWidth(46)
        br_chips = QHBoxLayout()
        br_chips.setSpacing(4)
        for pct_q in (0, 25, 50, 75, 100):
            qb = QPushButton("Off" if pct_q == 0 else f"{pct_q}%")
            qb.setCursor(Qt.PointingHandCursor)
            qb.setStyleSheet("padding: 3px 8px; font-size: 8pt;")
            qb.clicked.connect(lambda _c=False, p=pct_q: self.sld_bright.setValue(p))
            br_chips.addWidget(qb)
        tune_grid.addWidget(self.sld_bright, 0, 1)
        tune_grid.addWidget(self.lbl_bright, 0, 2)
        tune_grid.addLayout(br_chips, 0, 3)

        # Speed row (hidden when effect is Static or Off)
        self.lbl_speed_title = QLabel("Speed")
        tune_grid.addWidget(self.lbl_speed_title, 1, 0)
        self.sld_speed = QSlider(Qt.Horizontal)
        self.sld_speed.setRange(0, 9)
        self.sld_speed.setValue(5)
        self.sld_speed.valueChanged.connect(self._on_speed_changed)
        self.lbl_speed = QLabel("Medium (5)")
        self.lbl_speed.setObjectName("MonoLabel")
        self.lbl_speed.setMinimumWidth(90)
        self.dir_wrap = QWidget()
        dir_lay = QHBoxLayout(self.dir_wrap)
        dir_lay.setContentsMargins(0, 0, 0, 0)
        dir_lay.setSpacing(4)
        self.btn_dir_rtl = QPushButton("← R to L")
        self.btn_dir_rtl.setCheckable(True)
        self.btn_dir_rtl.setChecked(True)
        self.btn_dir_rtl.setCursor(Qt.PointingHandCursor)
        self.btn_dir_rtl.setStyleSheet("padding: 4px 10px; font-size: 8pt;")
        self.btn_dir_ltr = QPushButton("L to R →")
        self.btn_dir_ltr.setCheckable(True)
        self.btn_dir_ltr.setCursor(Qt.PointingHandCursor)
        self.btn_dir_ltr.setStyleSheet("padding: 4px 10px; font-size: 8pt;")
        self._dir_group = QButtonGroup(self)
        self._dir_group.addButton(self.btn_dir_rtl)
        self._dir_group.addButton(self.btn_dir_ltr)
        self.btn_dir_rtl.clicked.connect(lambda: self._set_direction("rtl"))
        self.btn_dir_ltr.clicked.connect(lambda: self._set_direction("ltr"))
        dir_lay.addWidget(self.btn_dir_rtl)
        dir_lay.addWidget(self.btn_dir_ltr)
        tune_grid.addWidget(self.sld_speed, 1, 1)
        tune_grid.addWidget(self.lbl_speed, 1, 2)
        tune_grid.addWidget(self.dir_wrap, 1, 3)

        tune_grid.setColumnStretch(1, 1)
        self.rgb_card.vbox.addLayout(tune_grid)

        # Divider line before presets + apply bar
        self._lighting_divider = QFrame()
        self._lighting_divider.setFixedHeight(1)
        self._lighting_divider.setStyleSheet(f"background-color: {_get_surface()['border']};")
        self.rgb_card.vbox.addWidget(self._lighting_divider)

        # Quick Looks + Presets + Primary Apply Bar
        bottom_bar = QHBoxLayout()
        bottom_bar.setSpacing(6)

        looks_lbl = QLabel("Quick Looks:")
        looks_lbl.setObjectName("MutedText")
        bottom_bar.addWidget(looks_lbl)
        for preset in BUILTIN_LIGHTING_PRESETS:
            pb = QPushButton(preset["name"])
            pb.setCursor(Qt.PointingHandCursor)
            c0 = preset["zones"][0]
            c3 = preset["zones"][3]
            pb.setStyleSheet(
                f"border-left: 3px solid rgb({c0[0]},{c0[1]},{c0[2]}); "
                f"border-right: 3px solid rgb({c3[0]},{c3[1]},{c3[2]}); padding: 4px 8px; font-size: 8pt;"
            )
            pb.clicked.connect(lambda _c=False, pr=preset: self._apply_builtin_look(pr))
            bottom_bar.addWidget(pb)

        bottom_bar.addStretch()

        self.cmb_presets = QComboBox()
        self.cmb_presets.setMinimumWidth(140)
        self.cmb_presets.setMaximumWidth(180)
        self.cmb_presets.activated.connect(lambda _idx: self._load_preset())
        bottom_bar.addWidget(self.cmb_presets)

        self.btn_load_preset = QPushButton("Load")
        self.btn_load_preset.clicked.connect(self._load_preset)
        self.btn_load_preset.hide()
        self.btn_save_preset = QPushButton("Save Preset")
        self.btn_save_preset.setCursor(Qt.PointingHandCursor)
        self.btn_save_preset.clicked.connect(self._save_preset)
        bottom_bar.addWidget(self.btn_save_preset)
        self.btn_delete_preset = QPushButton("Delete")
        self.btn_delete_preset.setCursor(Qt.PointingHandCursor)
        self.btn_delete_preset.setToolTip("Delete the selected saved preset")
        self.btn_delete_preset.clicked.connect(self._delete_preset)
        self.btn_delete_preset.setEnabled(False)
        bottom_bar.addWidget(self.btn_delete_preset)

        self.rgb_card.vbox.addLayout(bottom_bar)

        apply_bar = QHBoxLayout()
        apply_bar.setSpacing(12)
        self.chk_auto_apply = AnimatedToggle()
        self.chk_auto_apply.setChecked(False)
        lbl_aa = QLabel("Auto-Apply changes live")
        lbl_aa.setObjectName("MutedText")
        lbl_aa.setToolTip("Automatically send changes to the keyboard right after you click or adjust a slider.")
        apply_bar.addWidget(self.chk_auto_apply)
        apply_bar.addWidget(lbl_aa)
        apply_bar.addStretch()

        self.btn_apply_rgb = QPushButton("Apply to Keyboard")
        self.btn_apply_rgb.setObjectName("PrimaryBtn")
        self.btn_apply_rgb.setMinimumHeight(34)
        self.btn_apply_rgb.setMinimumWidth(160)
        self.btn_apply_rgb.setCursor(Qt.PointingHandCursor)
        self.btn_apply_rgb.clicked.connect(lambda: self._apply_rgb(show_feedback=True))
        apply_bar.addWidget(self.btn_apply_rgb)
        self.rgb_card.vbox.addLayout(apply_bar)

        tab_eff_lay.addWidget(self.rgb_card)
        tab_eff_lay.addStretch()
        self.lighting_tabs.addTab(self.tab_effects, "Keyboard")

        # ── Tab 1: Interactive Per-Key RGB Editor (only shown when per-key RGB is detected) ──
        self.tab_perkey = QWidget()
        tab_pk_lay = QVBoxLayout(self.tab_perkey)
        tab_pk_lay.setContentsMargins(6, 10, 6, 6)
        self.perkey_card = SectionCard("Per-Key Keyboard Color Editor")
        self.lbl_perkey_status = QLabel("Click any key to paint with the active color, or apply group actions.")
        self.lbl_perkey_status.setObjectName("MutedText")
        self.lbl_perkey_status.setWordWrap(True)
        self.perkey_card.vbox.addWidget(self.lbl_perkey_status)

        pk_tools = QGridLayout()
        pk_tools.setSpacing(6)
        self.btn_pk_color = QPushButton("Paint Color")
        self.btn_pk_color.clicked.connect(self._pick_perkey_color)
        pk_tools.addWidget(self.btn_pk_color, 0, 0)
        for idx, (label, fn) in enumerate((
            ("Fill All", self._pk_fill_all),
            ("Paint WASD", lambda: self._pk_paint_group("wasd")),
            ("Paint Arrows", lambda: self._pk_paint_group("arrow")),
            ("Paint F-Row", lambda: self._pk_paint_group("fn")),
            ("Paint Numpad", lambda: self._pk_paint_group("num")),
            ("4-Zone Gradient", self._pk_gradient),
            ("Clear All", self._pk_clear_all),
        ), start=1):
            b = QPushButton(label)
            b.clicked.connect(fn)
            pk_tools.addWidget(b, idx // 4, idx % 4)
        self.perkey_card.vbox.addLayout(pk_tools)

        self.perkey_widget = PerKeyKeyboardWidget(on_key_clicked=self._on_perkey_clicked)
        pk_center_row = QHBoxLayout()
        pk_center_row.addStretch(1)
        pk_center_row.addWidget(self.perkey_widget, 8)
        pk_center_row.addStretch(1)
        self.perkey_card.vbox.addLayout(pk_center_row)

        pk_apply_row = QHBoxLayout()
        pk_apply_row.addStretch()
        self.btn_apply_perkey = QPushButton("Apply Per-Key Matrix")
        self.btn_apply_perkey.setObjectName("PrimaryBtn")
        self.btn_apply_perkey.setMinimumHeight(36)
        self.btn_apply_perkey.clicked.connect(self._apply_perkey_matrix)
        pk_apply_row.addWidget(self.btn_apply_perkey)
        self.perkey_card.vbox.addLayout(pk_apply_row)
        tab_pk_lay.addWidget(self.perkey_card)
        tab_pk_lay.addStretch()
        self._perkey_tab_idx = self.lighting_tabs.addTab(self.tab_perkey, "Per-Key Matrix")

        # ── Tab 2: Lightbar / Chassis Accent ──
        self.tab_lightbar = QWidget()
        tab_lb_lay = QVBoxLayout(self.tab_lightbar)
        tab_lb_lay.setContentsMargins(6, 10, 6, 6)
        self.lb_card = SectionCard("Chassis Lightbar & Logo")
        self.lb_preview = LightbarPreviewWidget()
        self.lb_card.vbox.addWidget(self.lb_preview)

        lb_row = QHBoxLayout()
        lb_row.setSpacing(10)
        lb_row.addWidget(QLabel("Mode:"))
        self.cmb_lb_mode = QComboBox()
        for val, lbl in LIGHTBAR_MODES:
            self.cmb_lb_mode.addItem(lbl, val)
        self.cmb_lb_mode.setCurrentIndex(1)
        self.cmb_lb_mode.currentIndexChanged.connect(self._refresh_lb_preview)
        lb_row.addWidget(self.cmb_lb_mode)

        lb_row.addWidget(QLabel("Dir:"))
        self.cmb_lb_dir = QComboBox()
        self.cmb_lb_dir.addItem("R to L", "rtl")
        self.cmb_lb_dir.addItem("L to R", "ltr")
        self.cmb_lb_dir.addItem("None", "none")
        self.cmb_lb_dir.currentIndexChanged.connect(self._refresh_lb_preview)
        lb_row.addWidget(self.cmb_lb_dir)

        self.btn_lb_color = QPushButton("Color")
        self.btn_lb_color.clicked.connect(self._pick_lb_color)
        lb_row.addWidget(self.btn_lb_color)

        self.chk_lb_zones = QCheckBox("Split L/R (Static)")
        self.chk_lb_zones.setToolTip("Split Left and Right lightbar zones (available in Static mode only)")
        self.chk_lb_zones.toggled.connect(self._refresh_lb_preview)
        lb_row.addWidget(self.chk_lb_zones)

        self.btn_lb_z1 = QPushButton("Left")
        self.btn_lb_z1.clicked.connect(lambda: self._pick_lb_zone(0))
        self.btn_lb_z2 = QPushButton("Right")
        self.btn_lb_z2.clicked.connect(lambda: self._pick_lb_zone(1))
        lb_row.addWidget(self.btn_lb_z1)
        lb_row.addWidget(self.btn_lb_z2)
        lb_row.addStretch()
        self.lb_card.vbox.addLayout(lb_row)

        lb_sl_row = QHBoxLayout()
        lb_sl_row.setSpacing(10)
        lb_sl_row.addWidget(QLabel("Brightness"))
        self.sld_lb_bright = QSlider(Qt.Horizontal)
        self.sld_lb_bright.setRange(0, 100)
        self.sld_lb_bright.setValue(100)
        self.lbl_lb_bright = QLabel("100%")
        self.lbl_lb_bright.setObjectName("MonoLabel")
        self.lbl_lb_bright.setMinimumWidth(42)
        self.sld_lb_bright.valueChanged.connect(self._on_lb_slider_changed)
        lb_sl_row.addWidget(self.sld_lb_bright, 1)
        lb_sl_row.addWidget(self.lbl_lb_bright)

        lb_sl_row.addWidget(QLabel("Speed"))
        self.sld_lb_speed = QSlider(Qt.Horizontal)
        self.sld_lb_speed.setRange(0, 9)
        self.sld_lb_speed.setValue(5)
        self.lbl_lb_speed = QLabel("5")
        self.lbl_lb_speed.setObjectName("MonoLabel")
        self.lbl_lb_speed.setMinimumWidth(24)
        self.sld_lb_speed.valueChanged.connect(self._on_lb_slider_changed)
        lb_sl_row.addWidget(self.sld_lb_speed, 1)
        lb_sl_row.addWidget(self.lbl_lb_speed)

        self.btn_apply_lb = QPushButton("Apply Lightbar")
        self.btn_apply_lb.setObjectName("PrimaryBtn")
        self.btn_apply_lb.setMinimumHeight(34)
        self.btn_apply_lb.clicked.connect(self._apply_lightbar)
        lb_sl_row.addWidget(self.btn_apply_lb)
        self.lb_card.vbox.addLayout(lb_sl_row)

        tab_lb_lay.addWidget(self.lb_card)
        tab_lb_lay.addStretch()
        self._lightbar_tab_idx = self.lighting_tabs.addTab(self.tab_lightbar, "Chassis Lightbar")

        # Shared status confirmation bar below lighting_tabs so Tabs 0, 1, and 2 all see it
        status_row = QHBoxLayout()
        status_row.addStretch()
        self.lbl_apply_status = QLabel("")
        self.lbl_apply_status.setStyleSheet(f"color: {_COLOR_GREEN}; font-weight: 600; font-size: 8.75pt;")
        status_row.addWidget(self.lbl_apply_status)
        self._root_layout.addLayout(status_row)

        self._rebuild_effect_tiles(("static", "breathing", "neon", "wave", "shifting", "zoom", "meteor", "twinkling", "off"))
        self._refresh_swatches()
        self._refresh_perkey_paint_swatch()
        self._refresh_lb_swatch()
        self._reload_presets()
        self._sync_rgb_ui_state()

    def apply_density(self, density: str) -> None:
        dt = _density_tokens(density)
        self._root_layout.setContentsMargins(dt["page_mx"], max(10, dt["page_my"] - 4), dt["page_mx"], max(10, dt["page_my"] - 4))
        self._root_layout.setSpacing(max(6, dt["page_gap"] - 4))
        for card in (self.kbd_led_card, self.no_lighting_card, self.preview_card, self.rgb_card, self.perkey_card, self.lb_card):
            card.apply_density(density)

    def _on_led_slider_changed(self, v: int) -> None:
        mx = self.sld_led_bright.maximum()
        self.lbl_led_bright.setText(f"{v}/{mx}")

    def _on_lb_slider_changed(self) -> None:
        br = self.sld_lb_bright.value()
        self.lbl_lb_bright.setText("Off" if br == 0 else f"{br}%")
        self.lbl_lb_speed.setText(str(self.sld_lb_speed.value()))
        self._refresh_lb_preview()

    def _speed_label(self, v: int) -> str:
        if v <= 2:
            return f"Slow ({v})"
        if v <= 6:
            return f"Medium ({v})"
        return f"Fast ({v})"

    def _rebuild_effect_tiles(self, eff_list: Tuple[str, ...]) -> None:
        cur_eff = self.cmb_mode.currentData() or "static"
        # Put "static" first and "off" last for intuitive scanning
        ordered = [e for e in eff_list if e not in ("static", "off")]
        final_order: List[str] = []
        if "static" in eff_list:
            final_order.append("static")
        final_order.extend(ordered)
        if "off" in eff_list:
            final_order.append("off")

        if tuple(self._effect_tiles.keys()) == tuple(final_order):
            for eid, tile in self._effect_tiles.items():
                tile.set_accent(self._accent)
                tile.setChecked(eid == cur_eff)
            return

        for btn in self._effect_tiles.values():
            self._effect_group.removeButton(btn)
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()
        self._effect_tiles.clear()
        while self.effect_grid.count():
            self.effect_grid.takeAt(0)

        cols = 3
        for idx, eff_id in enumerate(final_order):
            meta = EFFECT_METADATA.get(eff_id, {})
            title = str(meta.get("title", eff_id.replace("_", " ").title()))
            subtitle = str(meta.get("subtitle", "Lighting mode"))
            tile = EffectTileButton(eff_id, title, subtitle)
            tile.set_accent(self._accent)
            tile.setChecked(eff_id == cur_eff)
            tile.clicked.connect(lambda _c=False, eid=eff_id: self._select_effect(eid))
            self._effect_group.addButton(tile)
            self._effect_tiles[eff_id] = tile
            self.effect_grid.addWidget(tile, idx // cols, idx % cols)

    def _select_effect(self, effect_id: str) -> None:
        self._user_dirty = True
        idx = self.cmb_mode.findData(effect_id)
        if idx >= 0:
            self.cmb_mode.setCurrentIndex(idx)
        for eid, tile in self._effect_tiles.items():
            tile.setChecked(eid == effect_id)
        self._sync_rgb_ui_state()
        self._maybe_auto_apply()

    def _set_zone_edit_mode(self, by_zone: bool) -> None:
        self._user_dirty = True
        self._zone_mode_custom = by_zone
        self.chk_sync.blockSignals(True)
        self.chk_sync.setChecked(not by_zone)
        self.chk_sync.blockSignals(False)
        self.btn_mode_whole.setChecked(not by_zone)
        self.btn_mode_byzone.setChecked(by_zone)
        self.btn_zone_all_same.setVisible(by_zone)
        if not by_zone:
            # Make all 4 zones match the currently selected zone immediately in preview
            c = self.zone_colors[self._selected_zone]
            self.zone_colors = [c] * 4
        self._refresh_swatches()
        self._sync_rgb_ui_state()
        self._maybe_auto_apply()

    def _copy_selected_zone_to_all(self) -> None:
        self._user_dirty = True
        c = self.zone_colors[self._selected_zone]
        self.zone_colors = [c] * 4
        self._refresh_swatches()
        self._refresh_preview()
        self._maybe_auto_apply()

    def _on_preview_zone_clicked(self, zone_idx: int) -> None:
        if (self.cmb_mode.currentData() or "static") != "static":
            return
        self._selected_zone = zone_idx
        if not self._zone_mode_custom:
            self._set_zone_edit_mode(True)
            return
        self._refresh_swatches()
        self._refresh_preview()

    def _on_zone_pill_clicked(self, idx: int) -> None:
        self._selected_zone = idx
        if self._zone_mode_custom and (self.cmb_mode.currentData() or "static") == "static":
            self._refresh_swatches()
            self._refresh_preview()
            return
        self._pick_active_color()

    def _active_target_color(self) -> RGBTuple:
        mode = self.cmb_mode.currentData() or "static"
        if self._snap and self._snap.perkey_rgb:
            return self.perkey_paint_color
        if mode == "static":
            return self.zone_colors[self._selected_zone]
        return self._effect_color

    def _set_active_target_color(self, rgb: RGBTuple) -> None:
        self._user_dirty = True
        rgb = _clamp_rgb(rgb)
        mode = self.cmb_mode.currentData() or "static"
        self.perkey_paint_color = rgb
        if mode == "static":
            if self._zone_mode_custom and self._snap and self._snap.keyboard_mode in ("4zone", "3zone"):
                self.zone_colors[self._selected_zone] = rgb
            else:
                self.zone_colors = [rgb] * 4
            self._effect_color = rgb
        else:
            # Dynamic effect: do NOT wipe custom 4-zone Static colors!
            self._effect_color = rgb
        self._refresh_swatches()
        self._refresh_perkey_paint_swatch()
        self._refresh_preview()
        self._maybe_auto_apply()

    def _on_brightness_changed(self, v: int) -> None:
        self._user_dirty = True
        self.lbl_bright.setText("Off" if v == 0 else f"{v}%")
        self._refresh_preview()
        self._maybe_auto_apply()

    def _on_speed_changed(self, v: int) -> None:
        self._user_dirty = True
        self.lbl_speed.setText(self._speed_label(v))
        self._refresh_preview()
        self._maybe_auto_apply()

    def _set_direction(self, d: str) -> None:
        self._user_dirty = True
        idx = self.cmb_dir.findData(d)
        if idx >= 0:
            self.cmb_dir.setCurrentIndex(idx)
        self._dir_group.setExclusive(False)
        self.btn_dir_rtl.setChecked(d == "rtl")
        self.btn_dir_ltr.setChecked(d == "ltr")
        self._dir_group.setExclusive(True)
        self._refresh_preview()
        self._maybe_auto_apply()

    def _maybe_auto_apply(self) -> None:
        if self.chk_auto_apply.isChecked() and self._snap and self._snap.writable:
            self._auto_apply_timer.start()

    def _refresh_preview(self) -> None:
        mode = self.cmb_mode.currentData() or "static"
        z_count = self._snap.zone_count if (self._snap and self._snap.zone_count in (3, 4)) else 4
        is_zoned_static = (
            mode == "static"
            and (self._snap is None or self._snap.keyboard_mode in ("4zone", "3zone"))
        )
        self.kbd_preview.set_accent(self._accent)
        self.kbd_preview.set_state(
            zone_count=z_count,
            zone_colors=self.zone_colors,
            effect_mode=mode,
            effect_color=self._effect_color,
            brightness=self.sld_bright.value(),
            speed=self.sld_speed.value(),
            direction=self.cmb_dir.currentData() or "rtl",
            selected_zone=self._selected_zone if (is_zoned_static and self._zone_mode_custom) else None,
            zone_interactive=is_zoned_static,
        )

    def _refresh_lb_preview(self) -> None:
        lb_mode = self.cmb_lb_mode.currentData() or "static"
        is_static = lb_mode == "static"
        self.chk_lb_zones.setEnabled(is_static)
        if not is_static and self.chk_lb_zones.isChecked():
            self.chk_lb_zones.blockSignals(True)
            self.chk_lb_zones.setChecked(False)
            self.chk_lb_zones.blockSignals(False)
        split = is_static and self.chk_lb_zones.isChecked()
        left = self.lightbar_zones[0] if split else self.lightbar_color
        right = self.lightbar_zones[1] if split else self.lightbar_color
        self.btn_lb_z1.setVisible(split)
        self.btn_lb_z2.setVisible(split)
        self.btn_lb_color.setVisible(not split)
        self.lb_preview.set_state(
            mode=lb_mode,
            left=left,
            right=right,
            brightness=self.sld_lb_bright.value(),
            speed=self.sld_lb_speed.value(),
            direction=self.cmb_lb_dir.currentData() or "rtl",
        )

    def _refresh_swatches(self) -> None:
        active = self._active_target_color()
        mode = self.cmb_mode.currentData() or "static"
        is_by_zone = mode == "static" and self._zone_mode_custom
        border_base = _get_surface()["border_strong"]
        sig = (active, mode, is_by_zone, self._selected_zone, tuple(self.zone_colors), border_base)
        if sig == getattr(self, "_last_swatch_sig", None):
            return
        self._last_swatch_sig = sig

        for idx, btn in enumerate(self.zone_btns):
            r, g, b = self.zone_colors[idx]
            fg = _contrast_fg(QColor(r, g, b))
            is_sel = is_by_zone and idx == self._selected_zone
            border = "2px solid #FFFFFF" if is_sel else f"1px solid {border_base}"
            prefix = "▸ " if is_sel else ""
            btn.setText(f"{prefix}Zone {idx + 1}  #{r:02X}{g:02X}{b:02X}")
            btn.setStyleSheet(
                f"background-color: rgb({r},{g},{b}); color: {fg}; border: {border}; "
                "border-radius: 12px; font-weight: 700; font-size: 8pt; padding: 5px 10px;"
            )

        for dot in self._swatch_dots:
            dot.set_selected(dot.rgb == active)

        r, g, b = active
        fg = _contrast_fg(QColor(r, g, b))
        self.btn_custom_color.setText(f"Custom  #{r:02X}{g:02X}{b:02X}")
        self.btn_custom_color.setStyleSheet(
            f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid {border_base}; "
            "border-radius: 12px; font-weight: 700; font-size: 8pt; padding: 4px 14px;"
        )

    def _refresh_perkey_paint_swatch(self) -> None:
        r, g, b = self.perkey_paint_color
        fg = _contrast_fg(QColor(r, g, b))
        self.btn_pk_color.setStyleSheet(
            f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid {_get_surface()['border_strong']};"
        )

    def _refresh_lb_swatch(self) -> None:
        border_col = _get_surface()["border_strong"]
        for btn, (r, g, b) in (
            (self.btn_lb_color, self.lightbar_color),
            (self.btn_lb_z1, self.lightbar_zones[0]),
            (self.btn_lb_z2, self.lightbar_zones[1]),
        ):
            fg = _contrast_fg(QColor(r, g, b))
            btn.setStyleSheet(f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid {border_col};")
        self._refresh_lb_preview()

    def _sync_rgb_ui_state(self) -> None:
        mode = self.cmb_mode.currentData() or "static"
        meta = EFFECT_METADATA.get(mode, {})
        uses_color = bool(meta.get("uses_color", True))
        uses_zones = bool(meta.get("uses_zones", False))
        uses_speed = bool(meta.get("uses_speed", False))
        uses_dir = bool(meta.get("uses_direction", False))
        is_off = mode == "off"
        is_zoned_hw = (self._snap is None) or (self._snap.keyboard_mode in ("4zone", "3zone"))

        for eid, tile in self._effect_tiles.items():
            tile.setChecked(eid == mode)

        # Zone switch above preview only relevant on Static + Zoned keyboards
        self.zone_mode_bar.setVisible(uses_zones and is_zoned_hw)
        self.btn_zone_all_same.setVisible(uses_zones and is_zoned_hw and self._zone_mode_custom)
        if is_off:
            self.lbl_preview_hint.setText("Backlight off")
        elif uses_zones and is_zoned_hw and self._zone_mode_custom:
            self.lbl_preview_hint.setText(f"Editing Zone {self._selected_zone + 1} — click any zone on the keyboard to switch")
        elif uses_zones and is_zoned_hw:
            self.lbl_preview_hint.setText("Whole keyboard uses one color — switch to By Zone to customize individually")
        elif not uses_color:
            self.lbl_preview_hint.setText("Automatic rainbow spectrum")
        else:
            self.lbl_preview_hint.setText("Live animation preview")

        # Color section
        if is_off:
            self.color_controls_wrap.hide()
            self.lbl_color_note.setText("Keyboard backlight will turn off when applied.")
            self.lbl_color_note.show()
            self.lbl_color_context.setText("")
        elif not uses_color:
            self.color_controls_wrap.hide()
            self.lbl_color_note.setText(
                f"{meta.get('title', mode.title())} uses a built-in rainbow spectrum — just adjust brightness and speed below."
            )
            self.lbl_color_note.show()
            self.lbl_color_context.setText("")
        else:
            self.lbl_color_note.hide()
            self.color_controls_wrap.show()
            show_zone_pills = uses_zones and is_zoned_hw and self._zone_mode_custom
            self.zones_widget.setVisible(show_zone_pills)
            if show_zone_pills:
                self.lbl_color_context.setText(f"Editing Zone {self._selected_zone + 1}")
            elif uses_zones and is_zoned_hw:
                self.lbl_color_context.setText("Applies to all zones")
            else:
                self.lbl_color_context.setText(f"Color for {meta.get('title', mode.title())}")

        # Speed & Direction rows shown only when effect uses them
        self.lbl_speed_title.setVisible(uses_speed)
        self.sld_speed.setVisible(uses_speed)
        self.lbl_speed.setVisible(uses_speed)
        self.sld_speed.setEnabled(uses_speed)
        self.dir_wrap.setVisible(uses_dir)
        self.cmb_dir.setEnabled(uses_dir)
        self.sld_bright.setEnabled(not is_off)
        self.lbl_bright.setEnabled(not is_off)

        # Keep dir buttons synced (clear both when direction=="none")
        cur_dir = self.cmb_dir.currentData() or "rtl"
        self._dir_group.setExclusive(False)
        self.btn_dir_rtl.setChecked(cur_dir == "rtl")
        self.btn_dir_ltr.setChecked(cur_dir == "ltr")
        self._dir_group.setExclusive(True)

        self._refresh_swatches()
        self._refresh_preview()

    def _apply_quick_swatch(self, rgb: RGBTuple) -> None:
        self._set_active_target_color(rgb)

    def _apply_builtin_look(self, preset: Dict[str, Any]) -> None:
        self._user_dirty = True
        zones = [_clamp_rgb(z) for z in preset["zones"]]
        all_same = len(set(zones)) == 1
        self.zone_colors = zones
        self._effect_color = zones[0]
        self.perkey_paint_color = zones[0]
        self._refresh_perkey_paint_swatch()
        self._zone_mode_custom = not all_same
        self.btn_mode_whole.setChecked(all_same)
        self.btn_mode_byzone.setChecked(not all_same)
        self.chk_sync.blockSignals(True)
        self.chk_sync.setChecked(all_same)
        self.chk_sync.blockSignals(False)
        self.sld_bright.setValue(int(preset.get("brightness", 100)))
        self._select_effect(str(preset.get("mode", "static")))
        self._maybe_auto_apply()

    def _pick_active_color(self) -> None:
        r, g, b = self._active_target_color()
        mode = self.cmb_mode.currentData() or "static"
        if mode == "static" and self._zone_mode_custom:
            title = f"Select Zone {self._selected_zone + 1} Color"
        else:
            title = "Select Keyboard Color"
        c = QColorDialog.getColor(QColor(r, g, b), self, title)
        if not c.isValid():
            return
        self._set_active_target_color((c.red(), c.green(), c.blue()))

    def _pick_color(self, idx: int) -> None:
        self._selected_zone = idx
        self._pick_active_color()

    def _pick_perkey_color(self) -> None:
        r, g, b = self.perkey_paint_color
        c = QColorDialog.getColor(QColor(r, g, b), self, "Select Per-Key Paint Color")
        if not c.isValid():
            return
        self.perkey_paint_color = (c.red(), c.green(), c.blue())
        self._refresh_perkey_paint_swatch()

    def _on_perkey_clicked(self, slot: int) -> None:
        self.perkey_widget.set_slot(slot, self.perkey_paint_color)

    def _pk_fill_all(self) -> None:
        self.perkey_widget.set_all(self.perkey_paint_color)

    def _pk_paint_group(self, group: str) -> None:
        self.perkey_widget.set_group(group, self.perkey_paint_color)

    def _pk_gradient(self) -> None:
        self.perkey_widget.apply_4zone_gradient(self.zone_colors)

    def _pk_clear_all(self) -> None:
        self.perkey_widget.set_all((0, 0, 0))
        # Consistent with Fill/WASD/Arrows/F-Row/Numpad/Gradient: only write immediately if Auto-Apply is ON
        if self.chk_auto_apply.isChecked() and self._snap and (self._snap.perkey_hid_writable or self._snap.daemon_connected):
            try:
                self.adapter.set_perkey_rgb(clear=True)
                self._flash_status("Per-key matrix cleared ✓")
            except Exception as exc:
                self._on_error(exc)

    def _apply_perkey_matrix(self) -> None:
        try:
            self.adapter.set_perkey_rgb(colors=self.perkey_widget.colors, brightness=self.sld_bright.value())
            self._flash_status("Per-key colors applied ✓")
        except Exception as exc:
            self._on_error(exc)

    def _pick_lb_color(self) -> None:
        r, g, b = self.lightbar_color
        c = QColorDialog.getColor(QColor(r, g, b), self, "Select Lightbar Color")
        if not c.isValid():
            return
        self.lightbar_color = (c.red(), c.green(), c.blue())
        self._refresh_lb_swatch()

    def _pick_lb_zone(self, idx: int) -> None:
        r, g, b = self.lightbar_zones[idx]
        c = QColorDialog.getColor(QColor(r, g, b), self, f"Select Lightbar Zone {idx + 1} Color")
        if not c.isValid():
            return
        self.lightbar_zones[idx] = (c.red(), c.green(), c.blue())
        self._refresh_lb_swatch()

    def _apply_kbd_led(self) -> None:
        try:
            max_b = max(1, self.sld_led_bright.maximum())
            pct = round((self.sld_led_bright.value() / max_b) * 100)
            self.adapter.set_kbd_backlight_brightness(max(0, min(100, pct)), self._leds_path)
            self._flash_status("Brightness updated ✓")
        except Exception as exc:
            self._on_error(exc)

    def _apply_kbd_led_pct(self, pct: int) -> None:
        max_b = max(1, self.sld_led_bright.maximum())
        self.sld_led_bright.setValue(round((pct / 100.0) * max_b))
        try:
            self.adapter.set_kbd_backlight_brightness(max(0, min(100, int(pct))), self._leds_path)
            self._flash_status("Brightness updated ✓")
        except Exception as exc:
            self._on_error(exc)

    def _flash_status(self, msg: str) -> None:
        self.lbl_apply_status.setText(msg)
        QTimer.singleShot(2000, lambda: self.lbl_apply_status.setText("") if self.lbl_apply_status.text() == msg else None)

    def _apply_rgb(self, show_feedback: bool = True) -> None:
        try:
            mode = self.cmb_mode.currentData() or "static"
            br = self.sld_bright.value()
            if mode == "static" and self._snap and self._snap.keyboard_mode in ("4zone", "3zone"):
                self.adapter.set_rgb_zones(self.zone_colors, brightness=br)
            elif mode == "static" and self._snap and self._snap.perkey_rgb:
                self.adapter.set_perkey_rgb(fill_rgb=self.perkey_paint_color, brightness=br)
            elif mode == "off" and self._snap and self._snap.perkey_rgb:
                self.adapter.set_perkey_rgb(clear=True)
            else:
                rgb_to_send = self.perkey_paint_color if (self._snap and self._snap.perkey_rgb) else self._effect_color
                self.adapter.set_rgb_effect(
                    mode,
                    speed=self.sld_speed.value(),
                    brightness=br,
                    direction=self.cmb_dir.currentData() or "rtl",
                    rgb=rgb_to_send,
                )
            if show_feedback:
                self._flash_status("Applied to keyboard ✓")
        except Exception as exc:
            self._on_error(exc)

    def _apply_lightbar(self) -> None:
        try:
            mode = self.cmb_lb_mode.currentData() or "static"
            zones = self.lightbar_zones if (mode == "static" and self.chk_lb_zones.isChecked()) else None
            self.adapter.set_lightbar(
                mode,
                rgb=self.lightbar_color,
                speed=self.sld_lb_speed.value(),
                brightness=self.sld_lb_bright.value(),
                direction=self.cmb_lb_dir.currentData(),
                zones=zones,
            )
            self._flash_status("Lightbar updated ✓")
        except Exception as exc:
            self._on_error(exc)

    def _reload_presets(self) -> None:
        cur = self.cmb_presets.currentData()
        self.cmb_presets.blockSignals(True)
        self.cmb_presets.clear()
        presets = self.adapter.load_presets()
        if not presets:
            self.cmb_presets.addItem("Saved presets...", "")
            self.cmb_presets.setEnabled(False)
            self.btn_delete_preset.setEnabled(False)
        else:
            self.cmb_presets.setEnabled(True)
            self.cmb_presets.addItem("Saved presets...", "")
            for name in sorted(presets):
                self.cmb_presets.addItem(name, name)
            idx = self.cmb_presets.findData(cur)
            if idx >= 0:
                self.cmb_presets.setCurrentIndex(idx)
            self.btn_delete_preset.setEnabled(bool(self.cmb_presets.currentData()))
        self.cmb_presets.blockSignals(False)

    def _save_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "Save Lighting Preset", "Preset name:")
        clean = name.strip() if ok else ""
        if not clean:
            return
        existing = self.adapter.load_presets()
        if clean in existing:
            reply = QMessageBox.question(
                self,
                "Overwrite Preset",
                f"A preset named '{clean}' already exists. Overwrite it?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
        data: Dict[str, Any] = {
            "mode": self.cmb_mode.currentData(),
            "direction": self.cmb_dir.currentData(),
            "brightness": self.sld_bright.value(),
            "speed": self.sld_speed.value(),
            "zones": [list(c) for c in self.zone_colors],
            "effect_color": list(self._effect_color),
        }
        if self._snap and self._snap.perkey_rgb:
            data["perkey_colors"] = [list(c) for c in self.perkey_widget.colors]
        try:
            self.adapter.save_preset(clean, data)
            self._reload_presets()
            self._flash_status(f"Saved '{clean}' ✓")
        except Exception as exc:
            self._on_error(exc)

    def _delete_preset(self) -> None:
        name = self.cmb_presets.currentData()
        if not name:
            return
        reply = QMessageBox.question(
            self,
            "Delete Preset",
            f"Delete saved preset '{name}'?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        try:
            self.adapter.delete_preset(str(name))
            self._reload_presets()
            self._flash_status(f"Deleted '{name}' ✓")
        except Exception as exc:
            self._on_error(exc)

    def _safe_rgb(self, val: Any) -> Optional[RGBTuple]:
        if isinstance(val, (list, tuple)) and len(val) == 3:
            try:
                return _clamp_rgb(val)
            except (TypeError, ValueError):
                return None
        return None

    def _load_preset(self) -> None:
        name = self.cmb_presets.currentData()
        self.btn_delete_preset.setEnabled(bool(name))
        if not name:
            return
        presets = self.adapter.load_presets()
        p = presets.get(name)
        if not isinstance(p, dict):
            return
        self._user_dirty = True
        # Suppress Auto-Apply timer while populating controls to prevent duplicate writes
        prev_timer = self._auto_apply_timer.isActive()
        self._auto_apply_timer.stop()

        mode = str(p.get("mode", "static"))
        idx = self.cmb_mode.findData(mode)
        if idx >= 0:
            self.cmb_mode.blockSignals(True)
            self.cmb_mode.setCurrentIndex(idx)
            self.cmb_mode.blockSignals(False)
        d_idx = self.cmb_dir.findData(str(p.get("direction", "rtl")))
        if d_idx >= 0:
            self.cmb_dir.blockSignals(True)
            self.cmb_dir.setCurrentIndex(d_idx)
            self.cmb_dir.blockSignals(False)

        try:
            br = max(0, min(100, int(p.get("brightness", 100))))
        except (TypeError, ValueError):
            br = 100
        try:
            sp = max(0, min(9, int(p.get("speed", 5))))
        except (TypeError, ValueError):
            sp = 5

        self.sld_bright.blockSignals(True)
        self.sld_bright.setValue(br)
        self.sld_bright.blockSignals(False)
        self.lbl_bright.setText("Off" if br == 0 else f"{br}%")

        self.sld_speed.blockSignals(True)
        self.sld_speed.setValue(sp)
        self.sld_speed.blockSignals(False)
        self.lbl_speed.setText(self._speed_label(sp))

        ec = self._safe_rgb(p.get("effect_color"))
        if ec is not None:
            self._effect_color = ec

        raw_zones = p.get("zones")
        if isinstance(raw_zones, list) and len(raw_zones) == 4:
            parsed_zones = [self._safe_rgb(z) for z in raw_zones]
            if all(z is not None for z in parsed_zones):
                self.zone_colors = [z for z in parsed_zones if z is not None]
                all_same = len(set(self.zone_colors)) == 1
                self._zone_mode_custom = not all_same
                self.btn_mode_whole.setChecked(all_same)
                self.btn_mode_byzone.setChecked(not all_same)
                self.chk_sync.blockSignals(True)
                self.chk_sync.setChecked(all_same)
                self.chk_sync.blockSignals(False)

        self._sync_rgb_ui_state()
        if prev_timer:
            self._auto_apply_timer.stop()

        pk = p.get("perkey_colors")
        if isinstance(pk, list) and len(pk) == 126 and self._snap and self._snap.perkey_rgb:
            parsed_pk = [self._safe_rgb(c) for c in pk]
            if all(c is not None for c in parsed_pk):
                self.perkey_widget.colors = [c for c in parsed_pk if c is not None]
                self.perkey_widget.refresh_colors()
                if self._snap.perkey_hid_writable or self._snap.daemon_connected:
                    self._apply_perkey_matrix()
                return
        if self._snap and self._snap.writable:
            self._apply_rgb(show_feedback=True)
        else:
            self._flash_status(f"Loaded '{name}' (read-only preview)")

    def _sync_from_live_hw(self, snap: GuiSnapshot) -> None:
        """Seed initial UI controls from the laptop's real current RGB state once on startup."""
        if self._hw_synced or self._user_dirty:
            return
        if not (snap.current_rgb_mode or snap.current_rgb_zones):
            return
        self._hw_synced = True
        if snap.current_rgb_zones and len(snap.current_rgb_zones) == 4:
            self.zone_colors = [_clamp_rgb(z) for z in snap.current_rgb_zones]
            all_same = len(set(self.zone_colors)) == 1
            self._zone_mode_custom = not all_same
            self.btn_mode_whole.setChecked(all_same)
            self.btn_mode_byzone.setChecked(not all_same)
            self.chk_sync.blockSignals(True)
            self.chk_sync.setChecked(all_same)
            self.chk_sync.blockSignals(False)
            self._effect_color = self.zone_colors[0]
        cur_mode = snap.current_rgb_mode or "static"
        uses_col = bool(EFFECT_METADATA.get(cur_mode, {}).get("uses_color", True))
        if snap.current_rgb_color and cur_mode != "static" and cur_mode != "off" and uses_col:
            rgb_c = _clamp_rgb(snap.current_rgb_color)
            if rgb_c != (0, 0, 0):
                self._effect_color = rgb_c
        if snap.current_rgb_mode:
            idx = self.cmb_mode.findData(snap.current_rgb_mode)
            if idx >= 0:
                self.cmb_mode.blockSignals(True)
                self.cmb_mode.setCurrentIndex(idx)
                self.cmb_mode.blockSignals(False)
        if snap.current_rgb_brightness is not None:
            self.sld_bright.blockSignals(True)
            self.sld_bright.setValue(int(snap.current_rgb_brightness))
            self.sld_bright.blockSignals(False)
            self.lbl_bright.setText("Off" if snap.current_rgb_brightness == 0 else f"{snap.current_rgb_brightness}%")
        if snap.current_rgb_speed is not None:
            self.sld_speed.blockSignals(True)
            self.sld_speed.setValue(int(snap.current_rgb_speed))
            self.sld_speed.blockSignals(False)
            self.lbl_speed.setText(self._speed_label(int(snap.current_rgb_speed)))
        if snap.current_rgb_direction:
            d_idx = self.cmb_dir.findData(snap.current_rgb_direction)
            if d_idx >= 0:
                self.cmb_dir.blockSignals(True)
                self.cmb_dir.setCurrentIndex(d_idx)
                self.cmb_dir.blockSignals(False)
        self._sync_rgb_ui_state()

    def set_accent(self, hex_color: str) -> None:
        self._accent = hex_color
        self.chk_auto_apply.set_accent(hex_color)
        self.kbd_preview.set_accent(hex_color)
        for card in (self.kbd_led_card, self.no_lighting_card, self.preview_card, self.rgb_card, self.perkey_card, self.lb_card):
            card.set_accent(hex_color)
        for tile in self._effect_tiles.values():
            tile.set_accent(hex_color)
        surf = _get_surface()
        self.lbl_color_note.setStyleSheet(
            f"background-color: {surf['tile']}; border: 1px solid {surf['border']}; border-radius: 6px; "
            f"padding: 9px 12px; color: {_TEXT_MUTED}; font-size: 8.75pt;"
        )
        self._lighting_divider.setStyleSheet(f"background-color: {surf['border']};")
        self._refresh_swatches()
        self._refresh_perkey_paint_swatch()
        self._refresh_lb_swatch()

    def update_state(self, snap: GuiSnapshot) -> None:
        self._snap = snap
        self._leds_path = snap.leds_path

        kbd_mode_txt = KEYBOARD_MODE_LABELS.get(snap.keyboard_mode, snap.keyboard_mode)
        badge_parts = [kbd_mode_txt.upper()]
        if snap.has_lightbar:
            badge_parts.append("LIGHTBAR")
        if snap.has_magkey:
            badge_parts.append("MAGKEY")
        self.lbl_hw_badge.setText("  •  ".join(badge_parts))
        self.lbl_devices.setText(kbd_mode_txt)

        show_rgb_card = snap.keyboard_mode in ("per_key", "4zone", "3zone") or snap.has_kbd_rgb
        show_mono_led = (not show_rgb_card) and bool(snap.leds_path and snap.kbd_backlight_brightness is not None)
        no_lighting = (not show_rgb_card) and (not show_mono_led) and (not snap.perkey_rgb) and (not snap.has_lightbar)
        self.no_lighting_card.setVisible(no_lighting)

        if no_lighting:
            self.lbl_lighting_sub.setText("No configurable lighting hardware was detected on this laptop.")
        elif snap.keyboard_mode in ("mono", "none") and not snap.has_kbd_rgb:
            self.lbl_lighting_sub.setText("Adjust your keyboard backlight brightness.")
        else:
            self.lbl_lighting_sub.setText("Pick an effect, choose your colors, and see it live before applying.")

        # Populate effects dynamically from detected controller capabilities
        eff_list = tuple(snap.supported_effects or (["off", *RGB_MODES.keys()] if snap.has_kbd_rgb else []))
        if eff_list and eff_list != self._rendered_effects_sig:
            cur_eff = self.cmb_mode.currentData()
            self.cmb_mode.blockSignals(True)
            self.cmb_mode.clear()
            for eff in eff_list:
                self.cmb_mode.addItem(eff.replace("_", " ").title(), eff)
            idx = self.cmb_mode.findData(cur_eff)
            if idx >= 0:
                self.cmb_mode.setCurrentIndex(idx)
            self.cmb_mode.blockSignals(False)
            self._rendered_effects_sig = eff_list
            self._rebuild_effect_tiles(eff_list)
            self._sync_rgb_ui_state()

        # Sync real current hardware RGB state once on initial load
        self._sync_from_live_hw(snap)

        show_rgb_card = snap.keyboard_mode in ("per_key", "4zone", "3zone") or snap.has_kbd_rgb
        is_zoned = snap.keyboard_mode in ("4zone", "3zone")
        if is_zoned and snap.zone_count > 0:
            self._selected_zone = min(self._selected_zone, snap.zone_count - 1)
        self.preview_card.setVisible(is_zoned and show_rgb_card)
        self.rgb_card.setVisible(show_rgb_card)
        if not is_zoned:
            self.zones_widget.setVisible(False)
            self.chk_sync.setVisible(False)
        else:
            cur_mode = self.cmb_mode.currentData() or "static"
            ui_sig = (cur_mode, self._zone_mode_custom, self._selected_zone, snap.keyboard_mode, _get_surface().get("border_strong"))
            if ui_sig != getattr(self, "_last_rgb_ui_sig", None):
                self._last_rgb_ui_sig = ui_sig
                self._sync_rgb_ui_state()
        if is_zoned and len(self.zone_btns) == 4:
            self.zone_btns[3].setVisible(snap.zone_count != 3)
        self.btn_apply_rgb.setEnabled(snap.writable)

        # Hide mono-only duplicate brightness card on RGB laptops!
        if show_mono_led:
            max_b = max(1, snap.kbd_backlight_max or 100)
            self.sld_led_bright.blockSignals(True)
            self.sld_led_bright.setRange(0, max_b)
            self.sld_led_bright.setValue(snap.kbd_backlight_brightness or 0)
            self.sld_led_bright.blockSignals(False)
            self.lbl_led_bright.setText(f"{snap.kbd_backlight_brightness}/{max_b}")
            can_led = bool(snap.leds_writable or snap.daemon_connected)
            self.sld_led_bright.setEnabled(can_led)
            self.btn_apply_led.setEnabled(can_led)
            for qb in self._led_quick_btns:
                qb.setEnabled(can_led)
            self.kbd_led_card.show()
        else:
            self.kbd_led_card.hide()

        # Per-Key RGB Editor tab only when machine supports per-key RGB
        self.lighting_tabs.setTabVisible(self._perkey_tab_idx, snap.perkey_rgb)
        self.perkey_card.setVisible(snap.perkey_rgb)
        if snap.perkey_rgb:
            can_pk = bool(snap.perkey_hid_writable or snap.daemon_connected)
            if can_pk:
                self.lbl_perkey_status.setText("Click keys or use group buttons to paint, then click Apply Per-Key Matrix.")
            elif snap.perkey_hid_ready:
                self.lbl_perkey_status.setText(
                    "Sunrex (05AF) Per-Key interface detected, but not writable yet. Start predatorsensed or check udev rules."
                )
            else:
                self.lbl_perkey_status.setText(
                    "Model supports Per-Key RGB, but no Sunrex (05AF) /dev/hidraw* interface is accessible yet."
                )
            self.btn_apply_perkey.setEnabled(can_pk)

        # Lightbar tab only when machine has EC or USB lightbar
        lb_eff_list = tuple(snap.supported_lightbar_effects or (["off", *RGB_MODES.keys()] if snap.has_lightbar else []))
        if lb_eff_list and lb_eff_list != self._rendered_lb_effects_sig:
            cur_lb = self.cmb_lb_mode.currentData()
            self.cmb_lb_mode.blockSignals(True)
            self.cmb_lb_mode.clear()
            for eff in lb_eff_list:
                self.cmb_lb_mode.addItem(eff.replace("_", " ").title(), eff)
            idx = self.cmb_lb_mode.findData(cur_lb)
            if idx >= 0:
                self.cmb_lb_mode.setCurrentIndex(idx)
            self.cmb_lb_mode.blockSignals(False)
            self._rendered_lb_effects_sig = lb_eff_list
        self.lighting_tabs.setTabVisible(self._lightbar_tab_idx, snap.has_lightbar)
        self.lb_card.setVisible(snap.has_lightbar)
        self.btn_apply_lb.setEnabled(bool(snap.lightbar_writable or snap.writable))

        # Hide outer tab bar completely when only 1 tab is visible (cache to avoid re-polishing tree!)
        visible_tabs = sum(1 for i in range(self.lighting_tabs.count()) if self.lighting_tabs.isTabVisible(i))
        single_tab = visible_tabs <= 1
        if single_tab != getattr(self, "_last_single_tab", None):
            self._last_single_tab = single_tab
            self.lighting_tabs.tabBar().setVisible(not single_tab)
            if single_tab:
                self.lighting_tabs.setStyleSheet("QTabWidget::pane { border: none; background: transparent; padding: 0; }")
            else:
                self.lighting_tabs.setStyleSheet("")

        self._refresh_preview()

class SystemSettingsPage(QWidget):
    """System Settings page dynamically driven by machine-detected utilities & GPU MUX."""

    def __init__(
        self,
        on_toggle: Callable[[str, bool], None],
        on_gpu_mode: Callable[[int], None],
        on_setting_value: Optional[Callable[[str, Any], None]] = None,
        on_appearance_changed: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._on_toggle = on_toggle
        self._on_gpu_mode = on_gpu_mode
        self._on_setting_value = on_setting_value
        self._on_appearance_changed = on_appearance_changed
        self._checkboxes: Dict[str, AnimatedToggle] = {}
        self._toggle_rows: Dict[str, QFrame] = {}
        self._enum_combos: Dict[str, QComboBox] = {}
        self._enum_apply_btns: Dict[str, QPushButton] = {}
        self._enum_rows: Dict[str, QFrame] = {}
        self._enum_dirty: Dict[str, bool] = {}
        self._gpu_mode_dirty: bool = False
        self._accent = SERIES_ACCENTS["predator"]["accent"]

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(22, 18, 22, 18)
        self._root_layout.setSpacing(14)

        hdr_row = QHBoxLayout()
        hdr = QVBoxLayout()
        hdr.setSpacing(2)
        title = QLabel("System Settings")
        title.setObjectName("PageTitle")
        self.lbl_settings_sub = QLabel("Automatically showing utilities supported by this laptop.")
        self.lbl_settings_sub.setObjectName("MutedText")
        self.lbl_settings_sub.setWordWrap(True)
        hdr.addWidget(title)
        hdr.addWidget(self.lbl_settings_sub)
        hdr_row.addLayout(hdr, 1)
        self._root_layout.addLayout(hdr_row)

        self.settings_tabs = QTabWidget()
        _wire_tab_fade(self.settings_tabs)
        self._root_layout.addWidget(self.settings_tabs, 1)

        # Tab 0: Hardware & GPU
        self.tab_hw_settings = QWidget()
        hw_lay = QVBoxLayout(self.tab_hw_settings)
        hw_lay.setContentsMargins(6, 10, 6, 6)
        hw_lay.setSpacing(14)

        self.toggles_card = SectionCard("Laptop Features & Controls", card_id="toggles")
        self.toggles_layout = QVBoxLayout()
        self.toggles_layout.setSpacing(8)
        for key, label, desc in TOGGLE_LABELS:
            row = QFrame()
            row.setObjectName("MetricTile")
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(14, 11, 14, 11)
            txt = QVBoxLayout()
            txt.setSpacing(3)
            l_title = QLabel(label)
            l_title.setStyleSheet("font-weight: 600;")
            l_title.setMinimumHeight(20)
            l_desc = QLabel(desc)
            l_desc.setObjectName("MutedText")
            l_desc.setWordWrap(True)
            txt.addWidget(l_title)
            txt.addWidget(l_desc)
            r_lay.addLayout(txt, 1)

            if key == "boot_sound_logo":
                cmb = QComboBox()
                cmb.addItem("Off", 0)
                cmb.addItem("Boot Sound + Logo", 1)
                cmb.addItem("Mode 2", 2)
                cmb.addItem("Mode 3", 3)
                cmb.activated.connect(lambda _idx, k=key: self._enum_dirty.__setitem__(k, True))
                btn = QPushButton("Apply")
                btn.clicked.connect(lambda _c=False, k=key, c=cmb: self._emit_enum(k, c))
                r_lay.addWidget(cmb)
                r_lay.addWidget(btn)
                self._enum_combos[key] = cmb
                self._enum_apply_btns[key] = btn
                self._enum_rows[key] = row
                self._enum_dirty[key] = False
            else:
                chk = AnimatedToggle()
                chk.toggled.connect(lambda checked, k=key: self._on_toggle(k, checked))
                r_lay.addWidget(chk)
                self._checkboxes[key] = chk
                self._toggle_rows[key] = row

            row.hide()
            self.toggles_layout.addWidget(row)

        self.lbl_no_toggles = QLabel("No extra laptop hardware toggles are available on this model.")
        self.lbl_no_toggles.setObjectName("MutedText")
        self.lbl_no_toggles.setWordWrap(True)
        self.toggles_card.vbox.addLayout(self.toggles_layout)
        self.toggles_card.vbox.addWidget(self.lbl_no_toggles)
        hw_lay.addWidget(self.toggles_card)

        # GPU Mode card (dynamic)
        self.gpu_card = SectionCard("Graphics Mode (Switch GPU)", card_id="gpu")
        g_row = QHBoxLayout()
        self.cmb_gpu_mode = QComboBox()
        for val, lbl in GPU_MODE_CHOICES:
            self.cmb_gpu_mode.addItem(lbl, val)
        self.cmb_gpu_mode.activated.connect(lambda _idx: setattr(self, "_gpu_mode_dirty", True))
        self.btn_apply_gpu = QPushButton("Apply GPU Mode")
        self.btn_apply_gpu.setObjectName("PrimaryBtn")
        self.btn_apply_gpu.clicked.connect(self._emit_gpu_mode)
        g_row.addWidget(self.cmb_gpu_mode, 1)
        g_row.addWidget(self.btn_apply_gpu)
        self.gpu_card.vbox.addLayout(g_row)
        self.lbl_gpu_reboot_note = QLabel("Reboot required for graphics mode changes to take effect.")
        self.lbl_gpu_reboot_note.setObjectName("MutedText")
        self.lbl_gpu_reboot_note.setWordWrap(True)
        self.gpu_card.vbox.addWidget(self.lbl_gpu_reboot_note)
        self.gpu_card.hide()
        hw_lay.addWidget(self.gpu_card)
        hw_lay.addStretch()
        self.settings_tabs.addTab(self.tab_hw_settings, "Hardware && GPU")

        self._reorder_cards = {"toggles": self.toggles_card, "gpu": self.gpu_card}
        self.btn_customize_layout, self.btn_reset_layout = _wire_card_reorder(
            "settings", hw_lay, self._reorder_cards, ["toggles", "gpu"], hdr_row
        )
        self.settings_tabs.currentChanged.connect(self._sync_reorder_visibility)

        # Tab 1: Desktop & Hotkeys
        self.tab_desktop = QWidget()
        desk_lay = QVBoxLayout(self.tab_desktop)
        desk_lay.setContentsMargins(6, 10, 6, 6)
        desk_lay.setSpacing(14)

        self.hotkey_card = SectionCard("Desktop & Hotkey Integration")
        hk_row = QFrame()
        hk_row.setObjectName("MetricTile")
        hk_lay = QHBoxLayout(hk_row)
        hk_lay.setContentsMargins(14, 10, 14, 10)
        hk_txt = QVBoxLayout()
        hk_txt.setSpacing(2)
        hk_title = QLabel("Open PredatorSense with Predator Key")
        hk_title.setStyleSheet("font-weight: 600;")
        hk_desc = QLabel(
            "Launch or focus PredatorSense when the dedicated Predator key (XF86Launch3 / Prog3) is pressed."
        )
        hk_desc.setObjectName("MutedText")
        hk_desc.setWordWrap(True)
        hk_txt.addWidget(hk_title)
        hk_txt.addWidget(hk_desc)
        hk_lay.addLayout(hk_txt, 1)

        self.chk_predator_key = AnimatedToggle()
        self.chk_predator_key.setChecked(is_hotkey_launch_enabled())
        self.chk_predator_key.toggled.connect(self._on_predator_key_toggled)
        hk_lay.addWidget(self.chk_predator_key)
        self.hotkey_card.vbox.addWidget(hk_row)

        self.lbl_hotkey_status = QLabel(
            "Predator key listener enabled." if self.chk_predator_key.isChecked() else "Predator key listener disabled."
        )
        self.lbl_hotkey_status.setObjectName("MutedText")
        self.lbl_hotkey_status.setWordWrap(True)
        self.hotkey_card.vbox.addWidget(self.lbl_hotkey_status)

        # Minimize to System Tray on Close
        tray_row = QFrame()
        tray_row.setObjectName("MetricTile")
        tr_lay = QHBoxLayout(tray_row)
        tr_lay.setContentsMargins(14, 10, 14, 10)
        tr_txt = QVBoxLayout()
        tr_txt.setSpacing(2)
        tr_title = QLabel("Minimize to System Tray on Close")
        tr_title.setStyleSheet("font-weight: 600;")
        tr_desc = QLabel("Keep PredatorSense running in the background system tray when closing the window.")
        tr_desc.setObjectName("MutedText")
        tr_desc.setWordWrap(True)
        tr_txt.addWidget(tr_title)
        tr_txt.addWidget(tr_desc)
        tr_lay.addLayout(tr_txt, 1)

        self.chk_minimize_tray = AnimatedToggle()
        self.chk_minimize_tray.setChecked(bool(load_ui_prefs().get("minimize_to_tray", True)))
        self.chk_minimize_tray.toggled.connect(self._on_minimize_tray_toggled)
        tr_lay.addWidget(self.chk_minimize_tray)
        self.hotkey_card.vbox.addWidget(tray_row)

        # Start PredatorSense on Login
        auto_row = QFrame()
        auto_row.setObjectName("MetricTile")
        au_lay = QHBoxLayout(auto_row)
        au_lay.setContentsMargins(14, 10, 14, 10)
        au_txt = QVBoxLayout()
        au_txt.setSpacing(2)
        au_title = QLabel("Start PredatorSense on Login")
        au_title.setStyleSheet("font-weight: 600;")
        au_desc = QLabel("Launch PredatorSense minimized to the system tray automatically when you log in.")
        au_desc.setObjectName("MutedText")
        au_desc.setWordWrap(True)
        au_txt.addWidget(au_title)
        au_txt.addWidget(au_desc)
        au_lay.addLayout(au_txt, 1)

        self.chk_login_autostart = AnimatedToggle()
        self.chk_login_autostart.setChecked(is_login_autostart_enabled())
        self.chk_login_autostart.toggled.connect(self._on_login_autostart_toggled)
        au_lay.addWidget(self.chk_login_autostart)
        self.hotkey_card.vbox.addWidget(auto_row)

        self.lbl_autostart_status = QLabel(
            "Login autostart enabled." if self.chk_login_autostart.isChecked() else "Login autostart disabled."
        )
        self.lbl_autostart_status.setObjectName("MutedText")
        self.lbl_autostart_status.setWordWrap(True)
        self.hotkey_card.vbox.addWidget(self.lbl_autostart_status)

        desk_lay.addWidget(self.hotkey_card)
        desk_lay.addStretch()
        self.settings_tabs.addTab(self.tab_desktop, "Desktop && Hotkeys")

        # Tab 2: Appearance & Personalization (persisted in ~/.config/predatorsense/ui_prefs.json)
        self.tab_appearance = QWidget()
        app_lay = QVBoxLayout(self.tab_appearance)
        app_lay.setContentsMargins(6, 10, 6, 6)
        app_lay.setSpacing(14)

        self.appearance_card = SectionCard("Theme, Colors & Personalization")
        prefs = load_ui_prefs()

        # Accent Color Presets + Custom Picker
        acc_lbl = QLabel("Accent Color")
        acc_lbl.setStyleSheet("font-weight: 600;")
        self.appearance_card.vbox.addWidget(acc_lbl)

        acc_grid = QGridLayout()
        acc_grid.setSpacing(6)
        self._accent_btns: List[QPushButton] = []
        for idx, (pname, phex) in enumerate(ACCENT_PRESETS):
            pb = QPushButton(pname)
            pb.setCheckable(True)
            if phex:
                pb.setStyleSheet(f"border-left: 4px solid {phex}; padding: 5px 10px;")
            pb.clicked.connect(lambda _c=False, hx=phex: self._set_accent_pref(hx))
            self._accent_btns.append(pb)
            acc_grid.addWidget(pb, idx // 4, idx % 4)
        self.btn_custom_accent = QPushButton("Custom Color...")
        self.btn_custom_accent.setCheckable(True)
        self.btn_custom_accent.clicked.connect(self._pick_custom_accent)
        acc_grid.addWidget(self.btn_custom_accent, len(ACCENT_PRESETS) // 4, len(ACCENT_PRESETS) % 4)
        self.appearance_card.vbox.addLayout(acc_grid)

        # Surface Style & Density
        surf_row = QGridLayout()
        surf_row.setHorizontalSpacing(14)
        surf_row.setVerticalSpacing(10)
        surf_row.addWidget(QLabel("Surface Style"), 0, 0)
        self.cmb_surface_style = QComboBox()
        for skey, sinfo in SURFACE_STYLES.items():
            self.cmb_surface_style.addItem(sinfo["label"], skey)
        s_idx = self.cmb_surface_style.findData(prefs.get("surface_style", "true_black"))
        if s_idx >= 0:
            self.cmb_surface_style.setCurrentIndex(s_idx)
        self.cmb_surface_style.currentIndexChanged.connect(self._on_surface_changed)
        surf_row.addWidget(self.cmb_surface_style, 0, 1)

        surf_row.addWidget(QLabel("Layout Density"), 1, 0)
        self.cmb_density = QComboBox()
        self.cmb_density.addItem("Comfortable", "comfortable")
        self.cmb_density.addItem("Compact", "compact")
        d_idx = self.cmb_density.findData(prefs.get("density", "comfortable"))
        if d_idx >= 0:
            self.cmb_density.setCurrentIndex(d_idx)
        self.cmb_density.currentIndexChanged.connect(self._on_density_changed)
        surf_row.addWidget(self.cmb_density, 1, 1)
        surf_row.setColumnStretch(1, 1)
        self.appearance_card.vbox.addLayout(surf_row)

        # Animations toggle
        anim_row = QFrame()
        anim_row.setObjectName("MetricTile")
        an_lay = QHBoxLayout(anim_row)
        an_lay.setContentsMargins(14, 10, 14, 10)
        an_txt = QVBoxLayout()
        an_txt.setSpacing(2)
        an_t = QLabel("Smooth UI Animations")
        an_t.setStyleSheet("font-weight: 600;")
        an_d = QLabel("Enable smooth page fade-ins, radial gauge sweeps, and toggle transitions.")
        an_d.setObjectName("MutedText")
        an_d.setWordWrap(True)
        an_txt.addWidget(an_t)
        an_txt.addWidget(an_d)
        an_lay.addLayout(an_txt, 1)
        self.chk_ui_animations = AnimatedToggle()
        self.chk_ui_animations.setChecked(bool(prefs.get("animations_enabled", True)))
        self.chk_ui_animations.toggled.connect(self._on_animations_toggled)
        an_lay.addWidget(self.chk_ui_animations)
        self.appearance_card.vbox.addWidget(anim_row)

        reset_row = QHBoxLayout()
        reset_row.addStretch()
        self.btn_reset_appearance = QPushButton("Reset Appearance to Default")
        self.btn_reset_appearance.clicked.connect(self._reset_appearance)
        reset_row.addWidget(self.btn_reset_appearance)
        self.appearance_card.vbox.addLayout(reset_row)

        app_lay.addWidget(self.appearance_card)
        app_lay.addStretch()
        self.settings_tabs.addTab(self.tab_appearance, "Appearance")
        self._sync_appearance_controls()

    def _sync_reorder_visibility(self, tab_idx: int) -> None:
        is_first = tab_idx == 0
        self.btn_customize_layout.setVisible(is_first)
        self.btn_reset_layout.setVisible(is_first and self.btn_customize_layout.isChecked())

    def apply_density(self, density: str) -> None:
        dt = _density_tokens(density)
        self._root_layout.setContentsMargins(dt["page_mx"], dt["page_my"], dt["page_mx"], dt["page_my"])
        self._root_layout.setSpacing(dt["page_gap"])
        for card in (self.toggles_card, self.gpu_card, self.hotkey_card, self.appearance_card):
            card.apply_density(density)

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        for card in (self.toggles_card, self.gpu_card, self.hotkey_card, self.appearance_card):
            card.set_accent(accent)
        for chk in self._checkboxes.values():
            chk.set_accent(accent)
        self.chk_predator_key.set_accent(accent)
        self.chk_minimize_tray.set_accent(accent)
        self.chk_login_autostart.set_accent(accent)
        self.chk_ui_animations.set_accent(accent)

    def _sync_appearance_controls(self) -> None:
        prefs = load_ui_prefs()
        cur_acc = prefs.get("accent_color")
        matched_preset = False
        for idx, (_pname, phex) in enumerate(ACCENT_PRESETS):
            is_match = (phex == cur_acc)
            self._accent_btns[idx].setChecked(is_match)
            if is_match:
                matched_preset = True
        if cur_acc and not matched_preset and QColor(cur_acc).isValid():
            self.btn_custom_accent.setChecked(True)
            self.btn_custom_accent.setText(f"Custom ({cur_acc.upper()})")
            self.btn_custom_accent.setStyleSheet(f"border-left: 4px solid {cur_acc}; padding: 5px 10px;")
        else:
            self.btn_custom_accent.setChecked(False)
            self.btn_custom_accent.setText("Custom Color...")
            self.btn_custom_accent.setStyleSheet("")

    def _set_accent_pref(self, hex_col: Optional[str]) -> None:
        prefs = load_ui_prefs()
        prefs["accent_color"] = hex_col
        save_ui_prefs(prefs)
        self._sync_appearance_controls()
        if self._on_appearance_changed:
            self._on_appearance_changed()

    def _pick_custom_accent(self) -> None:
        prefs = load_ui_prefs()
        init = QColor(prefs.get("accent_color") or SERIES_ACCENTS["predator"]["accent"])
        c = QColorDialog.getColor(init, self, "Choose PredatorSense Accent Color")
        if c.isValid():
            self._set_accent_pref(c.name().upper())
        else:
            self._sync_appearance_controls()

    def _on_surface_changed(self) -> None:
        prefs = load_ui_prefs()
        prefs["surface_style"] = self.cmb_surface_style.currentData() or "true_black"
        save_ui_prefs(prefs)
        if self._on_appearance_changed:
            self._on_appearance_changed()

    def _on_density_changed(self) -> None:
        prefs = load_ui_prefs()
        prefs["density"] = self.cmb_density.currentData() or "comfortable"
        save_ui_prefs(prefs)
        if self._on_appearance_changed:
            self._on_appearance_changed()

    def _on_animations_toggled(self, checked: bool) -> None:
        prefs = load_ui_prefs()
        prefs["animations_enabled"] = bool(checked)
        save_ui_prefs(prefs)
        if self._on_appearance_changed:
            self._on_appearance_changed()

    def _reset_appearance(self) -> None:
        prefs = load_ui_prefs()
        defaults = default_ui_prefs()
        prefs["accent_color"] = defaults["accent_color"]
        prefs["surface_style"] = defaults["surface_style"]
        prefs["animations_enabled"] = defaults["animations_enabled"]
        prefs["density"] = defaults["density"]
        save_ui_prefs(prefs)
        self.cmb_surface_style.blockSignals(True)
        self.cmb_surface_style.setCurrentIndex(max(0, self.cmb_surface_style.findData("true_black")))
        self.cmb_surface_style.blockSignals(False)
        self.cmb_density.blockSignals(True)
        self.cmb_density.setCurrentIndex(max(0, self.cmb_density.findData("comfortable")))
        self.cmb_density.blockSignals(False)
        self.chk_ui_animations.blockSignals(True)
        self.chk_ui_animations.setChecked(True)
        self.chk_ui_animations.blockSignals(False)
        self._sync_appearance_controls()
        if self._on_appearance_changed:
            self._on_appearance_changed()

    def _on_predator_key_toggled(self, checked: bool) -> None:
        ok, msg = set_hotkey_launch_enabled(checked)
        self.lbl_hotkey_status.setText(msg)
        if not ok:
            self.chk_predator_key.blockSignals(True)
            self.chk_predator_key.setChecked(not checked)
            self.chk_predator_key.blockSignals(False)

    def _on_minimize_tray_toggled(self, checked: bool) -> None:
        prefs = load_ui_prefs()
        prefs["minimize_to_tray"] = bool(checked)
        save_ui_prefs(prefs)

    def _on_login_autostart_toggled(self, checked: bool) -> None:
        ok, msg = set_login_autostart_enabled(checked)
        self.lbl_autostart_status.setText(msg)
        if not ok:
            self.chk_login_autostart.blockSignals(True)
            self.chk_login_autostart.setChecked(not checked)
            self.chk_login_autostart.blockSignals(False)

    def _emit_enum(self, key: str, cmb: QComboBox) -> None:
        val = cmb.currentData()
        self._enum_dirty[key] = False
        if self._on_setting_value is not None:
            self._on_setting_value(key, val)
        else:
            self._on_toggle(key, bool(val))

    def _emit_gpu_mode(self) -> None:
        data = self.cmb_gpu_mode.currentData()
        if data is None:
            return
        self._gpu_mode_dirty = False
        self._on_gpu_mode(int(data))

    def update_state(self, snap: GuiSnapshot) -> None:
        any_visible = False
        for key, _, _ in TOGGLE_LABELS:
            u_meta = snap.utilities.get(key) or {}
            supported = bool(u_meta.get("supported")) if u_meta else bool(snap.supported_toggles.get(key, False))
            can_write = snap.writable or bool(u_meta.get("writable", False))
            if key in self._enum_rows:
                self._enum_rows[key].setVisible(supported)
                if supported:
                    any_visible = True
                    cmb = self._enum_combos[key]
                    opts = u_meta.get("options")
                    if isinstance(opts, list) and opts:
                        sig = [(int(o["value"]), str(o["label"])) for o in opts if isinstance(o, dict) and "value" in o]
                        cur_sig = [(int(cmb.itemData(i)), cmb.itemText(i)) for i in range(cmb.count())]
                        if sig != cur_sig:
                            prev_data = cmb.currentData()
                            cmb.blockSignals(True)
                            cmb.clear()
                            for v, l in sig:
                                cmb.addItem(l, v)
                            if self._enum_dirty.get(key) and prev_data is not None:
                                pidx = cmb.findData(prev_data)
                                if pidx >= 0:
                                    cmb.setCurrentIndex(pidx)
                            cmb.blockSignals(False)
                    raw_val = snap.setting_values.get(key, snap.toggle_states.get(key))
                    popup_open = cmb.view() is not None and cmb.view().isVisible()
                    if raw_val is not None and not self._enum_dirty.get(key) and not cmb.hasFocus() and not popup_open:
                        int_val = int(raw_val) if not isinstance(raw_val, bool) else (1 if raw_val else 0)
                        idx = cmb.findData(int_val)
                        if idx >= 0 and cmb.currentIndex() != idx:
                            cmb.blockSignals(True)
                            cmb.setCurrentIndex(idx)
                            cmb.blockSignals(False)
                    cmb.setEnabled(can_write)
                    self._enum_apply_btns[key].setEnabled(can_write)
            elif key in self._toggle_rows:
                self._toggle_rows[key].setVisible(supported)
                if supported:
                    any_visible = True
                    chk = self._checkboxes[key]
                    state = snap.toggle_states.get(key)
                    chk.blockSignals(True)
                    chk.setChecked(bool(state) if state is not None else False)
                    chk.setEnabled(can_write)
                    chk.blockSignals(False)

        has_any_setting = any_visible or snap.gpu_mode_supported
        self.lbl_no_toggles.setVisible(not any_visible and not snap.gpu_mode_supported)
        self.toggles_card.setVisible(any_visible or not snap.gpu_mode_supported)
        self.lbl_settings_sub.setText(
            f"Showing utilities detected on {snap.product_name}." if has_any_setting else "No optional machine utilities detected."
        )

        gpu_meta = snap.utilities.get("gpu_mode") or {}
        if snap.gpu_mode_supported:
            self.gpu_card.show()
            opts = gpu_meta.get("options")
            if isinstance(opts, list) and opts:
                sig = [(int(o["value"]), str(o["label"])) for o in opts if isinstance(o, dict) and "value" in o]
                cur_sig = [(int(self.cmb_gpu_mode.itemData(i)), self.cmb_gpu_mode.itemText(i)) for i in range(self.cmb_gpu_mode.count())]
                if sig != cur_sig:
                    prev_data = self.cmb_gpu_mode.currentData()
                    self.cmb_gpu_mode.blockSignals(True)
                    self.cmb_gpu_mode.clear()
                    for v, l in sig:
                        self.cmb_gpu_mode.addItem(l, v)
                    if self._gpu_mode_dirty and prev_data is not None:
                        pidx = self.cmb_gpu_mode.findData(prev_data)
                        if pidx >= 0:
                            self.cmb_gpu_mode.setCurrentIndex(pidx)
                    self.cmb_gpu_mode.blockSignals(False)
            gpu_popup_open = self.cmb_gpu_mode.view() is not None and self.cmb_gpu_mode.view().isVisible()
            if snap.gpu_mode is not None and not self._gpu_mode_dirty and not self.cmb_gpu_mode.hasFocus() and not gpu_popup_open:
                idx = self.cmb_gpu_mode.findData(snap.gpu_mode)
                if idx >= 0 and self.cmb_gpu_mode.currentIndex() != idx:
                    self.cmb_gpu_mode.blockSignals(True)
                    self.cmb_gpu_mode.setCurrentIndex(idx)
                    self.cmb_gpu_mode.blockSignals(False)
            can_gpu = snap.writable or bool(gpu_meta.get("writable", False))
            self.cmb_gpu_mode.setEnabled(can_gpu)
            self.btn_apply_gpu.setEnabled(can_gpu)
        else:
            self.gpu_card.hide()


class DiagnosticsPage(QWidget):
    """Diagnostics page with Identity/Serial hero card, health pills, permission badges, and export."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._last_report = ""
        self._serial_text = ""
        self._snid_text = ""
        self._rendered_ident_sig: Optional[Tuple[Tuple[str, str], ...]] = None
        self._rendered_perm_sig: Optional[str] = None
        self._rendered_diag_sig: Optional[Tuple[Tuple[str, str], ...]] = None
        self._accent = SERIES_ACCENTS["predator"]["accent"]

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(22, 18, 22, 18)
        self._root_layout.setSpacing(14)

        hdr = QHBoxLayout()
        hdr_txt = QVBoxLayout()
        hdr_txt.setSpacing(2)
        title = QLabel("Diagnostics")
        title.setObjectName("PageTitle")
        sub = QLabel("Laptop identity, service health, and exportable technical details.")
        sub.setObjectName("MutedText")
        sub.setWordWrap(True)
        hdr_txt.addWidget(title)
        hdr_txt.addWidget(sub)
        hdr.addLayout(hdr_txt, 1)

        self.btn_export = QPushButton("Export Report")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self._export_report)
        self.btn_copy = QPushButton("Copy Report")
        self.btn_copy.setObjectName("PrimaryBtn")
        self.btn_copy.setEnabled(False)
        self.btn_copy.clicked.connect(self._copy_report)
        hdr.addWidget(self.btn_export)
        hdr.addWidget(self.btn_copy)
        self._root_layout.addLayout(hdr)

        # Color-coded Health Indicators Strip
        self.health_row = QHBoxLayout()
        self.health_row.setSpacing(10)
        self._health_pills: Dict[str, Tuple[QFrame, QLabel, QLabel]] = {}
        for key, title_txt in (
            ("driver", "Hardware Driver"),
            ("transport", "Control Mode"),
            ("facer", "Driver Conflict"),
            ("smbios", "Lighting Profile"),
        ):
            pill = QFrame()
            pill.setObjectName("HealthPill")
            p_lay = QHBoxLayout(pill)
            p_lay.setContentsMargins(12, 8, 12, 8)
            p_lay.setSpacing(8)
            dot = QLabel("●")
            dot.setStyleSheet(f"font-size: 8pt; color: {_TEXT_DISABLED};")
            txt_col = QVBoxLayout()
            txt_col.setSpacing(1)
            k_lbl = QLabel(title_txt.upper())
            k_lbl.setStyleSheet(f"font-size: 7.5pt; font-weight: 700; letter-spacing: 0.4px; color: {_TEXT_MUTED};")
            v_lbl = QLabel("--")
            v_lbl.setStyleSheet("font-family: 'JetBrains Mono', monospace; font-size: 8.75pt; font-weight: 700;")
            txt_col.addWidget(k_lbl)
            txt_col.addWidget(v_lbl)
            p_lay.addWidget(dot)
            p_lay.addLayout(txt_col, 1)
            self.health_row.addWidget(pill, 1)
            self._health_pills[key] = (pill, dot, v_lbl)
        self._root_layout.addLayout(self.health_row)

        # Device Identity & Serial / SNID Hero Card
        self.identity_card = SectionCard("Laptop Identity & Serial Numbers", object_name="HeroCard")
        serial_row = QHBoxLayout()
        serial_row.setSpacing(12)

        # Serial Number Badge Box
        sn_box = QFrame()
        sn_box.setObjectName("SerialBadgeBox")
        sn_lay = QHBoxLayout(sn_box)
        sn_lay.setContentsMargins(14, 10, 12, 10)
        sn_txt = QVBoxLayout()
        sn_txt.setSpacing(2)
        sn_hdr = QLabel("LAPTOP SERIAL NUMBER")
        sn_hdr.setObjectName("SectionTitle")
        self.lbl_serial_val = QLabel("Unavailable")
        self.lbl_serial_val.setObjectName("SerialValue")
        self.lbl_serial_val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sn_txt.addWidget(sn_hdr)
        sn_txt.addWidget(self.lbl_serial_val)
        sn_lay.addLayout(sn_txt, 1)
        self.btn_copy_serial = QPushButton("Copy")
        self.btn_copy_serial.clicked.connect(lambda: _flash_copy_feedback(self.btn_copy_serial, self._serial_text, "Copy"))
        sn_lay.addWidget(self.btn_copy_serial)
        serial_row.addWidget(sn_box, 1)

        # SNID Badge Box
        snid_box = QFrame()
        snid_box.setObjectName("SerialBadgeBox")
        snid_lay = QHBoxLayout(snid_box)
        snid_lay.setContentsMargins(14, 10, 12, 10)
        snid_txt = QVBoxLayout()
        snid_txt.setSpacing(2)
        snid_hdr = QLabel("ACER SNID")
        snid_hdr.setObjectName("SectionTitle")
        self.lbl_snid_val = QLabel("Unavailable")
        self.lbl_snid_val.setObjectName("SerialValue")
        self.lbl_snid_val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        snid_txt.addWidget(snid_hdr)
        snid_txt.addWidget(self.lbl_snid_val)
        snid_lay.addLayout(snid_txt, 1)
        self.btn_copy_snid = QPushButton("Copy")
        self.btn_copy_snid.clicked.connect(lambda: _flash_copy_feedback(self.btn_copy_snid, self._snid_text, "Copy"))
        snid_lay.addWidget(self.btn_copy_snid)
        serial_row.addWidget(snid_box, 1)

        self.identity_card.vbox.addLayout(serial_row)

        self.ident_grid = QGridLayout()
        self.ident_grid.setHorizontalSpacing(24)
        self.ident_grid.setVerticalSpacing(6)
        self.identity_card.vbox.addLayout(self.ident_grid)

        self.lbl_serial_hint = QLabel(
            "Serial Number and SNID require the background service (predatorsensed) to read protected system info."
        )
        self.lbl_serial_hint.setObjectName("MutedText")
        self.lbl_serial_hint.setWordWrap(True)
        self.lbl_serial_hint.hide()
        self.identity_card.vbox.addWidget(self.lbl_serial_hint)
        self._root_layout.addWidget(self.identity_card)

        # Structured Sub-Tabs
        self.diag_tabs = QTabWidget()
        _wire_tab_fade(self.diag_tabs)
        self._root_layout.addWidget(self.diag_tabs, 1)

        # Tab 0: System & Interfaces
        self.tab_diag_sys = QWidget()
        sys_lay = QVBoxLayout(self.tab_diag_sys)
        sys_lay.setContentsMargins(6, 10, 6, 6)
        sys_lay.setSpacing(12)

        self.perm_card = SectionCard("Feature Permissions")
        self.perm_row = QHBoxLayout()
        self.perm_row.setSpacing(8)
        self.perm_card.vbox.addLayout(self.perm_row)
        sys_lay.addWidget(self.perm_card)

        self.diag_card = SectionCard("System & Lighting Summary")
        self.diag_grid = QGridLayout()
        self.diag_grid.setHorizontalSpacing(24)
        self.diag_grid.setVerticalSpacing(8)
        self.diag_card.vbox.addLayout(self.diag_grid)
        sys_lay.addWidget(self.diag_card)
        sys_lay.addStretch()
        self.diag_tabs.addTab(self.tab_diag_sys, "Overview && Permissions")

        # Tab 1: Technical Details / Raw Report
        self.tab_diag_raw = QWidget()
        raw_lay = QVBoxLayout(self.tab_diag_raw)
        raw_lay.setContentsMargins(6, 10, 6, 6)
        self.txt_raw_report = QPlainTextEdit()
        self.txt_raw_report.setReadOnly(True)
        self.txt_raw_report.setMinimumHeight(240)
        self.txt_raw_report.setStyleSheet(
            "font-family: 'JetBrains Mono', 'Fira Code', monospace; font-size: 8.75pt;"
        )
        raw_lay.addWidget(self.txt_raw_report)
        self.diag_tabs.addTab(self.tab_diag_raw, "Technical Details / Raw Report")

    def apply_density(self, density: str) -> None:
        dt = _density_tokens(density)
        self._root_layout.setContentsMargins(dt["page_mx"], dt["page_my"], dt["page_mx"], dt["page_my"])
        self._root_layout.setSpacing(dt["page_gap"])
        for card in (self.identity_card, self.perm_card, self.diag_card):
            card.apply_density(density)

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        for card in (self.identity_card, self.perm_card, self.diag_card):
            card.set_accent(accent)

    def _copy_report(self) -> None:
        if self._last_report:
            _flash_copy_feedback(self.btn_copy, self._last_report, "Copy Report")

    def _export_report(self) -> None:
        if not self._last_report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export PredatorSense Diagnostics",
            "predatorsense-diagnostics.txt",
            "Text Files (*.txt);;All Files (*)",
        )
        if path:
            try:
                Path(path).write_text(self._last_report + "\n", encoding="utf-8")
                _flash_copy_feedback(self.btn_export, path, "Export Report", copied_label="Exported ✓")
            except OSError as exc:
                QMessageBox.warning(
                    self,
                    "Export Failed",
                    f"Could not write diagnostics report to:\n{path}\n\nDetails: {exc}",
                )

    def _set_health(self, key: str, label: str, color: str) -> None:
        if key not in self._health_pills:
            return
        cache = getattr(self, "_health_state_cache", None)
        if cache is None:
            cache = {}
            self._health_state_cache = cache
        state = (label, color)
        if cache.get(key) == state:
            return
        cache[key] = state
        pill, dot, v_lbl = self._health_pills[key]
        dot.setStyleSheet(f"font-size: 8pt; color: {color};")
        v_lbl.setText(label)
        v_lbl.setStyleSheet(f"font-family: 'JetBrains Mono', monospace; font-size: 8.75pt; font-weight: 700; color: {color};")
        pill.setStyleSheet(f"QFrame#HealthPill {{ border: 1px solid {color}; }}")

    def update_state(self, snap: GuiSnapshot, accent: Optional[str] = None) -> None:
        eff_accent = accent or self._accent
        self.set_accent(eff_accent)
        surf = _get_surface()

        # Update Health Strip
        self._set_health(
            "driver",
            "READY" if snap.driver_loaded else "OFFLINE",
            _COLOR_GREEN if snap.driver_loaded else _COLOR_RED,
        )
        if snap.daemon_connected:
            self._set_health("transport", "SERVICE ACTIVE", _COLOR_GREEN)
        elif snap.writable:
            self._set_health("transport", "DIRECT CONTROL", eff_accent)
        elif snap.driver_loaded:
            self._set_health("transport", "READ-ONLY", _COLOR_AMBER)
        else:
            self._set_health("transport", "UNAVAILABLE", _COLOR_RED)

        self._set_health(
            "facer",
            "CONFLICT" if snap.facer_conflict else "NONE",
            _COLOR_RED if snap.facer_conflict else _COLOR_GREEN,
        )
        smbios_val = snap.diagnostics.get("SMBIOS Type 172", "Absent")
        smbios_ok = smbios_val.startswith("Present")
        self._set_health("smbios", "DETECTED" if smbios_ok else "STANDARD", _COLOR_GREEN if smbios_ok else _TEXT_MUTED)

        # Update Serial & SNID Hero Badges
        self._serial_text = snap.serial_number or ""
        self._snid_text = snap.snid or ""
        if self._serial_text:
            self.lbl_serial_val.setText(self._serial_text)
            self.lbl_serial_val.setStyleSheet("")
        elif snap.daemon_connected:
            self.lbl_serial_val.setText("Unavailable")
            self.lbl_serial_val.setStyleSheet(f"color: {_TEXT_MUTED}; font-size: 9.5pt;")
        else:
            self.lbl_serial_val.setText("Start service to view")
            self.lbl_serial_val.setStyleSheet(f"color: {_TEXT_MUTED}; font-size: 9.5pt;")
        self.btn_copy_serial.setEnabled(bool(self._serial_text))

        self.lbl_snid_val.setText(self._snid_text or "Unavailable")
        self.lbl_snid_val.setStyleSheet("" if self._snid_text else f"color: {_TEXT_MUTED}; font-size: 9.5pt;")
        self.btn_copy_snid.setEnabled(bool(self._snid_text))
        if self._serial_text:
            self.lbl_serial_hint.hide()
        elif snap.daemon_connected:
            self.lbl_serial_hint.setText("Serial Number and SNID were not reported by firmware/DMI on this system.")
            self.lbl_serial_hint.show()
        else:
            self.lbl_serial_hint.setText(
                "Serial Number and SNID require the background service (predatorsensed) to read protected system info."
            )
            self.lbl_serial_hint.show()

        # Identity Grid (signature-cached, ghost-free, wordWrap)
        ident_pairs = (
            ("Brand & Model", f"{snap.sys_vendor} {snap.product_name}".strip()),
            ("Motherboard / BIOS", f"{snap.board_name} / {snap.bios_version}"),
            ("Laptop Series", f"{snap.series.upper()}"),
            ("Detected Profile", str(snap.matched_profile or snap.product_name)),
        )
        if ident_pairs != self._rendered_ident_sig:
            _clear_layout_widgets(self.ident_grid)
            ident_rows = [
                (ident_pairs[0][0], ident_pairs[0][1], ident_pairs[1][0], ident_pairs[1][1]),
                (ident_pairs[2][0], ident_pairs[2][1], ident_pairs[3][0], ident_pairs[3][1]),
            ]
            for r_idx, (k1, v1, k2, v2) in enumerate(ident_rows):
                for c_off, (k, v) in enumerate(((k1, v1), (k2, v2))):
                    kl = QLabel(k)
                    kl.setObjectName("MutedText")
                    vl = QLabel(v)
                    vl.setObjectName("MonoLabel")
                    vl.setWordWrap(True)
                    vl.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    self.ident_grid.addWidget(kl, r_idx, c_off * 2)
                    self.ident_grid.addWidget(vl, r_idx, c_off * 2 + 1)
            self.ident_grid.setColumnStretch(1, 1)
            self.ident_grid.setColumnStretch(3, 1)
            self._rendered_ident_sig = ident_pairs

        # Permission Badges (signature-cached, WCAG-readable Not Present)
        perm_raw = snap.diagnostics.get("Sysfs Permissions", "")
        perm_sig = f"{perm_raw}|{snap.perkey_rgb}|{surf['tile']}|{surf['border_strong']}"
        if perm_sig != self._rendered_perm_sig:
            _clear_layout_widgets(self.perm_row)
            perm_labels = {
                "wmi": "Power & Features",
                "pwm": "Fan Speeds",
                "leds": "Keyboard Light",
                "hidraw": "Per-Key USB",
            }
            if perm_raw:
                for token in perm_raw.split():
                    if "=" in token:
                        pk, pv = token.split("=", 1)
                        if pk.lower() == "hidraw" and not snap.perkey_rgb and pv.lower() != "true":
                            friendly = perm_labels.get(pk.lower(), pk.upper())
                            badge = QLabel(f"{friendly}: Not Present")
                            badge.setStyleSheet(
                                f"background-color: {surf['tile']}; color: {_TEXT_MUTED}; border: 1px solid {surf['border_strong']}; "
                                "border-radius: 6px; padding: 4px 10px; font-family: 'JetBrains Mono', monospace; font-size: 8pt; font-weight: 600;"
                            )
                            self.perm_row.addWidget(badge)
                            continue
                        ok = pv.lower() == "true"
                        friendly = perm_labels.get(pk.lower(), pk.upper())
                        badge = QLabel(f"{friendly}: {'Ready' if ok else 'Read-Only'}")
                        b_col = _COLOR_GREEN if ok else _COLOR_AMBER
                        badge.setStyleSheet(
                            f"background-color: {surf['tile']}; color: {b_col}; border: 1px solid {b_col}; "
                            "border-radius: 6px; padding: 4px 10px; font-family: 'JetBrains Mono', monospace; font-size: 8pt; font-weight: 600;"
                        )
                        self.perm_row.addWidget(badge)
            else:
                lbl_np = QLabel("Permission details unavailable.")
                lbl_np.setObjectName("MutedText")
                self.perm_row.addWidget(lbl_np)
            self.perm_row.addStretch()
            self._rendered_perm_sig = perm_sig

        # Plain-English Summary Grid (signature-cached, ghost-free)
        friendly_rows = (
            ("Hardware Driver", "Loaded and active" if snap.driver_loaded else "Not loaded"),
            ("Control Status", snap.transport_label),
            ("Keyboard Lighting", KEYBOARD_MODE_LABELS.get(snap.keyboard_mode, snap.keyboard_mode)),
            ("Chassis Lightbar", "Supported" if snap.has_lightbar else "None"),
            ("Detected Fans", ", ".join(f.label for f in snap.fans) if snap.fans else "None"),
        )
        if friendly_rows != self._rendered_diag_sig:
            _clear_layout_widgets(self.diag_grid)
            for row_idx, (key, val) in enumerate(friendly_rows):
                kl = QLabel(key)
                kl.setObjectName("MutedText")
                vl = QLabel(val)
                vl.setObjectName("MonoLabel")
                vl.setWordWrap(True)
                vl.setTextInteractionFlags(Qt.TextSelectableByMouse)
                self.diag_grid.addWidget(kl, row_idx, 0)
                self.diag_grid.addWidget(vl, row_idx, 1)
            self.diag_grid.setColumnStretch(1, 1)
            self._rendered_diag_sig = friendly_rows

        new_report = "\n".join(f"{key}: {val}" for key, val in snap.diagnostics.items())
        if new_report != self._last_report:
            self._last_report = new_report
            self.txt_raw_report.setPlainText(new_report)
        has_report = bool(self._last_report)
        self.btn_copy.setEnabled(has_report)
        self.btn_export.setEnabled(has_report)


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
        self._smart_fan = SmartFanController()
        self._smart_fan_cfg: Dict[str, Any] = _sanitize_smart_fan_prefs(load_ui_prefs().get("smart_fan"))
        self._current_series: Optional[str] = None
        self._auto_start = auto_start
        self._force_quit = False
        self.tray_icon: Optional[QSystemTrayIcon] = None
        self.tray_menu: Optional[QMenu] = None

        self.setMinimumSize(980, 640)
        self.resize(1160, 790)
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

        # Responsive Expandable / Collapsible Sidebar (click logo to toggle; auto-adapts to width!)
        self._sidebar_collapsed_w = 64
        self._sidebar_expanded_w = 216
        self._sidebar_auto_breakpoint = 1220
        self._sidebar_expanded: bool = False
        self._sidebar_manual_override: Optional[bool] = None
        self._last_auto_expanded: bool = False
        self._sidebar_anim_w: int = self._sidebar_collapsed_w

        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(self._sidebar_collapsed_w)
        sb_lay = QVBoxLayout(self.sidebar)
        sb_lay.setContentsMargins(10, 14, 10, 14)
        sb_lay.setSpacing(8)
        sb_lay.setAlignment(Qt.AlignTop)

        self._sidebar_anim = QPropertyAnimation(self, b"sidebarWidth", self)
        self._sidebar_anim.setDuration(_MOTION_BASE)
        self._sidebar_anim.setEasingCurve(_EASE_FLOW)

        # Clickable PredatorSense Logo toggles sidebar expand / collapse
        self.btn_logo_toggle = QPushButton()
        self.btn_logo_toggle.setObjectName("LogoToggle")
        self.btn_logo_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_logo_toggle.setFixedHeight(44)
        self.btn_logo_toggle.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.btn_logo_toggle.setToolTip("Expand / collapse sidebar")
        self.btn_logo_toggle.setAccessibleName("Toggle sidebar")
        self.btn_logo_toggle.setStyleSheet(
            "QPushButton#LogoToggle { background: transparent; border: none; padding: 0; border-radius: 12px; }"
            "QPushButton#LogoToggle:hover { background: rgba(255,255,255,0.05); }"
        )
        self.btn_logo_toggle.clicked.connect(self.toggle_sidebar)

        lw_lay = QHBoxLayout(self.btn_logo_toggle)
        lw_lay.setContentsMargins(0, 0, 0, 0)
        lw_lay.setSpacing(10)
        self._logo_tile = QFrame()
        self._logo_tile.setFixedSize(44, 44)
        self._logo_tile.setObjectName("MetricTile")
        self._logo_tile.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lt_lay = QHBoxLayout(self._logo_tile)
        lt_lay.setContentsMargins(0, 0, 0, 0)
        self.lbl_logo = QLabel()
        self.lbl_logo.setFixedSize(26, 26)
        self.lbl_logo.setAlignment(Qt.AlignCenter)
        logo_pix = load_svg_pixmap("org.predatorsense.PredatorSense.svg", size=26)
        if not logo_pix.isNull():
            self.lbl_logo.setPixmap(logo_pix)
        lt_lay.addWidget(self.lbl_logo, 0, Qt.AlignCenter)
        lw_lay.addWidget(self._logo_tile, 0, Qt.AlignVCenter)

        self._rail_brand_wrap = QWidget()
        self._rail_brand_wrap.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        rb_lay = QVBoxLayout(self._rail_brand_wrap)
        rb_lay.setContentsMargins(0, 0, 4, 0)
        rb_lay.setSpacing(1)
        self._rail_brand_lbl = QLabel("PredatorSense")
        self._rail_brand_lbl.setStyleSheet(f"color: {_TEXT_PRIMARY}; font-size: 9.75pt; font-weight: 700; background: transparent;")
        self._rail_brand_sub = QLabel("PREDATOR")
        self._rail_brand_sub.setStyleSheet(f"color: {_TEXT_MUTED}; font-size: 6.75pt; font-weight: 700; letter-spacing: 0.9px; background: transparent;")
        rb_lay.addWidget(self._rail_brand_lbl)
        rb_lay.addWidget(self._rail_brand_sub)
        self._rail_brand_wrap.hide()
        lw_lay.addWidget(self._rail_brand_wrap, 1, Qt.AlignVCenter)

        sb_lay.addWidget(self.btn_logo_toggle)
        sb_lay.addSpacing(10)

        self.nav_group = QButtonGroup(self)
        self.nav_buttons: List[Tuple[QPushButton, str]] = []
        nav_specs = [
            ("Overview", "nav-overview.svg"),
            ("Performance", "nav-performance.svg"),
            ("Lighting", "nav-lighting.svg"),
            ("Settings", "nav-settings.svg"),
            ("Diagnostics", "nav-diagnostics.svg"),
        ]
        for idx, (label, icon_name) in enumerate(nav_specs):
            btn = ChamferedTabButton(label, shortcut_hint=str(idx + 1))
            btn.setIconSize(QSize(20, 20))
            btn.setToolTip(f"{label}  (Ctrl+{idx + 1})")
            btn.clicked.connect(lambda checked, i=idx: self._select_page(i))
            btn.installEventFilter(self)
            self.nav_group.addButton(btn, idx)
            self.nav_buttons.append((btn, icon_name))
            sb_lay.addWidget(btn)

        sb_lay.addStretch(1)

        # Compact live status footer at bottom of sidebar (dot when collapsed, dot + model/status when expanded)
        self._rail_status_wrap = QWidget()
        rs_lay = QHBoxLayout(self._rail_status_wrap)
        rs_lay.setContentsMargins(0, 4, 4, 2)
        rs_lay.setSpacing(8)
        self._rail_status_dot = QLabel("●")
        self._rail_status_dot.setAlignment(Qt.AlignCenter)
        self._rail_status_dot.setFixedSize(44, 28)
        self._rail_status_dot.setStyleSheet(f"font-size: 9pt; color: {_TEXT_DISABLED};")
        self._rail_status_dot.setToolTip("Initializing...")
        rs_lay.addWidget(self._rail_status_dot, 0, Qt.AlignVCenter)

        self._rail_status_txt_wrap = QWidget()
        rst_lay = QVBoxLayout(self._rail_status_txt_wrap)
        rst_lay.setContentsMargins(0, 0, 0, 0)
        rst_lay.setSpacing(0)
        self._rail_model_lbl = QLabel("Detecting...")
        self._rail_model_lbl.setStyleSheet(f"color: {_TEXT_SECONDARY}; font-size: 7.75pt; font-weight: 600;")
        self._rail_conn_lbl = QLabel("Initializing")
        self._rail_conn_lbl.setStyleSheet(f"color: {_TEXT_MUTED}; font-size: 7pt;")
        rst_lay.addWidget(self._rail_model_lbl)
        rst_lay.addWidget(self._rail_conn_lbl)
        self._rail_status_txt_wrap.hide()
        rs_lay.addWidget(self._rail_status_txt_wrap, 1, Qt.AlignVCenter)
        sb_lay.addWidget(self._rail_status_wrap)

        # Gliding vertical indicator pill on left edge of active icon (synced with page transition)
        self._nav_indicator = QFrame(self.sidebar)
        self._nav_indicator.setFixedSize(4, 24)
        self._nav_indicator.setStyleSheet("background-color: #D7FEFA; border-radius: 2px;")
        self._nav_indicator.move(0, 88)
        self._nav_indicator.raise_()
        self._nav_ind_anim = QPropertyAnimation(self._nav_indicator, b"pos", self)
        self._nav_ind_anim.setDuration(_MOTION_BASE)
        self._nav_ind_anim.setEasingCurve(_EASE_FLOW)

        shell.addWidget(self.sidebar)

        # Right content column: slim centered top search pill + full-height stacked pages
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)

        self._search_strip = QWidget()
        ss_lay = QHBoxLayout(self._search_strip)
        ss_lay.setContentsMargins(20, 12, 20, 2)
        ss_lay.setSpacing(0)
        ss_lay.addStretch(1)

        self.btn_top_search = QPushButton()
        self.btn_top_search.setObjectName("TopSearchPill")
        self.btn_top_search.setCursor(Qt.PointingHandCursor)
        self.btn_top_search.setFixedHeight(36)
        self.btn_top_search.setMinimumWidth(280)
        self.btn_top_search.setMaximumWidth(460)
        self.btn_top_search.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.btn_top_search.setToolTip("Search settings, lighting, themes, and actions  (Ctrl+K)")
        self.btn_top_search.setAccessibleName("Search settings (Ctrl+K)")
        self.btn_top_search.clicked.connect(self.open_command_palette)

        ts_lay = QHBoxLayout(self.btn_top_search)
        ts_lay.setContentsMargins(14, 0, 8, 0)
        ts_lay.setSpacing(8)
        self._ts_icon = QLabel("⌕")
        self._ts_icon.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._ts_icon.setStyleSheet(f"font-size: 12pt; color: {_TEXT_MUTED}; background: transparent;")
        self._ts_text = QLabel("Search settings, lighting, themes…")
        self._ts_text.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._ts_text.setStyleSheet(f"font-size: 8.75pt; color: {_TEXT_MUTED}; background: transparent;")
        self._ts_kbd = QLabel("Ctrl+K")
        self._ts_kbd.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._ts_kbd.setFixedHeight(22)
        self._ts_kbd.setAlignment(Qt.AlignCenter)
        ts_lay.addWidget(self._ts_icon, 0, Qt.AlignVCenter)
        ts_lay.addWidget(self._ts_text, 1, Qt.AlignVCenter)
        ts_lay.addWidget(self._ts_kbd, 0, Qt.AlignVCenter)

        ss_lay.addWidget(self.btn_top_search, 2)
        ss_lay.addStretch(1)
        right_col.addWidget(self._search_strip)

        # Legacy attribute stubs kept off-screen so existing callers/tests stay compatible
        self.topbar = QFrame(self)
        self.topbar.hide()
        self._tb_lay = QHBoxLayout(self.topbar)
        self.lbl_series_badge = QLabel("PREDATOR", self.topbar)
        self.lbl_sidebar_model = QLabel("Detecting...", self.topbar)
        self._raw_model_text = "Detecting..."
        self._status_pill_frame = QFrame(self.topbar)
        self.lbl_transport_dot = QLabel("●", self.topbar)
        self.lbl_transport = QLabel("Initializing", self.topbar)
        self._raw_transport_text = "Initializing"

        # Stacked Pages
        self.pages = QStackedWidget()
        self.overview_page = OverviewPage(self._on_power_mode, self._on_setup_pkexec)
        self.perf_page = PerformanceFansPage(
            self._on_power_mode,
            self._on_fan_mode,
            on_smart_fan_config=self._on_smart_fan_config,
        )
        self.lighting_page = LightingPage(self.adapter, self._show_error)
        self.settings_page = SystemSettingsPage(
            self._on_toggle, self._on_gpu_mode, self._on_setting_value, self._on_appearance_changed
        )
        self.diag_page = DiagnosticsPage()

        for page in (
            self.overview_page,
            self.perf_page,
            self.lighting_page,
            self.settings_page,
            self.diag_page,
        ):
            self.pages.addWidget(_make_scroll_page(page))
        right_col.addWidget(self.pages, 1)
        shell.addLayout(right_col, 1)

        # Resource-efficient timer (runs ONLY while visible & unminimized)
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_INTERVAL_MS)
        self.timer.timeout.connect(self.refresh_status)

        self._gui_sock: Optional[socket.socket] = None
        self._gui_sock_path: Optional[str] = None
        self._gui_sock_ino: Optional[int] = None
        self._gui_notifier: Optional[QSocketNotifier] = None
        self._init_raise_socket()
        self._init_tray()
        self._init_shortcuts()

        self._select_page(0)
        self._apply_series_theme("predator", force=True)
        self.refresh_status()

    def _init_shortcuts(self) -> None:
        """Register global keyboard navigation shortcuts and the Ctrl+K search palette."""
        self._shortcuts: List[QShortcut] = []

        def _bind(seq: str, fn: Callable[[], None]) -> None:
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(fn)
            self._shortcuts.append(sc)

        _bind("Ctrl+K", self.open_command_palette)
        _bind("Ctrl+P", self.open_command_palette)
        for i in range(5):
            _bind(f"Ctrl+{i + 1}", lambda idx=i: self._select_page(idx))
            _bind(f"Alt+{i + 1}", lambda idx=i: self._select_page(idx))
        _bind("Ctrl+Tab", lambda: self._select_page((self.pages.currentIndex() + 1) % self.pages.count()))
        _bind("Ctrl+Shift+Tab", lambda: self._select_page((self.pages.currentIndex() - 1) % self.pages.count()))
        _bind("Ctrl+Backtab", lambda: self._select_page((self.pages.currentIndex() - 1) % self.pages.count()))
        _bind("Ctrl+R", self.refresh_status)
        _bind("F5", self.refresh_status)
        _bind("Ctrl+Q", self.quit_application)

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        if event.type() == QEvent.KeyPress:
            nav_list = [b for b, _ in getattr(self, "nav_buttons", [])]
            if obj in nav_list:
                idx = nav_list.index(obj)
                key = event.key()
                if key in (Qt.Key_Down, Qt.Key_Right):
                    nxt = (idx + 1) % len(nav_list)
                    nav_list[nxt].setFocus()
                    self._select_page(nxt)
                    return True
                if key in (Qt.Key_Up, Qt.Key_Left):
                    prv = (idx - 1) % len(nav_list)
                    nav_list[prv].setFocus()
                    self._select_page(prv)
                    return True
                if key == Qt.Key_Home:
                    nav_list[0].setFocus()
                    self._select_page(0)
                    return True
                if key == Qt.Key_End:
                    nav_list[-1].setFocus()
                    self._select_page(len(nav_list) - 1)
                    return True
                if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
                    self._select_page(idx)
                    return True
        return super().eventFilter(obj, event)

    def _jump_to(
        self,
        page_idx: int,
        *,
        tab_widget: Optional[QTabWidget] = None,
        tab_idx: Optional[int] = None,
        highlight: Optional[QWidget] = None,
    ) -> None:
        self._select_page(page_idx)
        if tab_widget is not None and tab_idx is not None:
            if 0 <= tab_idx < tab_widget.count() and tab_widget.isTabVisible(tab_idx):
                tab_widget.setCurrentIndex(tab_idx)
        if highlight is not None:
            scroll = self.pages.widget(page_idx)
            scroll_area = scroll if isinstance(scroll, QScrollArea) else None
            accent = self._effective_accent()
            QTimer.singleShot(80, lambda w=highlight, a=accent, s=scroll_area: pulse_highlight_widget(w, a, s))

    def _set_surface_from_palette(self, key: str) -> None:
        idx = self.settings_page.cmb_surface_style.findData(key)
        if idx >= 0:
            self.settings_page.cmb_surface_style.setCurrentIndex(idx)
        else:
            prefs = load_ui_prefs()
            prefs["surface_style"] = key
            save_ui_prefs(prefs)
            self._on_appearance_changed()
        self._jump_to(3, tab_widget=self.settings_page.settings_tabs, tab_idx=2, highlight=self.settings_page.cmb_surface_style)

    def _build_search_entries(self) -> List[SearchEntry]:
        ov, pf, lt, st, dg = (
            self.overview_page,
            self.perf_page,
            self.lighting_page,
            self.settings_page,
            self.diag_page,
        )
        entries: List[SearchEntry] = [
            # Pages
            SearchEntry("page.overview", "Overview", "Live temperatures, fan speeds, and active profile", "Page",
                        ("home", "dashboard", "temp", "temperature", "cpu", "gpu", "battery", "status"),
                        lambda: self._jump_to(0, highlight=ov.telem_card), "Ctrl+1"),
            SearchEntry("page.perf", "Performance & Fans", "Power modes, custom fan control, and GPU tuning", "Page",
                        ("thermal", "cooling", "rpm", "overclock", "speed", "fans"),
                        lambda: self._jump_to(1, tab_widget=pf.perf_tabs, tab_idx=0, highlight=pf.fan_card), "Ctrl+2"),
            SearchEntry("page.lighting", "Lighting", "Keyboard RGB colors, zones, effects, and lightbar", "Page",
                        ("rgb", "keyboard", "color", "colour", "backlight", "led", "light", "keys"),
                        lambda: self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=0, highlight=lt.preview_card), "Ctrl+3"),
            SearchEntry("page.settings", "System Settings", "Charge limiter, GPU mode, hotkeys, and appearance", "Page",
                        ("preferences", "config", "options", "hardware", "utilities"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st.toggles_card), "Ctrl+4"),
            SearchEntry("page.diag", "Diagnostics", "Serial number, SNID, permissions, and raw report", "Page",
                        ("debug", "logs", "info", "health", "driver", "daemon", "wmi"),
                        lambda: self._jump_to(4, tab_widget=dg.diag_tabs, tab_idx=0, highlight=dg.identity_card), "Ctrl+5"),

            # Operating profiles
            SearchEntry("mode.eco", "Operating Profile: Eco", "Maximum battery life and lowest power use", "Performance",
                        ("power", "battery saver", "saving", "low power", "eco"),
                        lambda: (self._on_power_mode("eco"), self._jump_to(0, highlight=ov.power_card))),
            SearchEntry("mode.quiet", "Operating Profile: Quiet", "Whisper-quiet fans and low heat", "Performance",
                        ("power", "silent", "quiet", "night", "low noise"),
                        lambda: (self._on_power_mode("quiet"), self._jump_to(0, highlight=ov.power_card))),
            SearchEntry("mode.balanced", "Operating Profile: Balanced / Default", "Balanced performance, noise, and battery", "Performance",
                        ("power", "default", "normal", "balanced", "auto"),
                        lambda: (self._on_power_mode("balanced"), self._jump_to(0, highlight=ov.power_card))),
            SearchEntry("mode.extreme", "Operating Profile: Extreme / Performance", "High performance for gaming and heavy loads", "Performance",
                        ("power", "performance", "gaming", "extreme", "fast"),
                        lambda: (self._on_power_mode("extreme"), self._jump_to(0, highlight=ov.power_card))),
            SearchEntry("mode.turbo", "Operating Profile: Turbo", "Maximum CPU/GPU performance and cooling", "Performance",
                        ("power", "turbo", "boost", "max", "overdrive", "gaming"),
                        lambda: (self._on_power_mode("turbo"), self._jump_to(0, highlight=ov.power_card))),

            # Fan controls
            SearchEntry("fan.auto", "Fans: Auto Mode", "Let firmware manage fan speeds automatically", "Performance",
                        ("fan", "cooling", "rpm", "auto", "automatic"),
                        lambda: (self._on_fan_mode("auto", None), self._jump_to(1, tab_widget=pf.perf_tabs, tab_idx=0, highlight=pf.fan_card))),
            SearchEntry("fan.turbo", "Fans: Max / Turbo Speed", "Run cooling fans at maximum speed", "Performance",
                        ("fan", "max", "full", "cooling", "turbo", "loud", "boost"),
                        lambda: (self._on_fan_mode("turbo", None), self._jump_to(1, tab_widget=pf.perf_tabs, tab_idx=0, highlight=pf.fan_card))),
            SearchEntry("fan.custom", "Fans: Custom Speed Sliders", "Set manual CPU and GPU fan speed percentages", "Performance",
                        ("fan", "custom", "manual", "slider", "percentage", "rpm"),
                        lambda: self._jump_to(1, tab_widget=pf.perf_tabs, tab_idx=0, highlight=pf.fan_card)),
            SearchEntry("fan.smart", "Fans: Smart Auto Curve", "Adaptive temperature curve with smoothing and hysteresis", "Performance",
                        ("fan", "smart", "curve", "auto curve", "intelligent", "adaptive", "silent", "balanced", "hysteresis", "temperature", "temp"),
                        lambda: (self._on_fan_mode("smart", None), self._jump_to(1, tab_widget=pf.perf_tabs, tab_idx=0, highlight=pf.smart_panel))),
            SearchEntry("perf.gpu_oc", "Graphics & Overclock Profiles", "View detected GPUs and factory OC offsets", "Performance",
                        ("gpu", "overclock", "oc", "vram", "clock", "nvidia", "graphics"),
                        lambda: self._jump_to(1, tab_widget=pf.perf_tabs, tab_idx=1, highlight=pf.tab_oc)),

            # Hardware settings
            SearchEntry("set.charge_limit", "80% Battery Charge Limit", "Cap charging at 80% to preserve battery health", "Setting",
                        ("charge", "limiter", "battery", "80%", "threshold", "cap", "health", "charging"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st._toggle_rows.get("battery_charge_limit", st.toggles_card))),
            SearchEntry("set.gpu_mode", "Graphics Mode (GPU MUX)", "Switch between Optimus, MSHybrid, and Discrete GPU", "Setting",
                        ("gpu", "mux", "optimus", "mshybrid", "discrete", "dgpu", "igpu", "nvidia", "switch graphics", "reboot"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st.gpu_card)),
            SearchEntry("set.boot_sound", "Startup Sound & Logo", "Control Predator boot audio and startup logo", "Setting",
                        ("boot", "sound", "logo", "startup", "audio", "animation", "power on"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st._enum_rows.get("boot_sound_logo", st.toggles_card))),
            SearchEntry("set.turbo_led", "Turbo Button Light", "Toggle illumination on the Turbo / Mode key", "Setting",
                        ("turbo", "led", "light", "button", "indicator", "mode key"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st._toggle_rows.get("turbo_led", st.toggles_card))),
            SearchEntry("set.lcd_od", "LCD Overdrive", "Reduce screen pixel response time for gaming", "Setting",
                        ("lcd", "overdrive", "display", "screen", "refresh", "blur", "response"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st._toggle_rows.get("lcd_overdrive", st.toggles_card))),
            SearchEntry("set.kbd_timeout", "Auto-Dim Keyboard Backlight (30s)", "Turn off keyboard lights after 30 seconds idle", "Setting",
                        ("timeout", "30s", "auto dim", "idle", "sleep", "keyboard", "backlight"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st._toggle_rows.get("kbd_timeout_30s", st.toggles_card))),
            SearchEntry("set.win_lock", "Disable Windows / Super Key", "Lock Super/Windows key while gaming", "Setting",
                        ("windows", "win", "super", "lock", "disable", "meta", "gaming"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st._toggle_rows.get("win_key_lock", st.toggles_card))),
            SearchEntry("set.usb_charge", "Power-Off USB Charging", "Charge devices over USB while laptop is off", "Setting",
                        ("usb", "charging", "power off", "sleep", "phone", "port"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=0, highlight=st._toggle_rows.get("usb_charging", st.toggles_card))),

            # Desktop & Appearance
            SearchEntry("desk.hotkey", "Predator Key Shortcut Launcher", "Open or focus PredatorSense with the Predator key", "Setting",
                        ("hotkey", "predator key", "launch", "shortcut", "xf86launch3", "prog3", "ps key"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=1, highlight=st.hotkey_card)),
            SearchEntry("desk.tray", "Minimize to System Tray on Close", "Keep app running in the tray when closed", "Setting",
                        ("tray", "minimize", "close", "background", "system tray"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=1, highlight=st.chk_minimize_tray)),
            SearchEntry("desk.autostart", "Start PredatorSense on Login", "Launch minimized automatically at login", "Setting",
                        ("autostart", "startup", "login", "boot", "launch automatically"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=1, highlight=st.chk_login_autostart)),
            SearchEntry("app.surface", "Surface Style / Theme", "Switch between Matte Ice, Deep Slate, Warm Matte, and OLED", "Theme",
                        ("theme", "surface", "style", "dark", "black", "color scheme", "appearance"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=2, highlight=st.cmb_surface_style)),
            SearchEntry("theme.oled", "Theme: OLED Pure Black", "True #000000 zero-emission pure black vibes", "Theme",
                        ("oled", "pure black", "amoled", "black", "pitch black", "true black", "dark theme", "vibe"),
                        lambda: self._set_surface_from_palette("oled")),
            SearchEntry("theme.matte_ice", "Theme: Matte Ice", "Signature #1A1D1D matte charcoal with Ice Mint", "Theme",
                        ("matte", "ice", "default", "charcoal", "grey", "gray", "mint"),
                        lambda: self._set_surface_from_palette("true_black")),
            SearchEntry("theme.deep_slate", "Theme: Deep Slate", "Cool slate dark surfaces", "Theme",
                        ("slate", "obsidian", "blue dark", "cool"),
                        lambda: self._set_surface_from_palette("obsidian")),
            SearchEntry("theme.warm_matte", "Theme: Warm Matte", "Warm neutral dark graphite surfaces", "Theme",
                        ("warm", "gunmetal", "graphite", "neutral"),
                        lambda: self._set_surface_from_palette("gunmetal")),
            SearchEntry("app.accent", "Accent Color", "Customize highlight color across buttons and gauges", "Theme",
                        ("accent", "color", "colour", "ice mint", "crimson", "teal", "blue", "violet", "amber"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=2, highlight=st.appearance_card)),
            SearchEntry("app.density", "Layout Density", "Switch between Comfortable and Compact spacing", "Theme",
                        ("density", "compact", "comfortable", "spacing", "padding", "size"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=2, highlight=st.cmb_density)),
            SearchEntry("app.animations", "Smooth UI Animations", "Enable or disable transitions, gauges, and fades", "Theme",
                        ("animations", "motion", "smooth", "fade", "transitions", "reduce motion", "effects"),
                        lambda: self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=2, highlight=st.chk_ui_animations)),
            SearchEntry("app.reset", "Reset Appearance to Default", "Restore default theme, accent, density, and motion", "Action",
                        ("reset", "default theme", "restore appearance"),
                        lambda: (st._reset_appearance(), self._jump_to(3, tab_widget=st.settings_tabs, tab_idx=2, highlight=st.appearance_card))),

            # Lighting effects & controls
            SearchEntry("rgb.zones", "Keyboard Zones (Whole vs By Zone)", "Color all keys together or customize Zone 1–4 individually", "Lighting",
                        ("zone", "zones", "4zone", "four zone", "split", "whole keyboard", "individual"),
                        lambda: (self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=0, highlight=lt.preview_card), lt._set_zone_edit_mode(True))),
            SearchEntry("rgb.brightness", "Keyboard Brightness", "Adjust keyboard RGB intensity from Off to 100%", "Lighting",
                        ("brightness", "dim", "bright", "intensity", "backlight", "level"),
                        lambda: self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=0, highlight=lt.sld_bright)),
            SearchEntry("rgb.presets", "Lighting Presets & Quick Looks", "Save, load, or apply Cyber, Ice, Lava, Emerald, White", "Lighting",
                        ("preset", "presets", "quick look", "cyber", "lava", "emerald", "ice", "white", "save"),
                        lambda: self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=0, highlight=lt.cmb_presets)),
            SearchEntry("rgb.auto_apply", "Auto-Apply Lighting Live", "Send lighting changes to keyboard automatically", "Lighting",
                        ("auto apply", "live", "instant", "real time", "keyboard"),
                        lambda: self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=0, highlight=lt.chk_auto_apply)),

            # Diagnostics & global actions
            SearchEntry("diag.serial", "Serial Number & SNID", "View or copy Acer Serial Number and SNID", "Action",
                        ("serial", "snid", "service tag", "model", "bios", "identity", "warranty"),
                        lambda: self._jump_to(4, tab_widget=dg.diag_tabs, tab_idx=0, highlight=dg.identity_card)),
            SearchEntry("diag.raw", "Technical Details / Raw Report", "Inspect full driver, WMI, and permission diagnostics", "Action",
                        ("raw", "report", "export", "copy", "logs", "debug", "technical", "permissions"),
                        lambda: self._jump_to(4, tab_widget=dg.diag_tabs, tab_idx=1, highlight=dg.txt_raw_report)),
            SearchEntry("act.refresh", "Refresh Hardware Status", "Poll sensors, fans, battery, and settings now", "Action",
                        ("refresh", "reload", "sync", "poll", "update"),
                        self.refresh_status, "Ctrl+R"),
            SearchEntry("act.quit", "Quit PredatorSense", "Close app completely instead of minimizing to tray", "Action",
                        ("quit", "exit", "close", "stop"),
                        self.quit_application, "Ctrl+Q"),
        ]

        # Add only lighting effect tiles supported on this laptop
        supported_effs = set(lt._effect_tiles.keys()) if lt._effect_tiles else set(EFFECT_METADATA.keys())
        for eff_id, meta in EFFECT_METADATA.items():
            if eff_id not in supported_effs:
                continue
            title = str(meta.get("title", eff_id.title()))
            subtitle = str(meta.get("subtitle", "Lighting effect"))
            entries.append(
                SearchEntry(
                    f"rgb.effect.{eff_id}",
                    f"Lighting: {title}",
                    f"{subtitle} — switch keyboard effect",
                    "Lighting",
                    ("effect", "keyboard", "rgb", "light", eff_id, title.lower(), subtitle.lower()),
                    lambda eid=eff_id: (
                        self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=0, highlight=lt.rgb_card),
                        lt._select_effect(eid),
                    ),
                )
            )

        # Add Quick Looks directly
        for preset in BUILTIN_LIGHTING_PRESETS:
            pname = str(preset["name"])
            entries.append(
                SearchEntry(
                    f"rgb.look.{pname.lower()}",
                    f"Quick Look: {pname}",
                    "One-click keyboard color palette",
                    "Lighting",
                    ("quick look", "palette", "color", "theme", "preset", pname.lower()),
                    lambda pr=preset: (
                        self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=0, highlight=lt.preview_card),
                        lt._apply_builtin_look(pr),
                    ),
                )
            )

        # Per-key & Lightbar tabs if hardware supports them
        if lt.lighting_tabs.isTabVisible(lt._perkey_tab_idx):
            entries.append(
                SearchEntry("rgb.perkey", "Per-Key RGB Matrix", "Paint individual keys, WASD, Arrows, or Numpad", "Lighting",
                            ("per key", "perkey", "wasd", "arrows", "paint", "matrix"),
                            lambda: self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=lt._perkey_tab_idx, highlight=lt.perkey_card))
            )
        if lt.lighting_tabs.isTabVisible(lt._lightbar_tab_idx):
            entries.append(
                SearchEntry("rgb.lightbar", "Chassis Lightbar", "Customize rear lightbar and logo lighting", "Lighting",
                            ("lightbar", "rear", "chassis", "logo", "strip", "split"),
                            lambda: self._jump_to(2, tab_widget=lt.lighting_tabs, tab_idx=lt._lightbar_tab_idx, highlight=lt.lb_card))
            )
        return entries

    def open_command_palette(self) -> None:
        """Open the Ctrl+K fuzzy search palette and execute the chosen setting/action."""
        dlg = CommandPaletteDialog(self._build_search_entries(), accent=self._effective_accent(), parent=self)
        if dlg.exec() == QDialog.Accepted:
            chosen = dlg.selected_entry()
            if chosen is not None:
                try:
                    chosen.action()
                except Exception as exc:
                    self._show_error(exc)

    def _style_tray_menu(self) -> None:
        if self.tray_menu is None:
            return
        surf = _get_surface()
        accent = self._effective_accent()
        tint = _hex_to_tint(accent, surf["card"])
        self.tray_menu.setStyleSheet(
            f"QMenu {{ background-color: {surf['card']}; color: {_TEXT_PRIMARY}; border: 1px solid {surf['border_strong']}; padding: 4px; border-radius: 6px; }}"
            "QMenu::item { padding: 6px 16px; border-radius: 4px; }"
            f"QMenu::item:selected {{ background-color: {tint}; color: #FFFFFF; }}"
            f"QMenu::separator {{ height: 1px; background: {surf['border']}; margin: 4px 8px; }}"
        )

    def _init_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = load_svg_icon("org.predatorsense.PredatorSense.svg", size=64)
        if icon.isNull():
            icon = self.windowIcon()
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip("PredatorSense")

        menu = QMenu(self)
        act_open = menu.addAction("Open PredatorSense")
        act_open.triggered.connect(self._restore_from_tray)
        menu.addSeparator()
        act_quit = menu.addAction("Quit PredatorSense")
        act_quit.triggered.connect(self.quit_application)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray_menu = menu
        self.tray_icon = tray
        self._style_tray_menu()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_application(self) -> None:
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _init_raise_socket(self) -> None:
        sock_path = gui_socket_path()
        try:
            if os.path.exists(sock_path):
                # Do not clobber a live running instance's socket!
                if _probe_existing_instance(sock_path, raise_window=False):
                    self._gui_sock = None
                    self._gui_sock_path = None
                    self._gui_sock_ino = None
                    return
                os.unlink(sock_path)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            srv.setblocking(False)
            self._gui_sock = srv
            self._gui_sock_path = sock_path
            try:
                self._gui_sock_ino = os.stat(sock_path).st_ino
            except OSError:
                self._gui_sock_ino = None
            self._gui_notifier = QSocketNotifier(srv.fileno(), QSocketNotifier.Read, self)
            self._gui_notifier.activated.connect(self._on_raise_socket_ready)
        except OSError:
            self._gui_sock = None
            self._gui_sock_path = None
            self._gui_sock_ino = None

    def _on_raise_socket_ready(self) -> None:
        if self._gui_sock is None:
            return
        try:
            conn, _ = self._gui_sock.accept()
            with conn:
                conn.settimeout(0.5)
                data = conn.recv(64)
                if data.strip().upper() == b"RAISE":
                    conn.sendall(b"OK\n")
                    self._restore_from_tray()
        except OSError:
            pass

    def _move_nav_indicator(self, index: int, animate: bool = True) -> None:
        if not (0 <= index < len(self.nav_buttons)):
            return
        btn = self.nav_buttons[index][0]
        target_y = btn.y() + (btn.height() - self._nav_indicator.height()) // 2
        if btn.y() == 0:
            # Before first layout polish, estimate vertical slot
            target_y = 80 + index * 54 + 10
        from PySide6.QtCore import QPoint
        target_pos = QPoint(0, target_y)
        self._nav_ind_anim.stop()
        if not animate or not _ANIMATIONS_ENABLED or not self.isVisible():
            self._nav_indicator.move(target_pos)
            return
        self._nav_ind_anim.setStartValue(self._nav_indicator.pos())
        self._nav_ind_anim.setEndValue(target_pos)
        self._nav_ind_anim.start()

    def _select_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        if 0 <= index < len(self.nav_buttons):
            self.nav_buttons[index][0].setChecked(True)
        self._refresh_nav_icons()
        self._move_nav_indicator(index, animate=True)
        fade_in_widget(self.pages.currentWidget(), duration_ms=_MOTION_BASE, slide_px=8)

    def _effective_accent(self, series: Optional[str] = None) -> str:
        s = series or self._current_series or "predator"
        prefs = load_ui_prefs()
        ov = prefs.get("accent_color")
        if isinstance(ov, str) and QColor(ov).isValid():
            return ov
        return SERIES_ACCENTS.get(s, SERIES_ACCENTS["predator"])["accent"]

    def _update_elided_topbar_labels(self) -> None:
        max_m = 200 if self.width() < 1080 else 320
        max_t = 190 if self.width() < 1080 else 240
        self.lbl_sidebar_model.setMaximumWidth(max_m)
        self.lbl_transport.setMaximumWidth(max_t)
        m_fm = QFontMetrics(self.lbl_sidebar_model.font())
        t_fm = QFontMetrics(self.lbl_transport.font())
        self.lbl_sidebar_model.setText(m_fm.elidedText(self._raw_model_text, Qt.ElideRight, max_m))
        self.lbl_sidebar_model.setToolTip(self._raw_model_text)
        self.lbl_transport.setText(t_fm.elidedText(self._raw_transport_text, Qt.ElideRight, max_t))
        self.lbl_transport.setToolTip(self._raw_transport_text)

    def _get_sidebar_width(self) -> int:
        return self._sidebar_anim_w

    def _set_sidebar_width(self, w: int) -> None:
        cw = max(self._sidebar_collapsed_w, min(self._sidebar_expanded_w, int(w)))
        self._sidebar_anim_w = cw
        self.sidebar.setFixedWidth(cw)
        span = max(1, self._sidebar_expanded_w - self._sidebar_collapsed_w)
        t = (cw - self._sidebar_collapsed_w) / span
        for btn, _ in self.nav_buttons:
            if isinstance(btn, ChamferedTabButton):
                btn.set_expand_progress(t)
        show_text = t > 0.35
        self._rail_brand_wrap.setVisible(show_text)
        self._rail_status_txt_wrap.setVisible(show_text)

    sidebarWidth = Property(int, _get_sidebar_width, _set_sidebar_width)  # type: ignore[arg-type]

    def set_sidebar_expanded(self, expanded: bool, *, animate: bool = True, manual: bool = False) -> None:
        """Expand or collapse the sidebar smoothly (optionally recording manual user override)."""
        if manual:
            self._sidebar_manual_override = expanded
        self._sidebar_expanded = expanded
        target_w = self._sidebar_expanded_w if expanded else self._sidebar_collapsed_w
        self.btn_logo_toggle.setToolTip("Collapse sidebar" if expanded else "Expand sidebar")
        self._sidebar_anim.stop()
        if not animate or not _ANIMATIONS_ENABLED or not self.isVisible():
            self._set_sidebar_width(target_w)
            return
        self._sidebar_anim.setStartValue(self.sidebar.width())
        self._sidebar_anim.setEndValue(target_w)
        self._sidebar_anim.start()

    def toggle_sidebar(self) -> None:
        self.set_sidebar_expanded(not self._sidebar_expanded, animate=True, manual=True)

    def _sync_responsive_sidebar(self, *, animate: bool = True) -> None:
        auto_exp = self.width() >= self._sidebar_auto_breakpoint
        if auto_exp != self._last_auto_expanded:
            # Crossing the responsive breakpoint resets any prior manual toggle
            self._last_auto_expanded = auto_exp
            self._sidebar_manual_override = None
        desired = self._sidebar_manual_override if self._sidebar_manual_override is not None else auto_exp
        if desired != self._sidebar_expanded:
            self.set_sidebar_expanded(desired, animate=animate, manual=False)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "lbl_sidebar_model"):
            self._update_elided_topbar_labels()
        if hasattr(self, "sidebar"):
            self._sync_responsive_sidebar(animate=self.isVisible())
        if hasattr(self, "_nav_indicator"):
            self._move_nav_indicator(self.pages.currentIndex(), animate=False)

    def _refresh_nav_icons(self) -> None:
        accent = self._effective_accent()
        active_idx = self.pages.currentIndex()
        for idx, (btn, icon_name) in enumerate(self.nav_buttons):
            color = accent if idx == active_idx else _TEXT_MUTED
            btn.setIcon(load_svg_icon(icon_name, size=20, color=color))
            if isinstance(btn, ChamferedTabButton):
                btn.set_accent(accent)
        if hasattr(self, "_nav_indicator"):
            self._nav_indicator.setStyleSheet(f"background-color: {accent}; border-radius: 2px;")

    def _on_appearance_changed(self) -> None:
        self._apply_series_theme(self._current_series or "predator", force=True)
        self.refresh_status()

    def _apply_series_theme(self, series: str, force: bool = False) -> None:
        if series == self._current_series and not force:
            return
        self._current_series = series
        prefs = load_ui_prefs()
        global _ANIMATIONS_ENABLED, _CURRENT_SURFACE
        _ANIMATIONS_ENABLED = bool(prefs.get("animations_enabled", True))
        surface_key = str(prefs.get("surface_style", "true_black"))
        density = str(prefs.get("density", "comfortable"))
        _CURRENT_SURFACE = dict(_surface_dict(surface_key))
        palette = SERIES_ACCENTS.get(series, SERIES_ACCENTS["predator"])
        self.lbl_series_badge.setText(palette["label"])
        if hasattr(self, "_rail_brand_sub"):
            self._rail_brand_sub.setText(palette["label"])
        qss = build_stylesheet(
            series,
            accent_override=prefs.get("accent_color"),
            surface_style=surface_key,
            density=density,
        )
        accent = self._effective_accent(series)
        app = QApplication.instance()
        if app is not None:
            _apply_dark_palette(app, surface_key, accent)
            app.setStyleSheet(qss)
        else:
            self.setStyleSheet(qss)
        dt = _density_tokens(density)
        self._tb_lay.setContentsMargins(24, dt["topbar_my"] + 2, 24, dt["topbar_my"] + 2)
        self.overview_page.apply_density(density)
        self.perf_page.apply_density(density)
        self.lighting_page.apply_density(density)
        self.settings_page.apply_density(density)
        self.diag_page.apply_density(density)
        self.perf_page.set_accent(accent)
        self.lighting_page.set_accent(accent)
        self.settings_page.set_accent(accent)
        self.diag_page.set_accent(accent)
        self._style_tray_menu()
        if hasattr(self, "btn_top_search"):
            surf = _get_surface()
            self.btn_top_search.setStyleSheet(
                f"QPushButton#TopSearchPill {{ background-color: {surf['card']}; "
                f"border: 1px solid {surf['border']}; border-radius: 18px; }}"
                f"QPushButton#TopSearchPill:hover {{ background-color: {surf['tile']}; "
                f"border-color: {surf['border_strong']}; }}"
                f"QPushButton#TopSearchPill:focus {{ border: 1.5px solid {accent}; }}"
            )
            self._ts_kbd.setStyleSheet(
                f"background-color: {surf['tile']}; color: {_TEXT_MUTED}; border: 1px solid {surf['border']}; "
                "border-radius: 7px; padding: 0px 9px; font-size: 7.25pt; font-weight: 700;"
            )
        self._refresh_nav_icons()

    def _show_error(self, exc: Exception) -> None:
        if isinstance(exc, PermissionError):
            detail = str(exc)
            if "PolicyKit" in detail or "PermissionDenied" in detail:
                QMessageBox.warning(
                    self,
                    "PredatorSense — Authorization Required",
                    "PolicyKit denied this hardware control request.\n\n"
                    "Make sure a PolicyKit authentication agent is active in your session, "
                    "and that the latest PredatorSense policy/daemon is installed and restarted:\n"
                    "  sudo ./install.sh\n\n"
                    f"Details: {detail}",
                )
            else:
                QMessageBox.warning(
                    self,
                    "PredatorSense — Permission Denied",
                    "Insufficient permissions to access PredatorSense hardware controls.\n\n"
                    "Enable the predatorsensed service (`sudo systemctl enable --now predatorsensed`) "
                    "or install udev rules (`sudo ./install.sh`).\n\n"
                    f"Details: {detail}",
                )
            return
        QMessageBox.warning(self, "PredatorSense", str(exc))

    def _on_power_mode(self, mode: str) -> None:
        try:
            self.adapter.set_power_mode(mode)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)
            self.refresh_status()

    def _persist_smart_fan_cfg(self) -> None:
        prefs = load_ui_prefs()
        prefs["smart_fan"] = self._smart_fan_cfg
        save_ui_prefs(prefs)

    def _on_smart_fan_config(
        self,
        enabled: bool,
        preset: str,
        cpu_points: List[CurvePoint],
        gpu_points: List[CurvePoint],
    ) -> None:
        self._smart_fan_cfg = {
            "enabled": bool(enabled),
            "preset": preset,
            "cpu_points": [list(pt) for pt in normalize_curve(cpu_points)],
            "gpu_points": [list(pt) for pt in normalize_curve(gpu_points)],
        }
        self._persist_smart_fan_cfg()
        # Clear last sent targets so edited curve applies on the very next cycle
        self._smart_fan._last_sent.clear()
        if enabled:
            self.refresh_status()

    def _on_fan_mode(self, mode: str, speeds: Optional[Dict[str, int]]) -> None:
        if mode == "smart":
            self._smart_fan_cfg["enabled"] = True
            self._persist_smart_fan_cfg()
            self._smart_fan.reset()
            self.refresh_status()
            return
        if self._smart_fan_cfg.get("enabled"):
            self._smart_fan_cfg["enabled"] = False
            self._persist_smart_fan_cfg()
            self._smart_fan.reset()
        try:
            self.adapter.set_fan_mode(mode, speeds=speeds)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)
            self.refresh_status()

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
            label = dict(GPU_MODE_CHOICES).get(mode, f"Mode {mode}")
            QMessageBox.information(
                self,
                "GPU Mode Updated",
                f"Graphics mode set to {label}.\n\nPlease reboot your laptop for the change to take effect.",
            )
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)
            self.refresh_status()

    def _on_setting_value(self, key: str, value: Any) -> None:
        try:
            self.adapter.set_setting(key, value)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)
            self.refresh_status()

    def _on_setup_pkexec(self) -> None:
        init_name, pkexec_cmd, human_cmd = _detect_init_system()
        pkexec = shutil.which("pkexec")
        if not pkexec or not pkexec_cmd:
            self._show_error(RuntimeError(f"Cannot auto-start on {init_name}. Run `{human_cmd}`."))
            return
        try:
            subprocess.Popen([pkexec, *pkexec_cmd])
            QTimer.singleShot(1500, self.refresh_status)
        except Exception as exc:
            self._show_error(exc)

    def refresh_status(self) -> None:
        try:
            snap = self.adapter.get_snapshot()
        except Exception as exc:
            self._raw_transport_text = "Connection Error"
            self._update_elided_topbar_labels()
            self.lbl_transport_dot.setStyleSheet(f"font-size: 7.5pt; color: {_COLOR_RED};")
            if hasattr(self, "_rail_status_dot"):
                self._rail_status_dot.setStyleSheet(f"font-size: 9pt; color: {_COLOR_RED};")
                self._rail_status_dot.setToolTip(f"Connection Error: {exc}")
            self.overview_page.show_connection_error(f"Unable to read hardware status: {exc}")
            return
        self._apply_series_theme(snap.series)
        accent = self._effective_accent(snap.series)

        self.setWindowTitle(f"PredatorSense — {snap.product_name}")
        self._raw_model_text = snap.product_name
        self._raw_transport_text = snap.transport_label
        self._update_elided_topbar_labels()
        t_dot_col = _COLOR_GREEN if snap.daemon_connected else (accent if snap.writable else (_COLOR_AMBER if snap.driver_loaded else _COLOR_RED))
        self.lbl_transport_dot.setStyleSheet(f"font-size: 7.5pt; color: {t_dot_col};")
        if hasattr(self, "_rail_status_dot"):
            self._rail_status_dot.setStyleSheet(f"font-size: 9pt; color: {t_dot_col};")
            self._rail_status_dot.setToolTip(f"{snap.product_name}  •  {snap.transport_label}")
        if hasattr(self, "_rail_model_lbl"):
            mfm = QFontMetrics(self._rail_model_lbl.font())
            self._rail_model_lbl.setText(mfm.elidedText(snap.product_name, Qt.ElideRight, 134))
            self._rail_conn_lbl.setText(mfm.elidedText(snap.transport_label, Qt.ElideRight, 134))

        self.overview_page.update_state(snap, accent)
        self.perf_page.update_state(snap, accent)
        if self._smart_fan_cfg.get("enabled"):
            smart_err: Optional[str] = None
            decision: Optional[SmartFanDecision] = None
            if snap.fans:
                decision = self._smart_fan.compute(
                    cpu_temp_c=snap.cpu_temp_c,
                    gpu_temp_c=snap.gpu_temp_c,
                    cpu_curve=normalize_curve(self._smart_fan_cfg["cpu_points"]),
                    gpu_curve=normalize_curve(self._smart_fan_cfg["gpu_points"]),
                    fan_keys=[f.key for f in snap.fans],
                )
                if decision.should_apply and decision.targets and snap.writable:
                    try:
                        self.adapter.set_fan_mode("custom", speeds=decision.targets)
                    except Exception as exc:
                        smart_err = str(exc)
                elif not snap.writable:
                    smart_err = "read-only permissions (daemon/sudo required)"
            self.perf_page.set_smart_fan_state(True, decision, error=smart_err)
        else:
            self.perf_page.set_smart_fan_state(False)
        self.lighting_page.update_state(snap)
        self.settings_page.update_state(snap)
        self.diag_page.update_state(snap, accent)

    def showEvent(self, event: QEvent) -> None:  # noqa: N802
        super().showEvent(event)
        if hasattr(self, "_nav_indicator"):
            QTimer.singleShot(0, lambda: self._move_nav_indicator(self.pages.currentIndex(), animate=False))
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

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        minimize_on_close = bool(load_ui_prefs().get("minimize_to_tray", True))
        if minimize_on_close and not self._force_quit and self.tray_icon is not None and self.tray_icon.isVisible():
            event.ignore()
            self.hide()
            return
        if self.timer.isActive():
            self.timer.stop()
        if self.tray_icon is not None:
            self.tray_icon.hide()
        if self._gui_notifier is not None:
            self._gui_notifier.setEnabled(False)
        if self._gui_sock is not None:
            try:
                self._gui_sock.close()
            except OSError:
                pass
            self._gui_sock = None
        if self._gui_sock_path and os.path.exists(self._gui_sock_path):
            try:
                if self._gui_sock_ino is None or os.stat(self._gui_sock_path).st_ino == self._gui_sock_ino:
                    os.unlink(self._gui_sock_path)
            except OSError:
                pass
        super().closeEvent(event)


def _probe_existing_instance(sock_path: str, raise_window: bool = True) -> bool:
    """Return True if an existing PredatorSense GUI instance answers on sock_path."""
    if not os.path.exists(sock_path):
        return False
    if not raise_window:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
                cli.settimeout(0.3)
                cli.connect(sock_path)
                return True
        except OSError:
            return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(0.5)
            cli.connect(sock_path)
            cli.sendall(b"RAISE\n")
            resp = cli.recv(32)
            return resp.strip().upper() == b"OK"
    except OSError:
        return False


def _apply_dark_palette(
    app: QApplication,
    surface_style: str = "true_black",
    accent: str = "#D7FEFA",
) -> None:
    """Force a clean neutral dark Fusion palette so desktop light themes never cause white-on-white."""
    surf = _surface_dict(surface_style)
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(surf["canvas"]))
    pal.setColor(QPalette.WindowText, QColor(_TEXT_PRIMARY))
    pal.setColor(QPalette.Base, QColor(surf["input_bg"]))
    pal.setColor(QPalette.AlternateBase, QColor(surf["card"]))
    pal.setColor(QPalette.ToolTipBase, QColor(surf["tile"]))
    pal.setColor(QPalette.ToolTipText, QColor(_TEXT_PRIMARY))
    pal.setColor(QPalette.Text, QColor(_TEXT_PRIMARY))
    pal.setColor(QPalette.Button, QColor(surf["tile"]))
    pal.setColor(QPalette.ButtonText, QColor(_TEXT_PRIMARY))
    pal.setColor(QPalette.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.Link, QColor(accent))
    pal.setColor(QPalette.Highlight, QColor(accent))
    pal.setColor(QPalette.HighlightedText, QColor(_contrast_fg(accent)))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(_TEXT_DISABLED))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(_TEXT_DISABLED))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(_TEXT_DISABLED))
    app.setPalette(pal)


def launch_gui(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    start_minimized = any(a in ("--minimized", "--tray") for a in args)
    # Single-instance check: raise existing window if already running
    if _probe_existing_instance(gui_socket_path(), raise_window=True):
        return 0
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    prefs = load_ui_prefs()
    _apply_dark_palette(
        app,
        surface_style=str(prefs.get("surface_style", "true_black")),
        accent=prefs.get("accent_color") or SERIES_ACCENTS["predator"]["accent"],
    )
    app.setApplicationName("PredatorSense")
    app.setDesktopFileName("org.predatorsense.PredatorSense")
    win = PredatorSenseWindow()
    if not (start_minimized and win.tray_icon is not None and win.tray_icon.isVisible()):
        win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(launch_gui())

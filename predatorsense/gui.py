#!/usr/bin/env python3
"""PySide6 desktop GUI for PredatorSense Linux."""

from __future__ import annotations

import base64
import colorsys
from collections import OrderedDict
import importlib.resources
import io
import json
import math
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import (
    Property,
    QByteArray,
    QEasingCurve,
    QEvent,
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
    QGuiApplication,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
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

try:
    import numpy as _np
except ImportError:
    _np = None  # type: ignore[assignment]

try:
    from PIL import Image as _PilImage
except ImportError:
    _PilImage = None  # type: ignore[assignment]

from .ambient import AmbientSampler, scale_ambient_for_system
from .client import BackendClient
from .hotkey import gui_socket_path, is_hotkey_launch_enabled, set_hotkey_launch_enabled
from .protocol import POWER_MODES, RGB_MODES, PredatorSenseBackend
from .usb_hid import USB_RGB_EFFECTS, map_4zone_to_grid, map_4zone_to_n, map_auxiliary_colors

POLL_INTERVAL_MS = 2000

SERIES_ACCENTS: Dict[str, Dict[str, str]] = {
    "predator": {"accent": "#00C8EC", "tint": "#004450", "highlight": "#81ECFF", "label": "PREDATOR"},
    "nitro": {"accent": "#E11D48", "tint": "#2A0912", "highlight": "#FF3399", "label": "NITRO"},
    "triton": {"accent": "#0ED8CC", "tint": "#003E46", "highlight": "#78EAFF", "label": "TRITON"},
}

SURFACE_STYLES: Dict[str, Dict[str, str]] = {
    "true_black": {"label": "True Black (#000000)", "canvas": "#000000", "card": "#04080C", "tile": "#0A1016", "topbar": "#030508"},
    "obsidian": {"label": "Predator Obsidian (#071924)", "canvas": "#040B11", "card": "#071924", "tile": "#0B2230", "topbar": "#05121B"},
    "gunmetal": {"label": "Gunmetal (#0C1017)", "canvas": "#090C11", "card": "#0E131B", "tile": "#141B26", "topbar": "#0B0F15"},
}

ACCENT_PRESETS: List[Tuple[str, Optional[str]]] = [
    ("Series Default", None),
    ("Predator Cyan", "#00C8EC"),
    ("Nitro Crimson", "#E11D48"),
    ("Triton Teal", "#0ED8CC"),
    ("Mint Green", "#1EFF96"),
    ("Cyber Violet", "#A855F7"),
    ("Amber", "#F59E0B"),
]

_ANIMATIONS_ENABLED: bool = True


def _ui_prefs_path() -> Path:
    override = os.environ.get("PREDATORSENSE_UI_PREFS")
    if override:
        return Path(override)
    return Path.home() / ".config" / "predatorsense" / "ui_prefs.json"


def default_ui_prefs() -> Dict[str, Any]:
    return {
        "accent_color": None,
        "surface_style": "true_black",
        "animations_enabled": True,
        "density": "comfortable",
        "minimize_to_tray": True,
        "card_orders": {},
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


def load_ui_prefs() -> Dict[str, Any]:
    base = default_ui_prefs()
    path = _ui_prefs_path()
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                base.update({k: v for k, v in raw.items() if k in base})
                if not isinstance(base.get("card_orders"), dict):
                    base["card_orders"] = {}
    except Exception:
        pass
    return base


def save_ui_prefs(prefs: Dict[str, Any]) -> None:
    path = _ui_prefs_path()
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

MUSIC_THEMES: Dict[str, Optional[List[RGBTuple]]] = {
    "Auto (Album Cover)": None,
    "Predator Cyan": [(0, 100, 255), (0, 220, 255), (0, 255, 170), (160, 40, 255)],
    "Cyberpunk Neon": [(180, 0, 90), (255, 30, 130), (255, 140, 0), (255, 220, 0)],
    "Toxic Acid Green": [(0, 130, 80), (0, 255, 110), (150, 255, 30), (230, 255, 40)],
    "Electric Amber": [(200, 40, 0), (255, 140, 0), (255, 210, 0), (255, 255, 100)],
    "Synthwave Sunset": [(90, 0, 200), (200, 0, 255), (255, 0, 120), (255, 110, 30)],
    "Sunset Lo-Fi": [(120, 40, 180), (230, 80, 130), (255, 140, 60), (255, 205, 95)],
}

MUSIC_ANIMATION_MODES: Tuple[str, ...] = (
    "Dynamic Studio EQ",
    "Static Album Art",
    "Static Album Dominant",
    "Cyber Knight Rider",
    "Fluid Waterfall",
    "Ping-Pong Rebound",
    "Neon Cyber Wave",
    "Center Wave Ripple",
    "Lush Chroma Aurora",
    "Starlight Twinkle",
    "Euphoria Breath",
    "Bass WASD & Melodic",
    "Center Explosive Pulse",
    "Bass Drop EDM Strobe",
)

MUSIC_EQ_PRESETS: Dict[str, Tuple[float, float, float, float]] = {
    "Flat (1.0x)": (1.0, 1.0, 1.0, 1.0),
    "Bass Punch": (2.2, 1.2, 0.8, 0.8),
    "Vocal Focus": (0.8, 1.0, 2.2, 1.1),
    "Treble Shimmer": (0.8, 0.9, 1.2, 2.4),
}

MUSIC_PRESETS: Dict[str, Dict[str, Any]] = {
    "Static Album Cover": {
        "mode": "Static Album Art",
        "speed": 1.0,
        "flash": 0.0,
        "sensitivity": 1.0,
        "silence_threshold": 0.001,
        "band_gains": [1.0, 1.0, 1.0, 1.0],
        "theme": "Auto (Album Cover)",
        "zone_overrides": {},
    },
    "Bass Heavy EDM": {
        "mode": "Dynamic Studio EQ",
        "speed": 1.3,
        "flash": 0.40,
        "sensitivity": 1.35,
        "silence_threshold": 0.001,
        "band_gains": [2.2, 1.3, 0.9, 0.8],
        "theme": "Predator Cyan",
        "zone_overrides": {},
    },
    "Chill Lo-Fi / Ambient": {
        "mode": "Lush Chroma Aurora",
        "speed": 0.7,
        "flash": 0.05,
        "sensitivity": 1.0,
        "silence_threshold": 0.001,
        "band_gains": [1.1, 1.0, 1.0, 0.7],
        "theme": "Sunset Lo-Fi",
        "zone_overrides": {},
    },
    "Competitive Gaming WASD": {
        "mode": "Bass WASD & Melodic",
        "speed": 1.0,
        "flash": 0.20,
        "sensitivity": 1.15,
        "silence_threshold": 0.001,
        "band_gains": [1.0, 1.0, 1.0, 1.0],
        "theme": "Auto (Album Cover)",
        "zone_overrides": {0: (255, 0, 0)},
    },
    "Cyberpunk Synthwave": {
        "mode": "Neon Cyber Wave",
        "speed": 1.1,
        "flash": 0.25,
        "sensitivity": 1.2,
        "silence_threshold": 0.001,
        "band_gains": [1.4, 1.1, 1.1, 1.0],
        "theme": "Cyberpunk Neon",
        "zone_overrides": {},
    },
    "Vocal & Acoustic": {
        "mode": "Euphoria Breath",
        "speed": 1.0,
        "flash": 0.15,
        "sensitivity": 1.1,
        "silence_threshold": 0.001,
        "band_gains": [0.8, 1.2, 1.8, 1.2],
        "theme": "Electric Amber",
        "zone_overrides": {},
    },
}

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


def _hex_to_tint(hex_col: str) -> str:
    c = QColor(hex_col)
    if not c.isValid():
        return "#004450"
    return f"#{c.red() // 4:02X}{c.green() // 4:02X}{c.blue() // 4:02X}"


def build_stylesheet(
    series: str,
    accent_override: Optional[str] = None,
    surface_style: str = "true_black",
    density: str = "comfortable",
) -> str:
    """Return an authentic PredatorSense 5.x dark QSS stylesheet with chamfered/angular accents."""
    palette = SERIES_ACCENTS.get(series, SERIES_ACCENTS["predator"])
    accent = accent_override if (accent_override and QColor(accent_override).isValid()) else palette["accent"]
    tint = _hex_to_tint(accent) if accent_override else palette["tint"]
    surf = SURFACE_STYLES.get(surface_style, SURFACE_STYLES["true_black"])
    canvas_bg = surf["canvas"]
    card_bg = surf["card"]
    tile_bg = surf["tile"]
    topbar_bg = surf["topbar"]
    btn_pad = "5px 11px" if density == "compact" else "7px 14px"
    check_svg = (_assets_dir() / "checkbox-check.svg").as_posix()
    return f"""
QMainWindow, QWidget#RootCanvas, QScrollArea, QWidget#ScrollContent {{
    background-color: {canvas_bg};
    color: #FFFFFF;
    font-family: "Inter", "Noto Sans", "Segoe UI", sans-serif;
    font-size: 13px;
}}
QWidget {{
    color: #FFFFFF;
    background-color: transparent;
}}
QWidget#RootCanvas, QMainWindow, QDialog {{
    background-color: {canvas_bg};
}}
QAbstractScrollArea {{
    background-color: {canvas_bg};
}}
QDoubleSpinBox, QSpinBox {{
    background-color: {tile_bg};
    border: 1px solid #2C2C32;
    border-radius: 3px;
    padding: 4px 8px;
    color: #FFFFFF;
}}
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button,
QSpinBox::up-button, QSpinBox::down-button {{
    background-color: #1E1E24;
    border: none;
    width: 16px;
}}
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover,
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background-color: #2E2E36;
}}
QGroupBox {{
    background-color: {card_bg};
    border: 1px solid #25252C;
    border-radius: 3px;
    margin-top: 8px;
    padding-top: 10px;
    color: #C0C0C0;
    font-weight: 700;
    font-size: 11px;
    letter-spacing: 1.2px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    color: #C0C0C0;
}}
QFrame#Topbar {{
    background-color: {topbar_bg};
    border-bottom: 1px solid #1C2B36;
}}
QFrame#Sidebar {{
    background-color: {topbar_bg};
    border-right: 1px solid #1C2B36;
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
    border: 1px solid #1F2A33;
    border-radius: 3px;
}}
QFrame#MetricTile:hover {{
    border-color: {accent};
    background-color: #101A24;
}}
QFrame#SerialBadgeBox {{
    background-color: {tile_bg};
    border: 1px solid #27323D;
    border-radius: 3px;
}}
QFrame#SerialBadgeBox:hover {{
    border-color: {accent};
}}
QLabel#SerialValue {{
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 16px;
    font-weight: 700;
    letter-spacing: 1.2px;
    color: #FFFFFF;
}}
QFrame#HealthPill {{
    background-color: {tile_bg};
    border: 1px solid #25252C;
    border-radius: 3px;
}}
QLabel#StatusPill {{
    background-color: {tint};
    color: #81ECFF;
    border: 1px solid {accent};
    border-radius: 3px;
    padding: 4px 12px;
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.8px;
}}
QFrame#BannerWarn {{
    background-color: #161006;
    border: 1px solid #854D0E;
    border-radius: 3px;
}}
QFrame#BannerError {{
    background-color: #17090B;
    border: 1px solid #991B1B;
    border-radius: 3px;
}}
QLabel#BrandTitle {{
    font-size: 16px;
    font-weight: 800;
    letter-spacing: 2.2px;
    color: #FFFFFF;
}}
QLabel#PageTitle {{
    font-size: 20px;
    font-weight: 800;
    letter-spacing: 1.0px;
    color: #FFFFFF;
}}
QLabel#SectionTitle {{
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 1.4px;
    color: #CBD5E1;
}}
QLabel#MutedText {{
    font-size: 12px;
    color: #B0BAC5;
}}
QLabel#MonoLabel {{
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 13px;
    color: #F1F5F9;
}}
QLabel#MetricValue {{
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 21px;
    font-weight: 700;
    color: #FFFFFF;
}}
QLabel#SeriesBadge {{
    background-color: {tint};
    color: {accent};
    border: 1px solid {accent};
    border-radius: 2px;
    padding: 2px 7px;
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 1.0px;
}}
QPushButton {{
    background-color: {tile_bg};
    border: 1px solid #2C343D;
    border-radius: 3px;
    padding: {btn_pad};
    font-weight: 600;
    color: #E4E4E7;
}}
QPushButton:hover {{
    background-color: #16202A;
    border-color: {accent};
    color: #FFFFFF;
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
    font-weight: 800;
    letter-spacing: 0.5px;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: #81ECFF;
    border-color: #81ECFF;
    color: #000000;
}}
QPushButton#TurboBtn:checked {{
    background-color: #2A0912;
    border-color: #FF3399;
    color: #FFFFFF;
}}
QPushButton#NavBtn {{
    background-color: transparent;
    border: none;
    padding: 8px 14px;
    font-weight: 700;
    letter-spacing: 0.6px;
    color: #9CA3AF;
}}
QPushButton#NavBtn:hover {{
    color: #FFFFFF;
}}
QPushButton#NavBtn:checked {{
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
    color: #F4F4F5;
    border: 1px solid #2E2E36;
    selection-background-color: {tint};
    selection-color: #FFFFFF;
    outline: none;
}}
QComboBox QAbstractItemView::item {{
    background-color: #0A0A0D;
    color: #F4F4F5;
    padding: 5px 10px;
}}
QComboBox QAbstractItemView::item:selected,
QComboBox QAbstractItemView::item:hover {{
    background-color: {tint};
    color: #FFFFFF;
}}
QCheckBox {{
    spacing: 8px;
    color: #E4E4E7;
    background-color: transparent;
}}
QCheckBox:disabled {{
    color: #71717A;
}}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border: 1px solid #52525B;
    border-radius: 4px;
    background-color: #0A0A0D;
}}
QCheckBox::indicator:hover {{
    border-color: {accent};
    background-color: #141418;
}}
QCheckBox::indicator:checked {{
    background-color: {tint};
    border: 2px solid {accent};
    image: url("{check_svg}");
}}
QCheckBox::indicator:checked:hover {{
    background-color: {accent};
    border-color: {accent};
    image: url("{check_svg}");
}}
QCheckBox::indicator:disabled {{
    background-color: #09090B;
    border-color: #27272A;
}}
QCheckBox::indicator:checked:disabled {{
    background-color: #18181E;
    border-color: #3F3F46;
    image: url("{check_svg}");
}}
QLineEdit, QTextEdit, QPlainTextEdit {{
    background-color: #111115;
    border: 1px solid #2E2E36;
    border-radius: 5px;
    padding: 6px 8px;
    color: #F4F4F5;
    selection-background-color: {tint};
    selection-color: #FFFFFF;
}}
QMessageBox, QDialog {{
    background-color: #0A0A0D;
    color: #F4F4F5;
}}
QMessageBox QLabel, QDialog QLabel {{
    color: #F4F4F5;
    background-color: transparent;
}}
QToolTip {{
    background-color: #111115;
    color: #F4F4F5;
    border: 1px solid #2E2E36;
    padding: 4px 8px;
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
QTabWidget::pane {{
    border: 1px solid #222228;
    border-radius: 6px;
    background-color: #050507;
    padding: 8px;
}}
QTabBar::tab {{
    background-color: #0A0A0D;
    border: 1px solid #222228;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    padding: 8px 16px;
    margin-right: 4px;
    color: #A1A1AA;
    font-weight: 600;
}}
QTabBar::tab:selected {{
    background-color: {tint};
    border-color: {accent};
    color: #FFFFFF;
}}
QTabBar::tab:hover:!selected {{
    background-color: #141418;
    color: #F4F4F5;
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
    supported_effects: List[str] = field(default_factory=list)
    has_kbd_rgb: bool = False
    has_lightbar: bool = False
    lightbar_transport: Optional[str] = None
    supported_lightbar_effects: List[str] = field(default_factory=list)
    kbd_backlight_brightness: Optional[int] = None
    kbd_backlight_max: int = 100
    has_magkey: bool = False
    has_dynamic_lighting: bool = False
    supports_music_sync: bool = False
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


@dataclass
class AudioFrameState:
    """Real-time audio beat & 4-band spectrum snapshot for MusicalPredator sync."""

    overall_energy: float = 0.0
    smoothed_bands: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    is_beat: bool = False
    is_hard_kick: bool = False
    beat_strength: float = 0.0
    bpm_estimate: float = 120.0
    is_silent: bool = True


def _clamp_rgb(rgb: Sequence[int]) -> RGBTuple:
    return (
        max(0, min(255, int(rgb[0]))),
        max(0, min(255, int(rgb[1]))),
        max(0, min(255, int(rgb[2]))),
    )


def _blend_white(color: RGBTuple, factor: float, intensity: float = 1.0) -> RGBTuple:
    f = max(0.0, min(1.0, factor * intensity * 0.65))
    if f <= 0.001:
        return color
    return (
        min(255, round(color[0] + (255 - color[0]) * f)),
        min(255, round(color[1] + (255 - color[1]) * f)),
        min(255, round(color[2] + (255 - color[2]) * f)),
    )


def _scale_color(color: RGBTuple, factor: float) -> RGBTuple:
    f = max(0.0, min(1.5, factor))
    if f == 1.0:
        return color
    f_eff = f if f >= 1.0 else (f ** 0.85)
    return (
        min(255, max(0, round(color[0] * f_eff))),
        min(255, max(0, round(color[1] * f_eff))),
        min(255, max(0, round(color[2] * f_eff))),
    )


def _lerp_color(c1: RGBTuple, c2: RGBTuple, t: float) -> RGBTuple:
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    inv = 1.0 - t
    out: List[int] = []
    for i in range(3):
        if abs(c2[i] - c1[i]) <= 2:
            out.append(c2[i])
        else:
            out.append(max(0, min(255, round(c1[i] * inv + c2[i] * t))))
    return (out[0], out[1], out[2])


def _enhance_rgb_for_leds(r: int, g: int, b: int) -> RGBTuple:
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    s_b = min(1.0, s * 1.15 + 0.05) if s > 0.05 else s
    v_b = min(1.0, max(0.35, v * 1.10))
    rn, gn, bn = colorsys.hsv_to_rgb(h, s_b, v_b)
    return (max(0, min(255, round(rn * 255))), max(0, min(255, round(gn * 255))), max(0, min(255, round(bn * 255))))


class LinuxAudioMonitor:
    """PipeWire/PulseAudio (`parec`/`pw-record`/`pactl`) loopback audio & 4-band FFT analyzer."""

    SAMPLE_RATE = 48000
    BUFFER_SIZE = 1024

    def __init__(self) -> None:
        self.sensitivity: float = 1.15
        self.silence_threshold: float = 0.001
        self.band_gains: List[float] = [1.0, 1.0, 1.0, 1.0]
        self.device_name: Optional[str] = None
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._state = AudioFrameState()
        self._smoothed = [0.0, 0.0, 0.0, 0.0]
        self._peak_energy = 0.05
        self._peak_bands = [0.5, 0.4, 0.3, 0.1]
        self._energy_history: List[float] = []
        self._beat_intervals: List[float] = []
        self._last_beat_time = 0.0
        self._prev_fft: Any = None
        self.last_error: Optional[str] = None

        if _np is not None:
            freqs = _np.fft.rfftfreq(self.BUFFER_SIZE, 1.0 / self.SAMPLE_RATE)
            self._window = _np.hanning(self.BUFFER_SIZE)
            self._masks = (
                (freqs >= 20) & (freqs < 120),
                (freqs >= 120) & (freqs < 500),
                (freqs >= 500) & (freqs < 3500),
                (freqs >= 3500) & (freqs < 16000),
            )
        else:
            self._window = None
            self._masks = ()

    @staticmethod
    def list_sources() -> List[Tuple[str, str]]:
        """Discover PipeWire/PulseAudio sources, putting `.monitor` loopbacks first."""
        sources: List[Tuple[str, str]] = [("", "Auto (Default Loopback / Monitor)")]
        pactl = shutil.which("pactl")
        if not pactl:
            return sources
        try:
            out = subprocess.check_output([pactl, "list", "short", "sources"], text=True, timeout=2.0)
            monitors: List[Tuple[str, str]] = []
            inputs: List[Tuple[str, str]] = []
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                name = parts[1].strip()
                if ".monitor" in name:
                    monitors.append((name, f"Loopback: {name}"))
                else:
                    inputs.append((name, f"Input: {name}"))
            sources.extend(monitors)
            sources.extend(inputs)
        except Exception:
            pass
        return sources

    @staticmethod
    def is_capture_supported() -> bool:
        return bool(shutil.which("parec") or shutil.which("pw-record"))

    def _resolve_default_monitor(self) -> Optional[str]:
        pactl = shutil.which("pactl")
        if not pactl:
            return None
        try:
            sink = subprocess.check_output([pactl, "get-default-sink"], text=True, timeout=1.5).strip()
            if sink:
                return f"{sink}.monitor"
        except Exception:
            pass
        for name, _ in self.list_sources():
            if ".monitor" in name:
                return name
        return None

    def start(self, device_name: Optional[str] = None) -> bool:
        self.stop()
        self.device_name = device_name
        self.last_error = None
        parec = shutil.which("parec")
        pw_rec = shutil.which("pw-record")
        if not parec and not pw_rec:
            self.last_error = "Install `parec` (pulseaudio-utils/libpulse) or `pw-record` (pipewire) for live audio sync."
            return False

        target = device_name or self._resolve_default_monitor()
        if parec:
            cmd = [parec, f"--rate={self.SAMPLE_RATE}", "--channels=1", "--format=s16le", "--latency-msec=20"]
            if target:
                cmd.extend(["--device", target])
        else:
            cmd = [pw_rec, f"--rate={self.SAMPLE_RATE}", "--channels=1", "--format=s16", "--raw", "-"]

        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.last_error = str(exc)
            self._proc = None
            return False

        self._running = True
        self._thread = threading.Thread(target=self._read_loop, daemon=True, name="PredatorMusicAudio")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._thread and self._thread.is_alive() and threading.current_thread() != self._thread:
            self._thread.join(timeout=0.5)
        self._thread = None
        with self._lock:
            self._state = AudioFrameState()

    def get_state(self) -> AudioFrameState:
        with self._lock:
            return AudioFrameState(
                overall_energy=self._state.overall_energy,
                smoothed_bands=self._state.smoothed_bands,
                is_beat=self._state.is_beat,
                is_hard_kick=self._state.is_hard_kick,
                beat_strength=self._state.beat_strength,
                bpm_estimate=self._state.bpm_estimate,
                is_silent=self._state.is_silent,
            )

    def _read_loop(self) -> None:
        chunk_bytes = self.BUFFER_SIZE * 2
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        while self._running and proc.poll() is None:
            raw = proc.stdout.read(chunk_bytes)
            if not raw or len(raw) < chunk_bytes:
                break
            self._process_chunk(raw)

    def _process_chunk(self, raw: bytes) -> None:
        if _np is not None and self._window is not None:
            samples = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768.0
            rms = float(_np.sqrt(_np.mean(samples ** 2)))
        else:
            vals = struct.unpack(f"<{self.BUFFER_SIZE}h", raw)
            samples_py = [v / 32768.0 for v in vals]
            rms = math.sqrt(sum(x * x for x in samples_py) / len(samples_py))

        if rms < self.silence_threshold:
            with self._lock:
                self._smoothed = [0.0 if v * 0.70 < 0.01 else v * 0.70 for v in self._smoothed]
                self._state = AudioFrameState(
                    overall_energy=0.0,
                    smoothed_bands=(self._smoothed[0], self._smoothed[1], self._smoothed[2], self._smoothed[3]),
                    is_beat=False,
                    is_hard_kick=False,
                    beat_strength=0.0,
                    bpm_estimate=self._state.bpm_estimate,
                    is_silent=True,
                )
            self._prev_fft = None
            return

        if _np is not None and self._window is not None:
            fft_data = _np.abs(_np.fft.rfft(samples * self._window))
            raw_bands = [
                (float(_np.mean(fft_data[m])) if _np.any(m) else 0.0) * self.band_gains[idx]
                for idx, m in enumerate(self._masks)
            ]
            flux = float(_np.sum(_np.maximum(0.0, fft_data - self._prev_fft))) if self._prev_fft is not None else float(_np.sum(fft_data))
            self._prev_fft = fft_data
        else:
            # Pure-Python 4-band DFT energy fallback when numpy is absent
            n_win = 128
            step = len(samples_py) // n_win
            sub = [samples_py[i * step] for i in range(n_win)]
            raw_bands = []
            for idx, freq_hz in enumerate((70.0, 280.0, 1400.0, 6000.0)):
                w = 2.0 * math.pi * freq_hz / (self.SAMPLE_RATE / step)
                re_v = sum(s * math.cos(w * k) for k, s in enumerate(sub))
                im_v = sum(s * math.sin(w * k) for k, s in enumerate(sub))
                raw_bands.append(math.sqrt(re_v * re_v + im_v * im_v) * self.band_gains[idx])
            flux = sum(raw_bands)

        self._peak_energy = max(rms, self._peak_energy * 0.992, 0.02)
        for i in range(4):
            self._peak_bands[i] = max(raw_bands[i], self._peak_bands[i] * 0.992, 0.02)
        norm_energy = min(1.0, rms / self._peak_energy)
        norm_bands = [min(1.0, max(0.0, raw_bands[i] / (self._peak_bands[i] + 1e-5))) ** 1.35 for i in range(4)]

        punch = (norm_bands[0] * 3.2) + (norm_bands[1] * 1.6) + (flux * 0.001)
        self._energy_history.append(punch)
        if len(self._energy_history) > 45:
            self._energy_history.pop(0)

        now = time.monotonic()
        is_beat = False
        is_hard_kick = False
        beat_strength = 0.0
        if len(self._energy_history) >= 8:
            avg_e = sum(self._energy_history) / len(self._energy_history)
            var_e = sum((x - avg_e) ** 2 for x in self._energy_history) / len(self._energy_history)
            std_e = math.sqrt(var_e)
            threshold = avg_e + std_e * self.sensitivity
            if punch > threshold and (now - self._last_beat_time) > 0.16:
                is_beat = True
                interval = now - self._last_beat_time
                self._last_beat_time = now
                beat_strength = min(1.5, 0.7 + ((punch - threshold) / (std_e + 1e-4)) * 0.6)
                is_hard_kick = norm_bands[0] > 0.60 or beat_strength > 1.1
                if 0.25 <= interval <= 1.5:
                    self._beat_intervals.append(interval)
                    if len(self._beat_intervals) > 8:
                        self._beat_intervals.pop(0)

        bpm = round(60.0 / (sum(self._beat_intervals) / len(self._beat_intervals)), 1) if self._beat_intervals else 120.0
        alpha = 0.65
        for i in range(4):
            self._smoothed[i] = self._smoothed[i] * (1.0 - alpha) + norm_bands[i] * alpha

        with self._lock:
            self._state = AudioFrameState(
                overall_energy=norm_energy,
                smoothed_bands=(self._smoothed[0], self._smoothed[1], self._smoothed[2], self._smoothed[3]),
                is_beat=is_beat,
                is_hard_kick=is_hard_kick,
                beat_strength=beat_strength,
                bpm_estimate=bpm,
                is_silent=False,
            )


class LinuxMprisMonitor:
    """Query active MPRIS2 media players over session D-Bus and extract 4-zone album palettes."""

    _DEDICATED_PLAYERS = (
        "spotify",
        "spicetify",
        "cider",
        "vlc",
        "mpv",
        "rhythmbox",
        "strawberry",
        "elisa",
        "amberol",
        "lollypop",
        "deadbeef",
        "audacious",
    )

    def __init__(self) -> None:
        self._art_cache: "OrderedDict[str, List[RGBTuple]]" = OrderedDict()
        self._pending_urls: set[str] = set()
        self._cache_lock = threading.Lock()
        self._last_track = "No Media Playing"
        self._last_art_url = ""
        self._last_palette: Optional[List[RGBTuple]] = None

    @classmethod
    def _score_player(cls, bus_name: str, status: str, title: str, art_url: str) -> int:
        if not title:
            if status == "Playing" and art_url:
                low = bus_name.lower()
                score = 120
                if any(p in low for p in cls._DEDICATED_PLAYERS):
                    score += 20
                if "playerctld" in low:
                    score -= 5
                return score
            return -1
        low = bus_name.lower()
        score = 200 if status == "Playing" else (40 if status == "Paused" else 10)
        if art_url:
            score += 50
        if any(p in low for p in cls._DEDICATED_PLAYERS):
            score += 20
        if "playerctld" in low:
            score -= 5
        return score

    def get_cached_palette(self) -> Optional[List[RGBTuple]]:
        if not self._last_art_url:
            return None
        with self._cache_lock:
            pal = self._art_cache.get(self._last_art_url)
            if pal is not None:
                self._art_cache.move_to_end(self._last_art_url)
                self._last_palette = pal
            return pal

    def _fetch_art_async(self, art_url: str) -> None:
        with self._cache_lock:
            if art_url in self._art_cache or art_url in self._pending_urls:
                return
            self._pending_urls.add(art_url)

        def _worker() -> None:
            try:
                self._extract_palette(art_url)
            finally:
                with self._cache_lock:
                    self._pending_urls.discard(art_url)

        threading.Thread(target=_worker, daemon=True).start()

    def _resolve_candidates(self, candidates: List[Tuple[int, str, str, str]]) -> Tuple[str, Optional[List[RGBTuple]]]:
        candidates.sort(key=lambda item: item[0], reverse=True)
        _sc, track_lbl, art_url, _status = candidates[0]
        if not art_url:
            for _sc2, _lbl2, alt_art, alt_st in candidates[1:]:
                if alt_art and alt_st == "Playing":
                    art_url = alt_art
                    break
        self._last_track = track_lbl
        if art_url:
            self._last_art_url = art_url
            with self._cache_lock:
                cached = self._art_cache.get(art_url)
            if cached is not None:
                self._last_palette = cached
                return track_lbl, cached
            if art_url.startswith(("http://", "https://")):
                self._fetch_art_async(art_url)
                return track_lbl, self._last_palette
            pal = self._extract_palette(art_url)
            if pal is not None:
                self._last_palette = pal
            return track_lbl, pal
        return track_lbl, self._last_palette

    def _poll_playerctl(self) -> List[Tuple[int, str, str, str]]:
        candidates: List[Tuple[int, str, str, str]] = []
        pctl = shutil.which("playerctl")
        if not pctl:
            return candidates
        try:
            out = subprocess.check_output(
                [pctl, "-a", "metadata", "--format", "{{status}}\t{{title}}\t{{artist}}\t{{mpris:artUrl}}"],
                text=True,
                timeout=0.5,
            )
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) < 4:
                    continue
                status, title, artist, art_url = (p.strip() for p in parts[:4])
                sc = self._score_player("playerctl", status, title, art_url)
                if sc >= 0:
                    track_lbl = f"{title} — {artist}".strip(" —") if title else "Playing Media"
                    candidates.append((sc, track_lbl, art_url, status))
        except Exception:
            pass
        return candidates

    def poll_now_playing(self) -> Tuple[str, Optional[List[RGBTuple]]]:
        candidates: List[Tuple[int, str, str, str]] = []
        try:
            from gi.repository import Gio, GLib

            conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            names_v = conn.call_sync(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "ListNames",
                None,
                GLib.VariantType("(as)"),
                Gio.DBusCallFlags.NONE,
                400,
                None,
            )
            names = [n for n in names_v.unpack()[0] if n.startswith("org.mpris.MediaPlayer2.")]
            for bus_name in names:
                try:
                    props = conn.call_sync(
                        bus_name,
                        "/org/mpris/MediaPlayer2",
                        "org.freedesktop.DBus.Properties",
                        "GetAll",
                        GLib.Variant("(s)", ("org.mpris.MediaPlayer2.Player",)),
                        GLib.VariantType("(a{sv})"),
                        Gio.DBusCallFlags.NONE,
                        400,
                        None,
                    ).unpack()[0]
                except Exception:
                    continue
                status = str(props.get("PlaybackStatus", ""))
                meta = props.get("Metadata") or {}
                title = str(meta.get("xesam:title") or "").strip()
                artists = meta.get("xesam:artist") or []
                artist = ", ".join(str(a) for a in artists) if isinstance(artists, (list, tuple)) else str(artists or "")
                art_url = str(meta.get("mpris:artUrl") or "").strip()
                sc = self._score_player(bus_name, status, title, art_url)
                if sc >= 0:
                    if title:
                        track_lbl = f"{title} — {artist}".strip(" —")
                    else:
                        url_path = urllib.parse.urlparse(str(meta.get("xesam:url") or "")).path
                        track_lbl = os.path.basename(url_path) or "Playing Media"
                    candidates.append((sc, track_lbl, art_url, status))
        except Exception:
            candidates = self._poll_playerctl()

        if candidates:
            return self._resolve_candidates(candidates)
        return self._last_track, None

    @staticmethod
    def _rgb_dist_sq(c1: RGBTuple, c2: RGBTuple) -> int:
        return (c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2

    @staticmethod
    def _open_image_bytes(raw_bytes: bytes) -> Optional[Any]:
        if _PilImage is None:
            return None
        try:
            return _PilImage.open(io.BytesIO(raw_bytes))
        except Exception:
            # Fallback via Qt QImage for WebP/AVIF/SVG thumbnails from browsers
            qimg = QImage.fromData(raw_bytes)
            if qimg.isNull():
                return None
            qimg = qimg.convertToFormat(QImage.Format_RGBA8888)
            buf = bytes(qimg.bits())
            return _PilImage.frombytes("RGBA", (qimg.width(), qimg.height()), buf)

    def _extract_palette(self, art_url: str) -> Optional[List[RGBTuple]]:
        with self._cache_lock:
            if art_url in self._art_cache:
                self._art_cache.move_to_end(art_url)
                return self._art_cache[art_url]
        if _PilImage is None or not art_url:
            return None
        try:
            if art_url.startswith("data:image/"):
                _hdr, sep, b64_payload = art_url.partition(",")
                if not sep or not b64_payload:
                    return None
                raw_bytes = base64.b64decode(urllib.parse.unquote(b64_payload))
                img = self._open_image_bytes(raw_bytes)
            else:
                parsed = urllib.parse.urlparse(art_url)
                if parsed.scheme == "file":
                    fpath = urllib.parse.unquote(parsed.path)
                    try:
                        img = _PilImage.open(fpath)
                    except Exception:
                        img = self._open_image_bytes(Path(fpath).read_bytes())
                elif parsed.scheme in ("http", "https"):
                    req = urllib.request.Request(art_url, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=2.5) as resp:
                        img = self._open_image_bytes(resp.read())
                elif not parsed.scheme and os.path.isfile(art_url):
                    try:
                        img = _PilImage.open(art_url)
                    except Exception:
                        img = self._open_image_bytes(Path(art_url).read_bytes())
                else:
                    return None
            if img is None:
                return None

            with img:
                img.thumbnail((64, 64))
                if img.mode in ("RGBA", "LA", "PA"):
                    rgba = img.convert("RGBA")
                    bg = _PilImage.new("RGBA", rgba.size, (18, 18, 22, 255))
                    # Filter transparent pixels to avoid black-border dominance
                    alpha = rgba.getchannel("A")
                    if alpha.getextrema()[0] < 64:
                        px_iter = rgba.get_flattened_data() if hasattr(rgba, "get_flattened_data") else rgba.getdata()
                        opaque_px = [p[:3] for p in px_iter if p[3] >= 64]
                        if opaque_px:
                            small = _PilImage.new("RGB", (len(opaque_px), 1))
                            small.putdata(opaque_px)
                        else:
                            small = _PilImage.alpha_composite(bg, rgba).convert("RGB")
                    else:
                        small = _PilImage.alpha_composite(bg, rgba).convert("RGB")
                else:
                    small = img.convert("RGB")

                quant = small.quantize(colors=16)
                counts = quant.getcolors(maxcolors=256) or []
                pal = quant.getpalette() or []
                scored: List[Tuple[float, RGBTuple]] = []
                for cnt, idx in counts:
                    off = idx * 3
                    if off + 2 < len(pal):
                        r, g, b = pal[off], pal[off + 1], pal[off + 2]
                        _h, _sat, val = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                        chroma = (max(r, g, b) - min(r, g, b)) / 255.0
                        val_weight = 1.0 if 0.15 <= val <= 0.95 else 0.10
                        chroma_weight = 0.01 + 4.0 * (chroma ** 1.5)
                        score = float(cnt) * chroma_weight * val_weight
                        scored.append((score, _enhance_rgb_for_leds(r, g, b)))
                if not scored:
                    return None
                scored.sort(key=lambda item: item[0], reverse=True)

                chosen: List[RGBTuple] = []
                min_dist_sq = 36 * 36
                for _sc, col in scored:
                    if all(self._rgb_dist_sq(col, prev) >= min_dist_sq for prev in chosen):
                        chosen.append(col)
                        if len(chosen) == 3:
                            break

                z2 = chosen[0]
                z1 = (z2[0] * 3 // 4, z2[1] * 3 // 4, z2[2] * 3 // 4)
                is_achromatic = (max(z2) - min(z2)) <= 15
                if len(chosen) > 1:
                    z3 = chosen[1]
                elif is_achromatic:
                    z3 = (max(0, z2[0] - 32), max(0, z2[1] - 32), max(0, z2[2] - 32))
                else:
                    h2, s2, v2 = colorsys.rgb_to_hsv(z2[0] / 255.0, z2[1] / 255.0, z2[2] / 255.0)
                    r3, g3, b3 = colorsys.hsv_to_rgb((h2 + 0.12) % 1.0, max(0.35, s2), v2)
                    z3 = (round(r3 * 255), round(g3 * 255), round(b3 * 255))

                if len(chosen) > 2:
                    z4 = chosen[2]
                elif is_achromatic:
                    z4 = (max(0, z2[0] - 64), max(0, z2[1] - 64), max(0, z2[2] - 64))
                else:
                    h2, s2, v2 = colorsys.rgb_to_hsv(z2[0] / 255.0, z2[1] / 255.0, z2[2] / 255.0)
                    r4, g4, b4 = colorsys.hsv_to_rgb((h2 - 0.14) % 1.0, max(0.35, s2), v2)
                    z4 = (round(r4 * 255), round(g4 * 255), round(b4 * 255))

                res = [z1, z2, z3, z4]
                with self._cache_lock:
                    self._art_cache[art_url] = res
                    while len(self._art_cache) > 32:
                        self._art_cache.popitem(last=False)
                return res
        except Exception:
            return None


class MusicAnimationEngine:
    """Implements all 14 MusicalPredator audio-reactive and static album-art lighting modes."""

    def __init__(self) -> None:
        self.mode: str = "Dynamic Studio EQ"
        self.speed: float = 1.0
        self.flash_intensity: float = 0.20
        self.palette: List[RGBTuple] = list(MUSIC_THEMES["Predator Cyan"] or [])
        self.zone_overrides: Dict[int, Optional[RGBTuple]] = {}
        self._last: List[RGBTuple] = [(0, 0, 0)] * 4
        self._levels = [0.0, 0.0, 0.0, 0.0]
        self._peaks = [0.0, 0.0, 0.0, 0.0]
        self._pos = 0.0
        self._target_pos = 0.0
        self._dir = 1.0
        self._flow = 0.0
        self._phase = 0.0
        self._radius = 0.0
        self._wave_active = False
        self._env = 0.0
        self._outer_env = 0.0
        self._strobe_idx = 0
        self._strobes = [0.0, 0.0, 0.0, 0.0]
        self._twinkle_phases = [random.uniform(0.0, 6.28) for _ in range(4)]

    def reset_for_mode(self, mode: str) -> None:
        self.mode = mode

    def _decay_silence(self, dt: float) -> List[RGBTuple]:
        decay = math.exp(-14.0 * dt)
        out = [
            (0 if r * decay <= 1 else round(r * decay), 0 if g * decay <= 1 else round(g * decay), 0 if b * decay <= 1 else round(b * decay))
            for r, g, b in self._last
        ]
        self._last = out
        return out

    def step(self, st: AudioFrameState, dt: float) -> List[RGBTuple]:
        dt = max(0.0, min(0.25, dt))
        pal = self.palette if len(self.palette) == 4 else [(0, 100, 255), (0, 220, 255), (0, 255, 170), (160, 40, 255)]
        if self.mode == "Static Album Art":
            out = list(pal)
        elif self.mode == "Static Album Dominant":
            out = [pal[1]] * 4
        elif st.overall_energy < 0.05:
            self._env = max(0.0, self._env * math.exp(-14.0 * dt))
            self._outer_env = max(0.0, self._outer_env * math.exp(-14.0 * dt))
            self._levels = [max(0.0, v * math.exp(-14.0 * dt)) for v in self._levels]
            self._peaks = [max(0.0, v - 2.0 * dt) for v in self._peaks]
            if self.mode == "Dynamic Studio EQ":
                out = [_scale_color(pal[i], self._levels[i]) for i in range(4)]
                self._last = out
            else:
                out = self._decay_silence(dt)
        else:
            out = self._step_reactive(st, pal, dt)
            self._last = list(out)

        for idx, ov in self.zone_overrides.items():
            if ov is not None and 0 <= idx < 4:
                out[idx] = ov
        return out

    def _step_reactive(self, st: AudioFrameState, pal: List[RGBTuple], dt: float) -> List[RGBTuple]:
        gate = min(1.0, (st.overall_energy - 0.05) / 0.12)
        bands = st.smoothed_bands
        m = self.mode

        if m in ("Dynamic Studio EQ", "Bass WASD & Melodic"):
            punch = [float(bands[i]) ** (2.0 if m == "Bass WASD & Melodic" else 1.35) for i in range(4)]
            if st.is_beat:
                punch[0] = max(punch[0], 0.95 + st.beat_strength * 0.35)
                if m == "Dynamic Studio EQ":
                    punch[1] = max(punch[1], 0.85 + st.beat_strength * 0.30)
                else:
                    self._env = 1.15 + st.beat_strength * 0.35
            self._env = max(0.0, self._env * math.exp(-8.0 * dt))
            decay = math.exp(-8.5 * dt)
            res: List[RGBTuple] = []
            for i in range(4):
                self._levels[i] = punch[i] if punch[i] > self._levels[i] else max(0.0, self._levels[i] * decay)
                self._peaks[i] = self._levels[i] if self._levels[i] > self._peaks[i] else max(0.0, self._peaks[i] - 1.2 * dt)
                lvl = self._levels[i]
                if m == "Bass WASD & Melodic" and i > 0:
                    lvl = min(1.35, (punch[i] * 1.1 + self._env * 0.35) * gate)
                else:
                    lvl = min(1.35, max(0.18, lvl * 1.25))
                c = pal[i]
                if lvl > 0.80 and self.flash_intensity > 0.05:
                    c = _blend_white(c, (lvl - 0.80) * 0.7, self.flash_intensity)
                res.append(_scale_color(c, lvl))
            return res

        if m in ("Cyber Knight Rider", "Ping-Pong Rebound"):
            if st.is_beat or (m == "Ping-Pong Rebound" and st.is_hard_kick):
                self._env = 1.35 + st.beat_strength * 0.45 * self.flash_intensity
                self._target_pos += self._dir * (1.5 if m == "Ping-Pong Rebound" else 1.0)
                if self._target_pos >= 3.0:
                    self._target_pos, self._dir = 3.0, -1.0
                elif self._target_pos <= 0.0:
                    self._target_pos, self._dir = 0.0, 1.0
            self._pos += (self._target_pos - self._pos) * min(1.0, 22.0 * self.speed * dt)
            self._env = max(0.0, self._env * math.exp(-7.5 * dt))
            active_lvl = max(self._env, (st.overall_energy ** 1.4) * 0.55)
            res = []
            for i in range(4):
                val = math.exp(-((abs(i - self._pos)) ** 2) / (2.0 * 0.85 * 0.85))
                lvl = min(1.35, val * active_lvl * gate)
                c = _blend_white(pal[i], (active_lvl - 0.80) * 0.55, self.flash_intensity) if val > 0.80 and active_lvl > 0.80 else pal[i]
                res.append(_scale_color(c, lvl))
            return res

        if m in ("Fluid Waterfall", "Lush Chroma Aurora"):
            spd = ((st.overall_energy ** 1.6) * 3.8 if m == "Fluid Waterfall" else (st.overall_energy ** 1.3) * 0.9) * self.speed
            self._flow = (self._flow + spd * dt) % 4.0
            if st.is_beat:
                self._env = 1.30 + st.beat_strength * 0.40
            self._env = max(0.0, self._env * math.exp(-8.0 * dt))
            res = []
            for i in range(4):
                pos = (i - self._flow) % 4.0 if m == "Fluid Waterfall" else (self._flow + i * 0.9) % 4.0
                idx1 = int(pos)
                c = _lerp_color(pal[idx1], pal[(idx1 + 1) % 4], pos - idx1)
                if m == "Fluid Waterfall":
                    lvl = min(1.35, ((float(bands[i]) ** 1.8) * 0.70 + self._env * 0.45) * gate)
                else:
                    lvl = min(1.30, ((st.overall_energy ** 1.3) * 0.90 + self._env * 0.35) * gate)
                if self._env > 0.80 and self.flash_intensity > 0.05:
                    c = _blend_white(c, (self._env - 0.80) * 0.50, self.flash_intensity)
                res.append(_scale_color(c, lvl))
            return res

        if m in ("Neon Cyber Wave", "Euphoria Breath", "Starlight Twinkle"):
            bpm = max(60.0, min(180.0, st.bpm_estimate))
            freq = (bpm / 60.0) * math.pi * 2.0 * self.speed * (st.overall_energy ** 1.0)
            self._phase = (self._phase + freq * dt) % (math.pi * 2.0)
            if st.is_beat:
                self._env = 1.15 + st.beat_strength * 0.35
                if m == "Euphoria Breath":
                    self._phase = 0.0
            self._env = max(0.0, self._env * math.exp(-7.5 * dt))
            res = []
            for i in range(4):
                if m == "Starlight Twinkle":
                    self._twinkle_phases[i] = (self._twinkle_phases[i] + (2.1 + 0.6 * i) * self.speed * dt) % (math.pi * 2.0)
                    w = ((math.sin(self._twinkle_phases[i]) + 1.0) * 0.5) ** 2.0
                    shimmer = float(bands[i]) ** 1.8 if i >= 2 else 0.0
                    lvl = min(1.35, ((w * 0.50 + shimmer * 0.60) * (st.overall_energy ** 1.3) + self._env * 0.40) * gate)
                else:
                    off = (i * (math.pi / 2.0)) if m == "Neon Cyber Wave" else (0.0 if i in (1, 2) else -0.85)
                    w = ((math.sin(self._phase + off) + 1.0) * 0.5) ** 2.0
                    bf = (float(bands[i]) ** 1.6) if m == "Neon Cyber Wave" else 0.85
                    lvl = min(1.35, (w * bf + self._env * 0.40) * (st.overall_energy ** 1.4) * gate)
                c = _blend_white(pal[i], (self._env - 0.80) * 0.50, self.flash_intensity) if self._env > 0.80 else pal[i]
                res.append(_scale_color(c, lvl))
            return res

        if m in ("Center Wave Ripple", "Center Explosive Pulse"):
            if st.is_beat:
                self._radius = 0.0
                self._wave_active = True
                self._env = 1.35 + st.beat_strength * 0.50 * self.flash_intensity
                self._outer_env = 1.15 + st.beat_strength * 0.35 * self.flash_intensity
            if self._wave_active:
                self._radius += 9.0 * self.speed * dt
                if self._radius > 3.5:
                    self._wave_active = False
            self._env = max(0.0, self._env * math.exp(-8.8 * dt))
            self._outer_env = max(0.0, self._outer_env * math.exp(-7.5 * dt))
            dists = (1.5, 0.5, 0.5, 1.5)
            res = []
            for i in range(4):
                ring = math.exp(-((abs(dists[i] - self._radius)) ** 2) / 0.60) if (self._wave_active and m == "Center Wave Ripple") else 0.0
                comp = self._env if i in (1, 2) else self._outer_env
                lvl = min(1.35, (ring * 0.60 + comp) * gate)
                c = _blend_white(pal[i], (comp - 0.80) * 0.60, self.flash_intensity) if comp > 0.80 else pal[i]
                res.append(_scale_color(c, lvl))
            return res

        # Bass Drop EDM Strobe
        if st.is_beat:
            self._strobe_idx += 1
            boost = (1.55 if st.is_hard_kick else 1.30) + st.beat_strength * 0.35 * self.flash_intensity
            if self._strobe_idx % 2 == 0:
                self._strobes = [boost * 0.95, 0.0, boost, 0.0]
            else:
                self._strobes = [0.0, boost, 0.0, boost * 0.95]
        decay = math.exp(-8.8 * dt)
        self._strobes = [max(0.0, v * decay) for v in self._strobes]
        return [
            _scale_color(_blend_white(pal[i], (self._strobes[i] * gate - 0.70) * 0.75, self.flash_intensity) if self._strobes[i] * gate > 0.70 else pal[i], min(1.35, self._strobes[i] * gate))
            for i in range(4)
        ]


class PerKeyKeyboardWidget(QFrame):
    """Interactive 6x21 Per-Key RGB matrix keyboard widget."""

    def __init__(self, on_key_clicked: Optional[Callable[[int], None]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MetricTile")
        self._on_key_clicked = on_key_clicked
        self.colors: List[RGBTuple] = [(14, 165, 233)] * 126
        self._key_buttons: Dict[int, QPushButton] = {}
        self._key_groups: Dict[str, List[int]] = {"fn": [], "wasd": [], "arrow": [], "num": [], "main": []}

        grid = QGridLayout(self)
        grid.setContentsMargins(10, 10, 10, 10)
        grid.setSpacing(3)
        for row_idx, row_keys in enumerate(PERKEY_KEY_ROWS):
            for col_idx, label, group in row_keys:
                slot = row_idx * 21 + col_idx
                btn = QPushButton(label)
                btn.setMinimumHeight(28)
                btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                span = 3 if label == "SPACE" else (2 if label in ("BKSP", "ENTR", "SHFT", "RSHF", "CAPS") else 1)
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
        for slot, btn in self._key_buttons.items():
            r, g, b = self.colors[slot]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            fg = "#000000" if lum > 140 else "#F4F4F5"
            btn.setStyleSheet(
                f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid #2E2E36; "
                "border-radius: 3px; padding: 2px 3px; font-size: 10px; font-weight: 700;"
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
        perkey_hid_ready = bool(lighting.get("perkey_hid_ready") or any(d.supports_per_key for d in lighting_devices))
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
        supported_lb_effects = list(lighting.get("supported_lightbar_effects") or (["off", *RGB_MODES.keys()] if has_lightbar else []))
        supports_music_sync = bool(lighting.get("supports_music_sync") if "supports_music_sync" in lighting else (has_kbd_rgb or has_lightbar or keyboard_mode == "mono"))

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
                    toggle_states[key] = (int(val) <= 85) if isinstance(val, int) and not isinstance(val, bool) else (bool(val) if val is not None else None)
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
        gpu_mode = int(gpu_mode_raw) if isinstance(gpu_mode_raw, int) else None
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
            keyboard_mode=keyboard_mode,
            zone_count=zone_count,
            perkey_rgb=perkey_rgb,
            perkey_hid_ready=perkey_hid_ready,
            supported_effects=supported_effects,
            has_kbd_rgb=has_kbd_rgb,
            has_lightbar=has_lightbar,
            lightbar_transport=lightbar_transport,
            supported_lightbar_effects=supported_lb_effects,
            kbd_backlight_brightness=kbd_bright,
            kbd_backlight_max=kbd_max,
            has_magkey=bool(lighting.get("has_magkey", False)),
            has_dynamic_lighting=bool(lighting.get("has_dynamic_lighting", False)),
            supports_music_sync=supports_music_sync,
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
            supported_effects=(list(USB_RGB_EFFECTS.keys()) if perkey_fixture else (["off", *RGB_MODES.keys()] if has_kbd_rgb else [])),
            has_kbd_rgb=has_kbd_rgb,
            has_lightbar=has_lightbar,
            supported_lightbar_effects=["off", *RGB_MODES.keys()] if has_lightbar else [],
            supports_music_sync=has_kbd_rgb or has_lightbar,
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


def fade_in_widget(widget: Optional[QWidget], duration_ms: int = 180) -> None:
    """Smoothly fade a page or tab widget in, detaching the effect afterwards for X11/Wayland safety."""
    if widget is None:
        return
    prev = getattr(widget, "_fade_anim", None)
    if prev is not None and prev.state() == QPropertyAnimation.Running:
        prev.stop()
    if not _ANIMATIONS_ENABLED or not widget.isVisible():
        widget.setGraphicsEffect(None)
        return
    eff = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(eff)
    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(duration_ms)
    anim.setStartValue(0.25)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    anim.finished.connect(lambda: widget.setGraphicsEffect(None))
    widget._fade_anim = anim  # type: ignore[attr-defined]
    anim.start()


def _wire_tab_fade(tabs: QTabWidget, duration_ms: int = 160) -> None:
    """Attach a smooth fade-in transition whenever the active tab changes."""
    tabs.currentChanged.connect(lambda idx: fade_in_widget(tabs.widget(idx), duration_ms=duration_ms))


def _flash_copy_feedback(btn: QPushButton, text_to_copy: str, default_label: str, copied_label: str = "Copied ✓") -> None:
    """Copy text to clipboard and show brief inline feedback on the button."""
    cb = QApplication.clipboard()
    if cb is not None and text_to_copy:
        cb.setText(text_to_copy)
    btn.setText(copied_label)
    btn.setProperty("copied", True)
    QTimer.singleShot(1400, lambda: btn.setText(default_label) if btn else None)


class AnimatedToggle(QCheckBox):
    """Sleek pill toggle switch with smooth QPropertyAnimation thumb slide."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._thumb_pos = 1.0 if self.isChecked() else 0.0
        self._accent_color = QColor("#0EA5E9")
        self._anim = QPropertyAnimation(self, b"thumbPos", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.setFixedSize(44, 24)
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
        self._anim.stop()
        self._anim.setStartValue(self._thumb_pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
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

        if not self.isEnabled():
            track_bg = QColor("#121216")
            track_border = QColor("#27272A")
            thumb_col = QColor("#52525B")
        elif self._thumb_pos > 0.5:
            track_bg = QColor(self._accent_color.red(), self._accent_color.green(), self._accent_color.blue(), 65)
            track_border = self._accent_color
            thumb_col = QColor("#FAFAFA")
        else:
            track_bg = QColor("#14141A")
            track_border = QColor("#3F3F46")
            thumb_col = QColor("#A1A1AA")

        painter.setPen(QPen(track_border, 1.4))
        painter.setBrush(QBrush(track_bg))
        painter.drawRoundedRect(r, radius, radius)

        margin = 4.0
        d = r.height() - 2 * margin
        x = r.left() + margin + self._thumb_pos * (r.width() - 2 * margin - d)
        y = r.top() + margin
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(thumb_col))
        painter.drawEllipse(QRectF(x, y, d, d))
        painter.end()


class AnimatedTelemetryBar(QWidget):
    """Thin animated horizontal bar for thermal, RPM, or battery gauges."""

    def __init__(self, accent: str = "#0EA5E9", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._progress = 0.0
        self._bar_color = QColor(accent)
        self._anim = QPropertyAnimation(self, b"progress", self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.setFixedHeight(4)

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
        if abs(target - self._progress) < 0.01:
            self._progress = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(target)
        self._anim.start()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#1E1E26")))
        painter.drawRoundedRect(QRectF(0.0, 0.0, w, h), 2.0, 2.0)
        if self._progress > 0.0:
            fill_w = max(4.0, w * self._progress)
            painter.setBrush(QBrush(self._bar_color))
            painter.drawRoundedRect(QRectF(0.0, 0.0, fill_w, h), 2.0, 2.0)
        painter.end()


def _chamfer_path(rect: QRectF, tl: float = 0.0, tr: float = 0.0, br: float = 0.0, bl: float = 0.0) -> QPainterPath:
    """Build a sharp angular chamfered QPainterPath."""
    x1, y1, x2, y2 = rect.left(), rect.top(), rect.right(), rect.bottom()
    p = QPainterPath()
    p.moveTo(x1 + tl, y1)
    p.lineTo(x2 - tr, y1)
    if tr > 0:
        p.lineTo(x2, y1 + tr)
    p.lineTo(x2, y2 - br)
    if br > 0:
        p.lineTo(x2 - br, y2)
    p.lineTo(x1 + bl, y2)
    if bl > 0:
        p.lineTo(x1, y2 - bl)
    p.lineTo(x1, y1 + tl)
    p.closeSubpath()
    return p


class ChamferedTabButton(QPushButton):
    """PredatorSense 5.x topbar navigation tab with top-left 18x12 chamfer and cyan fade."""

    def __init__(self, text: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("NavBtn")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self._accent = QColor("#00C8EC")
        self._hovered = False
        self.setMinimumHeight(38)

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        path = _chamfer_path(r, tl=14.0, tr=2.0, br=2.0, bl=2.0)

        if self.isChecked():
            grad = QLinearGradient(r.topLeft(), r.bottomLeft())
            grad.setColorAt(0.0, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 65))
            grad.setColorAt(1.0, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 10))
            painter.fillPath(path, QBrush(grad))
            painter.setPen(QPen(self._accent, 1.5))
            painter.drawPath(path)
        elif self._hovered:
            painter.fillPath(path, QBrush(QColor(255, 255, 255, 14)))
            painter.setPen(QPen(QColor("#808080"), 1.0))
            painter.drawPath(path)
        else:
            painter.fillPath(path, QBrush(QColor(255, 255, 255, 4)))
            painter.setPen(QPen(QColor("#2A323A"), 1.0))
            painter.drawPath(path)
        painter.end()
        super().paintEvent(event)


class ChamferedModeButton(QPushButton):
    """PredatorSense 5.x chamfered operating mode card button."""

    def __init__(self, text: str, is_turbo: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self._is_turbo = is_turbo
        self._accent = QColor("#FF3399" if is_turbo else "#00C8EC")
        self._hovered = False
        self.setMinimumHeight(46)
        if is_turbo:
            self.setObjectName("TurboBtn")

    def set_accent(self, hex_color: str) -> None:
        if not self._is_turbo:
            self._accent = QColor(hex_color)
            self.update()

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        path = _chamfer_path(r, tl=13.0, tr=2.0, br=2.0, bl=2.0)

        if self.isChecked():
            grad = QLinearGradient(r.topLeft(), r.bottomLeft())
            dark_stop = QColor("#2A0912" if self._is_turbo else "#004450")
            bright_stop = QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 195)
            grad.setColorAt(0.0, dark_stop)
            grad.setColorAt(1.0, bright_stop)
            painter.fillPath(path, QBrush(grad))
            border_col = QColor("#FF66B2" if self._is_turbo else "#81ECFF")
            painter.setPen(QPen(border_col, 1.8))
            painter.drawPath(path)
        else:
            grad = QLinearGradient(r.topLeft(), r.bottomLeft())
            grad.setColorAt(0.0, QColor("#040608"))
            grad.setColorAt(1.0, QColor("#181D22" if self._hovered else "#101418"))
            painter.fillPath(path, QBrush(grad))
            painter.setPen(QPen(QColor(self._accent if self._hovered else "#2E363E"), 1.3))
            painter.drawPath(path)

        painter.setPen(QPen(QColor("#FFFFFF" if (self.isChecked() or self.isEnabled()) else "#52525B")))
        font = painter.font()
        font.setBold(True)
        font.setPointSize(10)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
        painter.setFont(font)
        painter.drawText(r, Qt.AlignCenter, self.text())
        painter.end()


class HexPillButton(QPushButton):
    """PredatorSense 5.x hexagonal pointed pill button for Fan Auto/Max/Custom."""

    def __init__(self, text: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self._accent = QColor("#00C8EC")
        self._hovered = False
        self.setMinimumHeight(36)

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        mid_y = r.center().y()
        cut = 9.0
        path = QPainterPath()
        path.moveTo(r.left() + cut, r.top())
        path.lineTo(r.right() - cut, r.top())
        path.lineTo(r.right(), mid_y)
        path.lineTo(r.right() - cut, r.bottom())
        path.lineTo(r.left() + cut, r.bottom())
        path.lineTo(r.left(), mid_y)
        path.closeSubpath()

        if self.isChecked():
            grad = QLinearGradient(r.topLeft(), r.bottomLeft())
            grad.setColorAt(0.0, self._accent)
            grad.setColorAt(1.0, QColor("#004450"))
            painter.fillPath(path, QBrush(grad))
            painter.setPen(QPen(QColor("#81ECFF"), 1.6))
            painter.drawPath(path)
        else:
            painter.fillPath(path, QBrush(QColor(255, 255, 255, 18 if self._hovered else 10)))
            painter.setPen(QPen(QColor(self._accent if self._hovered else "#323840"), 1.2))
            painter.drawPath(path)

        painter.setPen(QPen(QColor("#FFFFFF" if self.isEnabled() else "#52525B")))
        font = painter.font()
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.9)
        painter.setFont(font)
        painter.drawText(r, Qt.AlignCenter, self.text())
        painter.end()


class RadialArcGauge(QWidget):
    """PredatorSense 5.x 270-degree radial arc gauge with animated sweep and tick marks."""

    def __init__(self, accent: str = "#00C8EC", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._progress = 0.0
        self._value_text = "--"
        self._accent = QColor(accent)
        self._arc_color = QColor(accent)
        self._anim = QPropertyAnimation(self, b"progress", self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.setMinimumSize(108, 92)
        self.setFixedHeight(96)

    def _get_progress(self) -> float:
        return self._progress

    def _set_progress(self, val: float) -> None:
        self._progress = max(0.0, min(1.0, val))
        self.update()

    progress = Property(float, _get_progress, _set_progress)  # type: ignore[arg-type]

    def set_value(self, fraction: float, text: str, color: Optional[str] = None) -> None:
        self._value_text = text
        if color:
            self._arc_color = QColor(color)
        target = max(0.0, min(1.0, fraction))
        if not _ANIMATIONS_ENABLED or abs(target - self._progress) < 0.01:
            self._progress = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(target)
        self._anim.start()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        size = min(self.width(), self.height()) - 10.0
        cx, cy = self.width() / 2.0, self.height() / 2.0 + 4.0
        arc_rect = QRectF(cx - size / 2.0, cy - size / 2.0, size, size)
        outer_rect = arc_rect.adjusted(-5.0, -5.0, 5.0, 5.0)

        # Outer subtle Predator bracket arcs (#003E46)
        bracket_pen = QPen(QColor("#003E46"), 2.0)
        painter.setPen(bracket_pen)
        painter.drawArc(outer_rect, 150 * 16, 65 * 16)
        painter.drawArc(outer_rect, -35 * 16, 65 * 16)

        # Background 270-degree track (start 225 deg, sweep -270 deg clockwise)
        track_pen = QPen(QColor("#1A232C"), 7.0, Qt.SolidLine, Qt.FlatCap)
        painter.setPen(track_pen)
        painter.drawArc(arc_rect, 225 * 16, -270 * 16)

        # Segmented radial tick marks
        tick_pen = QPen(QColor("#2A3844"), 1.3)
        painter.setPen(tick_pen)
        rad_in = size / 2.0 - 9.0
        rad_out = size / 2.0 - 5.0
        for step in range(10):
            ang_deg = 225.0 - step * 30.0
            ang = math.radians(ang_deg)
            x1 = cx + rad_in * math.cos(ang)
            y1 = cy - rad_in * math.sin(ang)
            x2 = cx + rad_out * math.cos(ang)
            y2 = cy - rad_out * math.sin(ang)
            painter.drawLine(int(x1), int(y1), int(x2), int(y2))

        # Active sweep arc
        if self._progress > 0.005:
            span = -270.0 * self._progress
            grad = QLinearGradient(arc_rect.bottomLeft(), arc_rect.topRight())
            grad.setColorAt(0.0, QColor("#00B4FF"))
            grad.setColorAt(1.0, self._arc_color)
            val_pen = QPen(QBrush(grad), 7.5, Qt.SolidLine, Qt.RoundCap)
            painter.setPen(val_pen)
            painter.drawArc(arc_rect, 225 * 16, int(span * 16))

        # Center numeric readout
        painter.setPen(QPen(QColor("#FFFFFF")))
        font = painter.font()
        font.setFamily("JetBrains Mono")
        font.setBold(True)
        font.setPointSize(13 if len(self._value_text) <= 6 else 10)
        painter.setFont(font)
        painter.drawText(arc_rect, Qt.AlignCenter, self._value_text)
        painter.end()


class SectionCard(QFrame):
    """PredatorSense 5.x chamfered obsidian/cyan card with optional layout reorder buttons."""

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
        self._accent = QColor("#00C8EC")
        self._is_hero = object_name == "HeroCard"
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(16, 14, 16, 14)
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

    def set_reorder_visible(self, visible: bool) -> None:
        if self.btn_move_up is not None:
            self.btn_move_up.setVisible(visible)
        if self.btn_move_down is not None:
            self.btn_move_down.setVisible(visible)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        path = _chamfer_path(r, tl=2.0, tr=14.0, br=14.0, bl=2.0)
        grad = QLinearGradient(r.topLeft(), r.bottomRight())
        grad.setColorAt(0.0, QColor(4, 12, 16, 225))
        grad.setColorAt(1.0, QColor(0, 24, 28, 210))
        painter.fillPath(path, QBrush(grad))
        alpha = 180 if self._is_hero else 72
        painter.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), alpha), 1.2))
        painter.drawPath(path)

        # Corner deco tick
        tick_pen = QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 140), 2.0)
        painter.setPen(tick_pen)
        painter.drawLine(int(r.left() + 4), int(r.top() + 1), int(r.left() + 26), int(r.top() + 1))
        painter.end()


class TelemetryTile(QFrame):
    """PredatorSense 5.x telemetry tile featuring a 270° radial arc gauge + live status dot."""

    def __init__(self, title: str, icon_name: str, accent: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MetricTile")
        self.setMinimumWidth(165)
        self._accent = accent
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(16, 16)
        self._icon_name = icon_name
        title_lbl = QLabel(title.upper())
        title_lbl.setObjectName("SectionTitle")
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("font-size: 9px; color: #52525B;")
        top.addWidget(self.icon_lbl)
        top.addWidget(title_lbl)
        top.addStretch()
        top.addWidget(self.status_dot)
        layout.addLayout(top)

        self.gauge = RadialArcGauge(accent)
        layout.addWidget(self.gauge)

        # Kept for backwards compatibility with callers/tests
        self.value_lbl = QLabel("--")
        self.value_lbl.hide()

        self.sub_lbl = QLabel("")
        self.sub_lbl.setObjectName("MutedText")
        self.sub_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.sub_lbl)

        self.progress_bar = AnimatedTelemetryBar(accent)
        self.progress_bar.hide()

        self.set_accent(accent)

    def set_accent(self, color: str) -> None:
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
        self.value_lbl.setText(value)
        self.sub_lbl.setText(subtitle)
        self.sub_lbl.setVisible(bool(subtitle))
        dot_col = bar_color or value_color or (self._accent if value != "--" else "#3F3F46")
        self.status_dot.setStyleSheet(f"font-size: 9px; color: {dot_col};")
        short_val = value.replace(" RPM", "").replace("Sleeping", "IDLE")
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
        return "#EF4444"
    if temp_c >= 68:
        return "#F59E0B"
    return "#10B981"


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

    def _move(cid: str, delta: int) -> None:
        cur = _current_order()
        if cid not in cur:
            return
        idx = cur.index(cid)
        nxt = idx + delta
        if 0 <= nxt < len(cur):
            cur[idx], cur[nxt] = cur[nxt], cur[idx]
            _apply_card_order(layout, cards, cur)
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

    def _reset_order() -> None:
        _apply_card_order(layout, cards, list(default_order))
        prefs = load_ui_prefs()
        prefs.setdefault("card_orders", {}).pop(page_key, None)
        save_ui_prefs(prefs)

    btn_cust.toggled.connect(_toggle_cust)
    btn_reset.clicked.connect(_reset_order)

    saved_order = load_ui_prefs().get("card_orders", {}).get(page_key)
    if isinstance(saved_order, list) and saved_order:
        _apply_card_order(layout, cards, saved_order)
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

        self.lbl_active_mode_pill = QLabel("PROFILE: --")
        self.lbl_active_mode_pill.setObjectName("StatusPill")
        hdr_row.addWidget(self.lbl_active_mode_pill)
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
        root.addWidget(self.telem_card)

        # Quick Operating Mode Card
        self.power_card = SectionCard("Operating Profile", card_id="power")
        self.power_btn_layout = QHBoxLayout()
        self.power_btn_layout.setSpacing(8)
        self.power_group = QButtonGroup(self)
        self.power_card.vbox.addLayout(self.power_btn_layout)
        self.lbl_power_hint = QLabel("Select an active thermal profile.")
        self.lbl_power_hint.setObjectName("MutedText")
        self.power_card.vbox.addWidget(self.lbl_power_hint)
        root.addWidget(self.power_card)

        # Tabbed Summary Capabilities Card
        self.summary_card = SectionCard("System & Lighting Summary", card_id="summary")
        self.summary_tabs = QTabWidget()
        _wire_tab_fade(self.summary_tabs)

        self.tab_hw_summary = QWidget()
        self.summary_grid = QGridLayout(self.tab_hw_summary)
        self.summary_grid.setContentsMargins(8, 10, 8, 8)
        self.summary_grid.setHorizontalSpacing(24)
        self.summary_grid.setVerticalSpacing(8)
        self.summary_tabs.addTab(self.tab_hw_summary, "Hardware && Lighting")

        self.tab_cap_summary = QWidget()
        self.cap_grid = QGridLayout(self.tab_cap_summary)
        self.cap_grid.setContentsMargins(8, 10, 8, 8)
        self.cap_grid.setHorizontalSpacing(24)
        self.cap_grid.setVerticalSpacing(8)
        self.summary_tabs.addTab(self.tab_cap_summary, "Capabilities && Profiles")

        self.summary_card.vbox.addWidget(self.summary_tabs)
        root.addWidget(self.summary_card)

        root.addStretch()
        self._reorder_cards = {
            "telem": self.telem_card,
            "power": self.power_card,
            "summary": self.summary_card,
        }
        self.btn_customize_layout, self.btn_reset_layout = _wire_card_reorder(
            "overview", root, self._reorder_cards, ["telem", "power", "summary"], hdr_row
        )

    def update_state(self, snap: GuiSnapshot, accent: str) -> None:
        self._accent = accent
        self.lbl_model_sub.setText(
            f"{snap.sys_vendor} {snap.product_name}  •  Board {snap.board_name}  •  BIOS {snap.bios_version}"
        )
        mode_lbl = (snap.power_mode_labels.get(snap.power_mode or "", snap.power_mode or "--") if snap.power_mode else "OFFLINE").upper()
        self.lbl_active_mode_pill.setText(f"PROFILE: {mode_lbl}")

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

        if snap.cpu_temp_c is not None:
            c_col = _temp_color(snap.cpu_temp_c, accent)
            self.tile_cpu.set_reading(
                f"{snap.cpu_temp_c}°C",
                "Processor package",
                progress=min(1.0, max(0.0, snap.cpu_temp_c / 100.0)),
                bar_color=c_col,
            )
        else:
            self.tile_cpu.set_reading("--", "Sensor unavailable")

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
            b_col = "#10B981" if snap.battery_pct >= 30 else "#F59E0B"
            self.tile_bat.set_reading(
                f"{snap.battery_pct}%",
                f"{ac_txt}{lim_txt}".strip(" •"),
                progress=min(1.0, max(0.0, snap.battery_pct / 100.0)),
                bar_color=b_col,
            )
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
            fan_prog = min(1.0, max(0.0, (fan.rpm or 0) / 6000.0)) if fan.rpm is not None else None
            tile.set_reading(rpm_txt, f"Mode: {mode_txt}{pct_txt}", progress=fan_prog, bar_color=accent)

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

        # Summary grids (split cleanly across 2 sub-tabs)
        for grid in (self.summary_grid, self.cap_grid):
            while grid.count():
                item = grid.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()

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
        if snap.supports_music_sync:
            cap_flags.append("Music Sync")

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

        for grid, rows in ((self.summary_grid, hw_rows), (self.cap_grid, cap_rows)):
            for row_idx, (k, v) in enumerate(rows):
                kl = QLabel(k)
                kl.setObjectName("MutedText")
                vl = QLabel(v)
                vl.setObjectName("MonoLabel")
                vl.setWordWrap(True)
                grid.addWidget(kl, row_idx, 0)
                grid.addWidget(vl, row_idx, 1)
            grid.setColumnStretch(1, 1)


class PerformanceFansPage(QWidget):
    """Performance & Fans page: tabbed operating profiles, fan curves, and [OC_GPU] tuning."""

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
        self._fan_sliders: Dict[str, Tuple[QSlider, QLabel, QLabel, AnimatedTelemetryBar]] = {}
        self._rendered_fans: List[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        hdr_row = QHBoxLayout()
        hdr = QVBoxLayout()
        hdr.setSpacing(2)
        title = QLabel("Performance & Fans")
        title.setObjectName("PageTitle")
        sub = QLabel("Configure thermal power limits, custom fan targets, and GPU overclocking.")
        sub.setObjectName("MutedText")
        hdr.addWidget(title)
        hdr.addWidget(sub)
        hdr_row.addLayout(hdr)
        hdr_row.addStretch()
        root.addLayout(hdr_row)

        self.perf_tabs = QTabWidget()
        _wire_tab_fade(self.perf_tabs)
        root.addWidget(self.perf_tabs, 1)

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
        for fmode, label in (("auto", "AUTO"), ("turbo", "MAX / TURBO"), ("custom", "CUSTOM")):
            btn = HexPillButton(label)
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
        self.btn_apply_fans = QPushButton("Apply Fan Speeds")
        self.btn_apply_fans.setObjectName("PrimaryBtn")
        self.btn_apply_fans.clicked.connect(lambda: self._handle_fan_mode("custom"))
        apply_row.addWidget(self.btn_apply_fans)
        self.fan_card.vbox.addLayout(apply_row)
        therm_lay.addWidget(self.fan_card)
        therm_lay.addStretch()
        self.perf_tabs.addTab(self.tab_thermal, "Power && Fans")

        self._reorder_cards = {"power": self.power_card, "fans": self.fan_card}
        self.btn_customize_layout, self.btn_reset_layout = _wire_card_reorder(
            "performance", therm_lay, self._reorder_cards, ["power", "fans"], hdr_row
        )

        # Tab 1: Graphics & Tuning
        self.tab_oc = QWidget()
        oc_lay = QVBoxLayout(self.tab_oc)
        oc_lay.setContentsMargins(6, 10, 6, 6)
        oc_lay.setSpacing(14)

        self.oc_card = SectionCard("Graphics & Factory Overclock Profiles")
        self.oc_grid = QGridLayout()
        self.oc_grid.setHorizontalSpacing(24)
        self.oc_grid.setVerticalSpacing(6)
        self.oc_card.vbox.addLayout(self.oc_grid)
        self.oc_card.hide()
        oc_lay.addWidget(self.oc_card)

        self.oc_empty_card = SectionCard("Graphics & Tuning Status")
        self.lbl_oc_empty = QLabel("Your laptop uses standard factory graphics clocks.")
        self.lbl_oc_empty.setObjectName("MutedText")
        self.oc_empty_card.vbox.addWidget(self.lbl_oc_empty)
        oc_lay.addWidget(self.oc_empty_card)
        oc_lay.addStretch()
        self.perf_tabs.addTab(self.tab_oc, "Graphics && Tuning")

    def _handle_fan_mode(self, mode: str) -> None:
        if mode == "custom":
            speeds = {k: sld.value() for k, (sld, _, _, _) in self._fan_sliders.items()}
            self._on_fan_mode("custom", speeds)
        else:
            self._on_fan_mode(mode, None)

    def update_state(self, snap: GuiSnapshot) -> None:
        accent = SERIES_ACCENTS.get(snap.series, SERIES_ACCENTS["predator"])["accent"]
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
                btn = ChamferedModeButton(lbl, is_turbo=(m == "turbo"))
                btn.clicked.connect(lambda checked, mode=m: self._on_power_mode(mode))
                self.power_group.addButton(btn)
                self._power_buttons[m] = btn
                self.power_grid.addWidget(btn, idx // 5, idx % 5)
            self._rendered_sig = sig

        self.power_card.setVisible(bool(modes) or snap.driver_loaded)
        for m, btn in self._power_buttons.items():
            btn.setEnabled(snap.writable)
            btn.setChecked(m == snap.power_mode)

        # OC_GPU & Detected GPU table
        has_oc = bool(snap.oc_gpu_offsets or snap.gpus or snap.oc_cpu_supported or snap.oc_pl_cpu_supported)
        if has_oc:
            while self.oc_grid.count():
                item = self.oc_grid.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            row_idx = 0
            for g in snap.gpus:
                gl = QLabel(f"GPU ({g.get('card', 'drm')})")
                gl.setObjectName("MutedText")
                role_tag = "dGPU" if g.get("is_dgpu") else "iGPU"
                gv = QLabel(
                    f"{role_tag}  •  {g.get('vendor_id')}:{g.get('device_id')}  •  "
                    f"status={g.get('runtime_status', 'unknown')}"
                )
                gv.setObjectName("MonoLabel")
                self.oc_grid.addWidget(gl, row_idx, 0)
                self.oc_grid.addWidget(gv, row_idx, 1)
                row_idx += 1
            for prof, (core, vram) in snap.oc_gpu_offsets.items():
                pl = QLabel(f"OC [{prof.upper()}]")
                pl.setObjectName("MutedText")
                vl = QLabel(f"Core {core:+d} MHz   |   VRAM {vram:+d} MHz")
                vl.setObjectName("MonoLabel")
                self.oc_grid.addWidget(pl, row_idx, 0)
                self.oc_grid.addWidget(vl, row_idx, 1)
                row_idx += 1
            if snap.oc_cpu_supported or snap.oc_pl_cpu_supported:
                cl = QLabel("CPU Tuning")
                cl.setObjectName("MutedText")
                cv = QLabel(f"CPU OC={snap.oc_cpu_supported}  |  Power Limit={snap.oc_pl_cpu_supported}")
                cv.setObjectName("MonoLabel")
                self.oc_grid.addWidget(cl, row_idx, 0)
                self.oc_grid.addWidget(cv, row_idx, 1)
            self.oc_grid.setColumnStretch(1, 1)
            self.oc_card.show()
            self.oc_empty_card.hide()
        else:
            self.oc_card.hide()
            self.oc_empty_card.show()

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
                bar = AnimatedTelemetryBar(accent)
                bar.setFixedWidth(72)
                sld.valueChanged.connect(lambda v, l=pct_lbl: l.setText(f"{v}%"))
                self.sliders_grid.addWidget(name_lbl, row, 0)
                self.sliders_grid.addWidget(sld, row, 1)
                self.sliders_grid.addWidget(pct_lbl, row, 2)
                self.sliders_grid.addWidget(rpm_lbl, row, 3)
                self.sliders_grid.addWidget(bar, row, 4)
                self._fan_sliders[fan.key] = (sld, pct_lbl, rpm_lbl, bar)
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
                sld, _, rpm_lbl, bar = self._fan_sliders[fan.key]
                sld.setEnabled(snap.writable)
                rpm_lbl.setText(f"{fan.rpm} RPM" if fan.rpm is not None else "-- RPM")
                bar.set_value(min(1.0, max(0.0, (fan.rpm or 0) / 6000.0)), accent)


class LightingPage(QWidget):
    """Lighting page adapting to Per-Key RGB, 4/3-Zone RGB, Mono LED, Lightbar, and MusicalPredator."""

    def __init__(self, adapter: GuiBackendAdapter, on_error: Callable[[Exception], None], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.adapter = adapter
        self._on_error = on_error
        self.zone_colors: List[RGBTuple] = [(14, 165, 233)] * 4
        self.perkey_paint_color: RGBTuple = (14, 165, 233)
        self.lightbar_color: RGBTuple = (14, 165, 233)
        self.lightbar_zones: List[RGBTuple] = [(14, 165, 233), (168, 85, 247)]
        self._leds_path: Optional[str] = None
        self._snap: Optional[GuiSnapshot] = None
        self._rendered_effects_sig: Tuple[str, ...] = ()
        self._rendered_lb_effects_sig: Tuple[str, ...] = ()

        # MusicalPredator sync state
        self.audio_monitor = LinuxAudioMonitor()
        self.mpris_monitor = LinuxMprisMonitor()
        self.music_engine = MusicAnimationEngine()
        self._music_active = False
        self._audio_capture_active = False
        self._music_last_tick = time.monotonic()
        self._music_last_mpris = 0.0
        self._music_last_zones: Optional[List[RGBTuple]] = None
        self._music_zone_locks: Dict[int, Optional[RGBTuple]] = {0: None, 1: None, 2: None, 3: None}
        self.music_timer = QTimer(self)
        self.music_timer.setInterval(50)  # 20 FPS adaptive sync
        self.music_timer.timeout.connect(self._tick_music_sync)

        # Ambient Light (M3 Tonal Spot) state
        self.ambient_sampler = AmbientSampler(smoothing=0.35, cols=21, rows=6)
        self._ambient_active = False
        self.ambient_timer = QTimer(self)
        self.ambient_timer.setInterval(125)  # 8 Hz ambient sampling
        self.ambient_timer.timeout.connect(self._tick_ambient_sync)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        hdr = QVBoxLayout()
        hdr.setSpacing(2)
        title = QLabel("Lighting")
        title.setObjectName("PageTitle")
        sub = QLabel("Customize keyboard zones, per-key colors, chassis lightbar, and audio-reactive sync.")
        sub.setObjectName("MutedText")
        hdr.addWidget(title)
        hdr.addWidget(sub)
        root.addLayout(hdr)

        # Hardware inventory card
        self.dev_card = SectionCard("Keyboard & Lightbar")
        self.lbl_devices = QLabel("Checking lighting hardware...")
        self.lbl_devices.setObjectName("MonoLabel")
        self.lbl_devices.setWordWrap(True)
        self.dev_card.vbox.addWidget(self.lbl_devices)
        root.addWidget(self.dev_card)

        self.lighting_tabs = QTabWidget()
        _wire_tab_fade(self.lighting_tabs)
        root.addWidget(self.lighting_tabs, 1)

        self.tab_effects = QWidget()
        tab_eff_lay = QVBoxLayout(self.tab_effects)
        tab_eff_lay.setContentsMargins(6, 10, 6, 6)
        tab_eff_lay.setSpacing(12)

        # Kernel Mono Backlight brightness
        self.kbd_led_card = SectionCard("Keyboard Backlight Brightness")
        led_row = QHBoxLayout()
        self.sld_led_bright = QSlider(Qt.Horizontal)
        self.sld_led_bright.setRange(0, 100)
        self.lbl_led_bright = QLabel("--")
        self.lbl_led_bright.setObjectName("MonoLabel")
        self.lbl_led_bright.setMinimumWidth(64)
        self.sld_led_bright.valueChanged.connect(lambda v: self.lbl_led_bright.setText(f"{v}"))
        self.btn_apply_led = QPushButton("Set Brightness")
        self.btn_apply_led.setObjectName("PrimaryBtn")
        self.btn_apply_led.clicked.connect(self._apply_kbd_led)
        led_row.addWidget(self.sld_led_bright, 1)
        led_row.addWidget(self.lbl_led_bright)
        led_row.addWidget(self.btn_apply_led)
        self.kbd_led_card.vbox.addLayout(led_row)

        led_quick = QHBoxLayout()
        for pct_q in (0, 25, 50, 75, 100):
            qb = QPushButton("Off" if pct_q == 0 else f"{pct_q}%")
            qb.clicked.connect(lambda _c=False, p=pct_q: self._apply_kbd_led_pct(p))
            led_quick.addWidget(qb)
        led_quick.addStretch()
        self.kbd_led_card.vbox.addLayout(led_quick)
        self.kbd_led_card.hide()
        tab_eff_lay.addWidget(self.kbd_led_card)

        # Keyboard RGB Controller Card (4-zone / 3-zone / USB effects)
        self.rgb_card = SectionCard("Keyboard RGB Effects & Zones")
        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        top_row.addWidget(QLabel("Effect:"))
        self.cmb_mode = QComboBox()
        for m in RGB_MODES:
            self.cmb_mode.addItem(m.replace("_", " ").title(), m)
        self.cmb_mode.currentIndexChanged.connect(self._sync_rgb_ui_state)
        top_row.addWidget(self.cmb_mode)

        top_row.addWidget(QLabel("Direction:"))
        self.cmb_dir = QComboBox()
        self.cmb_dir.addItem("Right to Left", "rtl")
        self.cmb_dir.addItem("Left to Right", "ltr")
        self.cmb_dir.addItem("None", "none")
        top_row.addWidget(self.cmb_dir)

        self.chk_sync = QCheckBox("Sync All Zones")
        self.chk_sync.setChecked(True)
        top_row.addWidget(self.chk_sync)
        top_row.addStretch()
        self.rgb_card.vbox.addLayout(top_row)

        self.zones_widget = QWidget()
        zones_row = QHBoxLayout(self.zones_widget)
        zones_row.setContentsMargins(0, 0, 0, 0)
        zones_row.setSpacing(8)
        self.zone_btns: List[QPushButton] = []
        for idx in range(4):
            zb = QPushButton(f"Zone {idx + 1}")
            zb.clicked.connect(lambda _c=False, i=idx: self._pick_color(i))
            self.zone_btns.append(zb)
            zones_row.addWidget(zb)
        self.rgb_card.vbox.addWidget(self.zones_widget)

        swatch_grid = QGridLayout()
        swatch_grid.setSpacing(6)
        lbl_sw = QLabel("Quick Palette:")
        lbl_sw.setObjectName("MutedText")
        swatch_grid.addWidget(lbl_sw, 0, 0)
        for idx, (sname, srgb) in enumerate(PREDATOR_COLOR_SWATCHES):
            sb = QPushButton(sname)
            sb.setStyleSheet(
                f"border-left: 4px solid rgb({srgb[0]},{srgb[1]},{srgb[2]}); padding: 4px 8px;"
            )
            sb.clicked.connect(lambda _c=False, c=srgb: self._apply_quick_swatch(c))
            swatch_grid.addWidget(sb, idx // 3, (idx % 3) + 1)
        swatch_grid.setColumnStretch(4, 1)
        self.rgb_card.vbox.addLayout(swatch_grid)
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
        tab_eff_lay.addWidget(self.rgb_card)
        tab_eff_lay.addStretch()
        self.lighting_tabs.addTab(self.tab_effects, "Effects && Zones")

        # Interactive Per-Key RGB Editor Tab (only shown when per-key RGB is detected)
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
        self.perkey_card.vbox.addWidget(self.perkey_widget)

        pk_apply_row = QHBoxLayout()
        pk_apply_row.addStretch()
        self.btn_apply_perkey = QPushButton("Apply Per-Key Matrix")
        self.btn_apply_perkey.setObjectName("PrimaryBtn")
        self.btn_apply_perkey.clicked.connect(self._apply_perkey_matrix)
        pk_apply_row.addWidget(self.btn_apply_perkey)
        self.perkey_card.vbox.addLayout(pk_apply_row)
        tab_pk_lay.addWidget(self.perkey_card)
        tab_pk_lay.addStretch()
        self._perkey_tab_idx = self.lighting_tabs.addTab(self.tab_perkey, "Per-Key Matrix")

        # Lightbar / Chassis Accent Tab (EC\ACPI2 & USB Lightbar)
        self.tab_lightbar = QWidget()
        tab_lb_lay = QVBoxLayout(self.tab_lightbar)
        tab_lb_lay.setContentsMargins(6, 10, 6, 6)
        self.lb_card = SectionCard("Chassis Lightbar & Logo")
        lb_row = QHBoxLayout()
        lb_row.setSpacing(10)
        lb_row.addWidget(QLabel("Mode:"))
        self.cmb_lb_mode = QComboBox()
        for val, lbl in LIGHTBAR_MODES:
            self.cmb_lb_mode.addItem(lbl, val)
        self.cmb_lb_mode.setCurrentIndex(1)
        lb_row.addWidget(self.cmb_lb_mode)

        lb_row.addWidget(QLabel("Dir:"))
        self.cmb_lb_dir = QComboBox()
        self.cmb_lb_dir.addItem("RTL", "rtl")
        self.cmb_lb_dir.addItem("LTR", "ltr")
        self.cmb_lb_dir.addItem("None", "none")
        lb_row.addWidget(self.cmb_lb_dir)

        self.btn_lb_color = QPushButton("Color")
        self.btn_lb_color.clicked.connect(self._pick_lb_color)
        lb_row.addWidget(self.btn_lb_color)

        self.chk_lb_zones = QCheckBox("Split L/R Zones")
        lb_row.addWidget(self.chk_lb_zones)

        self.btn_lb_z1 = QPushButton("Left")
        self.btn_lb_z1.clicked.connect(lambda: self._pick_lb_zone(0))
        self.btn_lb_z2 = QPushButton("Right")
        self.btn_lb_z2.clicked.connect(lambda: self._pick_lb_zone(1))
        lb_row.addWidget(self.btn_lb_z1)
        lb_row.addWidget(self.btn_lb_z2)

        lb_row.addWidget(QLabel("Br:"))
        self.sld_lb_bright = QSlider(Qt.Horizontal)
        self.sld_lb_bright.setRange(0, 100)
        self.sld_lb_bright.setValue(100)
        lb_row.addWidget(self.sld_lb_bright, 1)

        lb_row.addWidget(QLabel("Spd:"))
        self.sld_lb_speed = QSlider(Qt.Horizontal)
        self.sld_lb_speed.setRange(0, 9)
        self.sld_lb_speed.setValue(5)
        lb_row.addWidget(self.sld_lb_speed)

        self.btn_apply_lb = QPushButton("Apply Lightbar")
        self.btn_apply_lb.setObjectName("PrimaryBtn")
        self.btn_apply_lb.clicked.connect(self._apply_lightbar)
        lb_row.addWidget(self.btn_apply_lb)
        self.lb_card.vbox.addLayout(lb_row)
        tab_lb_lay.addWidget(self.lb_card)
        tab_lb_lay.addStretch()
        self._lightbar_tab_idx = self.lighting_tabs.addTab(self.tab_lightbar, "Chassis Lightbar")

        # Audio & Media Reactive Sync Tab
        self.tab_music = QWidget()
        tab_mus_lay = QVBoxLayout(self.tab_music)
        tab_mus_lay.setContentsMargins(6, 10, 6, 6)
        self.music_card = SectionCard("Music & Audio Sync")
        m_top = QHBoxLayout()
        m_top.setSpacing(10)
        self.btn_music_toggle = QPushButton("Start Music Sync")
        self.btn_music_toggle.setObjectName("PrimaryBtn")
        self.btn_music_toggle.setCheckable(True)
        self.btn_music_toggle.clicked.connect(self._toggle_music_sync)
        m_top.addWidget(self.btn_music_toggle)

        cap_status = "Audio capture ready" if LinuxAudioMonitor.is_capture_supported() else "Install parec or pw-record for live audio sync (album art still works)"
        self.lbl_music_status = QLabel(f"Ready  •  {cap_status}")
        self.lbl_music_status.setObjectName("MonoLabel")
        self.lbl_music_status.setWordWrap(True)
        m_top.addWidget(self.lbl_music_status, 1)

        self._music_pal_chips: List[QFrame] = []
        for _ in range(4):
            chip = QFrame()
            chip.setFixedSize(18, 18)
            chip.setStyleSheet("background-color: #18181E; border: 1px solid #2C343D; border-radius: 3px;")
            self._music_pal_chips.append(chip)
            m_top.addWidget(chip)
        self.music_card.vbox.addLayout(m_top)

        m_cfg = QGridLayout()
        m_cfg.setHorizontalSpacing(12)
        m_cfg.setVerticalSpacing(8)
        m_cfg.addWidget(QLabel("Mode"), 0, 0)
        self.cmb_music_mode = QComboBox()
        for mm in MUSIC_ANIMATION_MODES:
            self.cmb_music_mode.addItem(mm, mm)
        self.cmb_music_mode.currentIndexChanged.connect(self._sync_music_params)
        m_cfg.addWidget(self.cmb_music_mode, 0, 1)

        m_cfg.addWidget(QLabel("Palette"), 0, 2)
        self.cmb_music_theme = QComboBox()
        for mt in MUSIC_THEMES:
            self.cmb_music_theme.addItem(mt, mt)
        self.cmb_music_theme.currentIndexChanged.connect(self._sync_music_params)
        m_cfg.addWidget(self.cmb_music_theme, 0, 3)

        m_cfg.addWidget(QLabel("Preset"), 1, 0)
        self.cmb_music_preset = QComboBox()
        for mp in MUSIC_PRESETS:
            self.cmb_music_preset.addItem(mp, mp)
        m_cfg.addWidget(self.cmb_music_preset, 1, 1)
        btn_apply_mp = QPushButton("Load Preset")
        btn_apply_mp.clicked.connect(self._apply_music_preset)
        m_cfg.addWidget(btn_apply_mp, 1, 2)

        self.chk_music_aux = QCheckBox("Sync Lightbar / Logo")
        self.chk_music_aux.setChecked(True)
        m_cfg.addWidget(self.chk_music_aux, 1, 3)

        m_cfg.addWidget(QLabel("Audio Source"), 2, 0)
        self.cmb_audio_src = QComboBox()
        self._refresh_audio_sources()
        m_cfg.addWidget(self.cmb_audio_src, 2, 1, 1, 2)
        btn_ref_audio = QPushButton("Refresh Sources")
        btn_ref_audio.clicked.connect(self._refresh_audio_sources)
        m_cfg.addWidget(btn_ref_audio, 2, 3)
        self.music_card.vbox.addLayout(m_cfg)

        m_sl = QGridLayout()
        m_sl.setHorizontalSpacing(12)
        m_sl.setVerticalSpacing(6)
        self.sld_m_speed, self.lbl_m_speed = self._make_music_slider(m_sl, 0, "Speed", 2, 30, 10, lambda v: f"{v/10:.1f}x")
        self.sld_m_flash, self.lbl_m_flash = self._make_music_slider(m_sl, 1, "Transient Flash", 0, 100, 20, lambda v: f"{v}%")
        self.sld_m_bright, self.lbl_m_bright = self._make_music_slider(m_sl, 2, "Brightness", 5, 100, 100, lambda v: f"{v}%")
        self.sld_m_sens, self.lbl_m_sens = self._make_music_slider(m_sl, 3, "Beat Sensitivity", 5, 25, 12, lambda v: f"{v/10:.2f}x")
        self.sld_m_gate, self.lbl_m_gate = self._make_music_slider(m_sl, 4, "Quiet Sensitivity", 1, 30, 2, lambda v: f"{v*0.0005:.4f}")
        self.music_card.vbox.addLayout(m_sl)

        # 4-Band EQ Gains + EQ Presets + Zone Locks
        eq_row = QHBoxLayout()
        eq_row.setSpacing(8)
        self.music_gain_spins: List[QDoubleSpinBox] = []
        for idx, band_lbl in enumerate(("Sub-Bass", "Low-Mid", "High-Mid", "Treble")):
            eq_row.addWidget(QLabel(band_lbl))
            sp = QDoubleSpinBox()
            sp.setRange(0.0, 3.0)
            sp.setSingleStep(0.1)
            sp.setValue(1.0)
            sp.valueChanged.connect(self._sync_music_params)
            self.music_gain_spins.append(sp)
            eq_row.addWidget(sp)
        eq_row.addStretch()
        self.music_card.vbox.addLayout(eq_row)

        eq_preset_row = QHBoxLayout()
        eq_preset_row.setSpacing(6)
        lbl_eqp = QLabel("EQ Presets:")
        lbl_eqp.setObjectName("MutedText")
        eq_preset_row.addWidget(lbl_eqp)
        for eq_name, gains in MUSIC_EQ_PRESETS.items():
            eb = QPushButton(eq_name)
            eb.clicked.connect(lambda _c=False, g=gains: self._apply_eq_gains(g))
            eq_preset_row.addWidget(eb)
        eq_preset_row.addStretch()
        self.music_card.vbox.addLayout(eq_preset_row)

        lock_row = QHBoxLayout()
        lock_row.setSpacing(6)
        lbl_lk = QLabel("Static Zone Locks:")
        lbl_lk.setObjectName("MutedText")
        lock_row.addWidget(lbl_lk)
        self.music_lock_btns: List[QPushButton] = []
        for z_idx in range(4):
            lb = QPushButton(f"Z{z_idx + 1}: Sync")
            lb.clicked.connect(lambda _c=False, zi=z_idx: self._toggle_music_zone_lock(zi))
            self.music_lock_btns.append(lb)
            lock_row.addWidget(lb)
        btn_wasd_red = QPushButton("Lock Z1 Red")
        btn_wasd_red.clicked.connect(lambda: self._set_music_zone_lock(0, (255, 0, 0)))
        btn_unlock_all = QPushButton("Unlock All")
        btn_unlock_all.clicked.connect(self._unlock_all_music_zones)
        lock_row.addWidget(btn_wasd_red)
        lock_row.addWidget(btn_unlock_all)
        lock_row.addStretch()
        self.music_card.vbox.addLayout(lock_row)

        tab_mus_lay.addWidget(self.music_card)
        tab_mus_lay.addStretch()
        self._music_tab_idx = self.lighting_tabs.addTab(self.tab_music, "Audio && Media Sync")

        # Ambient Light (Screen Color Sync / Material You) Tab
        self.tab_ambient = QWidget()
        tab_amb_lay = QVBoxLayout(self.tab_ambient)
        tab_amb_lay.setContentsMargins(6, 10, 6, 6)
        self.ambient_card = SectionCard("Screen Color Sync (Material You)")

        amb_top = QHBoxLayout()
        amb_top.setSpacing(10)
        self.btn_ambient_toggle = QPushButton("Start Screen Sync")
        self.btn_ambient_toggle.setObjectName("PrimaryBtn")
        self.btn_ambient_toggle.setCheckable(True)
        self.btn_ambient_toggle.clicked.connect(self._toggle_ambient_sync)
        amb_top.addWidget(self.btn_ambient_toggle)

        self.lbl_ambient_status = QLabel(
            "Matches your keyboard and lightbar to the dominant colors on your screen."
        )
        self.lbl_ambient_status.setObjectName("MonoLabel")
        self.lbl_ambient_status.setWordWrap(True)
        amb_top.addWidget(self.lbl_ambient_status, 1)
        self.ambient_card.vbox.addLayout(amb_top)

        # Live Seed + M3 Tonal Spot Swatch Preview
        sw_row = QHBoxLayout()
        sw_row.setSpacing(8)
        self._ambient_swatches: Dict[str, Tuple[QFrame, QLabel]] = {}
        for role_key, role_title in (
            ("seed", "Seed"),
            ("primary", "Primary"),
            ("secondary", "Secondary"),
            ("tertiary", "Tertiary"),
        ):
            box = QFrame()
            box.setObjectName("MetricTile")
            b_lay = QVBoxLayout(box)
            b_lay.setContentsMargins(10, 8, 10, 8)
            b_lay.setSpacing(4)
            t_lbl = QLabel(role_title.upper())
            t_lbl.setObjectName("SectionTitle")
            chip = QFrame()
            chip.setFixedHeight(18)
            chip.setStyleSheet("background-color: #18181E; border-radius: 4px;")
            hex_lbl = QLabel("#--")
            hex_lbl.setObjectName("MonoLabel")
            b_lay.addWidget(t_lbl)
            b_lay.addWidget(chip)
            b_lay.addWidget(hex_lbl)
            sw_row.addWidget(box, 1)
            self._ambient_swatches[role_key] = (chip, hex_lbl)
        self.ambient_card.vbox.addLayout(sw_row)

        amb_sl = QGridLayout()
        amb_sl.setHorizontalSpacing(12)
        amb_sl.setVerticalSpacing(8)
        amb_sl.addWidget(QLabel("Smoothing"), 0, 0)
        self.sld_amb_smooth = QSlider(Qt.Horizontal)
        self.sld_amb_smooth.setRange(10, 90)
        self.sld_amb_smooth.setValue(35)
        self.lbl_amb_smooth = QLabel("0.35")
        self.lbl_amb_smooth.setObjectName("MonoLabel")
        self.lbl_amb_smooth.setMinimumWidth(52)
        self.sld_amb_smooth.valueChanged.connect(self._on_ambient_smooth_changed)
        amb_sl.addWidget(self.sld_amb_smooth, 0, 1)
        amb_sl.addWidget(self.lbl_amb_smooth, 0, 2)

        amb_sl.addWidget(QLabel("Brightness"), 1, 0)
        self.sld_amb_bright = QSlider(Qt.Horizontal)
        self.sld_amb_bright.setRange(10, 100)
        self.sld_amb_bright.setValue(100)
        self.lbl_amb_bright = QLabel("100%")
        self.lbl_amb_bright.setObjectName("MonoLabel")
        self.lbl_amb_bright.setMinimumWidth(52)
        self.sld_amb_bright.valueChanged.connect(lambda v: self.lbl_amb_bright.setText(f"{v}%"))
        amb_sl.addWidget(self.sld_amb_bright, 1, 1)
        amb_sl.addWidget(self.lbl_amb_bright, 1, 2)
        self.ambient_card.vbox.addLayout(amb_sl)

        self.chk_ambient_aux = QCheckBox("Sync Lightbar / Logo")
        self.chk_ambient_aux.setChecked(True)
        self.ambient_card.vbox.addWidget(self.chk_ambient_aux)

        tab_amb_lay.addWidget(self.ambient_card)
        tab_amb_lay.addStretch()
        self._ambient_tab_idx = self.lighting_tabs.addTab(self.tab_ambient, "Screen Color Sync")

        self._refresh_perkey_paint_swatch()
        self._refresh_lb_swatch()
        self._reload_presets()
        self._sync_rgb_ui_state()
        self._sync_music_params()

    def _make_music_slider(
        self,
        grid: QGridLayout,
        row: int,
        label: str,
        mn: int,
        mx: int,
        val: int,
        fmt: Callable[[int], str],
    ) -> Tuple[QSlider, QLabel]:
        grid.addWidget(QLabel(label), row, 0)
        sld = QSlider(Qt.Horizontal)
        sld.setRange(mn, mx)
        sld.setValue(val)
        lbl = QLabel(fmt(val))
        lbl.setObjectName("MonoLabel")
        lbl.setMinimumWidth(58)
        sld.valueChanged.connect(lambda v, l=lbl, f=fmt: (l.setText(f(v)), self._sync_music_params()))
        grid.addWidget(sld, row, 1)
        grid.addWidget(lbl, row, 2)
        return sld, lbl

    def _refresh_swatches(self) -> None:
        for idx, btn in enumerate(self.zone_btns):
            r, g, b = self.zone_colors[idx]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            fg = "#000000" if lum > 140 else "#FFFFFF"
            btn.setStyleSheet(f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid #3F3F4A;")

    def _refresh_perkey_paint_swatch(self) -> None:
        r, g, b = self.perkey_paint_color
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        fg = "#000000" if lum > 140 else "#FFFFFF"
        self.btn_pk_color.setStyleSheet(f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid #3F3F4A;")

    def _refresh_lb_swatch(self) -> None:
        for btn, (r, g, b) in (
            (self.btn_lb_color, self.lightbar_color),
            (self.btn_lb_z1, self.lightbar_zones[0]),
            (self.btn_lb_z2, self.lightbar_zones[1]),
        ):
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            fg = "#000000" if lum > 140 else "#FFFFFF"
            btn.setStyleSheet(f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid #3F3F4A;")

    def _sync_rgb_ui_state(self) -> None:
        mode = self.cmb_mode.currentData()
        is_static = mode == "static"
        is_off = mode == "off"
        self.sld_speed.setEnabled(not is_static and not is_off)
        self.cmb_dir.setEnabled(not is_static and not is_off)
        self.chk_sync.setEnabled(is_static)
        for i, btn in enumerate(self.zone_btns):
            btn.setEnabled(not is_off and (is_static or i == 0))

    def _apply_quick_swatch(self, rgb: RGBTuple) -> None:
        self.zone_colors = [rgb] * 4
        self.perkey_paint_color = rgb
        self._refresh_swatches()
        self._refresh_perkey_paint_swatch()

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
        try:
            self.adapter.set_perkey_rgb(clear=True)
        except Exception as exc:
            self._on_error(exc)

    def _apply_perkey_matrix(self) -> None:
        try:
            self.adapter.set_perkey_rgb(colors=self.perkey_widget.colors, brightness=self.sld_bright.value())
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
            self.adapter.set_kbd_backlight_brightness(self.sld_led_bright.value(), self._leds_path)
        except Exception as exc:
            self._on_error(exc)

    def _apply_kbd_led_pct(self, pct: int) -> None:
        self.sld_led_bright.setValue(round((pct / 100.0) * self.sld_led_bright.maximum()))
        self._apply_kbd_led()

    def _apply_rgb(self) -> None:
        self.stop_music_sync()
        try:
            mode = self.cmb_mode.currentData()
            br = self.sld_bright.value()
            if mode == "static" and self._snap and self._snap.keyboard_mode in ("4zone", "3zone"):
                self.adapter.set_rgb_zones(self.zone_colors, brightness=br)
            elif mode == "static" and self._snap and self._snap.perkey_rgb:
                self.adapter.set_perkey_rgb(fill_rgb=self.perkey_paint_color, brightness=br)
            elif mode == "off" and self._snap and self._snap.perkey_rgb and not self._snap.has_kbd_rgb:
                self.adapter.set_perkey_rgb(clear=True)
            else:
                self.adapter.set_rgb_effect(
                    mode,
                    speed=self.sld_speed.value(),
                    brightness=br,
                    direction=self.cmb_dir.currentData(),
                    rgb=self.perkey_paint_color if (self._snap and self._snap.perkey_rgb) else self.zone_colors[0],
                )
        except Exception as exc:
            self._on_error(exc)

    def _apply_lightbar(self) -> None:
        try:
            zones = self.lightbar_zones if self.chk_lb_zones.isChecked() else None
            self.adapter.set_lightbar(
                self.cmb_lb_mode.currentData(),
                rgb=self.lightbar_color,
                speed=self.sld_lb_speed.value(),
                brightness=self.sld_lb_bright.value(),
                direction=self.cmb_lb_dir.currentData(),
                zones=zones,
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
        data: Dict[str, Any] = {
            "mode": self.cmb_mode.currentData(),
            "direction": self.cmb_dir.currentData(),
            "brightness": self.sld_bright.value(),
            "speed": self.sld_speed.value(),
            "zones": [list(c) for c in self.zone_colors],
            "music": {
                "mode": self.cmb_music_mode.currentData(),
                "theme": self.cmb_music_theme.currentData(),
                "speed": self.sld_m_speed.value() / 10.0,
                "flash": self.sld_m_flash.value() / 100.0,
                "brightness": self.sld_m_bright.value(),
                "sensitivity": self.sld_m_sens.value() / 10.0,
                "silence_threshold": self.sld_m_gate.value() * 0.0005,
                "band_gains": [sp.value() for sp in self.music_gain_spins],
            },
        }
        if self._snap and self._snap.perkey_rgb:
            data["perkey_colors"] = [list(c) for c in self.perkey_widget.colors]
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
            self.zone_colors = [_clamp_rgb(z) for z in zones]
            self._refresh_swatches()
        pk = p.get("perkey_colors")
        if isinstance(pk, list) and len(pk) == 126 and self._snap and self._snap.perkey_rgb:
            self.perkey_widget.colors = [_clamp_rgb(c) for c in pk]
            self.perkey_widget.refresh_colors()
            self._apply_perkey_matrix()
        else:
            self._apply_rgb()

    # ---- MusicalPredator Controls & Sync Loop ----

    def _refresh_audio_sources(self) -> None:
        prev = self.cmb_audio_src.currentData()
        self.cmb_audio_src.clear()
        for dev_id, label in LinuxAudioMonitor.list_sources():
            self.cmb_audio_src.addItem(label, dev_id)
        if prev:
            idx = self.cmb_audio_src.findData(prev)
            if idx >= 0:
                self.cmb_audio_src.setCurrentIndex(idx)

    def _apply_eq_gains(self, gains: Sequence[float]) -> None:
        for idx, val in enumerate(gains[:4]):
            self.music_gain_spins[idx].setValue(float(val))
        self._sync_music_params()

    def _set_music_zone_lock(self, zone_idx: int, rgb: Optional[RGBTuple]) -> None:
        self._music_zone_locks[zone_idx] = rgb
        btn = self.music_lock_btns[zone_idx]
        if rgb is None:
            btn.setText(f"Z{zone_idx + 1}: Sync")
            btn.setStyleSheet("")
        else:
            btn.setText(f"Z{zone_idx + 1}: Locked")
            lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
            fg = "#000000" if lum > 140 else "#FFFFFF"
            btn.setStyleSheet(f"background-color: rgb({rgb[0]},{rgb[1]},{rgb[2]}); color: {fg};")
        self._sync_music_params()

    def _toggle_music_zone_lock(self, zone_idx: int) -> None:
        if self._music_zone_locks[zone_idx] is not None:
            self._set_music_zone_lock(zone_idx, None)
            return
        c = QColorDialog.getColor(QColor(255, 0, 0), self, f"Lock Music Zone {zone_idx + 1} Color")
        if c.isValid():
            self._set_music_zone_lock(zone_idx, (c.red(), c.green(), c.blue()))

    def _unlock_all_music_zones(self) -> None:
        for z in range(4):
            self._set_music_zone_lock(z, None)

    def _apply_music_preset(self) -> None:
        name = self.cmb_music_preset.currentData()
        preset = MUSIC_PRESETS.get(name)
        if not preset:
            return
        idx = self.cmb_music_mode.findData(preset["mode"])
        if idx >= 0:
            self.cmb_music_mode.setCurrentIndex(idx)
        t_idx = self.cmb_music_theme.findData(preset["theme"])
        if t_idx >= 0:
            self.cmb_music_theme.setCurrentIndex(t_idx)
        self.sld_m_speed.setValue(round(float(preset["speed"]) * 10))
        self.sld_m_flash.setValue(round(float(preset["flash"]) * 100))
        self.sld_m_sens.setValue(round(float(preset["sensitivity"]) * 10))
        self.sld_m_gate.setValue(max(1, round(float(preset["silence_threshold"]) / 0.0005)))
        self._apply_eq_gains(preset.get("band_gains", [1.0, 1.0, 1.0, 1.0]))
        self._unlock_all_music_zones()
        for z, col in (preset.get("zone_overrides") or {}).items():
            self._set_music_zone_lock(int(z), tuple(col))  # type: ignore[arg-type]
        self._sync_music_params()

    def _sync_music_params(self) -> None:
        mode = self.cmb_music_mode.currentData() or "Dynamic Studio EQ"
        theme = self.cmb_music_theme.currentData() or "Auto (Album Cover)"
        self.music_engine.reset_for_mode(mode)
        self.music_engine.speed = self.sld_m_speed.value() / 10.0
        self.music_engine.flash_intensity = self.sld_m_flash.value() / 100.0
        self.music_engine.zone_overrides = dict(self._music_zone_locks)
        pal = MUSIC_THEMES.get(theme)
        if pal is not None:
            # Static theme selected: apply it while preserving cached album palette.
            self.music_engine.palette = list(pal)
        elif theme == "Auto (Album Cover)":
            # Album cover mode: restore the last-fetched album palette if we have
            # one, so toggling sliders/mode doesn't revert to the default cyan.
            cached = getattr(self, "_music_album_palette", None)
            if cached:
                self.music_engine.palette = list(cached)
        if self._music_active and mode not in ("Static Album Art", "Static Album Dominant"):
            if not getattr(self, "_audio_capture_active", False):
                src = str(self.cmb_audio_src.currentData() or "") or None
                if self.audio_monitor.start(device_name=src):
                    self._audio_capture_active = True
        self.audio_monitor.sensitivity = self.sld_m_sens.value() / 10.0
        self.audio_monitor.silence_threshold = self.sld_m_gate.value() * 0.0005
        self.audio_monitor.band_gains = [sp.value() for sp in self.music_gain_spins]

    def _toggle_music_sync(self, checked: bool) -> None:
        if checked:
            self.stop_ambient_sync()
            self._sync_music_params()
            mode = self.music_engine.mode
            needs_audio = mode not in ("Static Album Art", "Static Album Dominant")
            if needs_audio:
                src = str(self.cmb_audio_src.currentData() or "") or None
                started = self.audio_monitor.start(device_name=src)
                if not started:
                    self.btn_music_toggle.setChecked(False)
                    self._music_active = False
                    self._audio_capture_active = False
                    self.lbl_music_status.setText(self.audio_monitor.last_error or "Audio capture unavailable.")
                    self._on_error(RuntimeError(self.audio_monitor.last_error or "Audio capture unavailable."))
                    return
                self._audio_capture_active = True
            self._music_active = True
            self._music_last_tick = time.monotonic()
            self._music_last_zones = None
            self.btn_music_toggle.setText("Stop Music Sync")
            self.music_timer.start()
        else:
            self.stop_music_sync()

    def stop_music_sync(self) -> None:
        self._music_active = False
        self._audio_capture_active = False
        if self.music_timer.isActive():
            self.music_timer.stop()
        self.audio_monitor.stop()
        if self.btn_music_toggle.isChecked():
            self.btn_music_toggle.setChecked(False)
        cap_status = "parec/pw-record ready" if LinuxAudioMonitor.is_capture_supported() else "audio capture unavailable (install parec or pw-record)"
        self.btn_music_toggle.setText("Start Music Sync")
        self.lbl_music_status.setText(f"Idle  •  {cap_status}")

    def _tick_music_sync(self) -> None:
        if not self._music_active or self._snap is None:
            return
        now = time.monotonic()
        dt = now - self._music_last_tick
        self._music_last_tick = now

        track_lbl = "No Media Playing"
        if (now - self._music_last_mpris) >= 1.5:
            self._music_last_mpris = now
            track_lbl, art_pal = self.mpris_monitor.poll_now_playing()
            if art_pal and (self.cmb_music_theme.currentData() == "Auto (Album Cover)"):
                self._music_album_palette = art_pal
                self.music_engine.palette = art_pal
        else:
            track_lbl = self.mpris_monitor._last_track
            if self.cmb_music_theme.currentData() == "Auto (Album Cover)":
                async_pal = self.mpris_monitor.get_cached_palette() if hasattr(self.mpris_monitor, "get_cached_palette") else None
                if isinstance(async_pal, list) and len(async_pal) == 4 and async_pal != getattr(self, "_music_album_palette", None):
                    self._music_album_palette = async_pal
                    self.music_engine.palette = async_pal

        for idx, chip in enumerate(self._music_pal_chips):
            if idx < len(self.music_engine.palette):
                cr, cg, cb = self.music_engine.palette[idx]
                chip.setStyleSheet(f"background-color: rgb({cr},{cg},{cb}); border: 1px solid #2C343D; border-radius: 3px;")

        a_state = self.audio_monitor.get_state()
        zones = self.music_engine.step(a_state, dt)
        if self._music_last_zones is not None and self.music_engine.mode in ("Static Album Art", "Static Album Dominant"):
            t = min(1.0, max(0.05, dt * 6.0))
            zones = [_lerp_color(self._music_last_zones[i], zones[i], t) for i in range(4)]
        br = self.sld_m_bright.value()
        b_pct = [round(b * 100) for b in a_state.smoothed_bands]
        self.lbl_music_status.setText(
            f"{track_lbl}  •  BPM {a_state.bpm_estimate:.0f}  •  "
            f"EQ [{b_pct[0]}%, {b_pct[1]}%, {b_pct[2]}%, {b_pct[3]}%]"
        )

        # Skip redundant hardware writes when frame is unchanged
        if zones == self._music_last_zones and not a_state.is_beat:
            return
        self._music_last_zones = list(zones)

        try:
            if self._snap.perkey_rgb:
                grid = map_4zone_to_grid(zones, rows=6, cols=21)
                self.adapter.set_perkey_rgb(colors=grid, brightness=br)
                self.perkey_widget.colors = grid
                self.perkey_widget.refresh_colors()
            elif self._snap.keyboard_mode in ("4zone", "3zone"):
                self.adapter.set_rgb_zones(zones, brightness=br)
                self.zone_colors = list(zones)
                self._refresh_swatches()
            elif self._snap.leds_path:
                avg = map_4zone_to_n(zones, 1)[0]
                lum = round(((avg[0] + avg[1] + avg[2]) / (3.0 * 255.0)) * br)
                self.adapter.set_kbd_backlight_brightness(round((lum / 100.0) * self._snap.kbd_backlight_max), self._leds_path)

            if self._snap.has_lightbar and self.chk_music_aux.isChecked():
                lb_cols = map_auxiliary_colors(zones, led_count=2, is_beat=a_state.is_beat, brightness=br)
                self.adapter.set_lightbar("static", rgb=lb_cols[0], speed=5, brightness=br, direction="rtl", zones=lb_cols)
        except Exception as exc:
            self.stop_music_sync()
            self._on_error(exc)

    def _on_ambient_smooth_changed(self, val: int) -> None:
        s = val / 100.0
        self.lbl_amb_smooth.setText(f"{s:.2f}")
        self.ambient_sampler.smoothing = s

    def _toggle_ambient_sync(self, checked: bool) -> None:
        if checked:
            self.stop_music_sync()
            self.ambient_sampler.reset()
            self.ambient_sampler.smoothing = self.sld_amb_smooth.value() / 100.0
            self._ambient_active = True
            self.btn_ambient_toggle.setText("Stop Ambient Sync")
            self.ambient_timer.start()
            self._tick_ambient_sync()
        else:
            self.stop_ambient_sync()

    def stop_ambient_sync(self) -> None:
        self._ambient_active = False
        if self.ambient_timer.isActive():
            self.ambient_timer.stop()
        self.ambient_sampler.reset()
        if self.btn_ambient_toggle.isChecked():
            self.btn_ambient_toggle.setChecked(False)
        self.btn_ambient_toggle.setText("Start Screen Sync")
        self.lbl_ambient_status.setText("Matches your keyboard and lightbar to the dominant colors on your screen.")

    def _update_ambient_swatches(self, palette: Any) -> None:
        mapping = {
            "seed": palette.seed_rgb,
            "primary": palette.primary_led,
            "secondary": palette.secondary_led,
            "tertiary": palette.tertiary_led,
        }
        for key, rgb in mapping.items():
            if key in self._ambient_swatches:
                chip, hex_lbl = self._ambient_swatches[key]
                r, g, b = rgb
                chip.setStyleSheet(f"background-color: rgb({r},{g},{b}); border-radius: 4px;")
                hex_lbl.setText(f"#{r:02X}{g:02X}{b:02X}")

    def _tick_ambient_sync(self) -> None:
        if not self._ambient_active or self._snap is None:
            return

        def _qt_grab() -> Any:
            scr = QGuiApplication.primaryScreen()
            return scr.grabWindow(0) if scr is not None else None

        try:
            palette, screen_grid = self.ambient_sampler.sample(qt_grab_fn=_qt_grab)
            self._update_ambient_swatches(palette)
            br = self.sld_amb_bright.value()
            out = scale_ambient_for_system(
                palette,
                self._snap.keyboard_mode,
                self._snap.zone_count,
                self._snap.perkey_rgb,
                self._snap.kbd_backlight_max,
                brightness=br,
                has_lightbar=self._snap.has_lightbar and self.chk_ambient_aux.isChecked(),
                screen_grid=screen_grid,
            )
            self.lbl_ambient_status.setText(
                f"Active  •  Hue {palette.hue:.0f}°  •  Mode: {KEYBOARD_MODE_LABELS.get(self._snap.keyboard_mode, self._snap.keyboard_mode)}"
            )
            if self._snap.perkey_rgb and out.perkey_grid is not None:
                flat = [px for row in out.perkey_grid for px in row]
                self.adapter.set_perkey_rgb(colors=flat, brightness=br)
                self.perkey_widget.colors = flat
                self.perkey_widget.refresh_colors()
            elif self._snap.keyboard_mode in ("4zone", "3zone"):
                self.adapter.set_rgb_zones(out.zones, brightness=br)
                self.zone_colors = list(out.zones) + [(0, 0, 0)] * max(0, 4 - len(out.zones))
                self._refresh_swatches()
            elif self._snap.leds_path:
                self.adapter.set_kbd_backlight_brightness(out.mono_brightness, self._leds_path)

            if self._snap.has_lightbar and self.chk_ambient_aux.isChecked() and out.lightbar:
                self.adapter.set_lightbar(
                    "static",
                    rgb=out.lightbar[0],
                    speed=5,
                    brightness=br,
                    direction="rtl",
                    zones=out.lightbar,
                )
        except Exception as exc:
            self.stop_ambient_sync()
            self._on_error(exc)

    def update_state(self, snap: GuiSnapshot) -> None:
        self._snap = snap
        self._leds_path = snap.leds_path

        kbd_mode_txt = KEYBOARD_MODE_LABELS.get(snap.keyboard_mode, snap.keyboard_mode)
        summary_lines = [
            f"Keyboard Lighting: {kbd_mode_txt}"
            + (f"  •  Lightbar: {snap.lightbar_transport}" if snap.has_lightbar else "")
            + ("  •  MagKey" if snap.has_magkey else "")
        ]
        if snap.lighting_devices:
            for d in snap.lighting_devices:
                vp = f" [{d.vid_pid}]" if d.vid_pid else ""
                summary_lines.append(f"{d.label}{vp}  •  transport={d.transport}  •  role={d.role}")
        elif not snap.leds_path:
            summary_lines.append("No WMI/USB RGB lighting controller detected on this host.")
        self.lbl_devices.setText("\n".join(summary_lines))

        # Populate effects dropdown dynamically from detected controller capabilities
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
            self._sync_rgb_ui_state()

        show_rgb_card = snap.keyboard_mode in ("per_key", "4zone", "3zone") or snap.has_kbd_rgb
        self.rgb_card.setVisible(show_rgb_card)
        is_zoned = snap.keyboard_mode in ("4zone", "3zone")
        self.zones_widget.setVisible(is_zoned)
        self.chk_sync.setVisible(is_zoned)
        if is_zoned and len(self.zone_btns) == 4:
            self.zone_btns[3].setVisible(snap.zone_count != 3)
        self.btn_apply_rgb.setEnabled(snap.writable)

        # Per-Key RGB Editor tab only when machine supports per-key RGB
        self.lighting_tabs.setTabVisible(self._perkey_tab_idx, snap.perkey_rgb)
        self.perkey_card.setVisible(snap.perkey_rgb)
        if snap.perkey_rgb:
            if snap.perkey_hid_ready:
                self.lbl_perkey_status.setText("Per-Key USB HID controller ready. Click keys or use group tools, then Apply.")
            else:
                self.lbl_perkey_status.setText(
                    "Model supports Per-Key RGB, but no Sunrex (05AF) /dev/hidraw* interface is accessible yet."
                )
            self.btn_apply_perkey.setEnabled(snap.writable or snap.perkey_hid_ready)

        # Lightbar tab only when machine has EC or USB lightbar
        lb_eff_list = tuple(snap.supported_lightbar_effects or (["off", *RGB_MODES.keys()] if snap.has_lightbar else []))
        if lb_eff_list and lb_eff_list != self._rendered_lb_effects_sig:
            cur_lb = self.cmb_lb_mode.currentData()
            self.cmb_lb_mode.clear()
            for eff in lb_eff_list:
                self.cmb_lb_mode.addItem(eff.replace("_", " ").title(), eff)
            idx = self.cmb_lb_mode.findData(cur_lb)
            if idx >= 0:
                self.cmb_lb_mode.setCurrentIndex(idx)
            self._rendered_lb_effects_sig = lb_eff_list
        self.lighting_tabs.setTabVisible(self._lightbar_tab_idx, snap.has_lightbar)
        self.lb_card.setVisible(snap.has_lightbar)
        self.btn_apply_lb.setEnabled(snap.writable)

        # Mono sysfs keyboard backlight slider
        if snap.leds_path and snap.kbd_backlight_brightness is not None:
            self.sld_led_bright.blockSignals(True)
            self.sld_led_bright.setRange(0, snap.kbd_backlight_max)
            self.sld_led_bright.setValue(snap.kbd_backlight_brightness)
            self.sld_led_bright.blockSignals(False)
            self.lbl_led_bright.setText(f"{snap.kbd_backlight_brightness}/{snap.kbd_backlight_max}")
            self.kbd_led_card.show()
        else:
            self.kbd_led_card.hide()

        # Audio & Media Reactive Sync tab
        self.lighting_tabs.setTabVisible(self._music_tab_idx, snap.supports_music_sync)
        self.music_card.setVisible(snap.supports_music_sync)
        self.chk_music_aux.setVisible(snap.has_lightbar)
        self.btn_music_toggle.setEnabled(snap.writable or snap.perkey_hid_ready)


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

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        hdr_row = QHBoxLayout()
        hdr = QVBoxLayout()
        hdr.setSpacing(2)
        title = QLabel("System Settings")
        title.setObjectName("PageTitle")
        self.lbl_settings_sub = QLabel("Automatically showing utilities supported by this laptop.")
        self.lbl_settings_sub.setObjectName("MutedText")
        hdr.addWidget(title)
        hdr.addWidget(self.lbl_settings_sub)
        hdr_row.addLayout(hdr)
        hdr_row.addStretch()
        root.addLayout(hdr_row)

        self.settings_tabs = QTabWidget()
        _wire_tab_fade(self.settings_tabs)
        root.addWidget(self.settings_tabs, 1)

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
            r_lay.addLayout(txt, 1)

            if key == "boot_sound_logo":
                cmb = QComboBox()
                cmb.addItem("Off", 0)
                cmb.addItem("Boot Sound + Logo", 1)
                cmb.addItem("Mode 2", 2)
                cmb.addItem("Mode 3", 3)
                btn = QPushButton("Apply")
                btn.clicked.connect(lambda _c=False, k=key, c=cmb: self._emit_enum(k, c))
                r_lay.addWidget(cmb)
                r_lay.addWidget(btn)
                self._enum_combos[key] = cmb
                self._enum_apply_btns[key] = btn
                self._enum_rows[key] = row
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
        self.toggles_card.vbox.addLayout(self.toggles_layout)
        self.toggles_card.vbox.addWidget(self.lbl_no_toggles)
        hw_lay.addWidget(self.toggles_card)

        # GPU Mode card (dynamic)
        self.gpu_card = SectionCard("Graphics Mode (Switch GPU)", card_id="gpu")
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
        hw_lay.addWidget(self.gpu_card)
        hw_lay.addStretch()
        self.settings_tabs.addTab(self.tab_hw_settings, "Hardware && GPU")

        self._reorder_cards = {"toggles": self.toggles_card, "gpu": self.gpu_card}
        self.btn_customize_layout, self.btn_reset_layout = _wire_card_reorder(
            "settings", hw_lay, self._reorder_cards, ["toggles", "gpu"], hdr_row
        )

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

    def _sync_appearance_controls(self) -> None:
        prefs = load_ui_prefs()
        cur_acc = prefs.get("accent_color")
        for idx, (_pname, phex) in enumerate(ACCENT_PRESETS):
            self._accent_btns[idx].setChecked(phex == cur_acc)

    def _set_accent_pref(self, hex_col: Optional[str]) -> None:
        prefs = load_ui_prefs()
        prefs["accent_color"] = hex_col
        save_ui_prefs(prefs)
        self._sync_appearance_controls()
        if self._on_appearance_changed:
            self._on_appearance_changed()

    def _pick_custom_accent(self) -> None:
        prefs = load_ui_prefs()
        init = QColor(prefs.get("accent_color") or "#00C8EC")
        c = QColorDialog.getColor(init, self, "Choose PredatorSense Accent Color")
        if c.isValid():
            self._set_accent_pref(c.name().upper())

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
        if self._on_setting_value is not None:
            self._on_setting_value(key, val)
        else:
            self._on_toggle(key, bool(val))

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
                            cmb.blockSignals(True)
                            cmb.clear()
                            for v, l in sig:
                                cmb.addItem(l, v)
                            cmb.blockSignals(False)
                    raw_val = snap.setting_values.get(key, snap.toggle_states.get(key))
                    if raw_val is not None:
                        int_val = int(raw_val) if not isinstance(raw_val, bool) else (1 if raw_val else 0)
                        idx = cmb.findData(int_val)
                        if idx >= 0:
                            cmb.setCurrentIndex(idx)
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

        self.lbl_no_toggles.setVisible(not any_visible)
        self.lbl_settings_sub.setText(
            f"Showing utilities detected on {snap.product_name}." if any_visible else "No optional machine utilities detected."
        )

        gpu_meta = snap.utilities.get("gpu_mode") or {}
        if snap.gpu_mode_supported:
            self.gpu_card.show()
            opts = gpu_meta.get("options")
            if isinstance(opts, list) and opts:
                sig = [(int(o["value"]), str(o["label"])) for o in opts if isinstance(o, dict) and "value" in o]
                cur_sig = [(int(self.cmb_gpu_mode.itemData(i)), self.cmb_gpu_mode.itemText(i)) for i in range(self.cmb_gpu_mode.count())]
                if sig != cur_sig:
                    self.cmb_gpu_mode.clear()
                    for v, l in sig:
                        self.cmb_gpu_mode.addItem(l, v)
            if snap.gpu_mode is not None:
                idx = self.cmb_gpu_mode.findData(snap.gpu_mode)
                if idx >= 0:
                    self.cmb_gpu_mode.setCurrentIndex(idx)
            self.btn_apply_gpu.setEnabled(snap.writable or bool(gpu_meta.get("writable", False)))
        else:
            self.gpu_card.hide()


class DiagnosticsPage(QWidget):
    """Redesigned Diagnostics page with Identity/Serial hero card, health pills, permission badges, and export."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._last_report = ""
        self._serial_text = ""
        self._snid_text = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(16)

        hdr = QHBoxLayout()
        hdr_txt = QVBoxLayout()
        hdr_txt.setSpacing(2)
        title = QLabel("Diagnostics")
        title.setObjectName("PageTitle")
        sub = QLabel("Laptop identity, service health, and exportable technical details.")
        sub.setObjectName("MutedText")
        hdr_txt.addWidget(title)
        hdr_txt.addWidget(sub)
        hdr.addLayout(hdr_txt)
        hdr.addStretch()

        self.btn_export = QPushButton("Export Report")
        self.btn_export.clicked.connect(self._export_report)
        self.btn_copy = QPushButton("Copy Report")
        self.btn_copy.setObjectName("PrimaryBtn")
        self.btn_copy.clicked.connect(self._copy_report)
        hdr.addWidget(self.btn_export)
        hdr.addWidget(self.btn_copy)
        root.addLayout(hdr)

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
            dot.setStyleSheet("font-size: 10px; color: #71717A;")
            txt_col = QVBoxLayout()
            txt_col.setSpacing(1)
            k_lbl = QLabel(title_txt.upper())
            k_lbl.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 0.6px; color: #B0BAC5;")
            v_lbl = QLabel("--")
            v_lbl.setStyleSheet("font-family: 'JetBrains Mono', monospace; font-size: 12px; font-weight: 700;")
            txt_col.addWidget(k_lbl)
            txt_col.addWidget(v_lbl)
            p_lay.addWidget(dot)
            p_lay.addLayout(txt_col, 1)
            self.health_row.addWidget(pill, 1)
            self._health_pills[key] = (pill, dot, v_lbl)
        root.addLayout(self.health_row)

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
        root.addWidget(self.identity_card)

        # Structured Sub-Tabs
        self.diag_tabs = QTabWidget()
        _wire_tab_fade(self.diag_tabs)
        root.addWidget(self.diag_tabs, 1)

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
            "font-family: 'JetBrains Mono', 'Fira Code', monospace; font-size: 12px;"
        )
        raw_lay.addWidget(self.txt_raw_report)
        self.diag_tabs.addTab(self.tab_diag_raw, "Technical Details / Raw Report")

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
            except OSError:
                pass

    def _set_health(self, key: str, label: str, color: str) -> None:
        if key not in self._health_pills:
            return
        pill, dot, v_lbl = self._health_pills[key]
        dot.setStyleSheet(f"font-size: 10px; color: {color};")
        v_lbl.setText(label)
        v_lbl.setStyleSheet(f"font-family: 'JetBrains Mono', monospace; font-size: 12px; font-weight: 700; color: {color};")
        pill.setStyleSheet(f"QFrame#HealthPill {{ border: 1px solid {color}; }}")

    def update_state(self, snap: GuiSnapshot) -> None:
        # Update Health Strip
        self._set_health(
            "driver",
            "READY" if snap.driver_loaded else "OFFLINE",
            "#10B981" if snap.driver_loaded else "#EF4444",
        )
        if snap.daemon_connected:
            self._set_health("transport", "SERVICE ACTIVE", "#10B981")
        elif snap.writable:
            self._set_health("transport", "DIRECT CONTROL", "#00C8EC")
        elif snap.driver_loaded:
            self._set_health("transport", "READ-ONLY", "#F59E0B")
        else:
            self._set_health("transport", "UNAVAILABLE", "#EF4444")

        self._set_health(
            "facer",
            "CONFLICT" if snap.facer_conflict else "NONE",
            "#EF4444" if snap.facer_conflict else "#10B981",
        )
        smbios_val = snap.diagnostics.get("SMBIOS Type 172", "Absent")
        smbios_ok = smbios_val.startswith("Present")
        self._set_health("smbios", "DETECTED" if smbios_ok else "STANDARD", "#10B981" if smbios_ok else "#94A3B8")

        # Update Serial & SNID Hero Badges
        self._serial_text = snap.serial_number or ""
        self._snid_text = snap.snid or ""
        self.lbl_serial_val.setText(self._serial_text or "Start service to view")
        self.lbl_serial_val.setStyleSheet("" if self._serial_text else "color: #B0BAC5; font-size: 13px;")
        self.btn_copy_serial.setEnabled(bool(self._serial_text))

        self.lbl_snid_val.setText(self._snid_text or "Unavailable")
        self.lbl_snid_val.setStyleSheet("" if self._snid_text else "color: #B0BAC5; font-size: 13px;")
        self.btn_copy_snid.setEnabled(bool(self._snid_text))
        self.lbl_serial_hint.setVisible(not bool(self._serial_text))

        # Identity Grid
        while self.ident_grid.count():
            item = self.ident_grid.takeAt(0)
            if item.widget():
                w = item.widget()
                w.hide()
                w.setParent(None)
                w.deleteLater()
        ident_rows = [
            ("Brand & Model", f"{snap.sys_vendor} {snap.product_name}".strip(), "Motherboard / BIOS", f"{snap.board_name} / {snap.bios_version}"),
            ("Laptop Series", f"{snap.series.upper()}", "Detected Profile", str(snap.matched_profile or snap.product_name)),
        ]
        for r_idx, (k1, v1, k2, v2) in enumerate(ident_rows):
            for c_off, (k, v) in enumerate(((k1, v1), (k2, v2))):
                kl = QLabel(k)
                kl.setObjectName("MutedText")
                vl = QLabel(v)
                vl.setObjectName("MonoLabel")
                vl.setTextInteractionFlags(Qt.TextSelectableByMouse)
                self.ident_grid.addWidget(kl, r_idx, c_off * 2)
                self.ident_grid.addWidget(vl, r_idx, c_off * 2 + 1)
        self.ident_grid.setColumnStretch(1, 1)
        self.ident_grid.setColumnStretch(3, 1)

        # Permission Badges (plain-English labels)
        while self.perm_row.count():
            item = self.perm_row.takeAt(0)
            if item.widget():
                w = item.widget()
                w.hide()
                w.setParent(None)
                w.deleteLater()
        perm_labels = {
            "wmi": "Power & Features",
            "pwm": "Fan Speeds",
            "leds": "Keyboard Light",
            "hidraw": "Per-Key USB",
        }
        perm_raw = snap.diagnostics.get("Sysfs Permissions", "")
        if perm_raw:
            for token in perm_raw.split():
                if "=" in token:
                    pk, pv = token.split("=", 1)
                    ok = pv.lower() == "true"
                    friendly = perm_labels.get(pk.lower(), pk.upper())
                    badge = QLabel(f"{friendly}: {'Ready' if ok else 'Read-Only'}")
                    b_col = "#10B981" if ok else "#F59E0B"
                    badge.setStyleSheet(
                        f"background-color: #0A1016; color: {b_col}; border: 1px solid {b_col}; "
                        "border-radius: 3px; padding: 4px 10px; font-family: 'JetBrains Mono', monospace; font-size: 11px; font-weight: 700;"
                    )
                    self.perm_row.addWidget(badge)
        else:
            lbl_np = QLabel("Permission details unavailable.")
            lbl_np.setObjectName("MutedText")
            self.perm_row.addWidget(lbl_np)
        self.perm_row.addStretch()

        # Plain-English Summary Grid + Full Technical Raw Report
        while self.diag_grid.count():
            item = self.diag_grid.takeAt(0)
            if item.widget():
                w = item.widget()
                w.hide()
                w.setParent(None)
                w.deleteLater()

        lines = [f"{key}: {val}" for key, val in snap.diagnostics.items()]
        friendly_rows = [
            ("Hardware Driver", "Loaded and active" if snap.driver_loaded else "Not loaded"),
            ("Control Status", snap.transport_label),
            ("Keyboard Lighting", KEYBOARD_MODE_LABELS.get(snap.keyboard_mode, snap.keyboard_mode)),
            ("Chassis Lightbar", "Supported" if snap.has_lightbar else "None"),
            ("Detected Fans", ", ".join(f.label for f in snap.fans) if snap.fans else "None"),
        ]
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
        self._last_report = "\n".join(lines)
        self.txt_raw_report.setPlainText(self._last_report)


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
        self._force_quit = False
        self.tray_icon: Optional[QSystemTrayIcon] = None
        self.tray_menu: Optional[QMenu] = None

        self.setMinimumSize(920, 620)
        self.resize(1120, 740)
        self.setWindowTitle("PredatorSense")
        icon = load_svg_icon("org.predatorsense.PredatorSense.svg", size=64)
        if not icon.isNull():
            self.setWindowIcon(icon)

        central = QWidget()
        central.setObjectName("RootCanvas")
        self.setCentralWidget(central)
        shell = QVBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # Authentic PredatorSense 5.x Topbar Navigation
        self.topbar = QFrame()
        self.topbar.setObjectName("Topbar")
        self.topbar.setFixedHeight(62)
        tb_lay = QHBoxLayout(self.topbar)
        tb_lay.setContentsMargins(18, 8, 18, 8)
        tb_lay.setSpacing(14)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        self.lbl_logo = QLabel()
        self.lbl_logo.setFixedSize(32, 32)
        logo_pix = load_svg_pixmap("org.predatorsense.PredatorSense.svg", size=32)
        if not logo_pix.isNull():
            self.lbl_logo.setPixmap(logo_pix)
        brand_col = QVBoxLayout()
        brand_col.setSpacing(1)
        brand_title = QLabel("PREDATORSENSE")
        brand_title.setObjectName("BrandTitle")
        self.lbl_series_badge = QLabel("PREDATOR")
        self.lbl_series_badge.setObjectName("SeriesBadge")
        self.lbl_series_badge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        brand_col.addWidget(brand_title)
        brand_col.addWidget(self.lbl_series_badge)
        brand_row.addWidget(self.lbl_logo)
        brand_row.addLayout(brand_col)
        tb_lay.addLayout(brand_row)

        self.nav_group = QButtonGroup(self)
        self.nav_buttons: List[Tuple[QPushButton, str]] = []
        nav_specs = [
            ("OVERVIEW", "nav-overview.svg"),
            ("PERFORMANCE", "nav-performance.svg"),
            ("LIGHTING", "nav-lighting.svg"),
            ("SETTINGS", "nav-settings.svg"),
            ("DIAGNOSTICS", "nav-diagnostics.svg"),
        ]
        nav_box = QHBoxLayout()
        nav_box.setSpacing(6)
        for idx, (label, icon_name) in enumerate(nav_specs):
            btn = ChamferedTabButton(f" {label}")
            btn.setIconSize(QSize(16, 16))
            btn.clicked.connect(lambda checked, i=idx: self._select_page(i))
            self.nav_group.addButton(btn, idx)
            self.nav_buttons.append((btn, icon_name))
            nav_box.addWidget(btn)
        tb_lay.addLayout(nav_box)
        tb_lay.addStretch()

        status_col = QVBoxLayout()
        status_col.setSpacing(1)
        self.lbl_sidebar_model = QLabel("Detecting...")
        self.lbl_sidebar_model.setObjectName("MutedText")
        self.lbl_sidebar_model.setAlignment(Qt.AlignRight)
        transport_row = QHBoxLayout()
        transport_row.setSpacing(6)
        transport_row.addStretch()
        self.lbl_transport_dot = QLabel("●")
        self.lbl_transport_dot.setStyleSheet("font-size: 9px; color: #71717A;")
        self.lbl_transport = QLabel("Initializing")
        self.lbl_transport.setObjectName("MonoLabel")
        transport_row.addWidget(self.lbl_transport_dot)
        transport_row.addWidget(self.lbl_transport)
        status_col.addWidget(self.lbl_sidebar_model)
        status_col.addLayout(transport_row)
        tb_lay.addLayout(status_col)

        shell.addWidget(self.topbar)

        # Stacked Pages
        self.pages = QStackedWidget()
        self.overview_page = OverviewPage(self._on_power_mode, self._on_setup_pkexec)
        self.perf_page = PerformanceFansPage(self._on_power_mode, self._on_fan_mode)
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
        shell.addWidget(self.pages, 1)

        # Resource-efficient timer (runs ONLY while visible & unminimized)
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_INTERVAL_MS)
        self.timer.timeout.connect(self.refresh_status)

        self._gui_sock: Optional[socket.socket] = None
        self._gui_sock_path: Optional[str] = None
        self._gui_notifier: Optional[QSocketNotifier] = None
        self._init_raise_socket()
        self._init_tray()

        self._select_page(0)
        self.refresh_status()

    def _init_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = load_svg_icon("org.predatorsense.PredatorSense.svg", size=64)
        if icon.isNull():
            icon = self.windowIcon()
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip("PredatorSense")

        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #071924; color: #FFFFFF; border: 1px solid #00C8EC; padding: 4px; }"
            "QMenu::item { padding: 6px 18px; border-radius: 3px; }"
            "QMenu::item:selected { background-color: #004450; color: #FFFFFF; }"
        )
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
                os.unlink(sock_path)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_path)
            srv.listen(4)
            srv.setblocking(False)
            self._gui_sock = srv
            self._gui_sock_path = sock_path
            self._gui_notifier = QSocketNotifier(srv.fileno(), QSocketNotifier.Read, self)
            self._gui_notifier.activated.connect(self._on_raise_socket_ready)
        except OSError:
            self._gui_sock = None
            self._gui_sock_path = None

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

    def _select_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        if 0 <= index < len(self.nav_buttons):
            self.nav_buttons[index][0].setChecked(True)
        self._refresh_nav_icons()
        fade_in_widget(self.pages.currentWidget(), duration_ms=170)

    def _effective_accent(self, series: Optional[str] = None) -> str:
        s = series or self._current_series or "predator"
        prefs = load_ui_prefs()
        ov = prefs.get("accent_color")
        if isinstance(ov, str) and QColor(ov).isValid():
            return ov
        return SERIES_ACCENTS.get(s, SERIES_ACCENTS["predator"])["accent"]

    def _refresh_nav_icons(self) -> None:
        accent = self._effective_accent()
        active_idx = self.pages.currentIndex()
        for idx, (btn, icon_name) in enumerate(self.nav_buttons):
            color = accent if idx == active_idx else "#8E8E98"
            btn.setIcon(load_svg_icon(icon_name, size=16, color=color))
            if isinstance(btn, ChamferedTabButton):
                btn.set_accent(accent)

    def _on_appearance_changed(self) -> None:
        self._apply_series_theme(self._current_series or "predator", force=True)
        self.refresh_status()

    def _apply_series_theme(self, series: str, force: bool = False) -> None:
        if series == self._current_series and not force:
            return
        self._current_series = series
        prefs = load_ui_prefs()
        global _ANIMATIONS_ENABLED
        _ANIMATIONS_ENABLED = bool(prefs.get("animations_enabled", True))
        palette = SERIES_ACCENTS.get(series, SERIES_ACCENTS["predator"])
        self.lbl_series_badge.setText(palette["label"])
        qss = build_stylesheet(
            series,
            accent_override=prefs.get("accent_color"),
            surface_style=str(prefs.get("surface_style", "true_black")),
            density=str(prefs.get("density", "comfortable")),
        )
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(qss)
        else:
            self.setStyleSheet(qss)
        accent = self._effective_accent(series)
        for chk in self.settings_page._checkboxes.values():
            chk.set_accent(accent)
        self.settings_page.chk_predator_key.set_accent(accent)
        self.settings_page.chk_minimize_tray.set_accent(accent)
        self.settings_page.chk_login_autostart.set_accent(accent)
        self.settings_page.chk_ui_animations.set_accent(accent)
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

    def _on_fan_mode(self, mode: str, speeds: Optional[Dict[str, int]]) -> None:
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
        if Path("/.flatpak-info").exists():
            self._show_error(
                RuntimeError(
                    f"Running inside Flatpak sandbox. Run `{human_cmd}` "
                    "(or `sudo ./install.sh --host-only`) on the host."
                )
            )
            return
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
        snap = self.adapter.get_snapshot()
        self._apply_series_theme(snap.series)
        accent = self._effective_accent(snap.series)

        self.setWindowTitle(f"PredatorSense — {snap.product_name}")
        self.lbl_sidebar_model.setText(snap.product_name)
        self.lbl_transport.setText(snap.transport_label)
        t_dot_col = "#10B981" if snap.daemon_connected else (accent if snap.writable else ("#F59E0B" if snap.driver_loaded else "#EF4444"))
        self.lbl_transport_dot.setStyleSheet(f"font-size: 10px; color: {t_dot_col};")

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

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        minimize_on_close = bool(load_ui_prefs().get("minimize_to_tray", True))
        if minimize_on_close and not self._force_quit and self.tray_icon is not None and self.tray_icon.isVisible():
            event.ignore()
            self.hide()
            return
        if hasattr(self.lighting_page, "stop_music_sync"):
            self.lighting_page.stop_music_sync()
        if hasattr(self.lighting_page, "stop_ambient_sync"):
            self.lighting_page.stop_ambient_sync()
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
                os.unlink(self._gui_sock_path)
            except OSError:
                pass
        super().closeEvent(event)


def _apply_dark_palette(app: QApplication) -> None:
    """Force a true-black Fusion palette so desktop light themes never cause white-on-white."""
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor("#000000"))
    pal.setColor(QPalette.WindowText, QColor("#F4F4F5"))
    pal.setColor(QPalette.Base, QColor("#0A0A0D"))
    pal.setColor(QPalette.AlternateBase, QColor("#111115"))
    pal.setColor(QPalette.ToolTipBase, QColor("#111115"))
    pal.setColor(QPalette.ToolTipText, QColor("#F4F4F5"))
    pal.setColor(QPalette.Text, QColor("#F4F4F5"))
    pal.setColor(QPalette.Button, QColor("#111115"))
    pal.setColor(QPalette.ButtonText, QColor("#E4E4E7"))
    pal.setColor(QPalette.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.Link, QColor("#0EA5E9"))
    pal.setColor(QPalette.Highlight, QColor("#0EA5E9"))
    pal.setColor(QPalette.HighlightedText, QColor("#000000"))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor("#52525B"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#52525B"))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#52525B"))
    app.setPalette(pal)


def launch_gui(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    start_minimized = any(a in ("--minimized", "--tray") for a in args)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    _apply_dark_palette(app)
    app.setApplicationName("PredatorSense")
    app.setDesktopFileName("org.predatorsense.PredatorSense")
    win = PredatorSenseWindow()
    if not (start_minimized and win.tray_icon is not None and win.tray_icon.isVisible()):
        win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(launch_gui())

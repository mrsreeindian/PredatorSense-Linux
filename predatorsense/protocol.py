"""PredatorSense Linux hardware protocol and sysfs backend."""

from __future__ import annotations

import glob
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

WMI_GUID = "7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56"

POWER_MODES = ("eco", "quiet", "balanced", "extreme", "turbo")
POWER_MODE_CODES = {
    "quiet": 0,
    "balanced": 1,
    "extreme": 4,
    "turbo": 5,
    "eco": 6,
}

FAN_MODES = ("auto", "turbo", "custom")
FAN_BEHAVIOR_CODES = {"auto": 1, "turbo": 2, "custom": 3}

RGB_MODES: Dict[str, int] = {
    "static": 0,
    "breathing": 1,
    "neon": 2,
    "wave": 3,
    "shifting": 4,
    "zoom": 5,
    "meteor": 6,
    "twinkling": 7,
}

DIRECTION_CODES: Dict[str, int] = {
    "none": 0,
    "rtl": 1,
    "ltr": 2,
}


def encode_effect_payload(
    mode: int,
    speed: int,
    brightness: int,
    direction: int,
    rgb: Tuple[int, int, int],
) -> bytes:
    """Encode the 16-byte SetGamingKBBacklight payload verified from AcerECKeyboardController.dll."""
    if not (0 <= mode <= 7):
        raise ValueError(f"mode must be 0..7, got {mode}")
    if not (0 <= speed <= 9):
        raise ValueError(f"speed must be 0..9, got {speed}")
    if not (0 <= brightness <= 100):
        raise ValueError(f"brightness must be 0..100, got {brightness}")
    if not (0 <= direction <= 2):
        raise ValueError(f"direction must be 0..2, got {direction}")
    r, g, b = rgb
    for c in (r, g, b):
        if not (0 <= c <= 255):
            raise ValueError(f"RGB component must be 0..255, got {c}")
    return bytes([mode, speed, brightness, direction, r, g, b, 0x00, 0x03, 0x01, 0, 0, 0, 0, 0, 0])


def encode_static_zone_u64(zone_index: int, rgb: Tuple[int, int, int]) -> int:
    """Encode the 64-bit SetGamingRgbKb input verified from AcerECKeyboardController.dll."""
    if not (0 <= zone_index <= 3):
        raise ValueError(f"zone_index must be 0..3, got {zone_index}")
    r, g, b = rgb
    for c in (r, g, b):
        if not (0 <= c <= 255):
            raise ValueError(f"RGB component must be 0..255, got {c}")
    return (r << 24) | (g << 16) | (b << 8) | (1 << zone_index)


def encode_fan_behavior(
    cpu_mode: int,
    gpu1_mode: int,
    sys1_mode: int = 1,
    sys2_mode: int = 1,
    gpu2_mode: int = 1,
    has_cpu: bool = True,
    has_sys1: bool = False,
    has_sys2: bool = False,
    has_gpu1: bool = True,
    has_gpu2: bool = False,
) -> int:
    """Encode the 64-bit SetGamingFanBehavior input verified from AcerAgentService.exe."""
    fan_mask = 0
    modes = 0
    if has_cpu:
        fan_mask |= 1 << 0
        modes |= (cpu_mode & 0x3) << 0
    if has_sys1:
        fan_mask |= 1 << 1
        modes |= (sys1_mode & 0x3) << 2
    if has_sys2:
        fan_mask |= 1 << 2
        modes |= (sys2_mode & 0x3) << 4
    if has_gpu1:
        fan_mask |= 1 << 3
        modes |= (gpu1_mode & 0x3) << 6
    if has_gpu2:
        fan_mask |= 1 << 4
        modes |= (gpu2_mode & 0x3) << 8
    return (modes << 16) | fan_mask


def encode_fan_speed(fan_id: int, speed_pct: int) -> int:
    """Encode the 64-bit SetGamingFanSpeed input (fan_id: 1=CPU, 4=GPU1)."""
    if fan_id not in (1, 2, 3, 4, 5):
        raise ValueError(f"invalid fan_id {fan_id}")
    if not (0 <= speed_pct <= 100):
        raise ValueError(f"speed_pct must be 0..100, got {speed_pct}")
    return (speed_pct << 8) | fan_id


def parse_hex_color(color_str: str) -> Tuple[int, int, int]:
    """Parse #RRGGBB or RRGGBB into an (R, G, B) tuple."""
    s = color_str.strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"Expected 6-digit hex color, got {color_str!r}")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


@dataclass
class SystemStatus:
    driver_loaded: bool
    wmi_path: Optional[str]
    hwmon_path: Optional[str]
    power_mode: Optional[str]
    available_power_modes: List[str]
    cpu_temp_c: Optional[int]
    gpu_temp_c: Optional[int]
    sys_temp_c: Optional[int]
    cpu_fan_rpm: Optional[int]
    gpu_fan_rpm: Optional[int]
    cpu_fan_mode: Optional[str]
    gpu_fan_mode: Optional[str]
    cpu_fan_pct: Optional[int]
    gpu_fan_pct: Optional[int]
    turbo_led: Optional[bool]


class PredatorSenseBackend:
    """Sysfs + hwmon interface to the predator_sense kernel driver."""

    def __init__(self, sysfs_root: str = "/sys") -> None:
        self.sysfs_root = Path(sysfs_root)

    def find_wmi_dir(self) -> Optional[Path]:
        pattern = str(self.sysfs_root / "bus/wmi/devices" / f"{WMI_GUID}*")
        for match in sorted(glob.glob(pattern)):
            p = Path(match)
            if (p / "power_mode").exists():
                return p
        return None

    def find_hwmon_dir(self) -> Optional[Path]:
        pattern = str(self.sysfs_root / "class/hwmon/hwmon*")
        for match in sorted(glob.glob(pattern)):
            p = Path(match)
            name_file = p / "name"
            if name_file.exists() and name_file.read_text().strip() == "predator_sense":
                return p
        return None

    def _read_str(self, path: Path) -> Optional[str]:
        try:
            return path.read_text().strip()
        except OSError:
            return None

    def _read_int(self, path: Path) -> Optional[int]:
        raw = self._read_str(path)
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def _write_wmi(self, attr: str, value: str) -> None:
        wmi_dir = self.find_wmi_dir()
        if wmi_dir is None:
            raise RuntimeError(
                "predator_sense kernel module is not loaded or not bound to WMI GUID "
                f"{WMI_GUID}. Run 'sudo modprobe predator_sense' or 'sudo make install'."
            )
        target = wmi_dir / attr
        target.write_text(value + "\n")

    def get_status(self) -> SystemStatus:
        wmi_dir = self.find_wmi_dir()
        hwmon_dir = self.find_hwmon_dir()
        if wmi_dir is None:
            return SystemStatus(
                driver_loaded=False,
                wmi_path=None,
                hwmon_path=str(hwmon_dir) if hwmon_dir else None,
                power_mode=None,
                available_power_modes=[],
                cpu_temp_c=None,
                gpu_temp_c=None,
                sys_temp_c=None,
                cpu_fan_rpm=None,
                gpu_fan_rpm=None,
                cpu_fan_mode=None,
                gpu_fan_mode=None,
                cpu_fan_pct=None,
                gpu_fan_pct=None,
                turbo_led=None,
            )

        avail_raw = self._read_str(wmi_dir / "available_power_modes") or ""
        avail = [x for x in avail_raw.split() if x]
        cpu_t = self._read_int(hwmon_dir / "temp1_input") if hwmon_dir else None
        gpu_t = self._read_int(hwmon_dir / "temp2_input") if hwmon_dir else None
        sys_t = self._read_int(hwmon_dir / "temp3_input") if hwmon_dir else None
        cpu_rpm = self._read_int(hwmon_dir / "fan1_input") if hwmon_dir else None
        gpu_rpm = self._read_int(hwmon_dir / "fan2_input") if hwmon_dir else None
        t_led = self._read_int(wmi_dir / "turbo_led")

        return SystemStatus(
            driver_loaded=True,
            wmi_path=str(wmi_dir),
            hwmon_path=str(hwmon_dir) if hwmon_dir else None,
            power_mode=self._read_str(wmi_dir / "power_mode"),
            available_power_modes=avail,
            cpu_temp_c=cpu_t // 1000 if cpu_t is not None else None,
            gpu_temp_c=gpu_t // 1000 if gpu_t is not None else None,
            sys_temp_c=sys_t // 1000 if sys_t is not None else None,
            cpu_fan_rpm=cpu_rpm,
            gpu_fan_rpm=gpu_rpm,
            cpu_fan_mode=self._read_str(wmi_dir / "cpu_fan_mode"),
            gpu_fan_mode=self._read_str(wmi_dir / "gpu_fan_mode"),
            cpu_fan_pct=self._read_int(wmi_dir / "cpu_fan_speed"),
            gpu_fan_pct=self._read_int(wmi_dir / "gpu_fan_speed"),
            turbo_led=bool(t_led) if t_led is not None else None,
        )

    def set_power_mode(self, mode: str) -> None:
        m = mode.lower()
        if m not in POWER_MODES:
            raise ValueError(f"Unsupported power mode {mode!r}; expected one of {POWER_MODES}")
        self._write_wmi("power_mode", m)

    def set_fan_mode(self, mode: str, cpu_pct: Optional[int] = None, gpu_pct: Optional[int] = None) -> None:
        m = mode.lower()
        if m not in FAN_MODES:
            raise ValueError(f"Unsupported fan mode {mode!r}; expected one of {FAN_MODES}")
        if m == "custom":
            if cpu_pct is not None:
                if not (0 <= cpu_pct <= 100):
                    raise ValueError("cpu_pct must be 0..100")
                self._write_wmi("cpu_fan_speed", str(cpu_pct))
            if gpu_pct is not None:
                if not (0 <= gpu_pct <= 100):
                    raise ValueError("gpu_pct must be 0..100")
                self._write_wmi("gpu_fan_speed", str(gpu_pct))
            if cpu_pct is None and gpu_pct is None:
                self._write_wmi("fan_mode", "custom")
        else:
            self._write_wmi("fan_mode", m)

    def set_cpu_fan(self, mode: str, pct: Optional[int] = None) -> None:
        if mode == "custom" and pct is not None:
            self._write_wmi("cpu_fan_speed", str(max(0, min(100, pct))))
        else:
            self._write_wmi("cpu_fan_mode", mode)

    def set_gpu_fan(self, mode: str, pct: Optional[int] = None) -> None:
        if mode == "custom" and pct is not None:
            self._write_wmi("gpu_fan_speed", str(max(0, min(100, pct))))
        else:
            self._write_wmi("gpu_fan_mode", mode)

    def set_turbo_led(self, enabled: bool) -> None:
        self._write_wmi("turbo_led", "1" if enabled else "0")

    def set_rgb_effect(
        self,
        mode: str,
        speed: int = 5,
        brightness: int = 100,
        direction: str = "rtl",
        rgb: Tuple[int, int, int] = (0, 200, 255),
    ) -> None:
        m_code = RGB_MODES[mode.lower()]
        d_code = DIRECTION_CODES[direction.lower()] if isinstance(direction, str) else int(direction)
        # Validate bounds through encoder
        encode_effect_payload(m_code, speed, brightness, d_code, rgb)
        self._write_wmi(
            "kbd_rgb_effect",
            f"{m_code} {speed} {brightness} {d_code} {rgb[0]} {rgb[1]} {rgb[2]}",
        )

    def set_rgb_zones(
        self,
        zones: List[Tuple[int, int, int]],
        brightness: int = 100,
    ) -> None:
        if len(zones) != 4:
            raise ValueError("Exactly 4 RGB zone tuples are required")
        if not (0 <= brightness <= 100):
            raise ValueError("brightness must be 0..100")
        for idx, z in enumerate(zones):
            encode_static_zone_u64(idx, z)
        flat = " ".join(f"{r} {g} {b}" for (r, g, b) in zones)
        self._write_wmi("kbd_rgb_zones", f"{brightness} {flat}")

    @staticmethod
    def presets_path() -> Path:
        return Path.home() / ".config/predatorsense/presets.json"

    @classmethod
    def load_presets(cls) -> Dict[str, dict]:
        p = cls.presets_path()
        if not p.exists():
            return {}
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}

    @classmethod
    def save_preset(cls, name: str, data: dict) -> None:
        p = cls.presets_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        presets = cls.load_presets()
        presets[name] = data
        p.write_text(json.dumps(presets, indent=2))

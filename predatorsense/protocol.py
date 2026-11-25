"""PredatorSense Linux hardware protocol, live device analyzer, and sysfs/HID backend.

Supports:
- Real DMI / SMBIOS Type 172 / WMI / hwmon / platform_profile / LEDs / DRM PCI / Power Supply discovery
- Zero hardcoded PHN16-71 defaults & zero fake/virtual device fallbacks
- Multi-fan Predator / Triton (CPU, SYS1, SYS2, GPU1, GPU2) & Nitro thermal schemes
- EC 4-zone RGB, EC Lightbar (EC\\ACPI2), and USB HID RGB (04F2, 05AF, 0D62)
- RTD3 dGPU runtime_status handling (reports 'suspended' cleanly instead of 0°C)
"""

from __future__ import annotations

import glob
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import (
    MODEL_REGISTRY,
    THERMAL_SCHEMES,
    FanTopology,
    ModelProfile,
    decode_operating_mode_mask,
    decode_sysinfo_fan_mask,
    detect_series_from_name,
    resolve_model_profile,
)
from .usb_hid import (
    USB_RGB_EFFECTS,
    AcerUsbController,
    DarfonUsbController,
    HidDeviceInfo,
    HidTransport,
    KeyboardHidMiscController,
    SunrexUsbKeyboard,
    discover_hidraw_devices,
    make_usb_rgb_controller,
)

WMI_GUID = "7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56"
APGE_ACTION_GUID = "61EF69EA-865C-4BC3-A502-A0DEBA0CB531"
APGE_EVENT_GUID = "676AA15E-6A47-4D9F-A2CC-1E6D18D14026"

POWER_MODES = ("eco", "quiet", "balanced", "extreme", "turbo")
POWER_MODE_CODES = {
    "quiet": 0,
    "balanced": 1,
    "extreme": 4,
    "turbo": 5,
    "eco": 6,
}

# Friendly aliases used across Predator 2024+, Nitro, and Linux platform_profile
POWER_MODE_ALIASES: Dict[str, str] = {
    "silent": "quiet",
    "low-power": "eco",
    "normal": "balanced",
    "default": "balanced",
    "performance": "extreme",
    "balanced-performance": "extreme",
}

FAN_NAMES = ("cpu", "sys1", "sys2", "gpu1", "gpu2")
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

# Fan name -> WMI sysfs mode/speed attr names (with legacy fallback for gpu1 -> gpu_fan_*)
_FAN_WMI_ATTRS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "cpu": (("cpu_fan_mode",), ("cpu_fan_speed",)),
    "sys1": (("sys1_fan_mode", "sys_fan_mode"), ("sys1_fan_speed", "sys_fan_speed")),
    "sys2": (("sys2_fan_mode",), ("sys2_fan_speed",)),
    "gpu1": (("gpu1_fan_mode", "gpu_fan_mode"), ("gpu1_fan_speed", "gpu_fan_speed")),
    "gpu2": (("gpu2_fan_mode",), ("gpu2_fan_speed",)),
}

# Canonical setting name -> possible WMI sysfs attribute names
_SETTING_ATTR_MAP: Dict[str, Tuple[str, ...]] = {
    "turbo_led": ("turbo_led",),
    "lcd_overdrive": ("lcd_overdrive",),
    "win_key_lock": ("win_key_lock",),
    "kbd_timeout_30s": ("kbd_timeout_30s", "kbd_30s_timeout", "backlight_30s"),
    "boot_sound_logo": ("boot_sound_logo", "boot_sound"),
    "usb_charging": ("usb_charging", "usb_off_charging"),
    "gpu_mode": ("gpu_mode",),
    "battery_charge_limit": ("battery_charge_limit", "battery_health_limit"),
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


def encode_lightbar_zone_u64(zone_index: int, rgb: Tuple[int, int, int], brightness: int = 100) -> int:
    """Encode 64-bit SetGamingRgbKb input for EC\\ACPI2 Lightbar (AcerECLightbarController.dll::FUN_180007220)."""
    if not (0 <= zone_index <= 7):
        raise ValueError(f"zone_index must be 0..7, got {zone_index}")
    if not (0 <= brightness <= 100):
        raise ValueError(f"brightness must be 0..100, got {brightness}")
    r, g, b = rgb
    for c in (r, g, b):
        if not (0 <= c <= 255):
            raise ValueError(f"RGB component must be 0..255, got {c}")
    zone_mask = 1 << zone_index
    return (zone_mask << 40) | ((brightness & 0xFF) << 32) | (r << 24) | (g << 16) | (b << 8)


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
    """Encode the 64-bit SetGamingFanSpeed input (1=CPU, 2=SYS1, 3=SYS2, 4=GPU1, 5=GPU2)."""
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


def normalize_power_mode(mode: str, available: Optional[Sequence[str]] = None) -> str:
    """Normalize mode string (e.g. 'Performance' -> 'extreme' or 'performance' if supported)."""
    m = mode.strip().lower()
    if available:
        avail_l = [a.lower() for a in available]
        if m in avail_l:
            return m
        mapped = POWER_MODE_ALIASES.get(m)
        if mapped and mapped in avail_l:
            return mapped
        for alias, canonical in POWER_MODE_ALIASES.items():
            if canonical == m and alias in avail_l:
                return alias
    return POWER_MODE_ALIASES.get(m, m)


@dataclass
class SystemStatus:
    """Live hardware telemetry & control state (real readings only, None when unavailable)."""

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
    # Extended v1.0.0 fields (with safe defaults for backward compatibility)
    product_name: Optional[str] = None
    series: str = "unknown"
    platform_profile: Optional[str] = None
    dgpu_status: str = "unknown"
    gpu2_temp_c: Optional[int] = None
    fans: Optional[Dict[str, Dict[str, Any]]] = None
    kbd_brightness: Optional[int] = None
    battery: Optional[Dict[str, Any]] = None
    settings: Optional[Dict[str, Any]] = None
    transport: str = "direct"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class PredatorSenseBackend:
    """Sysfs + hwmon + DMI + DRM + HIDRAW interface to Predator/Nitro/Triton hardware."""

    def __init__(
        self,
        sysfs_root: str = "/sys",
        dev_root: str = "/dev",
        hid_transport: Optional[HidTransport] = None,
    ) -> None:
        self.sysfs_root = Path(sysfs_root)
        self.dev_root = Path(dev_root)
        self.hid_transport = hid_transport

    # ---- Discovery helpers ----

    def _find_wmi_by_guid(self, guid: str, required_attr: Optional[str] = None) -> Optional[Path]:
        pattern = str(self.sysfs_root / "bus/wmi/devices" / f"{guid}*")
        for match in sorted(glob.glob(pattern)):
            p = Path(match)
            if required_attr is None or (p / required_attr).exists():
                return p
        return None

    def find_wmi_dir(self) -> Optional[Path]:
        """Locate AcerGamingFunction WMI sysfs directory bound to predator_sense."""
        p = self._find_wmi_by_guid(WMI_GUID, required_attr="power_mode")
        if p is not None:
            return p
        # Fallback if a driver binds WMI_GUID with different attribute layout
        cand = self._find_wmi_by_guid(WMI_GUID)
        if cand is not None and (cand / "driver").exists():
            return cand
        return None

    def find_apge_action_dir(self) -> Optional[Path]:
        wmi = self.find_wmi_dir()
        if wmi is not None and any((wmi / a).exists() for a in ("lcd_overdrive", "win_key_lock")):
            return wmi
        cand = self._find_wmi_by_guid(APGE_ACTION_GUID)
        if cand is not None and (cand / "driver").exists():
            return cand
        return None

    def find_apge_event_dir(self) -> Optional[Path]:
        cand = self._find_wmi_by_guid(APGE_EVENT_GUID)
        if cand is not None and (cand / "driver").exists():
            return cand
        return None

    def find_hwmon_dir(self, name_filter: Optional[str] = "predator_sense") -> Optional[Path]:
        pattern = str(self.sysfs_root / "class/hwmon/hwmon*")
        for match in sorted(glob.glob(pattern)):
            p = Path(match)
            name_file = p / "name"
            if name_file.exists():
                hw_name = self._read_str(name_file)
                if name_filter is None or hw_name == name_filter:
                    return p
        return None

    def find_platform_profile_dir(self) -> Optional[Path]:
        for match in sorted(glob.glob(str(self.sysfs_root / "class/platform-profile/platform-profile*"))):
            p = Path(match)
            if (p / "profile").exists():
                return p
        acpi_pp = self.sysfs_root / "firmware/acpi/platform_profile"
        if acpi_pp.exists():
            return acpi_pp.parent
        return None

    def find_kbd_led_dir(self) -> Optional[Path]:
        leds_root = self.sysfs_root / "class/leds"
        for preferred in ("predator::kbd_backlight", "acer::kbd_backlight"):
            p = leds_root / preferred
            if (p / "brightness").exists():
                return p
        for match in sorted(glob.glob(str(leds_root / "*kbd_backlight*"))):
            p = Path(match)
            if (p / "brightness").exists():
                return p
        return None

    def _read_str(self, path: Path) -> Optional[str]:
        try:
            return path.read_text(errors="replace").strip()
        except OSError:
            return None

    def _read_int(self, path: Path) -> Optional[int]:
        raw = self._read_str(path)
        if raw is None:
            return None
        try:
            return int(raw, 0) if raw.startswith("0x") else int(raw)
        except ValueError:
            return None

    def _is_writable(self, path: Optional[Path]) -> bool:
        if path is None or not path.exists():
            return False
        return os.access(path, os.W_OK)

    def _resolve_attr(self, base_dirs: Sequence[Optional[Path]], names: Sequence[str]) -> Optional[Path]:
        for d in base_dirs:
            if d is None:
                continue
            for name in names:
                p = d / name
                if p.exists():
                    return p
        return None

    def _write_wmi(self, attr: str, value: str) -> None:
        wmi_dir = self.find_wmi_dir()
        if wmi_dir is None:
            raise RuntimeError(
                "predator_sense kernel module is not loaded or not bound to WMI GUID "
                f"{WMI_GUID}. Install/load predator_sense or run predatorsensed."
            )
        target = wmi_dir / attr
        if not target.exists():
            raise NotImplementedError(f"Sysfs attribute '{attr}' is not exposed by current driver/hardware")
        target.write_text(value + "\n")

    # ---- DMI / SMBIOS / GPU / Battery / HID Inspection ----

    def read_dmi_identity(self) -> Dict[str, Optional[str]]:
        dmi = self.sysfs_root / "class/dmi/id"
        return {
            "sys_vendor": self._read_str(dmi / "sys_vendor"),
            "product_name": self._read_str(dmi / "product_name"),
            "product_family": self._read_str(dmi / "product_family"),
            "product_sku": self._read_str(dmi / "product_sku"),
            "board_name": self._read_str(dmi / "board_name"),
            "bios_version": self._read_str(dmi / "bios_version"),
        }

    def read_smbios_type172(self, wmi_dir: Optional[Path] = None) -> Dict[str, Any]:
        # Prefer driver-exported sysfs attribute if present, else DMI entry raw
        if wmi_dir is not None:
            raw_attr = self._read_str(wmi_dir / "smbios_type172")
            if raw_attr:
                hex_clean = raw_attr.replace(" ", "").replace("\n", "")
                return {"present": True, "raw_hex": hex_clean, "length": len(hex_clean) // 2}
        dmi_raw = self.sysfs_root / "firmware/dmi/entries/172-0/raw"
        if dmi_raw.exists():
            try:
                data = dmi_raw.read_bytes()
                return {"present": True, "raw_hex": data.hex(), "length": len(data)}
            except OSError:
                # Present on system, unreadable without root
                return {"present": True, "raw_hex": None, "length": 0}
        return {"present": False, "raw_hex": None, "length": 0}

    def discover_gpus(self, profile: Optional[ModelProfile] = None) -> List[Dict[str, Any]]:
        """Inspect /sys/class/drm/card* for iGPU/dGPU PCI IDs & RTD3 power/runtime_status."""
        gpus: List[Dict[str, Any]] = []
        seen_slots: set[str] = set()
        for card_path_str in sorted(glob.glob(str(self.sysfs_root / "class/drm/card*"))):
            card_path = Path(card_path_str)
            if "-" in card_path.name:  # skip connectors like card0-DP-1
                continue
            dev_dir = card_path / "device"
            if not dev_dir.exists():
                continue
            vendor = (self._read_str(dev_dir / "vendor") or "").lower()
            device = (self._read_str(dev_dir / "device") or "").lower()
            subsys_v = (self._read_str(dev_dir / "subsystem_vendor") or "").lower().removeprefix("0x")
            subsys_d = (self._read_str(dev_dir / "subsystem_device") or "").lower().removeprefix("0x")
            runtime_status = self._read_str(dev_dir / "power/runtime_status") or "unknown"
            try:
                slot = os.path.basename(os.path.realpath(dev_dir))
            except OSError:
                slot = card_path.name
            if slot in seen_slots:
                continue
            seen_slots.add(slot)

            is_nvidia = vendor == "0x10de"
            is_amd_dgpu = vendor == "0x1002" and (
                runtime_status in ("suspended", "active") and len(seen_slots) > 1
            )
            is_dgpu = is_nvidia or is_amd_dgpu

            # Match against ModelProfile OC_GPU table if available
            oc_offsets: Dict[str, List[int]] = {}
            if profile and is_nvidia:
                ven_hex = vendor.removeprefix("0x").upper()
                dev_hex = device.removeprefix("0x").upper()
                sub_hex = f"{subsys_d.zfill(4)}{subsys_v.zfill(4)}".upper()
                pci_key = f"PCI\\VEN_{ven_hex}&DEV_{dev_hex}&SUBSYS_{sub_hex}"
                matched_oc = profile.gpu_oc_table.get(pci_key)
                if matched_oc is None:
                    # Also match keys with trailing '_' in legacy AN515/AN517 INIs
                    alt_key = f"PCI\\VEN_{ven_hex}&DEV_{dev_hex}_&SUBSYS_{sub_hex}"
                    matched_oc = profile.gpu_oc_table.get(alt_key)
                if matched_oc:
                    oc_offsets = {m: [c, v] for m, (c, v) in matched_oc.items()}

            gpus.append(
                {
                    "card": card_path.name,
                    "pci_slot": slot,
                    "vendor_id": vendor or None,
                    "device_id": device or None,
                    "subsys": f"{subsys_v}:{subsys_d}" if subsys_v and subsys_d else None,
                    "is_dgpu": is_dgpu,
                    "runtime_status": runtime_status,
                    "oc_offsets_mhz": oc_offsets,
                }
            )
        return gpus

    def _dgpu_runtime_status(self, gpus: Optional[List[Dict[str, Any]]] = None) -> str:
        gpu_list = gpus if gpus is not None else self.discover_gpus()
        dgpus = [g for g in gpu_list if g.get("is_dgpu")]
        if not dgpus:
            return "unavailable"
        statuses = [str(g.get("runtime_status") or "unknown") for g in dgpus]
        if any(s == "active" for s in statuses):
            return "active"
        if all(s == "suspended" for s in statuses):
            return "suspended"
        return statuses[0]

    def read_battery_status(self) -> Dict[str, Any]:
        ps_root = self.sysfs_root / "class/power_supply"
        bat_dir: Optional[Path] = None
        ac_dir: Optional[Path] = None
        for match in sorted(glob.glob(str(ps_root / "*"))):
            p = Path(match)
            ptype = (self._read_str(p / "type") or "").lower()
            if ptype == "battery" and bat_dir is None:
                bat_dir = p
            elif ptype == "mains" and ac_dir is None:
                ac_dir = p
            elif p.name.startswith("BAT") and bat_dir is None:
                bat_dir = p
            elif p.name.startswith(("AC", "ADP")) and ac_dir is None:
                ac_dir = p

        ac_online: Optional[bool] = None
        if ac_dir is not None:
            on = self._read_int(ac_dir / "online")
            if on is not None:
                ac_online = bool(on)

        if bat_dir is None:
            return {
                "present": False,
                "capacity_pct": None,
                "status": None,
                "charge_control_end_threshold": None,
                "ac_online": ac_online,
            }

        return {
            "present": True,
            "path": str(bat_dir),
            "capacity_pct": self._read_int(bat_dir / "capacity"),
            "status": self._read_str(bat_dir / "status"),
            "charge_control_end_threshold": self._read_int(bat_dir / "charge_control_end_threshold"),
            "ac_online": ac_online,
        }

    def discover_usb_hid(self) -> List[HidDeviceInfo]:
        return discover_hidraw_devices(
            sysfs_root=str(self.sysfs_root),
            dev_root=str(self.dev_root),
            only_known=True,
        )

    def _module_loaded(self, module_name: str) -> bool:
        return (self.sysfs_root / "module" / module_name).exists()

    # ---- Full Hardware Analyzer ----

    def _probe_fans(self, wmi_dir: Optional[Path], hwmon_dir: Optional[Path], profile: Optional[ModelProfile]) -> Tuple[List[str], Optional[int]]:
        # 1. Explicit kernel sysfs attribute `available_fans`
        if wmi_dir is not None:
            avail_raw = self._read_str(wmi_dir / "available_fans")
            if avail_raw:
                parsed = [f.lower() for f in avail_raw.split() if f.lower() in FAN_NAMES]
                if parsed:
                    mask_val = self._read_int(wmi_dir / "fan_support_mask")
                    return parsed, mask_val

            mask_val = self._read_int(wmi_dir / "fan_support_mask")
            if mask_val is not None:
                topo = decode_sysinfo_fan_mask(mask_val)
                if topo.supported_fans():
                    return topo.supported_fans(), mask_val

        # 2. Static model profile topology (e.g., Triton PTX17-71 CPU+GPU1+GPU2)
        if profile is not None:
            return profile.fans.supported_fans(), profile.fans.sysinfo_mask

        # 3. Dynamic probing from live WMI/hwmon attributes for unknown models
        probed: List[str] = []
        for fname in FAN_NAMES:
            mode_attrs, speed_attrs = _FAN_WMI_ATTRS[fname]
            if self._resolve_attr((wmi_dir,), mode_attrs + speed_attrs) is not None:
                probed.append(fname)
        if not probed and hwmon_dir is not None:
            if (hwmon_dir / "fan1_input").exists():
                probed.append("cpu")
            if (hwmon_dir / "fan2_input").exists():
                probed.append("gpu1")
            if (hwmon_dir / "fan3_input").exists():
                probed.append("sys1")
            if (hwmon_dir / "fan4_input").exists():
                probed.append("sys2")
            if (hwmon_dir / "fan5_input").exists():
                probed.append("gpu2")
        return probed, None

    def _probe_power_modes(
        self,
        wmi_dir: Optional[Path],
        pp_dir: Optional[Path],
        profile: Optional[ModelProfile],
        series: str,
    ) -> Tuple[str, List[str], Dict[str, str], bool]:
        # Live WMI available_power_modes takes precedence
        avail: List[str] = []
        if wmi_dir is not None:
            raw = self._read_str(wmi_dir / "available_power_modes") or ""
            avail = [x.lower() for x in raw.split() if x]
            if not avail:
                cap_mask = self._read_int(wmi_dir / "operating_mode_mask")
                if cap_mask is not None:
                    avail = decode_operating_mode_mask(cap_mask)

        # Fallback to platform_profile_choices when predator_sense isn't loaded/bound
        if not avail and pp_dir is not None:
            choices_file = pp_dir / "choices"
            if not choices_file.exists():
                choices_file = self.sysfs_root / "firmware/acpi/platform_profile_choices"
            raw_pp = self._read_str(choices_file) or ""
            avail = [x.lower() for x in raw_pp.split() if x]

        if profile is not None:
            scheme = profile.thermal_scheme
            labels = profile.display_labels()
            has_turbo = profile.has_turbo and ("turbo" in avail if avail else True)
            if not avail:
                avail = profile.scheme_modes()
        else:
            if series == "nitro":
                scheme = "nitro_2024" if ("turbo" in avail or not avail) else "nitro_2024_noturbo"
            else:
                scheme = "predator_2024"
            labels = dict(THERMAL_SCHEMES[scheme]["labels"])  # type: ignore[arg-type]
            has_turbo = "turbo" in avail if avail else bool(THERMAL_SCHEMES[scheme]["has_turbo"])

        # Ensure every available mode has a clean label
        for m in avail:
            labels.setdefault(m, m.replace("-", " ").title())
        return scheme, avail, labels, has_turbo

    def analyze_hardware(self) -> Dict[str, Any]:
        """Perform full real-hardware discovery across DMI, WMI, hwmon, LEDs, DRM, and HIDRAW."""
        dmi = self.read_dmi_identity()
        product_name = dmi.get("product_name")
        profile = resolve_model_profile(product_name)
        series = profile.series if profile else detect_series_from_name(product_name)
        generation = profile.generation if profile else "unknown"

        wmi_dir = self.find_wmi_dir()
        apge_act = self.find_apge_action_dir()
        apge_evt = self.find_apge_event_dir()
        hwmon_dir = self.find_hwmon_dir("predator_sense")
        pp_dir = self.find_platform_profile_dir()
        led_dir = self.find_kbd_led_dir()
        usb_hid = self.discover_usb_hid()
        gpus = self.discover_gpus(profile=profile)
        smbios172 = self.read_smbios_type172(wmi_dir=wmi_dir)

        supported_fans, fan_mask = self._probe_fans(wmi_dir, hwmon_dir, profile)
        scheme, avail_modes, mode_labels, has_turbo = self._probe_power_modes(wmi_dir, pp_dir, profile, series)

        # Lighting capability resolution: combine live sysfs/HID with static model info
        ec_4zone = bool(
            wmi_dir is not None and ((wmi_dir / "kbd_rgb_effect").exists() or (wmi_dir / "kbd_rgb_zones").exists())
        )
        ec_lightbar = bool(
            wmi_dir is not None
            and any((wmi_dir / a).exists() for a in ("lightbar_effect", "lightbar_color", "lightbar_behavior", "lightbar_zones"))
        )
        if not ec_lightbar and profile is not None and profile.has_lightbar and profile.lightbar_type == 1:
            ec_lightbar = wmi_dir is not None

        has_sunrex_perkey = any(d.vid == 0x05AF for d in usb_hid)
        has_usb_lightbar = any(
            d.vid in (0x04F2, 0x0D62) and any("lightbar" in r or "ring" in r or "logo" in r for r in d.roles)
            for d in usb_hid
        )
        if has_sunrex_perkey:
            kbd_led_type = 0
        elif profile is not None:
            kbd_led_type = profile.keyboard_led_type
        elif ec_4zone:
            kbd_led_type = 4
        elif led_dir is not None:
            kbd_led_type = 1
        else:
            kbd_led_type = 4 if wmi_dir is not None else 1

        if ec_lightbar:
            lb_type = 1
        elif has_usb_lightbar:
            lb_type = 2
        elif profile is not None:
            lb_type = profile.lightbar_type
        else:
            lb_type = 255

        # Permissions summary (strictly factual, no faking)
        wmi_writable = self._is_writable(wmi_dir / "power_mode") if wmi_dir else False
        hwmon_pwm_writable = bool(
            hwmon_dir and any(self._is_writable(hwmon_dir / f"pwm{i}") for i in range(1, 6))
        )
        leds_writable = self._is_writable(led_dir / "brightness") if led_dir else False
        hidraw_writable = any(d.writable for d in usb_hid)

        pp_choices: List[str] = []
        if pp_dir is not None:
            choices_p = pp_dir / "choices"
            if not choices_p.exists():
                choices_p = self.sysfs_root / "firmware/acpi/platform_profile_choices"
            pp_choices = [x for x in (self._read_str(choices_p) or "").split() if x]

        # Misc settings supported by current hardware/kernel
        bat_info = self.read_battery_status()
        has_bat_thresh = bool(
            (wmi_dir and (wmi_dir / "battery_charge_limit").exists())
            or (bat_info.get("path") and Path(str(bat_info["path"]) + "/charge_control_end_threshold").exists())
        )
        perkey_usb = any(d.vid == 0x05AF for d in usb_hid)
        settings_caps = {
            "turbo_led": bool(wmi_dir and (wmi_dir / "turbo_led").exists()),
            "lcd_overdrive": bool(self._resolve_attr((wmi_dir, apge_act), _SETTING_ATTR_MAP["lcd_overdrive"])),
            "win_key_lock": bool(
                self._resolve_attr((wmi_dir, apge_act), _SETTING_ATTR_MAP["win_key_lock"]) or perkey_usb
            ),
            "kbd_timeout_30s": bool(
                self._resolve_attr((wmi_dir, apge_act), _SETTING_ATTR_MAP["kbd_timeout_30s"]) or perkey_usb
            ),
            "boot_sound_logo": bool(self._resolve_attr((wmi_dir,), _SETTING_ATTR_MAP["boot_sound_logo"])),
            "usb_charging": bool(self._resolve_attr((wmi_dir, apge_act), _SETTING_ATTR_MAP["usb_charging"])),
            "gpu_mode": bool(self._resolve_attr((wmi_dir,), _SETTING_ATTR_MAP["gpu_mode"])),
            "battery_charge_limit": has_bat_thresh,
        }

        return {
            "identity": {
                **dmi,
                "series": series,
                "generation": generation,
                "matched_profile": profile.model_id if profile else None,
                "dynamic_probed": profile is None,
            },
            "driver": {
                "predator_sense_loaded": wmi_dir is not None,
                "wmi_path": str(wmi_dir) if wmi_dir else None,
                "apge_action_path": str(apge_act) if apge_act else None,
                "apge_event_path": str(apge_evt) if apge_evt else None,
                "hwmon_path": str(hwmon_dir) if hwmon_dir else None,
                "platform_profile_path": str(pp_dir) if pp_dir else None,
                "platform_profile_choices": pp_choices,
                "acer_wmi_loaded": self._module_loaded("acer_wmi") or (self.sysfs_root / "devices/platform/acer-wmi").exists(),
                "facer_loaded": self._module_loaded("facer") or (self.dev_root / "acer-gkbbl-0").exists(),
                "writable_sysfs": wmi_writable,
                "permissions_summary": {
                    "wmi_writable": wmi_writable,
                    "hwmon_pwm_writable": hwmon_pwm_writable,
                    "leds_writable": leds_writable,
                    "hidraw_writable": hidraw_writable,
                },
            },
            "fans": {
                "supported": supported_fans,
                "sysinfo_mask": fan_mask,
                "modes": list(FAN_MODES),
            },
            "thermal": {
                "scheme": scheme,
                "available_power_modes": avail_modes,
                "display_labels": mode_labels,
                "has_turbo": has_turbo,
            },
            "lighting": {
                "ec_4zone": ec_4zone,
                "ec_lightbar": ec_lightbar,
                "leds_kbd_backlight": str(led_dir) if led_dir else None,
                "keyboard_led_type": kbd_led_type,
                "lightbar_type": lb_type,
                "usb_hid_devices": [d.to_dict() for d in usb_hid],
            },
            "gpus": gpus,
            "settings": settings_caps,
            "smbios_type172": smbios172,
        }

    # ---- Status Telemetry ----

    def _read_fan_channel(self, wmi_dir: Optional[Path], hwmon_dir: Optional[Path], fname: str, hwmon_idx: int) -> Dict[str, Any]:
        mode_attrs, speed_attrs = _FAN_WMI_ATTRS[fname]
        mode_p = self._resolve_attr((wmi_dir,), mode_attrs)
        speed_p = self._resolve_attr((wmi_dir,), speed_attrs)
        rpm = self._read_int(hwmon_dir / f"fan{hwmon_idx}_input") if hwmon_dir else None
        mode = self._read_str(mode_p) if mode_p else None
        pct = self._read_int(speed_p) if speed_p else None
        return {"rpm": rpm, "mode": mode, "pct": pct}

    def get_status(self) -> SystemStatus:
        dmi = self.read_dmi_identity()
        product_name = dmi.get("product_name")
        profile = resolve_model_profile(product_name)
        series = profile.series if profile else detect_series_from_name(product_name)

        wmi_dir = self.find_wmi_dir()
        apge_act = self.find_apge_action_dir()
        hwmon_dir = self.find_hwmon_dir("predator_sense")
        pp_dir = self.find_platform_profile_dir()
        led_dir = self.find_kbd_led_dir()
        gpus = self.discover_gpus(profile=profile)
        dgpu_status = self._dgpu_runtime_status(gpus)
        battery = self.read_battery_status()

        pp_val: Optional[str] = None
        if pp_dir is not None:
            pp_file = pp_dir / "profile"
            if not pp_file.exists():
                pp_file = self.sysfs_root / "firmware/acpi/platform_profile"
            pp_val = self._read_str(pp_file)

        kbd_bright = self._read_int(led_dir / "brightness") if led_dir else None

        if wmi_dir is None:
            # No predator_sense WMI bound: still read real platform_profile, hwmon, battery, dGPU status (never fake!)
            fallback_hwmon = hwmon_dir or self.find_hwmon_dir(None)
            cpu_t = self._read_int(fallback_hwmon / "temp1_input") if fallback_hwmon else None
            _, avail_modes, _, _ = self._probe_power_modes(None, pp_dir, profile, series)
            return SystemStatus(
                driver_loaded=False,
                wmi_path=None,
                hwmon_path=str(hwmon_dir) if hwmon_dir else None,
                power_mode=None,
                available_power_modes=avail_modes,
                cpu_temp_c=cpu_t // 1000 if cpu_t is not None else None,
                gpu_temp_c=None,
                sys_temp_c=None,
                cpu_fan_rpm=self._read_int(hwmon_dir / "fan1_input") if hwmon_dir else None,
                gpu_fan_rpm=self._read_int(hwmon_dir / "fan2_input") if hwmon_dir else None,
                cpu_fan_mode=None,
                gpu_fan_mode=None,
                cpu_fan_pct=None,
                gpu_fan_pct=None,
                turbo_led=None,
                product_name=product_name,
                series=series,
                platform_profile=pp_val,
                dgpu_status=dgpu_status,
                gpu2_temp_c=None,
                fans={},
                kbd_brightness=kbd_bright,
                battery=battery,
                settings={},
            )

        _, avail, _, _ = self._probe_power_modes(wmi_dir, pp_dir, profile, series)
        cpu_t = self._read_int(hwmon_dir / "temp1_input") if hwmon_dir else None
        gpu_t_raw = self._read_int(hwmon_dir / "temp2_input") if hwmon_dir else None
        sys_t = self._read_int(hwmon_dir / "temp3_input") if hwmon_dir else None
        gpu2_t_raw = self._read_int(hwmon_dir / "temp4_input") if hwmon_dir else None

        # RTD3 suspended NVIDIA dGPU reports 0 in EC; surface None + dgpu_status="suspended"
        gpu_temp_c: Optional[int]
        if gpu_t_raw is None or (dgpu_status == "suspended" and gpu_t_raw == 0):
            gpu_temp_c = None
        else:
            gpu_temp_c = gpu_t_raw // 1000

        gpu2_temp_c: Optional[int] = (
            None if (gpu2_t_raw is None or (dgpu_status == "suspended" and gpu2_t_raw == 0)) else gpu2_t_raw // 1000
        )

        # Read all supported fans
        supported_fans, _ = self._probe_fans(wmi_dir, hwmon_dir, profile)
        hwmon_slot = {"cpu": 1, "gpu1": 2, "sys1": 3, "sys2": 4, "gpu2": 5}
        fans_dict: Dict[str, Dict[str, Any]] = {}
        for fname in supported_fans:
            fans_dict[fname] = self._read_fan_channel(wmi_dir, hwmon_dir, fname, hwmon_slot[fname])

        cpu_fan = fans_dict.get("cpu") or self._read_fan_channel(wmi_dir, hwmon_dir, "cpu", 1)
        gpu1_fan = fans_dict.get("gpu1") or self._read_fan_channel(wmi_dir, hwmon_dir, "gpu1", 2)
        t_led = self._read_int(wmi_dir / "turbo_led")

        settings_state: Dict[str, Any] = {}
        for key, attrs in _SETTING_ATTR_MAP.items():
            if key == "turbo_led":
                continue
            p = self._resolve_attr((wmi_dir, apge_act), attrs)
            if p is not None:
                val = self._read_int(p)
                settings_state[key] = (
                    val
                    if key in ("gpu_mode", "battery_charge_limit", "boot_sound_logo")
                    else (bool(val) if val is not None else None)
                )
        if "battery_charge_limit" not in settings_state and battery.get("charge_control_end_threshold") is not None:
            settings_state["battery_charge_limit"] = battery["charge_control_end_threshold"]

        return SystemStatus(
            driver_loaded=True,
            wmi_path=str(wmi_dir),
            hwmon_path=str(hwmon_dir) if hwmon_dir else None,
            power_mode=self._read_str(wmi_dir / "power_mode"),
            available_power_modes=avail,
            cpu_temp_c=cpu_t // 1000 if cpu_t is not None else None,
            gpu_temp_c=gpu_temp_c,
            sys_temp_c=sys_t // 1000 if sys_t is not None else None,
            cpu_fan_rpm=cpu_fan["rpm"],
            gpu_fan_rpm=gpu1_fan["rpm"],
            cpu_fan_mode=cpu_fan["mode"],
            gpu_fan_mode=gpu1_fan["mode"],
            cpu_fan_pct=cpu_fan["pct"],
            gpu_fan_pct=gpu1_fan["pct"],
            turbo_led=bool(t_led) if t_led is not None else None,
            product_name=product_name,
            series=series,
            platform_profile=pp_val,
            dgpu_status=dgpu_status,
            gpu2_temp_c=gpu2_temp_c,
            fans=fans_dict,
            kbd_brightness=kbd_bright,
            battery=battery,
            settings=settings_state,
        )

    # ---- Control Methods ----

    def set_power_mode(self, mode: str) -> None:
        wmi_dir = self.find_wmi_dir()
        avail: List[str] = []
        if wmi_dir is not None:
            avail = [x.lower() for x in (self._read_str(wmi_dir / "available_power_modes") or "").split() if x]
        m = normalize_power_mode(mode, avail or None)
        if m not in POWER_MODES and (not avail or m not in avail):
            raise ValueError(f"Unsupported power mode {mode!r}; expected one of {avail or POWER_MODES}")
        if avail and m not in avail:
            raise ValueError(f"Power mode {mode!r} is not supported on this laptop (available: {avail})")

        if wmi_dir is not None:
            self._write_wmi("power_mode", m)
            return

        # Fallback: acer-wmi / ACPI platform_profile if predator_sense isn't bound
        pp_dir = self.find_platform_profile_dir()
        if pp_dir is not None:
            pp_file = pp_dir / "profile"
            if not pp_file.exists():
                pp_file = self.sysfs_root / "firmware/acpi/platform_profile"
            pp_map = {
                "eco": "low-power",
                "quiet": "quiet",
                "balanced": "balanced",
                "extreme": "balanced-performance",
                "turbo": "performance",
            }
            target_pp = pp_map.get(m, m)
            if pp_file.exists():
                pp_file.write_text(target_pp + "\n")
                return

        raise RuntimeError(
            "predator_sense kernel module is not loaded and no writable platform_profile was found."
        )

    def set_single_fan(self, fan_name: str, mode: str, pct: Optional[int] = None) -> None:
        fname = fan_name.strip().lower()
        if fname == "gpu":
            fname = "gpu1"
        if fname not in FAN_NAMES:
            raise ValueError(f"Unknown fan {fan_name!r}; expected one of {FAN_NAMES}")
        m = mode.strip().lower()
        if m not in FAN_MODES:
            raise ValueError(f"Unsupported fan mode {mode!r}; expected one of {FAN_MODES}")
        wmi_dir = self.find_wmi_dir()
        if wmi_dir is None:
            raise RuntimeError(f"predator_sense kernel module is not loaded (GUID {WMI_GUID})")

        mode_attrs, speed_attrs = _FAN_WMI_ATTRS[fname]
        if m == "custom" and pct is not None:
            if not (0 <= pct <= 100):
                raise ValueError(f"fan speed pct must be 0..100, got {pct}")
            sp_path = self._resolve_attr((wmi_dir,), speed_attrs)
            if sp_path is None:
                raise NotImplementedError(f"Fan speed attribute for {fname} not present")
            sp_path.write_text(f"{pct}\n")
        else:
            md_path = self._resolve_attr((wmi_dir,), mode_attrs)
            if md_path is None:
                raise NotImplementedError(f"Fan mode attribute for {fname} not present")
            md_path.write_text(f"{m}\n")

    def set_fan_mode(
        self,
        mode: str,
        cpu_pct: Optional[int] = None,
        gpu_pct: Optional[int] = None,
        speeds: Optional[Dict[str, int]] = None,
        fan_modes: Optional[Dict[str, str]] = None,
    ) -> None:
        if fan_modes:
            for fname, fmode in fan_modes.items():
                sp = speeds.get(fname) if speeds else None
                self.set_single_fan(fname, fmode, pct=sp)
            return

        m = mode.lower()
        if m not in FAN_MODES:
            raise ValueError(f"Unsupported fan mode {mode!r}; expected one of {FAN_MODES}")

        if speeds:
            for fname, pct in speeds.items():
                self.set_single_fan(fname, "custom", pct=pct)
            return

        if m == "custom":
            if cpu_pct is not None:
                if not (0 <= cpu_pct <= 100):
                    raise ValueError("cpu_pct must be 0..100")
                self._write_wmi("cpu_fan_speed", str(cpu_pct))
            if gpu_pct is not None:
                if not (0 <= gpu_pct <= 100):
                    raise ValueError("gpu_pct must be 0..100")
                self.set_single_fan("gpu1", "custom", pct=gpu_pct)
            if cpu_pct is None and gpu_pct is None:
                self._write_wmi("fan_mode", "custom")
        else:
            self._write_wmi("fan_mode", m)

    def set_cpu_fan(self, mode: str, pct: Optional[int] = None) -> None:
        self.set_single_fan("cpu", mode, pct=pct)

    def set_gpu_fan(self, mode: str, pct: Optional[int] = None) -> None:
        self.set_single_fan("gpu1", mode, pct=pct)

    def set_turbo_led(self, enabled: bool) -> None:
        self._write_wmi("turbo_led", "1" if enabled else "0")

    def set_kbd_brightness(self, brightness: int) -> None:
        if not (0 <= brightness <= 100):
            raise ValueError(f"brightness must be 0..100, got {brightness}")
        led_dir = self.find_kbd_led_dir()
        if led_dir is not None and (led_dir / "brightness").exists():
            max_b = self._read_int(led_dir / "max_brightness") or 100
            scaled = round((brightness / 100.0) * max_b)
            (led_dir / "brightness").write_text(f"{scaled}\n")
            return
        raise RuntimeError("No keyboard backlight LED device found under /sys/class/leds")

    def _usb_rgb_targets(self, target: str = "auto") -> List[HidDeviceInfo]:
        devs = self.discover_usb_hid()
        t = target.lower()
        if t in ("auto", "all"):
            return devs
        if t == "keyboard":
            return [d for d in devs if "keyboard" in d.roles]
        if t in ("lightbar", "lightbar_rear", "logo", "cover_logo", "infinite_ring"):
            return [d for d in devs if any(r in d.roles for r in (t, "lightbar", "cover_logo", "infinite_ring"))]
        return [d for d in devs if d.driver == t or d.hidraw_name == t]

    def set_rgb_effect(
        self,
        mode: str,
        speed: int = 5,
        brightness: int = 100,
        direction: str = "rtl",
        rgb: Tuple[int, int, int] = (0, 200, 255),
        target: str = "auto",
    ) -> None:
        m_low = mode.lower()
        d_code = DIRECTION_CODES[direction.lower()] if isinstance(direction, str) else int(direction)
        wmi_dir = self.find_wmi_dir()

        # Route to USB HID RGB if targeted or EC WMI kbd_rgb_effect is absent
        usb_devs = self._usb_rgb_targets(target)
        prefer_usb = target.lower().startswith("usb_") or (
            usb_devs and (wmi_dir is None or not (wmi_dir / "kbd_rgb_effect").exists())
        )
        if prefer_usb and usb_devs:
            usb_mode = USB_RGB_EFFECTS.get(m_low)
            if usb_mode is None:
                raise ValueError(f"Unsupported USB RGB mode {mode!r}")
            for dev in usb_devs:
                ctrl = make_usb_rgb_controller(dev, transport=self.hid_transport)
                if isinstance(ctrl, AcerUsbController):
                    ctrl.set_effect(usb_mode, rgb=rgb, speed=speed, brightness=brightness, direction=d_code)
                elif isinstance(ctrl, (SunrexUsbKeyboard, DarfonUsbController)):
                    ctrl.set_effect(usb_mode, rgb=rgb, speed=speed, brightness=brightness, direction=d_code)
            return

        if m_low not in RGB_MODES:
            raise ValueError(f"Unsupported EC RGB mode {mode!r}; expected one of {tuple(RGB_MODES)}")
        m_code = RGB_MODES[m_low]
        encode_effect_payload(m_code, speed, brightness, d_code, rgb)
        self._write_wmi(
            "kbd_rgb_effect",
            f"{m_code} {speed} {brightness} {d_code} {rgb[0]} {rgb[1]} {rgb[2]}",
        )

    def set_rgb_zones(
        self,
        zones: List[Tuple[int, int, int]],
        brightness: int = 100,
        target: str = "auto",
    ) -> None:
        if len(zones) != 4:
            raise ValueError("Exactly 4 RGB zone tuples are required")
        if not (0 <= brightness <= 100):
            raise ValueError("brightness must be 0..100")
        for idx, z in enumerate(zones):
            encode_static_zone_u64(idx, z)

        wmi_dir = self.find_wmi_dir()
        if target.lower() != "ec" and (wmi_dir is None or not (wmi_dir / "kbd_rgb_zones").exists()):
            usb_devs = self._usb_rgb_targets("keyboard")
            if usb_devs:
                avg_r = sum(z[0] for z in zones) // 4
                avg_g = sum(z[1] for z in zones) // 4
                avg_b = sum(z[2] for z in zones) // 4
                self.set_rgb_effect("static", brightness=brightness, rgb=(avg_r, avg_g, avg_b), target="keyboard")
                return

        flat = " ".join(f"{r} {g} {b}" for (r, g, b) in zones)
        self._write_wmi("kbd_rgb_zones", f"{brightness} {flat}")

    def set_perkey_rgb(self, matrix_rgb: bytes, layout: str = "matrix") -> int:
        usb_devs = [d for d in self.discover_usb_hid() if d.vid == 0x05AF]
        if not usb_devs:
            raise RuntimeError("No Sunrex (05AF) per-key USB RGB keyboard found on /dev/hidraw*")
        ctrl = SunrexUsbKeyboard(usb_devs[0].device_path, transport=self.hid_transport)
        return ctrl.send_perkey_frame(matrix_rgb, layout=layout)

    def set_lightbar(
        self,
        mode: str,
        rgb: Tuple[int, int, int] = (0, 200, 255),
        speed: int = 5,
        brightness: int = 100,
        direction: str = "rtl",
        zones: Optional[List[Tuple[int, int, int]]] = None,
    ) -> None:
        m_low = mode.lower()
        d_code = DIRECTION_CODES[direction.lower()] if isinstance(direction, str) else int(direction)
        wmi_dir = self.find_wmi_dir()

        # 1. EC\ACPI2 Lightbar via WMI sysfs
        if wmi_dir is not None:
            if m_low == "off" and (wmi_dir / "lightbar_behavior").exists():
                self._write_wmi("lightbar_behavior", "off")
                return
            if zones and (wmi_dir / "lightbar_zones").exists():
                flat = " ".join(f"{r} {g} {b}" for (r, g, b) in zones)
                self._write_wmi("lightbar_zones", f"{brightness} {flat}")
                return
            if m_low in ("static", "off") and (wmi_dir / "lightbar_color").exists():
                r, g, b = (0, 0, 0) if m_low == "off" else rgb
                br = 0 if m_low == "off" else brightness
                if (wmi_dir / "lightbar_behavior").exists() and m_low == "static":
                    self._write_wmi("lightbar_behavior", "on")
                self._write_wmi("lightbar_color", f"{br} {r} {g} {b}")
                return
            if (wmi_dir / "lightbar_effect").exists():
                m_code = 0 if m_low == "off" else RGB_MODES.get(m_low, 0)
                br = 0 if m_low == "off" else brightness
                if (wmi_dir / "lightbar_behavior").exists() and m_low != "off":
                    self._write_wmi("lightbar_behavior", "on")
                self._write_wmi(
                    "lightbar_effect",
                    f"{m_code} {speed} {br} {d_code} {rgb[0]} {rgb[1]} {rgb[2]}",
                )
                return

        # 2. USB Lightbar / CoverLogo / InfiniteRing (04F2 / 0D62)
        usb_lb = self._usb_rgb_targets("lightbar")
        if usb_lb:
            usb_mode = USB_RGB_EFFECTS.get(m_low)
            if usb_mode is None:
                raise ValueError(f"Unsupported USB lightbar mode {mode!r}")
            for dev in usb_lb:
                ctrl = make_usb_rgb_controller(dev, transport=self.hid_transport)
                if isinstance(ctrl, AcerUsbController):
                    ctrl.set_effect(usb_mode, rgb=rgb, speed=speed, brightness=brightness, direction=d_code, role="lightbar")
                elif isinstance(ctrl, DarfonUsbController):
                    ctrl.set_effect(usb_mode, rgb=rgb, speed=speed, brightness=brightness, direction=d_code)
            return

        raise NotImplementedError("No EC\\ACPI2 or USB HID lightbar device detected on this machine")

    def set_setting(self, name: str, value: Any) -> None:
        key = name.strip().lower()
        if key not in _SETTING_ATTR_MAP:
            raise ValueError(f"Unknown setting {name!r}; expected one of {tuple(_SETTING_ATTR_MAP)}")

        if key == "turbo_led":
            self.set_turbo_led(bool(value))
            return

        wmi_dir = self.find_wmi_dir()
        apge_act = self.find_apge_action_dir()

        # Battery 80% limit: WMI sysfs OR standard Linux power_supply charge_control_end_threshold
        if key == "battery_charge_limit":
            if isinstance(value, bool):
                threshold = 80 if value else 100
            else:
                threshold = int(value)
                if threshold not in (80, 100) and not (50 <= threshold <= 100):
                    raise ValueError(f"battery_charge_limit must be 80/100 (or 50..100), got {threshold}")
            p = self._resolve_attr((wmi_dir,), _SETTING_ATTR_MAP["battery_charge_limit"])
            if p is not None:
                p.write_text(f"{threshold}\n")
                return
            bat = self.read_battery_status()
            if bat.get("path"):
                thresh_path = Path(str(bat["path"])) / "charge_control_end_threshold"
                if thresh_path.exists():
                    thresh_path.write_text(f"{threshold}\n")
                    return
            raise NotImplementedError("battery_charge_limit is not exposed by kernel or power_supply")

        if key == "gpu_mode":
            val_int = int(value)
            if val_int not in (0, 1, 2, 3):
                raise ValueError(f"gpu_mode must be 0..3, got {val_int}")
            p = self._resolve_attr((wmi_dir,), _SETTING_ATTR_MAP["gpu_mode"])
            if p is None:
                raise NotImplementedError("gpu_mode is not exposed by current predator_sense driver")
            p.write_text(f"{val_int}\n")
            return

        if key == "boot_sound_logo":
            val_int = int(value) if not isinstance(value, bool) else (1 if value else 0)
            if not (0 <= val_int <= 3):
                raise ValueError(f"boot_sound_logo must be 0..3, got {val_int}")
            p = self._resolve_attr((wmi_dir,), _SETTING_ATTR_MAP["boot_sound_logo"])
            if p is None:
                raise NotImplementedError("boot_sound_logo is not exposed by current predator_sense driver")
            p.write_text(f"{val_int}\n")
            return

        # Per-key USB keyboard uses 8-byte KeyboardHID feature reports for win_key_lock / kbd_timeout_30s
        p = self._resolve_attr((wmi_dir, apge_act), _SETTING_ATTR_MAP[key])
        if p is not None:
            if isinstance(value, str) and key == "usb_charging":
                p.write_text(value.strip() + "\n")
            else:
                p.write_text(("1" if bool(value) else "0") + "\n")
            return

        if key in ("win_key_lock", "kbd_timeout_30s"):
            perkey_devs = [d for d in self.discover_usb_hid() if d.vid == 0x05AF]
            if perkey_devs:
                misc = KeyboardHidMiscController(perkey_devs[0].device_path, transport=self.hid_transport)
                if key == "win_key_lock":
                    misc.set_win_key_lock(bool(value))
                else:
                    misc.set_backlight_30s(bool(value))
                return

        raise NotImplementedError(f"Setting '{key}' is not supported by current hardware/kernel")

    # ---- Presets ----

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

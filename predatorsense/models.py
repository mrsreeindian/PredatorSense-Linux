"""Predator / Nitro / Triton model capability registry & RGBDevice.ini database.

Derived from PredatorSense 5.2.109 (all 42 OEM `.ini` capability tables,
`RGBDevice.ini` USB HID registry, and UWP `SupportedModel.txt` / 2025-2026 specs).
Zero hardcoded personal defaults: unknown laptops fall back to live hardware probing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class UsbRgbDeviceSpec:
    """USB HID RGB device definition from RGBDevice.ini."""

    vid: int
    pid: int
    usage_page: int
    controller: str
    driver: str
    roles: Tuple[str, ...]


def _build_usb_rgb_registry() -> Dict[Tuple[int, int], UsbRgbDeviceSpec]:
    reg: Dict[Tuple[int, int], UsbRgbDeviceSpec] = {}
    # 0x04F2 Chicony (UsagePage FF02)
    for pid, roles in (
        (0x0117, ("global", "keyboard", "lightbar")),
        (0x0119, ("global", "keyboard", "lightbar")),
        (0x011A, ("global", "keyboard", "lightbar")),
    ):
        reg[(0x04F2, pid)] = UsbRgbDeviceSpec(
            vid=0x04F2,
            pid=pid,
            usage_page=0xFF02,
            controller="AcerUSBController",
            driver="usb_04f2",
            roles=roles,
        )

    # 0x05AF Sunrex (40 PIDs, UsagePage FF02)
    sunrex_bases = (
        0x766A, 0x666A, 0x866A,
        0x667A, 0x867A, 0x767A,
        0x668A, 0x868A,
    )
    for base in sunrex_bases:
        for offset in range(5):  # ..A ..E
            pid = base + offset
            reg[(0x05AF, pid)] = UsbRgbDeviceSpec(
                vid=0x05AF,
                pid=pid,
                usage_page=0xFF02,
                controller="SunrexUSBKeyboard",
                driver="usb_05af",
                roles=("keyboard",),
            )

    # 0x0D62 Darfon (8 PIDs, UsagePage FF01)
    for pid in (0xBA51, 0xA00A, 0xA01A, 0xA20A, 0xA21A, 0xA54A, 0xA55A, 0xA56A):
        reg[(0x0D62, pid)] = UsbRgbDeviceSpec(
            vid=0x0D62,
            pid=pid,
            usage_page=0xFF01,
            controller="DarfonUSBController",
            driver="usb_0d62",
            roles=("cover_logo", "lightbar", "infinite_ring"),
        )
    return reg


USB_RGB_REGISTRY: Dict[Tuple[int, int], UsbRgbDeviceSpec] = _build_usb_rgb_registry()


def lookup_usb_rgb_device(vid: int, pid: int) -> Optional[UsbRgbDeviceSpec]:
    """Lookup a USB VID/PID in the RGBDevice.ini registry."""
    return USB_RGB_REGISTRY.get((int(vid), int(pid)))


@dataclass(frozen=True)
class FanTopology:
    """Fan channels present on a laptop model."""

    cpu: int = 1
    sys1: int = 0
    sys2: int = 0
    gpu1: int = 1
    gpu2: int = 0
    sysinfo_mask: Optional[int] = None

    def supported_fans(self) -> List[str]:
        fans: List[str] = []
        if self.cpu:
            fans.append("cpu")
        if self.sys1:
            fans.append("sys1")
        if self.sys2:
            fans.append("sys2")
        if self.gpu1:
            fans.append("gpu1")
        if self.gpu2:
            fans.append("gpu2")
        return fans

    def to_dict(self) -> Dict[str, object]:
        return {
            "cpu": self.cpu,
            "sys1": self.sys1,
            "sys2": self.sys2,
            "gpu1": self.gpu1,
            "gpu2": self.gpu2,
            "sysinfo_mask": self.sysinfo_mask,
            "supported": self.supported_fans(),
        }


def decode_sysinfo_fan_mask(mask: int) -> FanTopology:
    """Decode (GetGamingSysInfo(0) >> 24) & 0xFFFF fan topology bitmask."""
    return FanTopology(
        cpu=1 if (mask & 0x0002) else 0,
        sys1=1 if (mask & 0x0008) else 0,
        gpu1=1 if (mask & 0x0020) else 0,
        sys2=1 if (mask & 0x0080) else 0,
        gpu2=1 if (mask & 0x0100) else 0,
        sysinfo_mask=mask,
    )


def decode_operating_mode_mask(mask: int) -> List[str]:
    """Decode GetGamingMiscSetting(0x0A) >> 8 operating mode capability bitmask."""
    modes: List[str] = []
    if mask & (1 << 6):
        modes.append("eco")
    if mask & (1 << 0):
        modes.append("quiet")
    if mask & (1 << 1):
        modes.append("balanced")
    if mask & (1 << 4):
        modes.append("extreme")
    if mask & (1 << 5):
        modes.append("turbo")
    return modes


def parse_smbios_type172(raw: bytes | str) -> Dict[str, object]:
    """Decode Acer SMBIOS Type 172 capability table from raw bytes or hex string."""
    if isinstance(raw, str):
        cleaned = raw.replace(" ", "").replace("\n", "").strip()
        if not cleaned:
            return {}
        try:
            data = bytes.fromhex(cleaned)
        except ValueError:
            return {}
    else:
        data = bytes(raw)

    if len(data) < 6 or data[0] != 172:
        return {}

    major = data[4]
    minor = data[5]
    if major > 2 or (major == 2 and minor >= 0x5B):
        led_init_len = 16
    elif major == 2 and minor >= 0x56:
        led_init_len = 12
    else:
        led_init_len = 8

    records: Dict[int, int] = {}
    for idx in range(6, len(data) - 2, 3):
        rec_id = data[idx]
        rec_val = data[idx + 1]
        records[rec_id] = rec_val

    out: Dict[str, object] = {
        "version": f"{major}.{minor}",
        "led_init_len": led_init_len,
        "records": records,
    }
    if 0x08 in records:
        out["keyboard_led_type"] = records[0x08]
    if 0x0A in records:
        out["color_control"] = records[0x0A]
    if 0x10 in records:
        out["lightbar_type"] = records[0x10]
    return out


# Thermal scheme metadata (UI display labels & canonical Linux WMI names)
THERMAL_SCHEMES: Dict[str, Dict[str, object]] = {
    "predator_legacy": {
        "modes": ("eco", "quiet", "balanced", "extreme", "turbo"),
        "labels": {"eco": "Eco", "quiet": "Quiet", "balanced": "Default", "extreme": "Extreme", "turbo": "Turbo"},
        "has_turbo": True,
        "protocol": "acer_gaming_function",
    },
    "predator_2024": {
        "modes": ("eco", "quiet", "balanced", "extreme", "turbo"),
        "labels": {"eco": "Eco", "quiet": "Quiet", "balanced": "Balanced", "extreme": "Performance", "turbo": "Turbo"},
        "has_turbo": True,
        "protocol": "acer_gaming_function",
    },
    "nitro_legacy": {
        "modes": ("eco", "quiet", "balanced", "extreme", "turbo"),
        "labels": {"eco": "Eco", "quiet": "Quiet", "balanced": "Default", "extreme": "Extreme", "turbo": "Turbo"},
        "has_turbo": True,
        "protocol": "nitro_system_usage",
    },
    "nitro_2024": {
        "modes": ("eco", "quiet", "balanced", "extreme", "turbo"),
        "labels": {"eco": "Eco", "quiet": "Quiet", "balanced": "Balanced", "extreme": "Performance", "turbo": "Turbo"},
        "has_turbo": True,
        "protocol": "nitro_system_usage",
    },
    "nitro_legacy_noturbo": {
        "modes": ("quiet", "balanced", "extreme"),
        "labels": {"quiet": "Quiet", "balanced": "Default", "extreme": "Performance"},
        "has_turbo": False,
        "protocol": "nitro_system_usage",
    },
    "nitro_anv15_legacy_noturbo": {
        "modes": ("quiet", "balanced", "extreme"),
        "labels": {"quiet": "Quiet", "balanced": "Default", "extreme": "Extreme"},
        "has_turbo": False,
        "protocol": "nitro_system_usage",
    },
    "nitro_2024_noturbo": {
        "modes": ("quiet", "balanced", "extreme"),
        "labels": {"quiet": "Quiet", "balanced": "Balanced", "extreme": "Performance"},
        "has_turbo": False,
        "protocol": "nitro_system_usage",
    },
}


@dataclass(frozen=True)
class ModelProfile:
    """Static capability & OC profile for an Acer Predator / Nitro / Triton model."""

    model_id: str
    series: str  # "predator" | "triton" | "nitro"
    generation: str  # "legacy_2022" | "v2023" | "v2024" | "v2025" | "v2026"
    thermal_scheme: str
    ini_mode_keys: Tuple[str, ...]
    has_turbo: bool = True
    fans: FanTopology = field(default_factory=FanTopology)
    keyboard_led_type: int = 4  # 0=PERKEY, 1=ONE_AREA, 3=THREE_AREA, 4=FOUR_AREA
    color_control: int = 2  # 0=NONE, 1=SINGLE_COLOR, 2=RGB
    lightbar_type: int = 255  # 1=EC_CONTROL, 2=USB_CONTROL, 255=NONE
    has_lightbar: bool = False
    has_magkey: bool = False
    has_dynamic_lighting: bool = False
    oc_cpu: bool = False
    pl_cpu: bool = False
    gpu_oc_table: Dict[str, Dict[str, Tuple[int, int]]] = field(default_factory=dict)
    notes: str = ""

    def scheme_modes(self) -> List[str]:
        scheme = THERMAL_SCHEMES.get(self.thermal_scheme, THERMAL_SCHEMES["predator_2024"])
        return list(scheme["modes"])  # type: ignore[arg-type]

    def display_labels(self) -> Dict[str, str]:
        scheme = THERMAL_SCHEMES.get(self.thermal_scheme, THERMAL_SCHEMES["predator_2024"])
        return dict(scheme["labels"])  # type: ignore[arg-type]


def _gpu_map(
    subsys: str,
    dev_ids: Tuple[str, ...],
    offsets: Dict[str, Tuple[int, int]],
) -> Dict[str, Dict[str, Tuple[int, int]]]:
    return {f"PCI\\VEN_10DE&DEV_{dev}&SUBSYS_{subsys}": dict(offsets) for dev in dev_ids}


def _merge_gpus(*maps: Dict[str, Dict[str, Tuple[int, int]]]) -> Dict[str, Dict[str, Tuple[int, int]]]:
    out: Dict[str, Dict[str, Tuple[int, int]]] = {}
    for m in maps:
        out.update(m)
    return out


_OC_2023_TURBO_200 = {"Quiet": (0, 0), "Default": (0, 0), "Extreme": (0, 0), "Turbo": (100, 200)}
_OC_2023_TURBO_0 = {"Quiet": (0, 0), "Default": (0, 0), "Extreme": (0, 0), "Turbo": (100, 0)}
_OC_2023_EXT50_TURBO100 = {"Quiet": (0, 0), "Default": (0, 0), "Extreme": (50, 0), "Turbo": (100, 0)}
_OC_2024_TURBO_200 = {"Quiet": (0, 0), "Balanced": (0, 0), "Performance": (0, 0), "Turbo": (100, 200)}
_OC_2024_TURBO_0 = {"Quiet": (0, 0), "Balanced": (0, 0), "Performance": (0, 0), "Turbo": (100, 0)}
_OC_2024_PERF50_TURBO100 = {"Quiet": (0, 0), "Balanced": (0, 0), "Performance": (50, 0), "Turbo": (100, 0)}
_OC_NITRO_LEGACY_NOTURBO = {"Quiet": (0, 0), "Default": (0, 0), "Performance": (100, 200)}
_OC_ANV15_2024_200 = {"Quiet": (0, 0), "Balanced": (0, 0), "Performance": (100, 200)}
_OC_ANV15_2024_0 = {"Quiet": (0, 0), "Balanced": (0, 0), "Performance": (100, 0)}
_OC_ANV15_LEGACY_200 = {"Quiet": (0, 0), "Default": (0, 0), "Extreme": (100, 200)}
_OC_ANV15_LEGACY_0 = {"Quiet": (0, 0), "Default": (0, 0), "Extreme": (100, 0)}
_OC_PH3_EXT_TURBO = {"Quiet": (0, 0), "Default": (0, 0), "Extreme": (100, 200), "Turbo": (100, 200)}


def _build_model_registry() -> Dict[str, ModelProfile]:
    models: List[ModelProfile] = [
        # --- Nitro 42-INI models (26 models) ---
        ModelProfile(
            model_id="Nitro AN14-41", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("17541025", ("28E0", "28E1"), _OC_2024_TURBO_0),
                _gpu_map("17671025", ("25AC",), _OC_2024_TURBO_0),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN16-41", series="nitro", generation="v2023",
            thermal_scheme="nitro_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("16791025", ("2860", "28E0", "28E1"), _OC_2023_EXT50_TURBO100),
                _gpu_map("168B1025", ("28A1",), _OC_2023_EXT50_TURBO100),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN16-42", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("17321025", ("2860", "28E0", "28E1"), _OC_2024_PERF50_TURBO100),
                _gpu_map("17471025", ("25AC",), _OC_2024_PERF50_TURBO100),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN16-43", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("176D1025", ("28E0", "28E1"), _OC_2024_PERF50_TURBO100),
                _gpu_map("176E1025", ("25AC",), _OC_2024_PERF50_TURBO100),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN16-51", series="nitro", generation="v2023",
            thermal_scheme="nitro_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("168A1025", ("28A1", "25AC"), _OC_2023_TURBO_200),
                _gpu_map("16781025", ("28E0", "28E1"), _OC_2023_TURBO_200),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN16-71", series="nitro", generation="v2023",
            thermal_scheme="nitro_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("16741025", ("28E0",), _OC_2023_TURBO_200),
                _gpu_map("16861025", ("28A1", "25AC"), _OC_2023_TURBO_200),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN16-72", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("17421025", ("28E1", "28E0"), _OC_2024_TURBO_0),
                _gpu_map("17461025", ("25AC",), _OC_2024_TURBO_200),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN16-73", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("176B1025", ("28E1", "28E0"), _OC_2024_TURBO_0),
                _gpu_map("176C1025", ("25AC",), _OC_2024_TURBO_0),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN17-41", series="nitro", generation="v2023",
            thermal_scheme="nitro_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("16771025", ("2860", "28E0", "28E1"), _OC_2023_EXT50_TURBO100),
                _gpu_map("16851025", ("28A1",), _OC_2023_EXT50_TURBO100),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN17-42", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("17331025", ("2860", "28E0", "28E1"), _OC_2024_PERF50_TURBO100),
                _gpu_map("17531025", ("25AC",), _OC_2024_PERF50_TURBO100),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN17-51", series="nitro", generation="v2023",
            thermal_scheme="nitro_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("16751025", ("28E0", "28E1"), _OC_2023_TURBO_200),
                _gpu_map("16871025", ("28A1", "25AC"), _OC_2023_TURBO_200),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN17-71", series="nitro", generation="v2023",
            thermal_scheme="nitro_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("16741025", ("28E0", "28E1"), _OC_2023_TURBO_200),
                _gpu_map("16861025", ("28A1",), _OC_2023_TURBO_200),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN17-72", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("17381025", ("28E0", "28E1"), _OC_2024_TURBO_0),
                _gpu_map("17451025", ("25AC",), _OC_2024_TURBO_200),
            ),
        ),
        ModelProfile(
            model_id="Nitro AN515-58", series="nitro", generation="legacy_2022",
            thermal_scheme="nitro_legacy_noturbo", ini_mode_keys=("Quiet", "Default", "Performance"),
            has_turbo=False,
            gpu_oc_table=_merge_gpus(
                _gpu_map("159C1025", ("1F9D", "25A2", "25A0", "2520", "24A0", "249D", "25AD_", "28A1_", "28A0_"), _OC_NITRO_LEGACY_NOTURBO),
                _gpu_map("16461025", ("2560",), _OC_NITRO_LEGACY_NOTURBO),
            ),
            notes="No Turbo mode",
        ),
        ModelProfile(
            model_id="Nitro AN517-55", series="nitro", generation="legacy_2022",
            thermal_scheme="nitro_legacy_noturbo", ini_mode_keys=("Quiet", "Default", "Performance"),
            has_turbo=False,
            gpu_oc_table=_gpu_map("15971025", ("1F9D", "25A2", "25A0", "2520", "249D", "24A0", "25AD_", "28A1_", "28A0_"), _OC_NITRO_LEGACY_NOTURBO),
            notes="No Turbo mode",
        ),
        ModelProfile(
            model_id="Nitro ANV14-61", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("17991025", ("28A1", "25AC", "25AD"), _OC_2024_TURBO_0),
        ),
        ModelProfile(
            model_id="Nitro ANV15-41", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024_noturbo", ini_mode_keys=("Quiet", "Balanced", "Performance"),
            has_turbo=False,
            gpu_oc_table=_merge_gpus(
                _gpu_map("17581025", ("28A0", "28A1", "25AD"), _OC_ANV15_2024_200),
                _gpu_map("17581025", ("25AC",), _OC_ANV15_2024_0),
            ),
            notes="No Turbo mode",
        ),
        ModelProfile(
            model_id="Nitro ANV15-42", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024_noturbo", ini_mode_keys=("Quiet", "Balanced", "Performance"),
            has_turbo=False,
            gpu_oc_table=_gpu_map("18551025", ("28A1", "25AC"), _OC_ANV15_2024_0),
            notes="No Turbo mode",
        ),
        ModelProfile(
            model_id="Nitro ANV15-51", series="nitro", generation="v2023",
            thermal_scheme="nitro_anv15_legacy_noturbo", ini_mode_keys=("Quiet", "Default", "Extreme"),
            has_turbo=False,
            gpu_oc_table=_merge_gpus(
                _gpu_map("171E1025", ("25AC",), _OC_ANV15_LEGACY_0),
                _gpu_map("171E1025", ("25AD", "28A1"), _OC_ANV15_LEGACY_200),
            ),
            notes="No Turbo mode",
        ),
        ModelProfile(
            model_id="Nitro ANV15-52", series="nitro", generation="v2023",
            thermal_scheme="nitro_anv15_legacy_noturbo", ini_mode_keys=("Quiet", "Default", "Extreme"),
            has_turbo=False,
            gpu_oc_table=_merge_gpus(
                _gpu_map("18541025", ("25AC",), _OC_ANV15_LEGACY_0),
                _gpu_map("18541025", ("25AD", "28A1"), _OC_ANV15_LEGACY_200),
            ),
            notes="No Turbo mode",
        ),
        ModelProfile(
            model_id="Nitro ANV16-41", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("172C1025", ("28A0", "28A1", "25AD"), _OC_2024_TURBO_200),
                _gpu_map("172C1025", ("25AC",), _OC_2024_TURBO_0),
            ),
        ),
        ModelProfile(
            model_id="Nitro ANV16-42", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("19091025", ("25AC", "28A1"), _OC_2024_TURBO_200),
        ),
        ModelProfile(
            model_id="Nitro ANV16-61", series="nitro", generation="v2025",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("18371025", ("25AC", "28A1"), _OC_2024_TURBO_200),
        ),
        ModelProfile(
            model_id="Nitro ANV16-71", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("181A1025", ("28A0", "28A1", "25AD"), _OC_2024_TURBO_200),
                _gpu_map("181A1025", ("25AC",), _OC_2024_TURBO_0),
            ),
        ),
        ModelProfile(
            model_id="Nitro ANV17-41", series="nitro", generation="v2024",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("190A1025", ("25AC", "28A1"), _OC_2024_TURBO_200),
        ),
        ModelProfile(
            model_id="Nitro ANV17-61", series="nitro", generation="v2025",
            thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("183B1025", ("25AC", "28A1"), _OC_2024_TURBO_200),
        ),

        # --- Predator 42-INI models (12 Predator + 4 Triton/Ref = 16 models) ---
        ModelProfile(
            model_id="Predator PH16-71", series="predator", generation="v2023",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            keyboard_led_type=0,
            gpu_oc_table=_merge_gpus(
                _gpu_map("166C1025", ("27E0", "2860", "28E0"), _OC_2023_TURBO_200),
                _gpu_map("16811025", ("27E0", "2860", "28E0"), _OC_2023_TURBO_200),
            ),
        ),
        ModelProfile(
            model_id="Predator PH16-72", series="predator", generation="v2024",
            thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            keyboard_led_type=0, lightbar_type=1, has_lightbar=True, has_magkey=True,
            gpu_oc_table=_merge_gpus(
                _gpu_map("172D1025", ("2757", "27E0"), _OC_2024_TURBO_200),
                _gpu_map("172D1025", ("2860",), _OC_2024_TURBO_0),
            ),
            notes="2024 Rear Lightbar (EC\\ACPI2)",
        ),
        ModelProfile(
            model_id="Predator PH18-71", series="predator", generation="v2023",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            keyboard_led_type=0,
            gpu_oc_table=_merge_gpus(
                _gpu_map("166E1025", ("27E0", "2860", "28E0"), _OC_2023_TURBO_200),
                _gpu_map("16821025", ("27E0", "2860", "28E0"), _OC_2023_TURBO_200),
            ),
        ),
        ModelProfile(
            model_id="Predator PH18-72", series="predator", generation="v2024",
            thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            keyboard_led_type=0, lightbar_type=1, has_lightbar=True, has_magkey=True,
            gpu_oc_table=_merge_gpus(
                _gpu_map("17361025", ("2757", "27E0"), _OC_2024_TURBO_200),
                _gpu_map("17361025", ("2860",), _OC_2024_TURBO_0),
            ),
            notes="2024 Rear Lightbar (EC\\ACPI2)",
        ),
        ModelProfile(
            model_id="Predator PH315-55", series="predator", generation="legacy_2022",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            oc_cpu=True, pl_cpu=True,
            gpu_oc_table=_merge_gpus(
                _gpu_map("15981025", ("2520", "24A0", "249D", "249C"), _OC_PH3_EXT_TURBO),
                _gpu_map("15991025", ("2560", "24E0", "24DD", "24DC"), _OC_PH3_EXT_TURBO),
            ),
        ),
        ModelProfile(
            model_id="Predator PH315-55s", series="predator", generation="legacy_2022",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            oc_cpu=True, pl_cpu=True,
            gpu_oc_table=_merge_gpus(
                _gpu_map("15981025", ("2520", "24A0", "249D", "249C"), _OC_PH3_EXT_TURBO),
                _gpu_map("15991025", ("2560", "24E0", "24DD", "24DC"), _OC_PH3_EXT_TURBO),
            ),
        ),
        ModelProfile(
            model_id="Predator PH3D15-71", series="predator", generation="v2023",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            oc_cpu=True, pl_cpu=True,
            gpu_oc_table=_gpu_map("17091025", ("27A0", "24A0"), _OC_PH3_EXT_TURBO),
            notes="SpatialLabs 3D",
        ),
        ModelProfile(
            model_id="Predator PHN14-51", series="predator", generation="v2024",
            thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("17291025", ("2860", "28E0", "28E1"), _OC_2024_TURBO_0),
        ),
        ModelProfile(
            model_id="Predator PHN16-71", series="predator", generation="v2023",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_gpu_map("170F1025", ("28E1", "28A1", "28E0", "28A0", "2860"), _OC_2023_TURBO_200),
        ),
        ModelProfile(
            model_id="Predator PHN16-72", series="predator", generation="v2024",
            thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("17311025", ("2860", "28E0", "28E1"), _OC_2024_TURBO_200),
        ),
        ModelProfile(
            model_id="Predator PHN18-71", series="predator", generation="v2024",
            thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("17301025", ("2860", "28E0", "28E1"), _OC_2024_TURBO_200),
        ),
        ModelProfile(
            model_id="Predator PT14-51", series="triton", generation="v2023",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_gpu_map("166D1025", ("2860", "28E0", "28E1"), _OC_2023_TURBO_0),
        ),
        ModelProfile(
            model_id="Predator PT16-51", series="triton", generation="v2023",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            gpu_oc_table=_merge_gpus(
                _gpu_map("166F1025", ("2860", "28E0", "28E1"), _OC_2023_TURBO_0),
                _gpu_map("16751025", ("2860",), _OC_2023_TURBO_0),
            ),
        ),
        ModelProfile(
            model_id="Predator PTN16-51", series="triton", generation="v2024",
            thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("17491025", ("2860", "28E0", "28E1"), _OC_2024_TURBO_0),
        ),
        ModelProfile(
            model_id="Predator PTX17-71", series="triton", generation="v2023",
            thermal_scheme="predator_legacy", ini_mode_keys=("Quiet", "Default", "Extreme", "Turbo"),
            fans=FanTopology(cpu=1, sys1=0, sys2=0, gpu1=1, gpu2=1),
            keyboard_led_type=0, lightbar_type=1, has_lightbar=True,
            gpu_oc_table=_gpu_map("167B1025", ("2757",), _OC_2023_TURBO_0),
            notes="3 fans: 1 CPU + 2 GPU (GPU1/GPU2)",
        ),
        ModelProfile(
            model_id="T7001", series="predator", generation="v2024",
            thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
            gpu_oc_table=_gpu_map("17491025", ("2860", "28E0", "28E1"), _OC_2024_TURBO_0),
            notes="Engineering / bring-up target",
        ),
    ]

    # --- Additional UWP 2025-2026 Models (SupportedModel.txt & widgets/main/*.js) ---
    for m_id in (
        "Predator PH16-73",
        "Predator PH18-73",
        "Predator PT14-52T",
        "Predator PH18-I71",
        "Predator PH18-I72",
    ):
        series = "triton" if "PT" in m_id else "predator"
        models.append(
            ModelProfile(
                model_id=m_id, series=series, generation="v2025",
                thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
                keyboard_led_type=0, has_lightbar=(series == "predator"), lightbar_type=2 if series == "predator" else 255,
                has_dynamic_lighting=True,
                notes="2025-2026 Per-Key / Dynamic Lighting",
            )
        )

    for m_id in (
        "Predator PTN16-71",
        "Predator PHN16S-71",
        "Predator PHN14-71",
        "Predator PHN16-73",
        "Predator PHN18-72",
        "Predator PHN18-I71",
        "Predator PHN16-I71",
        "Predator PHN16-I31",
        "Predator PHN16S-I51",
        "Predator PHN16S-I71",
    ):
        series = "triton" if "PT" in m_id else "predator"
        models.append(
            ModelProfile(
                model_id=m_id, series=series, generation="v2025",
                thermal_scheme="predator_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
                keyboard_led_type=4, has_dynamic_lighting=True,
                notes="2025-2026 Zone RGB",
            )
        )

    for m_id in (
        "Nitro AN16-61",
        "Nitro AN16-74",
        "Nitro AN18-61",
        "Nitro AN18-71",
        "Nitro ANV14-62",
        "Nitro ANV14-71",
        "Nitro ANV16-72",
        "Nitro ANV17-71",
        "Nitro ANV16S-61",
        "Nitro ANV16S-71",
        "Nitro AN16S-61",
    ):
        models.append(
            ModelProfile(
                model_id=m_id, series="nitro", generation="v2025",
                thermal_scheme="nitro_2024", ini_mode_keys=("Quiet", "Balanced", "Performance", "Turbo"),
                keyboard_led_type=4, has_dynamic_lighting=True,
                notes="2025+ Nitro",
            )
        )

    return {m.model_id: m for m in models}


MODEL_REGISTRY: Dict[str, ModelProfile] = _build_model_registry()

# Aliases observed in DMI/UWP strings (e.g. underscore vs hyphen)
MODEL_ALIASES: Dict[str, str] = {
    "PREDATOR PHN16_I71": "Predator PHN16-I71",
    "PHN16_I71": "Predator PHN16-I71",
}

INI_MODEL_IDS: Tuple[str, ...] = tuple(
    k for k in MODEL_REGISTRY if MODEL_REGISTRY[k].gpu_oc_table or k == "T7001"
)


def _norm_name(name: str) -> str:
    return re.sub(r"[\s_]+", " ", name.strip()).upper()


_NORM_INDEX: Dict[str, str] = {_norm_name(k): k for k in MODEL_REGISTRY}


def detect_series_from_name(product_name: Optional[str]) -> str:
    """Infer series ('predator' | 'triton' | 'nitro' | 'unknown') from DMI product_name."""
    if not product_name:
        return "unknown"
    upper = product_name.upper()
    if any(tok in upper for tok in ("PT14", "PT16", "PTN", "PTX", "TRITON")):
        return "triton"
    if "NITRO" in upper or re.search(r"\bANV?\d", upper):
        return "nitro"
    if "PREDATOR" in upper or re.search(r"\bPHN?\d", upper) or "T7001" in upper:
        return "predator"
    return "unknown"


def resolve_model_profile(product_name: Optional[str]) -> Optional[ModelProfile]:
    """Lookup a static ModelProfile from DMI product_name without guessing PHN16-71."""
    if not product_name:
        return None
    cleaned = product_name.strip()
    if cleaned in MODEL_REGISTRY:
        return MODEL_REGISTRY[cleaned]

    norm = _norm_name(cleaned)
    if norm in MODEL_ALIASES:
        return MODEL_REGISTRY[MODEL_ALIASES[norm]]
    if norm in _NORM_INDEX:
        return MODEL_REGISTRY[_NORM_INDEX[norm]]

    # Try matching model code token (e.g. "PHN16-71" inside "Predator Helios Neo PHN16-71")
    for key, profile in MODEL_REGISTRY.items():
        short = key.split()[-1].upper()
        if len(short) >= 5 and re.search(rf"\b{re.escape(short)}\b", norm.replace(" ", "-")):
            return profile
        if len(short) >= 5 and short in norm:
            return profile
    return None

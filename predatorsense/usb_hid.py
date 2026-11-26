"""Pure-stdlib Linux hidraw USB HID controllers for Predator/Nitro/Triton RGB & EC HID.

Implements verified protocols from PredatorSense 5.2.109:
- AcerUSBController (VID 0x04F2, UsagePage 0xFF02)
- SunrexUsbKeyboard (VID 0x05AF, UsagePage 0xFF02, 9B feature + 65B hid_write per-key)
- DarfonUsbController (VID 0x0D62, UsagePage 0xFF01)
- KeyboardHidMiscController (8B HID feature reports for 30s timeout & Win-key lock)
- EcHidController (64B ReportID 0xA0 EC telemetry)

Uses only Python stdlib (fcntl.ioctl + os.write) with zero third-party pip dependencies.
"""

from __future__ import annotations

import fcntl
import glob
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol, Sequence, Tuple

from .models import UsbRgbDeviceSpec, lookup_usb_rgb_device

# Linux <linux/hidraw.h> ioctl definitions
_IOC_NONE = 0
_IOC_WRITE = 1
_IOC_READ = 2
_IOC_NRBITS = 8
_IOC_TYPEBITS = 8
_IOC_SIZEBITS = 14
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS


def _ioc(direction: int, ioc_type: str, nr: int, size: int) -> int:
    return (
        (direction << _IOC_DIRSHIFT)
        | (ord(ioc_type) << _IOC_TYPESHIFT)
        | (nr << _IOC_NRSHIFT)
        | (size << _IOC_SIZESHIFT)
    )


def hidiocsfeature(length: int) -> int:
    """Compute HIDIOCSFEATURE(len) ioctl request number."""
    return _ioc(_IOC_WRITE | _IOC_READ, "H", 0x06, length)


def hidiocgfeature(length: int) -> int:
    """Compute HIDIOCGFEATURE(len) ioctl request number."""
    return _ioc(_IOC_WRITE | _IOC_READ, "H", 0x07, length)


HIDIOCGRAWINFO = _ioc(_IOC_READ, "H", 0x03, 8)


def hid_checksum(payload: Sequence[int]) -> int:
    """Compute 8th-byte Acer HID checksum: (~sum(payload[0..6])) & 0xFF."""
    if len(payload) < 7:
        raise ValueError(f"Expected at least 7 bytes for checksum, got {len(payload)}")
    return (~sum(int(b) & 0xFF for b in payload[:7])) & 0xFF


def build_feature_report_9b(cmd_bytes: Sequence[int], report_id: int = 0x00) -> bytes:
    """Build a 9-byte feature report: [report_id, b0..b6, ~sum(b0..b6)]."""
    if len(cmd_bytes) != 7:
        raise ValueError(f"Expected 7 payload bytes before checksum, got {len(cmd_bytes)}")
    body = [int(b) & 0xFF for b in cmd_bytes]
    csum = hid_checksum(body)
    return bytes([report_id & 0xFF, *body, csum])


def build_feature_report_8b(cmd_bytes: Sequence[int]) -> bytes:
    """Build an 8-byte feature report (no leading 0x00): [b0..b6, ~sum(b0..b6)]."""
    if len(cmd_bytes) != 7:
        raise ValueError(f"Expected 7 payload bytes before checksum, got {len(cmd_bytes)}")
    body = [int(b) & 0xFF for b in cmd_bytes]
    return bytes([*body, hid_checksum(body)])


class HidTransport(Protocol):
    """Abstraction over Linux /dev/hidraw* I/O for unit testing and real hardware."""

    def set_feature(self, device_path: str, report: bytes) -> int: ...
    def get_feature(self, device_path: str, report: bytes) -> bytes: ...
    def write_output(self, device_path: str, report: bytes) -> int: ...


class LinuxHidrawTransport:
    """Pure-stdlib Linux hidraw transport via os.open + fcntl.ioctl + os.write."""

    def set_feature(self, device_path: str, report: bytes) -> int:
        fd = os.open(device_path, os.O_RDWR)
        try:
            buf = bytearray(report)
            return fcntl.ioctl(fd, hidiocsfeature(len(buf)), buf, True)
        finally:
            os.close(fd)

    def get_feature(self, device_path: str, report: bytes) -> bytes:
        fd = os.open(device_path, os.O_RDWR)
        try:
            buf = bytearray(report)
            fcntl.ioctl(fd, hidiocgfeature(len(buf)), buf, True)
            return bytes(buf)
        finally:
            os.close(fd)

    def write_output(self, device_path: str, report: bytes) -> int:
        fd = os.open(device_path, os.O_RDWR)
        try:
            return os.write(fd, report)
        finally:
            os.close(fd)


@dataclass(frozen=True)
class HidDeviceInfo:
    """Discovered Linux hidraw device metadata."""

    hidraw_name: str
    device_path: str
    vid: int
    pid: int
    usage_page: Optional[int]
    driver: str
    controller: str
    roles: Tuple[str, ...]
    writable: bool
    readable: bool

    def to_dict(self) -> Dict[str, object]:
        return {
            "hidraw": self.hidraw_name,
            "path": self.device_path,
            "vid": f"{self.vid:04x}",
            "pid": f"{self.pid:04x}",
            "usage_page": f"{self.usage_page:04X}" if self.usage_page is not None else None,
            "driver": self.driver,
            "controller": self.controller,
            "roles": list(self.roles),
            "writable": self.writable,
            "readable": self.readable,
        }


def parse_usage_pages_from_descriptor(desc: bytes) -> List[int]:
    """Parse top-level HID Usage Page items (tag 0x04/0x05/0x06) from a report descriptor."""
    pages: List[int] = []
    i = 0
    n = len(desc)
    while i < n:
        b = desc[i]
        if b == 0xFE:  # Long item
            if i + 2 >= n:
                break
            data_len = desc[i + 1]
            i += 3 + data_len
            continue
        size_code = b & 0x03
        size = 4 if size_code == 3 else size_code
        item_type = (b >> 2) & 0x03
        tag = (b >> 4) & 0x0F
        if i + 1 + size > n:
            break
        # Global item (type == 1), Usage Page (tag == 0)
        if item_type == 1 and tag == 0 and size in (1, 2):
            val = int.from_bytes(desc[i + 1 : i + 1 + size], "little")
            if val not in pages:
                pages.append(val)
        i += 1 + size
    return pages


_HID_ID_RE = re.compile(r"^HID_ID=([0-9A-Fa-f]+):([0-9A-Fa-f]+):([0-9A-Fa-f]+)$", re.M)


def discover_hidraw_devices(
    sysfs_root: str = "/sys",
    dev_root: str = "/dev",
    only_known: bool = True,
) -> List[HidDeviceInfo]:
    """Scan /sys/class/hidraw/* and match RGB/Acer HID devices safely without crashing on 0600 nodes."""
    sys_path = Path(sysfs_root)
    dev_path = Path(dev_root)
    found: List[HidDeviceInfo] = []

    for entry in sorted(glob.glob(str(sys_path / "class/hidraw/hidraw*"))):
        node = Path(entry)
        name = node.name
        uevent_file = node / "device/uevent"
        if not uevent_file.exists():
            continue
        try:
            uevent_txt = uevent_file.read_text(errors="replace")
        except OSError:
            continue
        m = _HID_ID_RE.search(uevent_txt)
        if not m:
            continue
        vid = int(m.group(2), 16)
        pid = int(m.group(3), 16)
        spec: Optional[UsbRgbDeviceSpec] = lookup_usb_rgb_device(vid, pid)
        if only_known and spec is None:
            continue

        usage_pages: List[int] = []
        rdesc = node / "device/report_descriptor"
        if rdesc.exists():
            try:
                usage_pages = parse_usage_pages_from_descriptor(rdesc.read_bytes())
            except OSError:
                usage_pages = []

        selected_up: Optional[int] = None
        if spec is not None:
            if usage_pages:
                if spec.usage_page not in usage_pages:
                    # Multi-interface USB devices expose standard boot kbd (0x01) + vendor (0xFF02/0xFF01).
                    continue
                selected_up = spec.usage_page
            else:
                selected_up = spec.usage_page
        elif usage_pages:
            selected_up = usage_pages[0]

        dev_node = dev_path / name
        writable = os.access(dev_node, os.R_OK | os.W_OK) if dev_node.exists() else False
        readable = os.access(dev_node, os.R_OK) if dev_node.exists() else False

        found.append(
            HidDeviceInfo(
                hidraw_name=name,
                device_path=str(dev_node),
                vid=vid,
                pid=pid,
                usage_page=selected_up,
                driver=spec.driver if spec else f"usb_{vid:04x}",
                controller=spec.controller if spec else "UnknownHID",
                roles=spec.roles if spec else ("unknown",),
                writable=writable,
                readable=readable,
            )
        )
    return found


def _validate_rgb(rgb: Tuple[int, int, int]) -> Tuple[int, int, int]:
    r, g, b = rgb
    for name, c in (("r", r), ("g", g), ("b", b)):
        if not (0 <= int(c) <= 255):
            raise ValueError(f"RGB {name} must be 0..255, got {c}")
    return int(r), int(g), int(b)


def _sleep_ms(ms: float, sleep_fn: Callable[[float], None] = time.sleep) -> None:
    if ms > 0:
        sleep_fn(ms / 1000.0)


PERKEY_MATRIX_BYTES = 512
PERKEY_SINGLE_BYTES = 64
PERKEY_MAX_LEDS = PERKEY_MATRIX_BYTES // 3  # 170 RGB triplets


def build_perkey_matrix(
    colors: Sequence[Tuple[int, int, int]],
    brightness: int = 100,
    layout: str = "matrix",
) -> bytes:
    """Encode a sequence of (R, G, B) key colors into a Sunrex 512B ('matrix') or 64B ('O') frame."""
    if not (0 <= int(brightness) <= 100):
        raise ValueError(f"brightness must be 0..100, got {brightness}")
    lay = layout.upper()
    if lay not in ("MATRIX", "O"):
        raise ValueError(f"Unsupported Sunrex per-key layout {layout!r}; expected 'matrix' or 'O'")
    target_len = PERKEY_SINGLE_BYTES if lay == "O" else PERKEY_MATRIX_BYTES
    max_leds = target_len // 3
    scale = int(brightness) / 100.0

    buf = bytearray(target_len)
    for idx, rgb in enumerate(colors[:max_leds]):
        r, g, b = _validate_rgb(rgb)
        off = idx * 3
        buf[off] = round(r * scale)
        buf[off + 1] = round(g * scale)
        buf[off + 2] = round(b * scale)
    return bytes(buf)


def build_perkey_solid_matrix(
    rgb: Tuple[int, int, int],
    brightness: int = 100,
    layout: str = "matrix",
) -> bytes:
    """Fill all LED slots in a Sunrex per-key frame with a single scaled RGB color."""
    r, g, b = _validate_rgb(rgb)
    lay = layout.upper()
    if lay not in ("MATRIX", "O"):
        raise ValueError(f"Unsupported Sunrex per-key layout {layout!r}; expected 'matrix' or 'O'")
    max_leds = (PERKEY_SINGLE_BYTES if lay == "O" else PERKEY_MATRIX_BYTES) // 3
    return build_perkey_matrix([(r, g, b)] * max_leds, brightness=brightness, layout=layout)


def map_4zone_to_n(
    zone_colors: Sequence[Tuple[int, int, int]],
    count: int,
) -> List[Tuple[int, int, int]]:
    """Map 4 zone RGB colors to `count` LEDs via smoothstep Hermite interpolation."""
    if count <= 0:
        return []
    if len(zone_colors) != 4:
        raise ValueError(f"Expected 4 zone colors, got {len(zone_colors)}")
    zones = [_validate_rgb(c) for c in zone_colors]
    if count == 1:
        return [(
            sum(z[0] for z in zones) // 4,
            sum(z[1] for z in zones) // 4,
            sum(z[2] for z in zones) // 4,
        )]
    if count == 2:
        return [
            ((zones[0][0] + zones[1][0]) // 2, (zones[0][1] + zones[1][1]) // 2, (zones[0][2] + zones[1][2]) // 2),
            ((zones[2][0] + zones[3][0]) // 2, (zones[2][1] + zones[3][1]) // 2, (zones[2][2] + zones[3][2]) // 2),
        ]
    if count == 3:
        return [
            zones[0],
            ((zones[1][0] + zones[2][0]) // 2, (zones[1][1] + zones[2][1]) // 2, (zones[1][2] + zones[2][2]) // 2),
            zones[3],
        ]
    if count == 4:
        return list(zones)

    out: List[Tuple[int, int, int]] = []
    for idx in range(count):
        pos = (idx / (count - 1)) * 3.0
        lo = min(2, int(pos))
        frac = pos - lo
        s = frac * frac * (3.0 - 2.0 * frac)
        c0 = zones[lo]
        c1 = zones[lo + 1]
        out.append((
            round(c0[0] + (c1[0] - c0[0]) * s),
            round(c0[1] + (c1[1] - c0[1]) * s),
            round(c0[2] + (c1[2] - c0[2]) * s),
        ))
    return out


def map_4zone_to_grid(
    zone_colors: Sequence[Tuple[int, int, int]],
    rows: int = 6,
    cols: int = 21,
) -> List[Tuple[int, int, int]]:
    """Expand 4 zone RGB colors across a 2D per-key grid (row-major)."""
    if rows <= 0 or cols <= 0:
        return []
    row_colors = map_4zone_to_n(zone_colors, cols)
    out: List[Tuple[int, int, int]] = []
    for _ in range(rows):
        out.extend(row_colors)
    return out


def map_auxiliary_colors(
    zone_colors: Sequence[Tuple[int, int, int]],
    led_count: int = 2,
    is_beat: bool = False,
    brightness: int = 100,
) -> List[Tuple[int, int, int]]:
    """Map 4 zone RGB colors to auxiliary lightbar/logo LEDs with optional beat boost."""
    if led_count <= 0:
        return []
    if not (0 <= int(brightness) <= 100):
        raise ValueError(f"brightness must be 0..100, got {brightness}")
    base = map_4zone_to_n(zone_colors, led_count)
    scale = int(brightness) / 100.0
    out: List[Tuple[int, int, int]] = []
    for r, g, b in base:
        if is_beat:
            r = min(255, round(r * 1.25 + 24))
            g = min(255, round(g * 1.25 + 24))
            b = min(255, round(b * 1.25 + 24))
        out.append((round(r * scale), round(g * scale), round(b * scale)))
    return out


# Canonical effect name -> numeric HID mode code shared across USB RGB vendors
USB_RGB_EFFECTS: Dict[str, int] = {
    "off": 0x00,
    "static": 0x01,
    "breathing": 0x02,
    "wave": 0x03,
    "snake": 0x04,
    "ripple": 0x05,
    "neon": 0x06,
    "rain_drop": 0x07,
    "lightning": 0x08,
    "spot": 0x09,
    "star": 0x0A,
    "fireball": 0x0B,
    "snow": 0x0C,
    "heartbeat": 0x0D,
    "shifting": 0x0E,
    "zoom": 0x0F,
    "meteor": 0x10,
    "twinkling": 0x11,
    "rainbow": 0x13,
    "dynamic_lighting": 0x22,
}


class AcerUsbController:
    """VID 0x04F2 (Chicony, UsagePage 0xFF02) Global / Keyboard / LightBar USB HID controller."""

    def __init__(
        self,
        device_path: str,
        transport: Optional[HidTransport] = None,
    ) -> None:
        self.device_path = device_path
        self.transport = transport or LinuxHidrawTransport()

    def set_off(self, role: str = "keyboard") -> None:
        r = role.lower()
        if r == "global":
            # Off on Global (FUN_1800065f0): [00, 08, 01, 00, 00, 00, 00, 00, F6]
            self.transport.set_feature(self.device_path, build_feature_report_9b([0x08, 0x01, 0, 0, 0, 0, 0]))
            return

        subtype = 0x03 if r in ("lightbar", "lightbar_rear") else 0x02
        self.transport.set_feature(self.device_path, build_feature_report_9b([0xB1, 0, 0, 0, 0, 0, 0]))
        self.transport.set_feature(self.device_path, build_feature_report_9b([0x08, 0x02, 0, 0, 0, 0, 0]))
        self.transport.set_feature(self.device_path, build_feature_report_9b([0x14, 0, 0, 0, 0, 0, 0]))
        self.transport.set_feature(
            self.device_path,
            build_feature_report_9b([0x08, subtype, 0x01, 0x01, 0x00, 0x01, 0x00]),
        )

    def set_effect(
        self,
        mode: int,
        rgb: Tuple[int, int, int] = (0, 200, 255),
        speed: int = 5,
        brightness: int = 100,
        direction: int = 0,
        role: str = "keyboard",
    ) -> None:
        if mode == 0:
            self.set_off(role=role)
            return
        r, g, b = _validate_rgb(rgb)
        if not (0 <= speed <= 9):
            raise ValueError(f"speed must be 0..9, got {speed}")
        if not (0 <= brightness <= 100):
            raise ValueError(f"brightness must be 0..100, got {brightness}")
        if not (0 <= direction <= 3):
            raise ValueError(f"direction must be 0..3, got {direction}")

        role_l = role.lower()
        is_dl = mode == 0x22
        if not is_dl:
            self.transport.set_feature(self.device_path, build_feature_report_9b([0xB1, 0, 0, 0, 0, 0, 0]))
            if role_l != "global":
                self.transport.set_feature(self.device_path, build_feature_report_9b([0x08, 0x02, 0, 0, 0, 0, 0]))

        color_pkt = build_feature_report_9b([0x14, 0x00, 1 if is_dl else 0, r, g, b, 0x00])
        self.transport.set_feature(self.device_path, color_pkt)
        if not is_dl and role_l == "global":
            self.transport.set_feature(self.device_path, build_feature_report_9b([0x08, 0x02, 0, 0, 0, 0, 0]))

        if role_l == "keyboard":
            if is_dl:
                eff_pkt = build_feature_report_9b([0x08, 0x03, 0x22, 0x05, 0x32, 0x02, 0x01])
            else:
                eff_pkt = build_feature_report_9b(
                    [0x08, 0x02, mode & 0xFF, max(0, 10 - speed), brightness, 0x01, direction + 1]
                )
        else:
            subtype = 0x03 if role_l in ("lightbar", "lightbar_rear") else 0x04
            spd = max(0, min(6, 6 - min(speed, 6)))
            eff_pkt = build_feature_report_9b(
                [0x08, subtype, mode & 0xFF, spd, brightness, 0x01, direction + 1]
            )
        self.transport.set_feature(self.device_path, eff_pkt)


class SunrexUsbKeyboard:
    """VID 0x05AF (Sunrex, UsagePage 0xFF02) Per-Key / Zone USB keyboard controller."""

    def __init__(
        self,
        device_path: str,
        transport: Optional[HidTransport] = None,
    ) -> None:
        self.device_path = device_path
        self.transport = transport or LinuxHidrawTransport()

    def set_off(self) -> None:
        self.transport.set_feature(self.device_path, build_feature_report_9b([0xB1, 0, 0, 0, 0, 0, 0]))
        self.transport.set_feature(self.device_path, build_feature_report_9b([0x08, 0x02, 0, 0, 0, 0, 0]))
        self.transport.set_feature(self.device_path, build_feature_report_9b([0x14, 0, 0, 0, 0, 0, 0]))
        self.transport.set_feature(
            self.device_path,
            build_feature_report_9b([0x08, 0x02, 0x01, 0x01, 0x00, 0x01, 0x00]),
        )

    def set_effect(
        self,
        mode: int,
        rgb: Tuple[int, int, int] = (0, 200, 255),
        speed: int = 5,
        brightness: int = 100,
        direction: int = 0,
        custom_flag: int = 0x01,
    ) -> None:
        if mode == 0:
            self.set_off()
            return
        r, g, b = _validate_rgb(rgb)
        if not (0 <= speed <= 9):
            raise ValueError(f"speed must be 0..9, got {speed}")
        if not (0 <= brightness <= 100):
            raise ValueError(f"brightness must be 0..100, got {brightness}")
        if not (0 <= direction <= 3):
            raise ValueError(f"direction must be 0..3, got {direction}")

        mapped_mode = 0x4C if mode == 0x49 else (mode & 0xFF)
        is_perkey_4x = 1 if 0x40 <= mapped_mode <= 0x4F else 0

        self.transport.set_feature(self.device_path, build_feature_report_9b([0xB1, 0, 0, 0, 0, 0, 0]))
        self.transport.set_feature(self.device_path, build_feature_report_9b([0x08, 0x02, 0, 0, 0, 0, 0]))
        self.transport.set_feature(
            self.device_path,
            build_feature_report_9b(
                [0x08, 0x02, mapped_mode, max(0, 10 - speed), brightness, custom_flag & 0xFF, direction + 1]
            ),
        )
        self.transport.set_feature(
            self.device_path,
            build_feature_report_9b([0x14, 0x00, is_perkey_4x, r, g, b, 0x00]),
        )

    def send_perkey_frame(self, rgb_data: bytes, layout: str = "matrix") -> int:
        """Send per-key RGB LED matrix via 9B feature header + 65B hid_write output reports.

        layout == "O": single chunk (feature cmd 0x13, checksum 0xE4), 1 write of up to 65 bytes.
        layout == "matrix": 8 sequential chunks (feature cmd 0x12, checksum 0xE5), 512 bytes padded.
        Returns number of hid_write packets transmitted.
        """
        if not isinstance(rgb_data, (bytes, bytearray)):
            raise TypeError("rgb_data must be bytes or bytearray")
        lay = layout.upper()
        if lay == "O":
            header = build_feature_report_9b([0x13, 0x00, 0x00, 0x08, 0x00, 0x00, 0x00])
            self.transport.set_feature(self.device_path, header)
            chunk = bytes(rgb_data[:64]).ljust(64, b"\x00")
            self.transport.write_output(self.device_path, b"\x00" + chunk)
            return 1

        if lay != "MATRIX":
            raise ValueError(f"Unsupported Sunrex per-key layout {layout!r}; expected 'matrix' or 'O'")

        header = build_feature_report_9b([0x12, 0x00, 0x00, 0x08, 0x00, 0x00, 0x00])
        self.transport.set_feature(self.device_path, header)
        padded = bytes(rgb_data[:512]).ljust(512, b"\x00")
        chunks = 8
        for idx in range(chunks):
            slice_64 = padded[idx * 64 : (idx + 1) * 64]
            self.transport.write_output(self.device_path, b"\x00" + slice_64)
        return chunks

    def set_perkey_colors(
        self,
        colors: Sequence[Tuple[int, int, int]],
        brightness: int = 100,
        layout: str = "matrix",
    ) -> int:
        """Encode per-key (R, G, B) list with brightness scaling and send frame."""
        frame = build_perkey_matrix(colors, brightness=brightness, layout=layout)
        return self.send_perkey_frame(frame, layout=layout)

    def set_all_keys_color(
        self,
        rgb: Tuple[int, int, int],
        brightness: int = 100,
        layout: str = "matrix",
    ) -> int:
        """Fill all per-key LED slots with one RGB color and send frame."""
        frame = build_perkey_solid_matrix(rgb, brightness=brightness, layout=layout)
        return self.send_perkey_frame(frame, layout=layout)

    def clear_perkey(self, layout: str = "matrix") -> int:
        """Clear all per-key LEDs (set to black/off)."""
        return self.set_all_keys_color((0, 0, 0), brightness=0, layout=layout)


class DarfonUsbController:
    """VID 0x0D62 (Darfon, UsagePage 0xFF01) CoverLogo / LightBar / InfiniteRing controller."""

    def __init__(
        self,
        device_path: str,
        transport: Optional[HidTransport] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.device_path = device_path
        self.transport = transport or LinuxHidrawTransport()
        self.sleep_fn = sleep_fn

    def set_off(self) -> None:
        self.transport.set_feature(
            self.device_path,
            build_feature_report_9b([0x14, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00]),
        )
        _sleep_ms(15, self.sleep_fn)
        self.transport.set_feature(
            self.device_path,
            build_feature_report_9b([0x08, 0x00, 0x01, 0x01, 0x00, 0x01, 0x00]),
        )

    def set_effect(
        self,
        mode: int,
        rgb: Tuple[int, int, int] = (0, 200, 255),
        speed: int = 5,
        brightness: int = 100,
        direction: int = 0,
    ) -> None:
        if mode == 0:
            self.set_off()
            return
        if mode == 0xFF:
            self.set_per_led([rgb, rgb])
            return
        r, g, b = _validate_rgb(rgb)
        if not (0 <= speed <= 5):
            # Darfon uses 11 - 2*speed (clamped cleanly for 0..9 callers too)
            if not (0 <= speed <= 9):
                raise ValueError(f"speed must be 0..9, got {speed}")
            eff_speed = max(1, min(11, 11 - speed))
        else:
            eff_speed = max(1, 11 - 2 * speed)
        if not (0 <= brightness <= 100):
            raise ValueError(f"brightness must be 0..100, got {brightness}")
        if not (0 <= direction <= 3):
            raise ValueError(f"direction must be 0..3, got {direction}")

        mapped_mode = {0x04: 0x03, 0x05: 0x08}.get(mode, mode & 0xFF)
        self.transport.set_feature(
            self.device_path,
            build_feature_report_9b([0x14, 0x00, mode & 0xFF, r, g, b, 0x00]),
        )
        _sleep_ms(15, self.sleep_fn)
        self.transport.set_feature(
            self.device_path,
            build_feature_report_9b([0x08, 0x00, mapped_mode, eff_speed, brightness, 0x01, direction + 1]),
        )

    def set_per_led(self, leds: Sequence[Tuple[int, int, int]]) -> int:
        """Stream 2 x 4-byte [R, G, B, 0] tuples per DarfonUSBController::FUN_180002e80."""
        if not leds:
            raise ValueError("At least one RGB LED tuple is required")
        pkt = bytearray([0x00])
        for rgb in leds[:2]:
            r, g, b = _validate_rgb(rgb)
            pkt.extend((r, g, b, 0x00))
        while len(pkt) < 9:
            pkt.extend((0, 0, 0, 0))
        return self.transport.write_output(self.device_path, bytes(pkt[:9]))


class KeyboardHidMiscController:
    """8-byte HID Feature Reports for Per-Key USB keyboard misc controls (acer::KYD100::KeyboardHID)."""

    def __init__(
        self,
        device_path: str,
        transport: Optional[HidTransport] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.device_path = device_path
        self.transport = transport or LinuxHidrawTransport()
        self.sleep_fn = sleep_fn

    def set_backlight_30s(self, enabled: bool) -> None:
        en = 1 if enabled else 0
        pkt = build_feature_report_8b([0x30, 0x01, en, 0x00, 0x00, 0x00, 0x00])
        self.transport.set_feature(self.device_path, pkt)

    def get_backlight_30s(self) -> bool:
        query = build_feature_report_8b([0xB0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
        self.transport.set_feature(self.device_path, query)
        _sleep_ms(20, self.sleep_fn)
        resp = self.transport.get_feature(self.device_path, bytes([0x00] * 8))
        return bool(resp[2]) if len(resp) >= 3 else False

    def set_win_key_lock(self, locked: bool) -> None:
        val = 0x00 if locked else 0x03
        pkt = build_feature_report_8b([0x03, val, 0x00, 0x00, 0x00, 0x00, 0x00])
        self.transport.set_feature(self.device_path, pkt)

    def get_win_key_lock(self) -> bool:
        query = build_feature_report_8b([0x83, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
        self.transport.set_feature(self.device_path, query)
        _sleep_ms(20, self.sleep_fn)
        resp = self.transport.get_feature(self.device_path, bytes([0x00] * 8))
        return (resp[1] == 0) if len(resp) >= 2 else False


class EcHidController:
    """64-byte ReportID 0xA0 controller for acer::KYD100::EcHID & AcerHID2025."""

    def __init__(self, device_path: str, transport: Optional[HidTransport] = None) -> None:
        self.device_path = device_path
        self.transport = transport or LinuxHidrawTransport()

    def query(self, cmd: int, subcmd: int = 0) -> bytes:
        pkt = bytearray(64)
        pkt[0] = 0x00
        pkt[1] = 0xA0
        pkt[2] = 0x08
        pkt[3] = 0x00
        pkt[4] = cmd & 0xFF
        pkt[5] = subcmd & 0xFF
        self.transport.set_feature(self.device_path, bytes(pkt))
        return self.transport.get_feature(self.device_path, bytes([0x00] + [0xA0] + [0x00] * 62))


def make_usb_rgb_controller(
    dev: HidDeviceInfo,
    transport: Optional[HidTransport] = None,
) -> object:
    """Instantiate the appropriate USB RGB controller for a discovered HidDeviceInfo."""
    if dev.vid == 0x04F2:
        return AcerUsbController(dev.device_path, transport=transport)
    if dev.vid == 0x05AF:
        return SunrexUsbKeyboard(dev.device_path, transport=transport)
    if dev.vid == 0x0D62:
        return DarfonUsbController(dev.device_path, transport=transport)
    raise ValueError(f"Unsupported USB RGB VID {dev.vid:04x}")

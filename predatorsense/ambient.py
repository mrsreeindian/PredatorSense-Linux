"""Material Design 3 (M3) Tonal Spot ambient light extraction and keyboard scaling.

Pure-Python implementation of:
- CIE L*a*b* / CAM16 / M3 HCT color space (`rgb_to_hct`, `hct_to_rgb`)
- Dominant vibrant seed extraction (`extract_seed_color`)
- M3 `SchemeTonalSpot` palette generation (`m3_tonal_spot_palette`)
- Cross-platform Linux screen capture (`capture_screen_rgb_grid`, `AmbientSampler`)
- Temporal smoothing (`lerp_color`, `lerp_colors`)
- Hardware scaling for mono, 3-zone, 4-zone, 6x21 per-key, and lightbar (`scale_ambient_for_system`)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import io
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any, Callable, Iterable, Mapping, Sequence


RgbColor = tuple[int, int, int]
RgbGrid = list[list[RgbColor]]

# ---------------------------------------------------------------------------
# CIE XYZ / L*a*b* / CAM16 / M3 HCT Color Space (Pure Python)
# ---------------------------------------------------------------------------

_WHITE_POINT_D65 = (95.047, 100.0, 108.883)

_SRGB_TO_XYZ = (
    (0.41233895, 0.35762064, 0.18051042),
    (0.2126, 0.7152, 0.0722),
    (0.01932141, 0.11916382, 0.95034478),
)

_XYZ_TO_SRGB = (
    (3.2413774792388685, -1.5376652402851851, -0.49885366846268053),
    (-0.9691452513005321, 1.8758853451067872, 0.04156585616912061),
    (0.05562093689691305, -0.20395524564742123, 1.0571799111220335),
)

_XYZ_TO_CAT16 = (
    (0.401288, 0.650173, -0.051461),
    (-0.250268, 1.204414, 0.045854),
    (-0.002079, 0.048952, 0.953127),
)

_CAT16_TO_XYZ = (
    (1.86206786, -1.01125463, 0.14918677),
    (0.38752654, 0.62144744, -0.00897398),
    (-0.01584150, -0.03412294, 1.04996444),
)


def _clamp_int(v: float, lo: int = 0, hi: int = 255) -> int:
    if v <= lo:
        return lo
    if v >= hi:
        return hi
    return int(round(v))


def clamp_rgb(rgb: Sequence[float | int]) -> RgbColor:
    return (_clamp_int(rgb[0]), _clamp_int(rgb[1]), _clamp_int(rgb[2]))


def _srgb_to_linear(channel_0_255: float) -> float:
    normalized = max(0.0, min(255.0, float(channel_0_255))) / 255.0
    if normalized <= 0.040449936:
        return normalized / 12.92
    return ((normalized + 0.055) / 1.055) ** 2.4


def _linear_to_srgb_float(linear: float) -> float:
    if linear <= 0.0031308:
        return linear * 12.92 * 255.0
    return (1.055 * (linear ** (1.0 / 2.4)) - 0.055) * 255.0


def _mat3_mul(m: tuple[tuple[float, float, float], ...], v: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _lab_f(t: float) -> float:
    e = 216.0 / 24389.0
    kappa = 24389.0 / 27.0
    if t > e:
        return t ** (1.0 / 3.0)
    return (kappa * t + 16.0) / 116.0


def _lab_inv_f(ft: float) -> float:
    e = 216.0 / 24389.0
    kappa = 24389.0 / 27.0
    ft3 = ft * ft * ft
    if ft3 > e:
        return ft3
    return (116.0 * ft - 16.0) / kappa


def _lstar_from_y(y: float) -> float:
    return 116.0 * _lab_f(max(0.0, y) / 100.0) - 16.0


def _y_from_lstar(lstar: float) -> float:
    return 100.0 * _lab_inv_f((lstar + 16.0) / 116.0)


def _rgb_to_xyz(rgb: RgbColor) -> tuple[float, float, float]:
    lin = (_srgb_to_linear(rgb[0]), _srgb_to_linear(rgb[1]), _srgb_to_linear(rgb[2]))
    x, y, z = _mat3_mul(_SRGB_TO_XYZ, lin)
    return (x * 100.0, y * 100.0, z * 100.0)


def _xyz_to_linear_srgb(xyz: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = xyz[0] / 100.0, xyz[1] / 100.0, xyz[2] / 100.0
    return _mat3_mul(_XYZ_TO_SRGB, (x, y, z))


def _signum(x: float) -> float:
    if x < 0.0:
        return -1.0
    if x > 0.0:
        return 1.0
    return 0.0


@dataclass(frozen=True)
class _ViewingConditions:
    n: float
    aw: float
    nbb: float
    ncb: float
    c: float
    nc: float
    rgb_d: tuple[float, float, float]
    fl: float
    fl_root: float
    z: float


def _make_default_viewing_conditions() -> _ViewingConditions:
    white = _WHITE_POINT_D65
    background_lstar = 50.0
    adapting_luminance = (200.0 / math.pi) * _y_from_lstar(50.0) / 100.0
    surround = 2.0
    f = 0.8 + (surround / 10.0)
    c = 0.59 + (f - 0.9) * (0.69 - 0.59) / 0.1
    nc = f
    rgb_w = _mat3_mul(_XYZ_TO_CAT16, white)
    d = max(0.0, min(1.0, f * (1.0 - (1.0 / 3.6) * math.exp((-adapting_luminance - 42.0) / 92.0))))
    rgb_d = (
        d * (100.0 / rgb_w[0]) + 1.0 - d,
        d * (100.0 / rgb_w[1]) + 1.0 - d,
        d * (100.0 / rgb_w[2]) + 1.0 - d,
    )
    k = 1.0 / (5.0 * adapting_luminance + 1.0)
    k4 = k * k * k * k
    k4_f = 1.0 - k4
    fl = k4 * adapting_luminance + 0.1 * k4_f * k4_f * ((5.0 * adapting_luminance) ** (1.0 / 3.0))
    n = _y_from_lstar(background_lstar) / white[1]
    z = 1.48 + math.sqrt(n)
    nbb = 0.725 / (n ** 0.2)
    ncb = nbb
    rgb_af = (
        ((fl * rgb_d[0] * rgb_w[0]) / 100.0) ** 0.42,
        ((fl * rgb_d[1] * rgb_w[1]) / 100.0) ** 0.42,
        ((fl * rgb_d[2] * rgb_w[2]) / 100.0) ** 0.42,
    )
    rgb_a = (
        (400.0 * rgb_af[0]) / (rgb_af[0] + 27.13),
        (400.0 * rgb_af[1]) / (rgb_af[1] + 27.13),
        (400.0 * rgb_af[2]) / (rgb_af[2] + 27.13),
    )
    aw = (2.0 * rgb_a[0] + rgb_a[1] + 0.05 * rgb_a[2]) * nbb
    return _ViewingConditions(
        n=n,
        aw=aw,
        nbb=nbb,
        ncb=ncb,
        c=c,
        nc=nc,
        rgb_d=rgb_d,
        fl=fl,
        fl_root=fl ** 0.25,
        z=z,
    )


_DEFAULT_VC = _make_default_viewing_conditions()


def _xyz_to_cam16_jch(xyz: tuple[float, float, float]) -> tuple[float, float, float]:
    vc = _DEFAULT_VC
    r_c, g_c, b_c = _mat3_mul(_XYZ_TO_CAT16, xyz)
    r_d = vc.rgb_d[0] * r_c
    g_d = vc.rgb_d[1] * g_c
    b_d = vc.rgb_d[2] * b_c

    def _adapt(val: float) -> float:
        af = (vc.fl * abs(val) / 100.0) ** 0.42
        return _signum(val) * 400.0 * af / (af + 27.13)

    r_a = _adapt(r_d)
    g_a = _adapt(g_d)
    b_a = _adapt(b_d)

    a = (11.0 * r_a - 12.0 * g_a + b_a) / 11.0
    b = (r_a + g_a - 2.0 * b_a) / 9.0
    u = (20.0 * r_a + 20.0 * g_a + 21.0 * b_a) / 20.0
    p2 = (40.0 * r_a + 20.0 * g_a + b_a) / 20.0

    atan_rad = math.atan2(b, a)
    hue = (math.degrees(atan_rad) + 360.0) % 360.0
    hue_rad = math.radians(hue)
    ac = p2 * vc.nbb
    j = 100.0 * ((max(0.0, ac) / vc.aw) ** (vc.c * vc.z))
    hue_prime = hue + 360.0 if hue < 20.14 else hue
    e_hue = 0.25 * (math.cos(math.radians(hue_prime) + 2.0) + 3.8)
    p1 = (50000.0 / 13.0) * e_hue * vc.nc * vc.ncb
    t = (p1 * math.hypot(a, b)) / (u + 0.305)
    alpha = (1.64 - (0.29 ** vc.n)) ** 0.73 * (t ** 0.9)
    chroma = alpha * math.sqrt(max(0.0, j) / 100.0)
    return (hue, chroma, j)


def _cam16_jch_to_xyz(j: float, chroma: float, hue: float) -> tuple[float, float, float]:
    vc = _DEFAULT_VC
    if j <= 0.0:
        return (0.0, 0.0, 0.0)
    alpha = 0.0 if chroma <= 0.0 else chroma / math.sqrt(j / 100.0)
    t = (alpha / ((1.64 - (0.29 ** vc.n)) ** 0.73)) ** (1.0 / 0.9)
    h_rad = math.radians(hue)
    e_hue = 0.25 * (math.cos(h_rad + 2.0) + 3.8)
    ac = vc.aw * ((j / 100.0) ** (1.0 / (vc.c * vc.z)))
    p1 = e_hue * (50000.0 / 13.0) * vc.nc * vc.ncb
    p2 = ac / vc.nbb

    h_sin = math.sin(h_rad)
    h_cos = math.cos(h_rad)
    gamma = 23.0 * (p2 + 0.305) * t / (23.0 * p1 + 11.0 * t * h_cos + 108.0 * t * h_sin)
    a = gamma * h_cos
    b = gamma * h_sin

    r_a = (460.0 * p2 + 451.0 * a + 288.0 * b) / 1403.0
    g_a = (460.0 * p2 - 891.0 * a - 261.0 * b) / 1403.0
    b_a = (460.0 * p2 - 220.0 * a - 6300.0 * b) / 1403.0

    def _inv_adapt(val_a: float, d_factor: float) -> float:
        base = max(0.0, (27.13 * abs(val_a)) / max(1e-9, 400.0 - abs(val_a)))
        c_val = _signum(val_a) * (100.0 / vc.fl) * (base ** (1.0 / 0.42))
        return c_val / d_factor

    r_f = _inv_adapt(r_a, vc.rgb_d[0])
    g_f = _inv_adapt(g_a, vc.rgb_d[1])
    b_f = _inv_adapt(b_a, vc.rgb_d[2])
    return _mat3_mul(_CAT16_TO_XYZ, (r_f, g_f, b_f))


def rgb_to_hct(rgb: Sequence[int]) -> tuple[float, float, float]:
    """Convert an sRGB ``(r, g, b)`` tuple (0..255) to M3 HCT ``(hue, chroma, tone)``."""
    c_rgb = clamp_rgb(rgb)
    xyz = _rgb_to_xyz(c_rgb)
    hue, chroma, _ = _xyz_to_cam16_jch(xyz)
    tone = max(0.0, min(100.0, _lstar_from_y(xyz[1])))
    return (hue, chroma, tone)


def _find_xyz_for_hct(hue: float, chroma: float, y_target: float) -> tuple[float, float, float]:
    """Solve for CAM16 ``J`` in ``[0, 100]`` matching ``y_target`` at ``(hue, chroma)``."""
    lo = 0.0
    hi = 100.0
    for _ in range(22):
        mid = 0.5 * (lo + hi)
        xyz = _cam16_jch_to_xyz(mid, chroma, hue)
        if xyz[1] < y_target:
            lo = mid
        else:
            hi = mid
    return _cam16_jch_to_xyz(0.5 * (lo + hi), chroma, hue)


def _in_srgb_gamut(lin: tuple[float, float, float], eps: float = 1e-4) -> bool:
    return (
        -eps <= lin[0] <= 1.0 + eps
        and -eps <= lin[1] <= 1.0 + eps
        and -eps <= lin[2] <= 1.0 + eps
    )


def hct_to_rgb(hue: float, chroma: float, tone: float) -> RgbColor:
    """Convert M3 HCT ``(hue, chroma, tone)`` to an in-gamut sRGB ``(r, g, b)`` tuple."""
    t = max(0.0, min(100.0, float(tone)))
    if t <= 0.0001:
        return (0, 0, 0)
    if t >= 99.9999:
        return (255, 255, 255)

    h = float(hue) % 360.0
    c = max(0.0, float(chroma))
    y_target = _y_from_lstar(t)

    if c < 1e-4:
        gray = _clamp_int(_linear_to_srgb_float(y_target / 100.0))
        return (gray, gray, gray)

    xyz_full = _find_xyz_for_hct(h, c, y_target)
    lin_full = _xyz_to_linear_srgb(xyz_full)
    if _in_srgb_gamut(lin_full):
        return (
            _clamp_int(_linear_to_srgb_float(max(0.0, min(1.0, lin_full[0])))),
            _clamp_int(_linear_to_srgb_float(max(0.0, min(1.0, lin_full[1])))),
            _clamp_int(_linear_to_srgb_float(max(0.0, min(1.0, lin_full[2])))),
        )

    lo = 0.0
    hi = c
    best_lin = _xyz_to_linear_srgb(_find_xyz_for_hct(h, 0.0, y_target))
    for _ in range(18):
        mid = 0.5 * (lo + hi)
        xyz_mid = _find_xyz_for_hct(h, mid, y_target)
        lin_mid = _xyz_to_linear_srgb(xyz_mid)
        if _in_srgb_gamut(lin_mid):
            best_lin = lin_mid
            lo = mid
        else:
            hi = mid

    return (
        _clamp_int(_linear_to_srgb_float(max(0.0, min(1.0, best_lin[0])))),
        _clamp_int(_linear_to_srgb_float(max(0.0, min(1.0, best_lin[1])))),
        _clamp_int(_linear_to_srgb_float(max(0.0, min(1.0, best_lin[2])))),
    )


# ---------------------------------------------------------------------------
# Seed Color Extraction & M3 SchemeTonalSpot
# ---------------------------------------------------------------------------

_TONAL_STOPS = (10, 20, 30, 40, 50, 60, 70, 80, 90, 95)


@dataclass(frozen=True)
class TonalSpotPalette:
    """Material Design 3 Tonal Spot palette derived from a seed RGB color."""

    seed_rgb: RgbColor
    seed_hct: tuple[float, float, float]
    hue: float
    primary_chroma: float
    secondary_chroma: float
    tertiary_hue: float
    tertiary_chroma: float
    primary_tones: dict[int, RgbColor]
    secondary_tones: dict[int, RgbColor]
    tertiary_tones: dict[int, RgbColor]
    primary_led: RgbColor
    secondary_led: RgbColor
    tertiary_led: RgbColor

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _iter_rgb_pixels(pixels_or_grid: Any) -> Iterable[RgbColor]:
    """Yield ``(r, g, b)`` tuples from a flat list, 2D grid, or raw byte buffer."""
    if pixels_or_grid is None:
        return
    if isinstance(pixels_or_grid, (bytes, bytearray, memoryview)):
        raw = bytes(pixels_or_grid)
        for idx in range(0, len(raw) - 2, 3):
            yield (raw[idx], raw[idx + 1], raw[idx + 2])
        return
    if isinstance(pixels_or_grid, Sequence) and not isinstance(pixels_or_grid, (str, bytes)):
        if not pixels_or_grid:
            return
        first = pixels_or_grid[0]
        if isinstance(first, Sequence) and not isinstance(first, (str, bytes)) and first:
            # Check if 2D grid of RGB tuples: first[0] is a sequence or tuple of ints
            inner = first[0]
            if isinstance(inner, Sequence) and not isinstance(inner, (str, bytes)):
                for row in pixels_or_grid:
                    for px in row:
                        yield clamp_rgb(px)
                return
        for px in pixels_or_grid:
            yield clamp_rgb(px)
        return
    # Generic iterable of RGB tuples
    for px in pixels_or_grid:
        yield clamp_rgb(px)


def extract_seed_color(
    pixels_or_grid: Any,
    *,
    fallback: RgbColor = (66, 133, 244),
) -> RgbColor:
    """Extract the dominant vibrant M3 seed color from an image/pixel buffer.

    Quantizes pixels into 5-bit/channel buckets, filters out near-black, near-white,
    and achromatic background noise so vibrant accents win, and falls back gracefully
    on monochrome or empty inputs.
    """
    buckets: dict[int, list[int]] = {}
    total = 0
    for r, g, b in _iter_rgb_pixels(pixels_or_grid):
        key = ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3)
        entry = buckets.get(key)
        if entry is None:
            buckets[key] = [1, r, g, b]
        else:
            entry[0] += 1
            entry[1] += r
            entry[2] += g
            entry[3] += b
        total += 1

    if total == 0:
        return clamp_rgb(fallback)

    hue_population = [0.0] * 360
    candidates: list[tuple[RgbColor, float, float, float, int]] = []
    monochrome_best: tuple[int, RgbColor, float] | None = None

    for count, sum_r, sum_g, sum_b in buckets.values():
        avg_rgb = (
            _clamp_int(sum_r / count),
            _clamp_int(sum_g / count),
            _clamp_int(sum_b / count),
        )
        h, c, t = rgb_to_hct(avg_rgb)

        # Track dominant mid-tone fallback in case the entire image is monochrome
        if 10.0 <= t <= 92.0:
            if monochrome_best is None or count > monochrome_best[0]:
                monochrome_best = (count, avg_rgb, t)

        # Filter near-black, near-white, and achromatic background noise
        if t < 12.0 or t > 92.0 or c < 12.0:
            continue

        hue_idx = int(round(h)) % 360
        hue_population[hue_idx] += count
        candidates.append((avg_rgb, h, c, t, count))

    if not candidates:
        if monochrome_best is not None:
            return monochrome_best[1]
        return clamp_rgb(fallback)

    # M3-style hue-excited population + chroma scoring
    best_rgb = candidates[0][0]
    best_score = -1e9
    for avg_rgb, h, c, _t, _count in candidates:
        hue_idx = int(round(h)) % 360
        excited = 0.0
        for offset in range(-15, 16):
            excited += hue_population[(hue_idx + offset) % 360]
        proportion = excited / float(total)
        # Weight chroma heavily enough that vibrant accents beat dull backgrounds,
        # while still respecting population.
        chroma_weight = 0.3 if c < 48.0 else 0.75
        score = proportion * 70.0 + (c - 48.0) * chroma_weight + 15.0
        if score > best_score:
            best_score = score
            best_rgb = avg_rgb

    return best_rgb


def m3_tonal_spot_palette(seed_rgb: Sequence[int]) -> TonalSpotPalette:
    """Generate a Material Design 3 ``SchemeTonalSpot`` palette from ``seed_rgb``.

    - Primary: input hue, ``chroma >= 36``
    - Secondary: input hue, ``chroma = 16``
    - Tertiary: ``(hue + 60) % 360``, ``chroma = 24``
    - LED-optimized Primary/Secondary/Tertiary tones for bright RGB keyboard backlights.
    """
    c_seed = clamp_rgb(seed_rgb)
    hue, chroma, tone = rgb_to_hct(c_seed)

    primary_chroma = max(36.0, chroma)
    secondary_chroma = 16.0
    tertiary_hue = (hue + 60.0) % 360.0
    tertiary_chroma = 24.0

    primary_tones = {stop: hct_to_rgb(hue, primary_chroma, float(stop)) for stop in _TONAL_STOPS}
    secondary_tones = {stop: hct_to_rgb(hue, secondary_chroma, float(stop)) for stop in _TONAL_STOPS}
    tertiary_tones = {stop: hct_to_rgb(tertiary_hue, tertiary_chroma, float(stop)) for stop in _TONAL_STOPS}

    # LED-optimized vibrant tones (tone 55-60 gives high saturation & brightness on RGB LEDs)
    primary_led = hct_to_rgb(hue, max(48.0, primary_chroma), 58.0)
    secondary_led = hct_to_rgb(hue, max(20.0, secondary_chroma), 52.0)
    tertiary_led = hct_to_rgb(tertiary_hue, max(36.0, tertiary_chroma), 58.0)

    return TonalSpotPalette(
        seed_rgb=c_seed,
        seed_hct=(hue, chroma, tone),
        hue=hue,
        primary_chroma=primary_chroma,
        secondary_chroma=secondary_chroma,
        tertiary_hue=tertiary_hue,
        tertiary_chroma=tertiary_chroma,
        primary_tones=primary_tones,
        secondary_tones=secondary_tones,
        tertiary_tones=tertiary_tones,
        primary_led=primary_led,
        secondary_led=secondary_led,
        tertiary_led=tertiary_led,
    )


# ---------------------------------------------------------------------------
# Temporal Smoothing
# ---------------------------------------------------------------------------


def lerp_color(c1: Sequence[int], c2: Sequence[int], alpha: float) -> RgbColor:
    """Linearly interpolate between two RGB colors with ``alpha`` in ``[0.0, 1.0]``."""
    t = max(0.0, min(1.0, float(alpha)))
    inv = 1.0 - t
    return (
        _clamp_int(c1[0] * inv + c2[0] * t),
        _clamp_int(c1[1] * inv + c2[1] * t),
        _clamp_int(c1[2] * inv + c2[2] * t),
    )


def lerp_colors(
    prev_colors: Sequence[RgbColor] | RgbGrid | None,
    next_colors: Sequence[RgbColor] | RgbGrid,
    alpha: float,
) -> list[Any]:
    """Temporally smooth a list of RGB colors or a 2D RGB grid."""
    if prev_colors is None or len(prev_colors) != len(next_colors):
        if next_colors and isinstance(next_colors[0], list):
            return [[clamp_rgb(px) for px in row] for row in next_colors]  # type: ignore[union-attr]
        return [clamp_rgb(px) for px in next_colors]  # type: ignore[arg-type]

    if next_colors and isinstance(next_colors[0], list):
        out_grid: RgbGrid = []
        for prev_row, next_row in zip(prev_colors, next_colors):
            out_grid.append(lerp_colors(prev_row, next_row, alpha))  # type: ignore[arg-type]
        return out_grid

    return [
        lerp_color(prev_c, next_c, alpha)  # type: ignore[arg-type]
        for prev_c, next_c in zip(prev_colors, next_colors)
    ]


# ---------------------------------------------------------------------------
# Screen Capture (X11 / Wayland / Wallpaper Fallback)
# ---------------------------------------------------------------------------


def _downsample_pil_image(img: Any, cols: int, rows: int) -> RgbGrid:
    rgb_img = img.convert("RGB")
    resized = rgb_img.resize((cols, rows))
    pixels = list(resized.get_flattened_data()) if hasattr(resized, "get_flattened_data") else list(resized.getdata())
    grid: RgbGrid = []
    for r in range(rows):
        row_slice = pixels[r * cols : (r + 1) * cols]
        grid.append([clamp_rgb(px) for px in row_slice])
    return grid


def _image_bytes_to_grid(data: bytes, cols: int, rows: int) -> RgbGrid | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            return _downsample_pil_image(img, cols, rows)
    except Exception:
        return None


def _qpixmap_or_image_to_grid(grabbed: Any, cols: int, rows: int) -> RgbGrid | None:
    if grabbed is None:
        return None
    # Allow tests or callers to pass a prebuilt grid directly
    if isinstance(grabbed, list) and grabbed and isinstance(grabbed[0], list):
        if len(grabbed) == rows and len(grabbed[0]) == cols:
            return [[clamp_rgb(px) for px in row] for row in grabbed]

    try:
        # QPixmap -> QImage -> scaled RGB888
        img = grabbed.toImage() if hasattr(grabbed, "toImage") else grabbed
        if hasattr(img, "isNull") and img.isNull():
            return None
        if hasattr(img, "convertToFormat") and hasattr(img, "scaled"):
            from PySide6.QtGui import QImage

            rgb_img = img.scaled(cols, rows).convertToFormat(QImage.Format.Format_RGB888)
            w = rgb_img.width()
            h = rgb_img.height()
            bpl = rgb_img.bytesPerLine()
            ptr = rgb_img.constBits()
            raw = bytes(ptr)
            grid: RgbGrid = []
            for r in range(h):
                row_start = r * bpl
                row_pixels: list[RgbColor] = []
                for c in range(w):
                    off = row_start + c * 3
                    row_pixels.append((raw[off], raw[off + 1], raw[off + 2]))
                grid.append(row_pixels)
            return grid
    except Exception:
        pass

    # PIL Image fallback
    if hasattr(grabbed, "convert") and hasattr(grabbed, "resize"):
        try:
            return _downsample_pil_image(grabbed, cols, rows)
        except Exception:
            return None
    return None


def _capture_via_grim(cols: int, rows: int) -> RgbGrid | None:
    if not shutil.which("grim"):
        return None
    try:
        proc = subprocess.run(
            ["grim", "-t", "ppm", "-"],
            capture_output=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            return _image_bytes_to_grid(proc.stdout, cols, rows)
    except Exception:
        return None
    return None


def _capture_via_cli_tool(tool: str, cols: int, rows: int) -> RgbGrid | None:
    if not shutil.which(tool):
        return None
    tmp_path: str | None = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="predator_ambient_", suffix=".png")
        os.close(fd)
        if tool == "spectacle":
            cmd = ["spectacle", "-b", "-n", "-o", tmp_path]
        elif tool == "gnome-screenshot":
            cmd = ["gnome-screenshot", "-f", tmp_path]
        else:
            return None
        proc = subprocess.run(cmd, capture_output=True, timeout=3.0, check=False)
        if proc.returncode == 0 and os.path.exists(tmp_path):
            with open(tmp_path, "rb") as fh:
                data = fh.read()
            if data:
                return _image_bytes_to_grid(data, cols, rows)
    except Exception:
        return None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return None


def _capture_wallpaper_fallback(cols: int, rows: int) -> RgbGrid | None:
    candidates: list[Path] = []
    home = Path.home()
    for rel in (
        ".config/nitrogen/bg-saved.cfg",
        ".cache/swww",
        ".local/share/backgrounds",
        "Pictures/Wallpapers",
    ):
        p = home / rel
        if p.is_dir():
            for child in sorted(p.iterdir()):
                if child.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                    candidates.append(child)
                    break
    for path in candidates:
        try:
            grid = _image_bytes_to_grid(path.read_bytes(), cols, rows)
            if grid is not None:
                return grid
        except Exception:
            continue
    return None


def _default_fallback_grid(cols: int, rows: int, color: RgbColor = (32, 96, 192)) -> RgbGrid:
    return [[color for _ in range(cols)] for _ in range(rows)]


def capture_screen_rgb_grid(
    cols: int = 21,
    rows: int = 6,
    *,
    qt_grab_fn: Callable[[], Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> RgbGrid:
    """Capture the current screen and downsample it to a ``rows x cols`` RGB grid.

    Supports:
    - Wayland (`grim` on wlroots/Hyprland/Sway, `spectacle`, `gnome-screenshot`)
    - X11 (`qt_grab_fn` callback e.g. `QScreen.grabWindow(0)`, plus CLI fallbacks)
    - Wallpaper / deterministic fallback when screen capture is restricted/headless.
    """
    environ = env if env is not None else os.environ
    session_type = str(environ.get("XDG_SESSION_TYPE", "")).lower()
    is_wayland = session_type == "wayland" or bool(
        environ.get("WAYLAND_DISPLAY")
        or environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        or environ.get("SWAYSOCK")
    )

    if is_wayland:
        grid = _capture_via_grim(cols, rows)
        if grid is not None:
            return grid
        for tool in ("spectacle", "gnome-screenshot"):
            grid = _capture_via_cli_tool(tool, cols, rows)
            if grid is not None:
                return grid
        if qt_grab_fn is not None:
            try:
                grid = _qpixmap_or_image_to_grid(qt_grab_fn(), cols, rows)
                if grid is not None:
                    return grid
            except Exception:
                pass
    else:
        if qt_grab_fn is not None:
            try:
                grid = _qpixmap_or_image_to_grid(qt_grab_fn(), cols, rows)
                if grid is not None:
                    return grid
            except Exception:
                pass
        for tool in ("spectacle", "gnome-screenshot"):
            grid = _capture_via_cli_tool(tool, cols, rows)
            if grid is not None:
                return grid
        grid = _capture_via_grim(cols, rows)
        if grid is not None:
            return grid

    wp_grid = _capture_wallpaper_fallback(cols, rows)
    if wp_grid is not None:
        return wp_grid

    return _default_fallback_grid(cols, rows)


class AmbientSampler:
    """Stateful screen sampler with temporal smoothing to avoid LED flicker."""

    def __init__(self, smoothing: float = 0.35, cols: int = 21, rows: int = 6) -> None:
        self.smoothing = max(0.0, min(1.0, float(smoothing)))
        self.cols = int(cols)
        self.rows = int(rows)
        self._last_seed: RgbColor | None = None
        self._last_grid: RgbGrid | None = None

    def reset(self) -> None:
        self._last_seed = None
        self._last_grid = None

    def sample(
        self,
        *,
        qt_grab_fn: Callable[[], Any] | None = None,
        grid: RgbGrid | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[TonalSpotPalette, RgbGrid]:
        raw_grid = (
            [[clamp_rgb(px) for px in row] for row in grid]
            if grid is not None
            else capture_screen_rgb_grid(self.cols, self.rows, qt_grab_fn=qt_grab_fn, env=env)
        )

        if self._last_grid is not None and len(self._last_grid) == len(raw_grid):
            smoothed_grid: RgbGrid = lerp_colors(self._last_grid, raw_grid, self.smoothing)
        else:
            smoothed_grid = raw_grid
        self._last_grid = smoothed_grid

        raw_seed = extract_seed_color(smoothed_grid)
        if self._last_seed is not None:
            smoothed_seed = lerp_color(self._last_seed, raw_seed, self.smoothing)
        else:
            smoothed_seed = raw_seed
        self._last_seed = smoothed_seed

        palette = m3_tonal_spot_palette(smoothed_seed)
        return palette, smoothed_grid


# ---------------------------------------------------------------------------
# Hardware Scaling (Mono / 3-Zone / 4-Zone / 6x21 Per-Key / Lightbar)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AmbientSystemOutput:
    """Scaled ambient lighting output ready for PredatorSense hardware backends."""

    mono_brightness: int
    zones: list[RgbColor]
    perkey_grid: RgbGrid | None
    lightbar: list[RgbColor] | None
    palette: TonalSpotPalette

    def to_dict(self) -> dict[str, Any]:
        return {
            "mono_brightness": self.mono_brightness,
            "zones": list(self.zones),
            "perkey_grid": [list(row) for row in self.perkey_grid] if self.perkey_grid is not None else None,
            "lightbar": list(self.lightbar) if self.lightbar is not None else None,
            "palette": self.palette.to_dict(),
        }

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in {"mono_brightness", "zones", "perkey_grid", "lightbar", "palette"}


def _scale_rgb_brightness(rgb: RgbColor, brightness: float) -> RgbColor:
    factor = max(0.0, min(1.0, float(brightness) / 100.0))
    return (
        _clamp_int(rgb[0] * factor),
        _clamp_int(rgb[1] * factor),
        _clamp_int(rgb[2] * factor),
    )


def _build_perkey_ambient_grid(
    palette: TonalSpotPalette,
    brightness: float,
    screen_grid: RgbGrid | None = None,
    rows: int = 6,
    cols: int = 21,
) -> RgbGrid:
    p_led = palette.primary_led
    s_led = palette.secondary_led
    t_led = palette.tertiary_led

    grid: RgbGrid = []
    for r in range(rows):
        row_colors: list[RgbColor] = []
        v_mix = r / max(1, rows - 1)
        for c in range(cols):
            u = c / max(1, cols - 1)
            # Smooth horizontal gradient across Primary -> Secondary -> Tertiary
            if u <= 0.5:
                base = lerp_color(p_led, s_led, u * 2.0)
            else:
                base = lerp_color(s_led, t_led, (u - 0.5) * 2.0)
            # Subtle vertical tonal shift toward primary/tertiary
            accent = palette.primary_tones.get(70, p_led) if u < 0.5 else palette.tertiary_tones.get(70, t_led)
            blended = lerp_color(base, accent, 0.18 * (1.0 - v_mix))

            if screen_grid is not None and r < len(screen_grid) and c < len(screen_grid[r]):
                blended = lerp_color(blended, screen_grid[r][c], 0.35)

            row_colors.append(_scale_rgb_brightness(blended, brightness))
        grid.append(row_colors)
    return grid


def scale_ambient_for_system(
    tonal_result: TonalSpotPalette,
    keyboard_mode: str,
    zone_count: int,
    perkey_rgb: bool,
    kbd_backlight_max: int,
    brightness: int = 100,
    has_lightbar: bool = False,
    *,
    screen_grid: RgbGrid | None = None,
) -> AmbientSystemOutput:
    """Scale a ``TonalSpotPalette`` to mono, 3-zone, 4-zone, 6x21 per-key, and lightbar."""
    br = max(0, min(100, int(brightness)))
    max_bl = max(0, int(kbd_backlight_max))

    # Mono brightness: combine primary LED luminance with user brightness
    p_led = tonal_result.primary_led
    lum_ratio = (0.2126 * p_led[0] + 0.7152 * p_led[1] + 0.0722 * p_led[2]) / 255.0
    # Keep a healthy floor when brightness > 0 so ambient stays visible
    effective_ratio = (0.35 + 0.65 * lum_ratio) * (br / 100.0) if br > 0 else 0.0
    mono_brightness = max(0, min(max_bl, int(round(effective_ratio * max_bl))))

    # Multi-zone colors (3 or 4 zones)
    effective_zones = 3 if (zone_count == 3 or keyboard_mode == "3zone") else 4
    if effective_zones == 3:
        raw_zones = [
            tonal_result.primary_led,
            tonal_result.secondary_led,
            tonal_result.tertiary_led,
        ]
    else:
        raw_zones = [
            tonal_result.primary_led,
            lerp_color(tonal_result.primary_led, tonal_result.secondary_led, 0.5),
            tonal_result.secondary_led,
            tonal_result.tertiary_led,
        ]
    zones = [_scale_rgb_brightness(z, br) for z in raw_zones]

    # Per-key 6x21 grid
    is_perkey = bool(perkey_rgb or keyboard_mode == "per_key")
    perkey_grid = (
        _build_perkey_ambient_grid(tonal_result, br, screen_grid=screen_grid)
        if is_perkey
        else None
    )

    # Optional 2-zone lightbar
    lightbar = (
        [
            _scale_rgb_brightness(tonal_result.primary_led, br),
            _scale_rgb_brightness(tonal_result.tertiary_led, br),
        ]
        if has_lightbar
        else None
    )

    return AmbientSystemOutput(
        mono_brightness=mono_brightness,
        zones=zones,
        perkey_grid=perkey_grid,
        lightbar=lightbar,
        palette=tonal_result,
    )

"""Unit tests for M3 Tonal Spot ambient lighting (`predatorsense.ambient`)."""

from __future__ import annotations

import io
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest

from predatorsense.ambient import (
    AmbientSampler,
    AmbientSystemOutput,
    TonalSpotPalette,
    capture_screen_rgb_grid,
    extract_seed_color,
    hct_to_rgb,
    lerp_color,
    lerp_colors,
    m3_tonal_spot_palette,
    rgb_to_hct,
    scale_ambient_for_system,
)


def _hue_diff(a: float, b: float) -> float:
    diff = abs((a - b) % 360.0)
    return min(diff, 360.0 - diff)


# ---------------------------------------------------------------------------
# HCT Color Space Tests
# ---------------------------------------------------------------------------


def test_hct_black_white_gray_endpoints():
    assert hct_to_rgb(0.0, 0.0, 0.0) == (0, 0, 0)
    assert hct_to_rgb(180.0, 50.0, 100.0) == (255, 255, 255)

    h_b, c_b, t_b = rgb_to_hct((0, 0, 0))
    assert t_b == pytest.approx(0.0, abs=0.1)
    assert c_b == pytest.approx(0.0, abs=0.5)

    h_w, c_w, t_w = rgb_to_hct((255, 255, 255))
    assert t_w == pytest.approx(100.0, abs=0.1)
    assert c_w < 3.5

    gray = hct_to_rgb(120.0, 0.0, 50.0)
    assert abs(gray[0] - gray[1]) <= 1 and abs(gray[1] - gray[2]) <= 1


@pytest.mark.parametrize(
    "rgb",
    [
        (220, 40, 40),
        (30, 180, 90),
        (50, 120, 235),
        (200, 160, 40),
        (150, 60, 200),
    ],
)
def test_hct_roundtrip_chromatic_colors(rgb: tuple[int, int, int]):
    h, c, t = rgb_to_hct(rgb)
    rebuilt = hct_to_rgb(h, c, t)
    h2, c2, t2 = rgb_to_hct(rebuilt)
    assert _hue_diff(h, h2) < 2.0
    assert t2 == pytest.approx(t, abs=1.5)
    assert c2 == pytest.approx(c, abs=3.0)
    for ch in rebuilt:
        assert 0 <= ch <= 255


def test_hct_to_rgb_clamps_out_of_gamut_chroma():
    rgb = hct_to_rgb(210.0, 200.0, 55.0)
    assert all(0 <= ch <= 255 for ch in rgb)
    _, _, t = rgb_to_hct(rgb)
    assert t == pytest.approx(55.0, abs=2.0)


# ---------------------------------------------------------------------------
# Seed Color Extraction & M3 Tonal Spot Palette Tests
# ---------------------------------------------------------------------------


def test_extract_seed_color_filters_background_noise_so_vibrant_wins():
    pixels: list[tuple[int, int, int]] = []
    # 70% near-black, near-white, and gray noise
    pixels.extend([(8, 8, 10)] * 250)
    pixels.extend([(248, 249, 250)] * 250)
    pixels.extend([(128, 128, 130)] * 200)
    # 30% vibrant cyan-blue accent
    pixels.extend([(20, 165, 240)] * 300)

    seed = extract_seed_color(pixels)
    h, c, _ = rgb_to_hct(seed)
    _, c_expected, _ = rgb_to_hct((20, 165, 240))
    assert c >= 25.0
    assert c_expected >= 25.0
    assert _hue_diff(h, rgb_to_hct((20, 165, 240))[0]) < 15.0


def test_extract_seed_color_supports_2d_grid_and_raw_bytes():
    grid = [[(230, 50, 80) for _ in range(21)] for _ in range(6)]
    seed_grid = extract_seed_color(grid)
    assert seed_grid[0] > 180 and seed_grid[1] < 90

    raw = bytes([30, 200, 90] * 12)
    seed_bytes = extract_seed_color(raw)
    assert seed_bytes[1] > 160


def test_extract_seed_color_monochrome_and_empty_fallbacks():
    empty_seed = extract_seed_color([], fallback=(12, 34, 56))
    assert empty_seed == (12, 34, 56)

    gray_pixels = [(110, 110, 110)] * 100 + [(250, 250, 250)] * 50
    mono_seed = extract_seed_color(gray_pixels)
    assert all(0 <= ch <= 255 for ch in mono_seed)
    # Should still produce a valid M3 Tonal Spot palette
    pal = m3_tonal_spot_palette(mono_seed)
    assert isinstance(pal, TonalSpotPalette)


def test_m3_tonal_spot_palette_rules():
    # Low-chroma seed should still enforce primary_chroma >= 36
    low_chroma_pal = m3_tonal_spot_palette((120, 128, 132))
    assert low_chroma_pal.primary_chroma >= 36.0
    assert low_chroma_pal.secondary_chroma == pytest.approx(16.0)
    assert low_chroma_pal.tertiary_chroma == pytest.approx(24.0)
    assert _hue_diff(low_chroma_pal.tertiary_hue, (low_chroma_pal.hue + 60.0) % 360.0) < 0.1

    # Vibrant seed should preserve its higher chroma on primary
    seed = (240, 60, 40)
    pal = m3_tonal_spot_palette(seed)
    assert pal.primary_chroma >= 36.0
    assert pal.secondary_chroma == pytest.approx(16.0)
    assert pal.tertiary_chroma == pytest.approx(24.0)
    assert _hue_diff(pal.tertiary_hue, (pal.hue + 60.0) % 360.0) < 0.1

    for stop in (10, 20, 30, 40, 50, 60, 70, 80, 90, 95):
        assert stop in pal.primary_tones
        assert stop in pal.secondary_tones
        assert stop in pal.tertiary_tones
    for led in (pal.primary_led, pal.secondary_led, pal.tertiary_led):
        assert len(led) == 3 and all(0 <= c <= 255 for c in led)


# ---------------------------------------------------------------------------
# Temporal Smoothing & Screen Capture Tests
# ---------------------------------------------------------------------------


def test_lerp_color_and_lerp_colors():
    assert lerp_color((0, 0, 0), (100, 200, 50), 0.0) == (0, 0, 0)
    assert lerp_color((0, 0, 0), (100, 200, 50), 1.0) == (100, 200, 50)
    assert lerp_color((0, 0, 0), (100, 200, 50), 0.5) == (50, 100, 25)

    prev_list = [(0, 0, 0), (200, 100, 0)]
    next_list = [(100, 100, 100), (0, 100, 200)]
    mid_list = lerp_colors(prev_list, next_list, 0.5)
    assert mid_list == [(50, 50, 50), (100, 100, 100)]

    prev_grid = [[(0, 0, 0) for _ in range(3)] for _ in range(2)]
    next_grid = [[(100, 200, 40) for _ in range(3)] for _ in range(2)]
    mid_grid = lerp_colors(prev_grid, next_grid, 0.5)
    assert mid_grid == [[(50, 100, 20) for _ in range(3)] for _ in range(2)]


def test_capture_screen_wayland_grim():
    img = Image.new("RGB", (42, 12), color=(35, 190, 220))
    buf = io.BytesIO()
    img.save(buf, format="PPM")
    ppm_bytes = buf.getvalue()

    fake_proc = MagicMock(returncode=0, stdout=ppm_bytes)
    with (
        patch("predatorsense.ambient.shutil.which", side_effect=lambda cmd: "/usr/bin/grim" if cmd == "grim" else None),
        patch("predatorsense.ambient.subprocess.run", return_value=fake_proc) as mock_run,
    ):
        grid = capture_screen_rgb_grid(cols=21, rows=6, env={"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-1"})

    assert mock_run.called
    assert len(grid) == 6
    assert all(len(row) == 21 for row in grid)
    assert grid[0][0] == (35, 190, 220)


def test_capture_screen_x11_qt_callback_and_restricted_fallback():
    x11_img = Image.new("RGB", (64, 32), color=(210, 80, 40))
    grid_x11 = capture_screen_rgb_grid(
        cols=21,
        rows=6,
        qt_grab_fn=lambda: x11_img,
        env={"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"},
    )
    assert len(grid_x11) == 6
    assert len(grid_x11[0]) == 21
    assert grid_x11[2][10] == (210, 80, 40)

    # Restricted/headless environment with no tools must still return a valid 6x21 grid
    with patch("predatorsense.ambient.shutil.which", return_value=None):
        grid_fb = capture_screen_rgb_grid(cols=21, rows=6, qt_grab_fn=None, env={})
    assert len(grid_fb) == 6
    assert all(len(row) == 21 for row in grid_fb)


def test_ambient_sampler_temporal_smoothing():
    sampler = AmbientSampler(smoothing=0.5, cols=21, rows=6)
    red_grid = [[(220, 20, 20) for _ in range(21)] for _ in range(6)]
    blue_grid = [[(20, 40, 220) for _ in range(21)] for _ in range(6)]

    pal1, g1 = sampler.sample(grid=red_grid)
    assert pal1.seed_rgb[0] > 180
    assert g1[0][0] == (220, 20, 20)

    pal2, g2 = sampler.sample(grid=blue_grid)
    # Smoothed midway between red and blue, not an instant jump
    assert 90 <= g2[0][0][0] <= 150
    assert 90 <= g2[0][0][2] <= 150
    assert pal2.seed_rgb != (20, 40, 220)

    sampler.reset()
    pal3, _ = sampler.sample(grid=blue_grid)
    assert pal3.seed_rgb[2] > 180


# ---------------------------------------------------------------------------
# Hardware Scaling Tests
# ---------------------------------------------------------------------------


def test_scale_ambient_for_system_all_modes():
    pal = m3_tonal_spot_palette((40, 140, 245))

    # Mono mode
    mono = scale_ambient_for_system(
        pal,
        keyboard_mode="mono",
        zone_count=1,
        perkey_rgb=False,
        kbd_backlight_max=100,
        brightness=80,
        has_lightbar=False,
    )
    assert isinstance(mono, AmbientSystemOutput)
    assert 0 < mono.mono_brightness <= 100
    assert mono["mono_brightness"] == mono.mono_brightness
    assert mono.perkey_grid is None
    assert mono.lightbar is None

    # Mono with small max (e.g., sysfs max_brightness=3) and brightness=0
    mono_zero = scale_ambient_for_system(pal, "mono", 1, False, kbd_backlight_max=3, brightness=0)
    assert mono_zero.mono_brightness == 0

    # 3-zone mode
    z3 = scale_ambient_for_system(pal, "3zone", 3, False, kbd_backlight_max=100, brightness=100, has_lightbar=True)
    assert len(z3.zones) == 3
    assert all(len(c) == 3 and all(0 <= v <= 255 for v in c) for c in z3.zones)
    assert z3.lightbar is not None and len(z3.lightbar) == 2

    # 4-zone mode
    z4 = scale_ambient_for_system(pal, "4zone", 4, False, kbd_backlight_max=100, brightness=100, has_lightbar=False)
    assert len(z4.zones) == 4
    assert z4.lightbar is None

    # Per-key 6x21 mode + lightbar
    screen_grid = [[(50, 160, 240) for _ in range(21)] for _ in range(6)]
    pk = scale_ambient_for_system(
        pal,
        "per_key",
        0,
        True,
        kbd_backlight_max=100,
        brightness=90,
        has_lightbar=True,
        screen_grid=screen_grid,
    )
    assert pk.perkey_grid is not None
    assert len(pk.perkey_grid) == 6
    assert all(len(row) == 21 for row in pk.perkey_grid)
    assert all(0 <= ch <= 255 for row in pk.perkey_grid for px in row for ch in px)
    assert pk.lightbar is not None and len(pk.lightbar) == 2

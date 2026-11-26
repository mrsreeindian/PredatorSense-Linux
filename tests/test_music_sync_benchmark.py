"""Benchmarks and accuracy/regression tests for the album cover light sync pipeline."""

from __future__ import annotations

import base64
import io
import math
import os
import statistics
import tempfile
import time
import tracemalloc
import unittest
from typing import List, Tuple
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from predatorsense.gui import (
    AudioFrameState,
    GuiSnapshot,
    LinuxMprisMonitor,
    MUSIC_ANIMATION_MODES,
    MUSIC_THEMES,
    MusicAnimationEngine,
    PredatorSenseWindow,
    _enhance_rgb_for_leds,
)
from predatorsense.client import BackendClient

RGBTuple = Tuple[int, int, int]


def _rgb_dist(a: RGBTuple, b: RGBTuple) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _chroma(c: RGBTuple) -> int:
    return max(c) - min(c)


def _make_synthetic_cover(
    kind: str,
    size: Tuple[int, int] = (300, 300),
    mode: str = "RGB",
    accent1: RGBTuple = (0, 220, 255),
    accent2: RGBTuple = (230, 30, 80),
) -> Image.Image:
    w, h = size
    if kind == "dark_with_accent":
        img = Image.new("RGB", size, (8, 8, 12))
        px = img.load()
        for y in range(h // 3, 2 * h // 3):
            for x in range(w // 3, 2 * w // 3):
                px[x, y] = accent1
    elif kind == "white_with_accent":
        img = Image.new("RGB", size, (248, 248, 245))
        px = img.load()
        for y in range(h // 3, 2 * h // 3):
            for x in range(w // 3, 2 * w // 3):
                px[x, y] = accent2
    elif kind == "monochrome":
        img = Image.new("RGB", size, (0, 0, 0))
        px = img.load()
        for y in range(h):
            for x in range(w):
                v = int(255 * x / max(1, w - 1))
                px[x, y] = (v, v, v)
    elif kind == "split_tone":
        img = Image.new("RGB", size, accent2)
        px = img.load()
        for y in range(h):
            for x in range(w // 2, w):
                px[x, y] = accent1
    elif kind == "quad_color":
        img = Image.new("RGB", size, accent1)
        px = img.load()
        c3 = (255, 190, 0)
        c4 = (150, 40, 255)
        for y in range(h):
            for x in range(w):
                if x >= w // 2 and y < h // 2:
                    px[x, y] = accent2
                elif x < w // 2 and y >= h // 2:
                    px[x, y] = c3
                elif x >= w // 2 and y >= h // 2:
                    px[x, y] = c4
    elif kind == "rgba_transparent_border":
        img = Image.new("RGBA", size, (0, 0, 0, 0))
        px = img.load()
        for y in range(h // 4, 3 * h // 4):
            for x in range(w // 4, 3 * w // 4):
                px[x, y] = (accent1[0], accent1[1], accent1[2], 255)
        return img if mode == "RGBA" else img.convert(mode)
    elif kind == "all_black":
        img = Image.new("RGB", size, (0, 0, 0))
    elif kind == "all_white":
        img = Image.new("RGB", size, (255, 255, 255))
    else:
        raise ValueError(f"Unknown cover kind: {kind}")

    if mode != "RGB":
        img = img.convert(mode)
    return img


class MusicSyncBenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_palette_extraction_speed_50_plus_covers_and_modes(self) -> None:
        """Benchmark _extract_palette across 54 synthetic covers, modes, high-res, file://, data:, and http(s)://."""
        mon = LinuxMprisMonitor()
        timings_ms: List[float] = []

        with tempfile.TemporaryDirectory() as td:
            specs = []
            accents = [
                ((0, 220, 255), (230, 30, 80)),
                ((255, 160, 0), (120, 40, 255)),
                ((30, 230, 110), (255, 50, 180)),
                ((240, 60, 20), (20, 140, 255)),
                ((180, 255, 30), (200, 0, 120)),
                ((0, 255, 190), (255, 90, 40)),
            ]
            kinds = [
                "dark_with_accent",
                "white_with_accent",
                "monochrome",
                "split_tone",
                "quad_color",
                "all_black",
                "all_white",
            ]
            # 6 * 7 = 42 RGB covers
            idx = 0
            for a1, a2 in accents:
                for k in kinds:
                    specs.append((f"c_{idx}_{k}.png", k, (300, 300), "RGB", a1, a2))
                    idx += 1
            # + 12 extra mode / high-res covers = 54 total
            specs.extend([
                ("hi_1024_split.png", "split_tone", (1024, 1024), "RGB", accents[0][0], accents[0][1]),
                ("hi_1024_quad.png", "quad_color", (1024, 1024), "RGB", accents[1][0], accents[1][1]),
                ("hi_1024_dark.png", "dark_with_accent", (1024, 1024), "RGB", accents[2][0], accents[2][1]),
                ("mode_rgba.png", "rgba_transparent_border", (300, 300), "RGBA", accents[0][0], accents[0][1]),
                ("mode_p_split.png", "split_tone", (300, 300), "P", accents[0][0], accents[0][1]),
                ("mode_p_quad.png", "quad_color", (300, 300), "P", accents[1][0], accents[1][1]),
                ("mode_l_mono.png", "monochrome", (300, 300), "L", accents[0][0], accents[0][1]),
                ("mode_la.png", "monochrome", (300, 300), "LA", accents[0][0], accents[0][1]),
                ("space path cover.png", "split_tone", (300, 300), "RGB", accents[3][0], accents[3][1]),
                ("small_64.png", "quad_color", (64, 64), "RGB", accents[4][0], accents[4][1]),
                ("wide_600x200.png", "split_tone", (600, 200), "RGB", accents[5][0], accents[5][1]),
                ("tall_200x600.png", "split_tone", (200, 600), "RGB", accents[2][0], accents[2][1]),
            ])
            self.assertGreaterEqual(len(specs), 54)

            urls: List[str] = []
            for fname, kind, sz, md, a1, a2 in specs:
                path = os.path.join(td, fname)
                _make_synthetic_cover(kind, sz, md, a1, a2).save(path)
                url = "file://" + path.replace(" ", "%20")
                urls.append(url)
                mon._art_cache.clear()
                t0 = time.perf_counter()
                pal = mon._extract_palette(url)
                dt_ms = (time.perf_counter() - t0) * 1000.0
                timings_ms.append(dt_ms)
                self.assertIsNotNone(pal, f"Failed to extract palette for {fname}")
                self.assertEqual(len(pal), 4)

            mean_ms = statistics.mean(timings_ms)
            p95_ms = sorted(timings_ms)[int(0.95 * len(timings_ms))]
            max_ms = max(timings_ms)
            self.assertLess(mean_ms, 15.0, f"Mean extraction too slow: {mean_ms:.2f} ms")
            self.assertLess(max_ms, 50.0, f"Max extraction too slow: {max_ms:.2f} ms (p95={p95_ms:.2f} ms)")

            # Verify HTTP(S) caching (1st miss fetches, 2nd hit does not call urlopen)
            buf = io.BytesIO()
            _make_synthetic_cover("split_tone", (256, 256)).save(buf, format="PNG")
            png_bytes = buf.getvalue()

            fake_resp = MagicMock()
            fake_resp.read.return_value = png_bytes
            fake_resp.__enter__.return_value = fake_resp
            fake_resp.__exit__.return_value = False

            mon._art_cache.clear()
            with patch("urllib.request.urlopen", return_value=fake_resp) as mock_open:
                http_url = "https://example.com/album/cover1.png"
                p1 = mon._extract_palette(http_url)
                t_hit = time.perf_counter()
                p2 = mon._extract_palette(http_url)
                hit_ms = (time.perf_counter() - t_hit) * 1000.0
                self.assertEqual(mock_open.call_count, 1)
                self.assertEqual(p1, p2)
                self.assertLess(hit_ms, 0.5)

            # Verify data:image/png;base64,... URI support (used by Chromium/Electron players)
            b64 = base64.b64encode(png_bytes).decode("ascii")
            data_url = f"data:image/png;base64,{b64}"
            data_pal = mon._extract_palette(data_url)
            self.assertIsNotNone(data_pal, "data:image/png;base64,... URIs must be supported")
            self.assertEqual(len(data_pal), 4)

    def test_palette_color_accuracy_vibrancy_and_distinctness(self) -> None:
        """Audit that accent colors beat dark/white backgrounds and zones 1..4 are distinct."""
        mon = LinuxMprisMonitor()
        with tempfile.TemporaryDirectory() as td:
            # 1. Dark background (89%) + vibrant cyan accent (11%)
            p_dark = os.path.join(td, "dark_accent.png")
            _make_synthetic_cover("dark_with_accent", (300, 300), accent1=(0, 220, 255)).save(p_dark)
            pal_dark = mon._extract_palette(f"file://{p_dark}")
            self.assertIsNotNone(pal_dark)
            # Dominant zone pal[1] (used by Static Album Dominant) should be vibrant cyan, not dark gray
            self.assertGreaterEqual(
                _chroma(pal_dark[1]),
                120,
                f"Dark background dominated pal[1]={pal_dark[1]} instead of cyan accent: {pal_dark}",
            )

            # 2. White background (89%) + vibrant crimson accent (11%)
            p_white = os.path.join(td, "white_accent.png")
            _make_synthetic_cover("white_with_accent", (300, 300), accent2=(230, 30, 80)).save(p_white)
            pal_white = mon._extract_palette(f"file://{p_white}")
            self.assertIsNotNone(pal_white)
            self.assertGreaterEqual(
                _chroma(pal_white[1]),
                120,
                f"White background dominated pal[1]={pal_white[1]} instead of crimson accent: {pal_white}",
            )

            # 3. Split-tone & quad-color distinctness across zones 1..4 (no near-duplicate zones)
            for kind in ("split_tone", "quad_color"):
                p_multi = os.path.join(td, f"{kind}.png")
                _make_synthetic_cover(kind, (300, 300)).save(p_multi)
                pal = mon._extract_palette(f"file://{p_multi}")
                self.assertIsNotNone(pal)
                min_pair = min(
                    _rgb_dist(pal[i], pal[j])
                    for i in range(4)
                    for j in range(i + 1, 4)
                )
                self.assertGreaterEqual(
                    min_pair,
                    25.0,
                    f"Near-duplicate zones in {kind}: {pal} (min_dist={min_pair:.1f})",
                )

            # 4. Solid all-black and all-white must not wrap % 256 into bogus cyan/pink
            p_black = os.path.join(td, "black.png")
            _make_synthetic_cover("all_black", (128, 128)).save(p_black)
            pal_black = mon._extract_palette(f"file://{p_black}")
            self.assertIsNotNone(pal_black)
            for c in pal_black:
                self.assertLessEqual(_chroma(c), 15, f"All-black cover produced tinted zone {c} in {pal_black}")

            p_white_only = os.path.join(td, "white.png")
            _make_synthetic_cover("all_white", (128, 128)).save(p_white_only)
            pal_white_only = mon._extract_palette(f"file://{p_white_only}")
            self.assertIsNotNone(pal_white_only)
            for c in pal_white_only:
                self.assertLessEqual(_chroma(c), 15, f"All-white cover produced tinted zone {c} in {pal_white_only}")

    def test_music_animation_engine_benchmark_all_14_modes(self) -> None:
        """Benchmark all 14 modes at 20 Hz: frame time, memory allocations, silence zero-flicker, beat response."""
        eng = MusicAnimationEngine()
        silent = AudioFrameState(
            overall_energy=0.0,
            smoothed_bands=(0.0, 0.0, 0.0, 0.0),
            is_beat=False,
            is_hard_kick=False,
            beat_strength=0.0,
            bpm_estimate=120.0,
            is_silent=True,
        )
        low_steady = AudioFrameState(
            overall_energy=0.25,
            smoothed_bands=(0.25, 0.20, 0.15, 0.10),
            is_beat=False,
            is_hard_kick=False,
            beat_strength=0.0,
            bpm_estimate=120.0,
            is_silent=False,
        )
        beat_frame = AudioFrameState(
            overall_energy=0.95,
            smoothed_bands=(0.95, 0.70, 0.55, 0.40),
            is_beat=True,
            is_hard_kick=True,
            beat_strength=0.95,
            bpm_estimate=128.0,
            is_silent=False,
        )
        dt = 0.05  # 20 Hz

        for mode in MUSIC_ANIMATION_MODES:
            eng.reset_for_mode(mode)
            eng.palette = [(20, 100, 255), (0, 220, 255), (0, 255, 170), (180, 40, 255)]
            for _ in range(10):
                eng.step(low_steady, dt)

            tracemalloc.start()
            t0 = time.perf_counter()
            for i in range(1000):
                eng.step(beat_frame if i % 10 == 0 else low_steady, dt)
            elapsed_us = ((time.perf_counter() - t0) * 1e6) / 1000.0
            _cur, peak_bytes = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            self.assertLess(elapsed_us, 500.0, f"{mode} frame time too high: {elapsed_us:.1f} us")
            self.assertLess(peak_bytes, 65536, f"{mode} peak alloc too high: {peak_bytes} B")

            if mode == "Static Album Art":
                self.assertEqual(eng.step(silent, dt), eng.palette)
            elif mode == "Static Album Dominant":
                self.assertEqual(eng.step(silent, dt), [eng.palette[1]] * 4)
            else:
                # 60 silent frames = 3.0s decay
                for _ in range(60):
                    eng.step(silent, dt)
                sil_frames = [tuple(eng.step(silent, dt)) for _ in range(20)]
                self.assertEqual(len(set(sil_frames)), 1, f"{mode} flickered during silence: {set(sil_frames)}")
                self.assertEqual(sil_frames[0], ((0, 0, 0),) * 4, f"{mode} did not decay to black on silence")

                # Beat response must produce higher total luminance than silence/low steady
                eng.reset_for_mode(mode)
                for _ in range(5):
                    base_out = eng.step(low_steady, dt)
                beat_out = eng.step(beat_frame, dt)
                beat_lum = sum(sum(c) for c in beat_out)
                self.assertGreater(beat_lum, 100, f"{mode} weak beat response: {beat_out}")

    def test_track_transition_theme_switching_and_pause_resume(self) -> None:
        """Audit smooth track transitions, Auto<->Static theme switching, and mode switching while active."""
        with tempfile.TemporaryDirectory() as td:
            sys_dir = os.path.join(td, "sys")
            dev_dir = os.path.join(td, "dev")
            os.makedirs(sys_dir, exist_ok=True)
            os.makedirs(dev_dir, exist_ok=True)
            client = BackendClient(sysfs_root=sys_dir, dev_root=dev_dir, prefer_daemon=False)
            win = PredatorSenseWindow(backend=client, sysfs_root=sys_dir, auto_start=False)
            lp = win.lighting_page
            lp._snap = GuiSnapshot(keyboard_mode="4zone", zone_count=4, has_kbd_rgb=True, writable=True)
            lp.adapter = MagicMock()
            lp.audio_monitor = MagicMock()
            lp.audio_monitor.start.return_value = True
            lp.audio_monitor.get_state.return_value = AudioFrameState()
            lp.mpris_monitor = MagicMock()

            pal_a = [(200, 20, 20), (255, 40, 40), (255, 100, 40), (255, 180, 40)]
            pal_b = [(20, 40, 200), (40, 120, 255), (40, 220, 255), (120, 60, 255)]

            # Select Static Album Art + Auto (Album Cover)
            lp.cmb_music_mode.setCurrentIndex(lp.cmb_music_mode.findData("Static Album Art"))
            lp.cmb_music_theme.setCurrentIndex(lp.cmb_music_theme.findData("Auto (Album Cover)"))
            lp._toggle_music_sync(True)
            lp._music_last_mpris = 0.0
            lp.mpris_monitor.poll_now_playing.return_value = ("Track A", pal_a)
            lp._tick_music_sync()
            # Let any transition settle
            for _ in range(25):
                lp._tick_music_sync()

            # 1. Switch Auto -> Static Theme -> Auto: album palette should be restored, not lost
            lp.cmb_music_theme.setCurrentIndex(lp.cmb_music_theme.findData("Predator Cyan"))
            self.assertEqual(lp.music_engine.palette, MUSIC_THEMES["Predator Cyan"])
            lp.cmb_music_theme.setCurrentIndex(lp.cmb_music_theme.findData("Auto (Album Cover)"))
            self.assertEqual(
                lp.music_engine.palette,
                pal_a,
                "Switching from static theme back to Auto (Album Cover) lost cached album palette",
            )

            # 2. Switch mode Static Album Art -> Dynamic Studio EQ while active: audio_monitor must start
            lp.cmb_music_mode.setCurrentIndex(lp.cmb_music_mode.findData("Dynamic Studio EQ"))
            self.assertGreaterEqual(
                lp.audio_monitor.start.call_count,
                1,
                "Switching from Static Album Art to reactive mode while active did not start audio_monitor",
            )

            # 3. Track switch A -> B in Static Album Art should cross-fade smoothly (intermediate frame != pal_b)
            lp.cmb_music_mode.setCurrentIndex(lp.cmb_music_mode.findData("Static Album Art"))
            lp._music_last_mpris = 0.0
            lp.mpris_monitor.poll_now_playing.return_value = ("Track B", pal_b)
            lp._tick_music_sync()
            first_step_zones = list(lp._music_last_zones or [])
            self.assertNotEqual(
                first_step_zones,
                pal_b,
                "Track switch snapped instantaneously to pal_b without smooth cross-fade",
            )

            lp.stop_music_sync()
            win.close()


if __name__ == "__main__":
    unittest.main()

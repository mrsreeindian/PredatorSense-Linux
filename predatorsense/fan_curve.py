"""Intelligent fan curve controller and cross-checked temperature filtering.

Pure-stdlib engine that:
- Rejects implausible EC/WMI temperature glitches (e.g. momentary 25 C CPU while
  chassis is 62 C or coretemp reports 90 C) by cross-checking coretemp/k10temp/zenpower
  and Linux thermal_zone sensors.
- Smooths sudden burst spikes with exponential moving average (EMA) filtering.
- Applies asymmetric ramp rates (fast ramp-up for thermal safety, gentle ramp-down
  with hysteresis and hold time to prevent noisy fan hunting).
- Enforces minimum floor and emergency critical override (100% at >= 95 C CPU / >= 88 C GPU).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

CurvePoint = Tuple[int, int]  # (temp_c, fan_pct)

SMART_FAN_PRESETS: Dict[str, Dict[str, List[CurvePoint]]] = {
    "silent": {
        "cpu": [(35, 20), (50, 24), (65, 38), (78, 60), (88, 82), (95, 100)],
        "gpu": [(35, 20), (50, 25), (65, 42), (76, 65), (86, 100)],
    },
    "balanced": {
        "cpu": [(35, 22), (50, 34), (65, 52), (78, 74), (88, 92), (95, 100)],
        "gpu": [(35, 22), (50, 34), (65, 54), (76, 78), (85, 100)],
    },
    "performance": {
        "cpu": [(35, 32), (48, 48), (62, 68), (74, 86), (84, 100)],
        "gpu": [(35, 32), (48, 50), (62, 72), (74, 90), (82, 100)],
    },
}

MIN_TEMP_C = 30
MAX_TEMP_C = 100
MIN_FAN_PCT = 20
CRITICAL_CPU_C = 95
CRITICAL_GPU_C = 88


def _read_int(path: Path) -> Optional[int]:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


_TRUSTED_SENSOR_CACHE: Dict[str, Tuple[Path, str]] = {}


def clear_trusted_sensor_cache() -> None:
    """Clear cached sysfs sensor path (useful in tests)."""
    _TRUSTED_SENSOR_CACHE.clear()


def probe_trusted_cpu_temp(sysfs_root: Path = Path("/sys")) -> Tuple[Optional[int], Optional[str]]:
    """Read real CPU package/die temperature from coretemp, k10temp, zenpower, or thermal_zone.

    Caches the resolved sysfs input path per sysfs_root so repeated polls perform a
    single tiny file read instead of globbing /sys/class/hwmon on every tick.
    Returns (temp_c, source_label).
    """
    cache_key = str(sysfs_root)
    cached = _TRUSTED_SENSOR_CACHE.get(cache_key)
    if cached is not None:
        cpath, clabel = cached
        raw = _read_int(cpath)
        if raw is not None:
            c = round(raw / 1000.0)
            if 5 <= c <= 120:
                return c, clabel
        _TRUSTED_SENSOR_CACHE.pop(cache_key, None)

    hwmon_root = sysfs_root / "class" / "hwmon"
    if hwmon_root.is_dir():
        preferred_drivers = ("coretemp", "k10temp", "zenpower", "fam15h_power")
        by_name: Dict[str, List[Path]] = {}
        for hdir in sorted(hwmon_root.glob("hwmon*")):
            name = (_read_text(hdir / "name") or "").lower()
            if name in preferred_drivers:
                by_name.setdefault(name, []).append(hdir)

        for drv in preferred_drivers:
            for hdir in by_name.get(drv, ()):
                inputs = sorted(hdir.glob("temp*_input"))
                # Prefer Package id 0 / Tctl / Tdie labels
                best_pkg: Optional[Tuple[int, str, Path]] = None
                fallback_vals: List[Tuple[int, str, Path]] = []
                for inp in inputs:
                    raw = _read_int(inp)
                    if raw is None:
                        continue
                    c = round(raw / 1000.0)
                    if not (5 <= c <= 120):
                        continue
                    lbl = _read_text(inp.with_name(inp.name.replace("_input", "_label"))) or inp.stem
                    low = lbl.lower()
                    if any(tok in low for tok in ("package id 0", "tctl", "tdie", "cpu")):
                        best_pkg = (c, f"{drv} ({lbl})", inp)
                        break
                    fallback_vals.append((c, f"{drv} ({lbl})", inp))
                if best_pkg is not None:
                    c, src, inp = best_pkg
                    if len(_TRUSTED_SENSOR_CACHE) < 16:
                        _TRUSTED_SENSOR_CACHE[cache_key] = (inp, src)
                    return c, src
                if fallback_vals:
                    # Use hottest core if no package label present
                    c, src, inp = max(fallback_vals, key=lambda x: x[0])
                    if len(_TRUSTED_SENSOR_CACHE) < 16:
                        _TRUSTED_SENSOR_CACHE[cache_key] = (inp, src)
                    return c, src

    # Fallback: Linux thermal_zone x86_pkg_temp / TCPU / acpitz
    tz_root = sysfs_root / "class" / "thermal"
    if tz_root.is_dir():
        priority = ("x86_pkg_temp", "tcpu", "tcpu_pci", "acpitz")
        found: Dict[str, Tuple[int, str, Path]] = {}
        for zdir in sorted(tz_root.glob("thermal_zone*")):
            ztype = (_read_text(zdir / "type") or "").strip()
            zlow = ztype.lower()
            if zlow in priority:
                tpath = zdir / "temp"
                raw = _read_int(tpath)
                if raw is not None:
                    c = round(raw / 1000.0)
                    if 5 <= c <= 120:
                        found[zlow] = (c, f"thermal ({ztype})", tpath)
        for key in priority:
            if key in found:
                c, src, tpath = found[key]
                if len(_TRUSTED_SENSOR_CACHE) < 16:
                    _TRUSTED_SENSOR_CACHE[cache_key] = (tpath, src)
                return c, src

    return None, None


def reconcile_cpu_temp(
    wmi_cpu_c: Optional[int],
    trusted_cpu_c: Optional[int],
    trusted_source: Optional[str],
    sys_temp_c: Optional[int] = None,
) -> Tuple[Optional[int], str]:
    """Cross-check WMI EC CPU temp against direct kernel die sensor, rejecting EC glitches.

    Acer EC WMI occasionally returns momentary low glitches (e.g. 25 C or 0 C) while the
    chassis is 62 C or coretemp reports 90+ C. Prefer the trusted kernel sensor when
    available and clearly flag implausible WMI values.
    """
    wmi_valid = wmi_cpu_c is not None and 5 <= wmi_cpu_c <= 120
    trusted_valid = trusted_cpu_c is not None and 5 <= trusted_cpu_c <= 120

    if trusted_valid:
        assert trusted_cpu_c is not None
        if not wmi_valid:
            return trusted_cpu_c, trusted_source or "coretemp"
        assert wmi_cpu_c is not None
        # If WMI drops wildly below trusted die sensor (classic 25 C EC glitch), trust die sensor
        if wmi_cpu_c + 12 < trusted_cpu_c:
            return trusted_cpu_c, f"{trusted_source or 'coretemp'} (WMI glitch {wmi_cpu_c}°C ignored)"
        return trusted_cpu_c, trusted_source or "coretemp"

    if wmi_valid:
        assert wmi_cpu_c is not None
        # Without coretemp, still reject an absurdly low CPU reading far below chassis temp
        if sys_temp_c is not None and sys_temp_c >= 45 and wmi_cpu_c + 20 < sys_temp_c:
            return sys_temp_c, f"chassis fallback (WMI glitch {wmi_cpu_c}°C ignored)"
        return wmi_cpu_c, "predator_sense WMI"

    return None, "Unavailable"


def normalize_curve(points: Sequence[Sequence[float]], min_pct: int = MIN_FAN_PCT) -> List[CurvePoint]:
    """Sort, clamp, and deduplicate curve control points."""
    cleaned: Dict[int, int] = {}
    for pt in points:
        if len(pt) < 2:
            continue
        t = max(MIN_TEMP_C, min(MAX_TEMP_C, int(round(float(pt[0])))))
        p = max(min_pct, min(100, int(round(float(pt[1])))))
        cleaned[t] = p
    if not cleaned:
        return list(SMART_FAN_PRESETS["balanced"]["cpu"])
    return sorted(cleaned.items(), key=lambda x: x[0])


def interpolate_curve(temp_c: float, points: Sequence[CurvePoint]) -> int:
    """Linearly interpolate target fan % for a given temperature."""
    pts = normalize_curve(points)
    if temp_c <= pts[0][0]:
        return pts[0][1]
    if temp_c >= pts[-1][0]:
        return pts[-1][1]
    for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
        if t0 <= temp_c <= t1:
            if t1 == t0:
                return max(p0, p1)
            frac = (temp_c - t0) / (t1 - t0)
            return max(MIN_FAN_PCT, min(100, int(round(p0 + (p1 - p0) * frac))))
    return pts[-1][1]


@dataclass
class _ChannelState:
    smoothed_temp: Optional[float] = None
    last_target_pct: Optional[int] = None
    last_peak_temp: float = 0.0
    last_change_ts: float = 0.0


@dataclass
class SmartFanDecision:
    """Result of one smart fan control cycle."""

    targets: Dict[str, int]
    smoothed_cpu_c: Optional[float]
    smoothed_gpu_c: Optional[float]
    should_apply: bool
    critical_override: bool = False
    reason: str = ""


class SmartFanController:
    """Stateful intelligent fan controller with EMA smoothing, hysteresis, and ramp limits."""

    def __init__(
        self,
        *,
        ema_alpha: float = 0.35,
        hysteresis_c: float = 3.0,
        hold_down_s: float = 6.0,
        deadband_pct: int = 3,
        max_ramp_up_pct: int = 12,
        max_ramp_down_pct: int = 6,
    ) -> None:
        self.ema_alpha = max(0.1, min(1.0, ema_alpha))
        self.hysteresis_c = max(0.0, hysteresis_c)
        self.hold_down_s = max(0.0, hold_down_s)
        self.deadband_pct = max(1, deadband_pct)
        self.max_ramp_up_pct = max(1, max_ramp_up_pct)
        self.max_ramp_down_pct = max(1, max_ramp_down_pct)
        self._cpu_state = _ChannelState()
        self._gpu_state = _ChannelState()
        self._last_sent: Dict[str, int] = {}

    def reset(self) -> None:
        self._cpu_state = _ChannelState()
        self._gpu_state = _ChannelState()
        self._last_sent.clear()

    def _step_channel(
        self,
        state: _ChannelState,
        raw_temp_c: Optional[int],
        curve: Sequence[CurvePoint],
        critical_c: int,
        now: float,
    ) -> Tuple[Optional[int], bool]:
        if raw_temp_c is None:
            return state.last_target_pct, False

        # Sanity clamp & reject sudden implausible negative glitch (> 25 C instant drop below EMA)
        if not (5 <= raw_temp_c <= 120):
            return state.last_target_pct, False

        if state.smoothed_temp is None:
            state.smoothed_temp = float(raw_temp_c)
        elif raw_temp_c < state.smoothed_temp - 25.0 and raw_temp_c <= 30:
            # Classic EC cold-read glitch (e.g. 90 C -> 25 C): ignore completely
            return state.last_target_pct, False
        else:
            state.smoothed_temp = self.ema_alpha * float(raw_temp_c) + (1.0 - self.ema_alpha) * state.smoothed_temp

        # Emergency critical override ignores EMA lag and ramp limits
        if raw_temp_c >= critical_c or state.smoothed_temp >= critical_c:
            state.last_target_pct = 100
            state.last_peak_temp = max(float(raw_temp_c), state.smoothed_temp)
            state.last_change_ts = now
            return 100, True

        desired = interpolate_curve(state.smoothed_temp, curve)
        prev = state.last_target_pct
        if prev is None:
            state.last_target_pct = desired
            state.last_peak_temp = state.smoothed_temp
            state.last_change_ts = now
            return desired, False

        if desired > prev:
            # Ramp UP quickly to protect silicon
            nxt = min(desired, prev + self.max_ramp_up_pct)
            state.last_target_pct = nxt
            state.last_peak_temp = max(state.last_peak_temp, state.smoothed_temp)
            state.last_change_ts = now
            return nxt, False

        if desired < prev:
            # Hysteresis + hold timer before ramping down to prevent noisy hunting
            cooled_enough = state.smoothed_temp <= (state.last_peak_temp - self.hysteresis_c)
            held_enough = (now - state.last_change_ts) >= self.hold_down_s
            if not (cooled_enough and held_enough):
                return prev, False
            nxt = max(desired, prev - self.max_ramp_down_pct)
            state.last_target_pct = nxt
            if nxt == desired:
                state.last_peak_temp = state.smoothed_temp
            state.last_change_ts = now
            return nxt, False

        return prev, False

    def compute(
        self,
        *,
        cpu_temp_c: Optional[int],
        gpu_temp_c: Optional[int],
        cpu_curve: Sequence[CurvePoint],
        gpu_curve: Sequence[CurvePoint],
        fan_keys: Sequence[str],
        now: Optional[float] = None,
    ) -> SmartFanDecision:
        ts = time.monotonic() if now is None else now
        cpu_pct, cpu_crit = self._step_channel(self._cpu_state, cpu_temp_c, cpu_curve, CRITICAL_CPU_C, ts)
        eff_gpu_temp = gpu_temp_c if gpu_temp_c is not None else cpu_temp_c
        gpu_pct, gpu_crit = self._step_channel(self._gpu_state, eff_gpu_temp, gpu_curve, CRITICAL_GPU_C, ts)

        targets: Dict[str, int] = {}
        for key in fan_keys:
            if key.startswith("gpu"):
                if gpu_pct is not None:
                    targets[key] = gpu_pct
            elif key == "cpu":
                if cpu_pct is not None:
                    targets[key] = cpu_pct
            else:
                # System fans track whichever component is hotter
                c_val = cpu_pct or MIN_FAN_PCT
                g_val = gpu_pct or MIN_FAN_PCT
                targets[key] = max(c_val, g_val)

        critical = cpu_crit or gpu_crit
        should_apply = False
        if targets:
            if critical and any(self._last_sent.get(k) != 100 for k in targets):
                should_apply = True
            elif not self._last_sent:
                should_apply = True
            else:
                for k, v in targets.items():
                    prev = self._last_sent.get(k)
                    if prev is None or abs(v - prev) >= self.deadband_pct:
                        should_apply = True
                        break

        if should_apply:
            self._last_sent.update(targets)

        reason = "Critical thermal protection (100%)" if critical else (
            "Adjusted curve target" if should_apply else "Steady (within hysteresis/deadband)"
        )
        return SmartFanDecision(
            targets=targets,
            smoothed_cpu_c=self._cpu_state.smoothed_temp,
            smoothed_gpu_c=self._gpu_state.smoothed_temp,
            should_apply=should_apply,
            critical_override=critical,
            reason=reason,
        )

#!/usr/bin/env python3
"""Command-line interface for PredatorSense Linux."""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from .protocol import (
    DIRECTION_CODES,
    FAN_MODES,
    POWER_MODES,
    RGB_MODES,
    PredatorSenseBackend,
    parse_hex_color,
)


def cmd_status(backend: PredatorSenseBackend) -> int:
    st = backend.get_status()
    if not st.driver_loaded:
        print("Driver status : NOT LOADED (predator_sense)")
        print("Tip           : Build & load with 'cd predatorsense-linux && sudo make install'")
        return 1
    print(f"Driver WMI    : {st.wmi_path}")
    print(f"HWMON         : {st.hwmon_path}")
    print(f"Power Mode    : {st.power_mode} (available: {', '.join(st.available_power_modes)})")
    print(f"Turbo LED     : {'ON' if st.turbo_led else 'OFF'}")
    print(f"Temperatures  : CPU={st.cpu_temp_c}°C  GPU={st.gpu_temp_c}°C  SYS={st.sys_temp_c}°C")
    print(
        f"CPU Fan       : mode={st.cpu_fan_mode} target={st.cpu_fan_pct}% speed={st.cpu_fan_rpm} RPM"
    )
    print(
        f"GPU Fan       : mode={st.gpu_fan_mode} target={st.gpu_fan_pct}% speed={st.gpu_fan_rpm} RPM"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="predatorsense", description="Acer PredatorSense Linux Control")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show power mode, temperatures, fan speeds, and driver status")
    sub.add_parser("gui", help="Launch the PredatorSense desktop GUI")

    p_pow = sub.add_parser("power", help="Set power/operating mode")
    p_pow.add_argument("mode", choices=POWER_MODES)

    p_fan = sub.add_parser("fan", help="Control CPU & GPU fans")
    p_fan.add_argument("mode", choices=FAN_MODES)
    p_fan.add_argument("--cpu", type=int, default=None, help="CPU custom fan speed (0-100%%)")
    p_fan.add_argument("--gpu", type=int, default=None, help="GPU custom fan speed (0-100%%)")

    p_led = sub.add_parser("turbo-led", help="Toggle Turbo button LED")
    p_led.add_argument("state", choices=("on", "off"))

    p_rgb = sub.add_parser("rgb", help="Control 4-zone EC RGB keyboard backlight")
    rgb_sub = p_rgb.add_subparsers(dest="rgb_cmd", required=True)

    p_st = rgb_sub.add_parser("static", help="Set static RGB color(s)")
    p_st.add_argument("--brightness", type=int, default=100)
    p_st.add_argument("--color", help="Single #RRGGBB color for all 4 zones")
    p_st.add_argument("--zones", nargs=4, metavar=("Z1", "Z2", "Z3", "Z4"), help="4 hex colors")

    p_ef = rgb_sub.add_parser("effect", help="Set animated keyboard RGB effect")
    p_ef.add_argument("mode", choices=tuple(k for k in RGB_MODES if k != "static"))
    p_ef.add_argument("--speed", type=int, default=5, help="0..9")
    p_ef.add_argument("--brightness", type=int, default=100, help="0..100")
    p_ef.add_argument("--direction", choices=tuple(DIRECTION_CODES), default="rtl")
    p_ef.add_argument("--color", default="#00C8FF")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "gui":
        from .gui import launch_gui
        return launch_gui()

    backend = PredatorSenseBackend()
    try:
        if args.cmd == "status":
            return cmd_status(backend)
        if args.cmd == "power":
            backend.set_power_mode(args.mode)
            print(f"Power mode set to {args.mode}")
        elif args.cmd == "fan":
            backend.set_fan_mode(args.mode, cpu_pct=args.cpu, gpu_pct=args.gpu)
            print(f"Fan mode set to {args.mode}")
        elif args.cmd == "turbo-led":
            backend.set_turbo_led(args.state == "on")
            print(f"Turbo LED set to {args.state}")
        elif args.cmd == "rgb":
            if args.rgb_cmd == "static":
                if args.zones:
                    zones = [parse_hex_color(c) for c in args.zones]
                else:
                    c = parse_hex_color(args.color or "#00C8FF")
                    zones = [c, c, c, c]
                backend.set_rgb_zones(zones, brightness=args.brightness)
                print("Static RGB keyboard zones updated")
            elif args.rgb_cmd == "effect":
                rgb = parse_hex_color(args.color)
                backend.set_rgb_effect(
                    args.mode,
                    speed=args.speed,
                    brightness=args.brightness,
                    direction=args.direction,
                    rgb=rgb,
                )
                print(f"Keyboard RGB effect set to {args.mode}")
    except PermissionError as exc:
        print(f"Permission error: {exc}. Ensure udev rules are installed or run with sudo.", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

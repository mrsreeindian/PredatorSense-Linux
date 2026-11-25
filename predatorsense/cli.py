#!/usr/bin/env python3
"""Command-line interface for PredatorSense Linux."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional

from .client import BackendClient
from .protocol import (
    DIRECTION_CODES,
    FAN_MODES,
    FAN_NAMES,
    POWER_MODES,
    RGB_MODES,
    parse_hex_color,
)
from .usb_hid import USB_RGB_EFFECTS


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


def cmd_analyze(client: BackendClient, as_json: bool = False) -> int:
    report = client.analyze_hardware()
    if as_json:
        _print_json(report)
        return 0
    ident = report["identity"]
    drv = report["driver"]
    fans = report["fans"]
    therm = report["thermal"]
    light = report["lighting"]

    print(f"Machine       : {ident.get('sys_vendor') or 'Unknown'} / {ident.get('product_name') or 'Unknown'}")
    print(f"Series / Gen  : {ident.get('series')} ({ident.get('generation')})")
    print(f"Matched Model : {ident.get('matched_profile') or 'Dynamic Probed'}")
    print(f"Board / BIOS  : {ident.get('board_name') or '-'} / {ident.get('bios_version') or '-'}")
    print(f"Driver Loaded : {'YES' if drv['predator_sense_loaded'] else 'NO'}")
    print(f"WMI Path      : {drv['wmi_path'] or '-'}")
    print(f"HWMON Path    : {drv['hwmon_path'] or '-'}")
    print(f"Platform Prof : {drv['platform_profile_path'] or '-'}")
    print(f"Fans          : {', '.join(fans['supported']) or 'none detected'}")
    print(f"Thermal       : {therm['scheme']} ({', '.join(therm['available_power_modes'])})")
    print(f"EC Lighting   : 4-zone={light['ec_4zone']}  lightbar={light['ec_lightbar']}")
    usb_devs = light.get("usb_hid_devices") or []
    print(f"USB HID RGB   : {len(usb_devs)} device(s)")
    for d in usb_devs:
        print(f"  - {d['path']} [{d['vid']}:{d['pid']}] {d['controller']} rw={d['writable']}")
    for g in report.get("gpus") or []:
        oc = g.get("oc_offsets_mhz") or {}
        oc_str = f" OC={oc}" if oc else ""
        print(f"GPU ({g['card']})   : {g['vendor_id']}:{g['device_id']} status={g['runtime_status']}{oc_str}")
    if drv.get("facer_loaded"):
        print("Warning       : Out-of-tree 'facer' driver detected (may conflict with WMI/hotkeys)")
    return 0


def cmd_status(client: BackendClient, as_json: bool = False) -> int:
    st = client.get_status()
    if as_json:
        _print_json(st)
        return 0 if st.get("driver_loaded") else 1

    print(f"Transport     : {st.get('transport', 'direct')}")
    print(f"Machine       : {st.get('product_name') or 'Unknown'} ({st.get('series')})")
    if not st.get("driver_loaded"):
        print("Driver status : NOT LOADED (predator_sense)")
        if st.get("platform_profile"):
            print(f"Platform Prof : {st['platform_profile']}")
        if st.get("dgpu_status") == "suspended":
            print("dGPU Status   : Suspended (RTD3)")
        print("Tip           : Install/load predator_sense or run predatorsensed")
        return 1

    print(f"Driver WMI    : {st.get('wmi_path')}")
    print(f"HWMON         : {st.get('hwmon_path')}")
    avail = st.get("available_power_modes") or []
    print(f"Power Mode    : {st.get('power_mode')} (available: {', '.join(avail)})")
    if st.get("turbo_led") is not None:
        print(f"Turbo LED     : {'ON' if st['turbo_led'] else 'OFF'}")
    gpu_str = "Suspended (RTD3)" if st.get("dgpu_status") == "suspended" and st.get("gpu_temp_c") is None else f"{st.get('gpu_temp_c')}°C"
    print(f"Temperatures  : CPU={st.get('cpu_temp_c')}°C  GPU={gpu_str}  SYS={st.get('sys_temp_c')}°C")
    fans = st.get("fans") or {}
    if fans:
        for fname, finfo in fans.items():
            print(
                f"{fname.upper():<5} Fan     : mode={finfo.get('mode')} target={finfo.get('pct')}% speed={finfo.get('rpm')} RPM"
            )
    else:
        print(f"CPU Fan       : mode={st.get('cpu_fan_mode')} target={st.get('cpu_fan_pct')}% speed={st.get('cpu_fan_rpm')} RPM")
        print(f"GPU Fan       : mode={st.get('gpu_fan_mode')} target={st.get('gpu_fan_pct')}% speed={st.get('gpu_fan_rpm')} RPM")
    bat = st.get("battery") or {}
    if bat.get("present"):
        lim = bat.get("charge_control_end_threshold")
        lim_str = f"{lim}%" if lim is not None else "n/a"
        print(
            f"Battery       : {bat.get('capacity_pct')}% ({bat.get('status')}) limit={lim_str} AC={bat.get('ac_online')}"
        )
    return 0


def cmd_daemon_check(client: BackendClient, as_json: bool = False) -> int:
    info = client.ping()
    if as_json:
        _print_json(info)
        return 0
    print(f"Transport : {info.get('transport')}")
    print(f"Version   : {info.get('version')}")
    print(f"Daemon PID: {info.get('pid') or 'not running (direct sysfs mode)'}")
    return 0


def _parse_bool_or_int(val: str) -> Any:
    low = val.strip().lower()
    if low in ("on", "true", "yes", "1"):
        return True
    if low in ("off", "false", "no", "0"):
        return False
    return int(val)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output JSON where supported")
    common.add_argument("--direct", action="store_true", default=argparse.SUPPRESS, help="Bypass predatorsensed and talk to sysfs/hidraw directly")
    common.add_argument("--sysfs-root", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--dev-root", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--socket", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    p = argparse.ArgumentParser(prog="predatorsense", description="Acer PredatorSense Linux Control")
    p.add_argument("--json", action="store_true", default=False, help="Output JSON where supported")
    p.add_argument("--direct", action="store_true", default=False, help="Bypass predatorsensed and talk to sysfs/hidraw directly")
    p.add_argument("--sysfs-root", default="/sys", help=argparse.SUPPRESS)
    p.add_argument("--dev-root", default="/dev", help=argparse.SUPPRESS)
    p.add_argument("--socket", default=None, help=argparse.SUPPRESS)

    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("analyze", parents=[common], help="Analyze real hardware identity, WMI, fans, GPU OC, and USB HID devices")
    sub.add_parser("status", parents=[common], help="Show power mode, temperatures, fan speeds, and driver status")
    sub.add_parser("daemon-check", parents=[common], help="Check active transport (D-Bus, Unix socket, or direct sysfs)")
    sub.add_parser("gui", parents=[common], help="Launch the PredatorSense desktop GUI")

    p_pow = sub.add_parser("power", parents=[common], help="Set power/operating mode")
    p_pow.add_argument("mode", help=f"Power mode (e.g. {', '.join(POWER_MODES)}, performance, default)")

    p_fan = sub.add_parser("fan", parents=[common], help="Control CPU, GPU1, GPU2, SYS1, SYS2 fans")
    p_fan.add_argument("mode", choices=FAN_MODES)
    p_fan.add_argument("--fan", choices=FAN_NAMES, default=None, help="Target a specific fan")
    p_fan.add_argument("--cpu", type=int, default=None, help="CPU custom fan speed (0-100%%)")
    p_fan.add_argument("--gpu", type=int, default=None, help="GPU1 custom fan speed (0-100%%)")
    p_fan.add_argument("--pct", type=int, default=None, help="Custom fan speed %% when --fan is given")

    p_led = sub.add_parser("turbo-led", parents=[common], help="Toggle Turbo button LED")
    p_led.add_argument("state", choices=("on", "off"))

    p_rgb = sub.add_parser("rgb", parents=[common], help="Control EC 4-zone or USB HID RGB keyboard backlight")
    rgb_sub = p_rgb.add_subparsers(dest="rgb_cmd", required=True)

    p_st = rgb_sub.add_parser("static", parents=[common], help="Set static RGB color(s)")
    p_st.add_argument("--brightness", type=int, default=100)
    p_st.add_argument("--color", help="Single #RRGGBB color for all zones")
    p_st.add_argument("--zones", nargs=4, metavar=("Z1", "Z2", "Z3", "Z4"), help="4 hex colors")
    p_st.add_argument("--target", default="auto", help="auto|ec|keyboard|usb_04f2|usb_05af")

    all_effects = tuple(dict.fromkeys([*RGB_MODES.keys(), *USB_RGB_EFFECTS.keys()]))
    p_ef = rgb_sub.add_parser("effect", parents=[common], help="Set animated keyboard RGB effect")
    p_ef.add_argument("mode", choices=all_effects)
    p_ef.add_argument("--speed", type=int, default=5, help="0..9")
    p_ef.add_argument("--brightness", type=int, default=100, help="0..100")
    p_ef.add_argument("--direction", choices=tuple(DIRECTION_CODES), default="rtl")
    p_ef.add_argument("--color", default="#00C8FF")
    p_ef.add_argument("--target", default="auto", help="auto|ec|keyboard|usb_04f2|usb_05af")

    p_lb = sub.add_parser("lightbar", parents=[common], help="Control EC\\ACPI2 or USB HID Lightbar")
    p_lb.add_argument("mode", choices=all_effects)
    p_lb.add_argument("--color", default="#00C8FF")
    p_lb.add_argument("--speed", type=int, default=5)
    p_lb.add_argument("--brightness", type=int, default=100)
    p_lb.add_argument("--direction", choices=tuple(DIRECTION_CODES), default="rtl")

    p_set = sub.add_parser("setting", parents=[common], help="Configure hardware feature settings")
    p_set.add_argument(
        "name",
        choices=(
            "turbo_led",
            "lcd_overdrive",
            "win_key_lock",
            "kbd_timeout_30s",
            "boot_sound_logo",
            "usb_charging",
            "gpu_mode",
            "battery_charge_limit",
        ),
    )
    p_set.add_argument("value", help="on/off or numeric value (e.g. 80/100 for battery_charge_limit, 0..3 for gpu_mode)")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "gui":
        from .gui import launch_gui
        return launch_gui()

    kwargs: Dict[str, Any] = {
        "sysfs_root": args.sysfs_root,
        "dev_root": args.dev_root,
        "prefer_daemon": not args.direct,
    }
    if args.socket is not None:
        kwargs["socket_path"] = args.socket
    client = BackendClient(**kwargs)

    try:
        if args.cmd == "analyze":
            return cmd_analyze(client, as_json=args.json)
        if args.cmd == "status":
            return cmd_status(client, as_json=args.json)
        if args.cmd == "daemon-check":
            return cmd_daemon_check(client, as_json=args.json)
        if args.cmd == "power":
            res = client.set_power_mode(args.mode)
            if args.json:
                _print_json(res)
            else:
                print(f"Power mode set to {args.mode}")
        elif args.cmd == "fan":
            if args.fan:
                res = client.set_single_fan(args.fan, args.mode, pct=args.pct)
            else:
                res = client.set_fan_mode(args.mode, cpu_pct=args.cpu, gpu_pct=args.gpu)
            if args.json:
                _print_json(res)
            else:
                print(f"Fan mode set to {args.mode}")
        elif args.cmd == "turbo-led":
            res = client.set_turbo_led(args.state == "on")
            if args.json:
                _print_json(res)
            else:
                print(f"Turbo LED set to {args.state}")
        elif args.cmd == "rgb":
            if args.rgb_cmd == "static":
                if args.zones:
                    zones = [parse_hex_color(c) for c in args.zones]
                else:
                    c = parse_hex_color(args.color or "#00C8FF")
                    zones = [c, c, c, c]
                res = client.set_rgb_zones(zones, brightness=args.brightness, target=args.target)
                if args.json:
                    _print_json(res)
                else:
                    print("Static RGB keyboard zones updated")
            elif args.rgb_cmd == "effect":
                rgb = parse_hex_color(args.color)
                res = client.set_rgb_effect(
                    args.mode,
                    speed=args.speed,
                    brightness=args.brightness,
                    direction=args.direction,
                    rgb=rgb,
                    target=args.target,
                )
                if args.json:
                    _print_json(res)
                else:
                    print(f"Keyboard RGB effect set to {args.mode}")
        elif args.cmd == "lightbar":
            rgb = parse_hex_color(args.color)
            res = client.set_lightbar(
                args.mode,
                rgb=rgb,
                speed=args.speed,
                brightness=args.brightness,
                direction=args.direction,
            )
            if args.json:
                _print_json(res)
            else:
                print(f"Lightbar set to {args.mode}")
        elif args.cmd == "setting":
            val = int(args.value) if args.name in ("gpu_mode", "battery_charge_limit") and args.value.isdigit() else _parse_bool_or_int(args.value)
            res = client.set_setting(args.name, val)
            if args.json:
                _print_json(res)
            else:
                print(f"Setting {args.name} updated to {val}")
    except PermissionError as exc:
        print(f"Permission error: {exc}. Enable predatorsensed or install udev rules.", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

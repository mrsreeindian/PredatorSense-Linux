# PredatorSense Linux Port (Acer Predator PHN16-71 & Compatible)

A native Linux kernel WMI driver (`predator_sense.ko`), CLI (`predatorsense`), and PySide6 desktop GUI (`predatorsense-gui`) ported from **Acer PredatorSense 5.2.109** via Ghidra reverse engineering.

## Features

- **Power & Operating Modes** (`platform_profile` + sysfs): `eco`, `quiet`, `balanced`, `extreme`, `turbo` (automatically syncs the Turbo LED and integrates with `powerprofilesctl` / KDE / GNOME).
- **Fan Control & Telemetry** (`hwmon` + sysfs):
  - Auto, Max/Turbo, and independent Custom (`0–100%`) speeds for CPU & GPU fans.
  - Real-time CPU, GPU, and System temperatures plus CPU & GPU fan RPMs via standard Linux `hwmon`.
- **4-Zone EC RGB Keyboard Lighting** (`leds` + sysfs):
  - Brightness slider via `predator::kbd_backlight`.
  - Static per-zone 4-zone RGB coloring (`SetGamingLED` + `SetGamingKBBacklight` + `SetGamingRgbKb`).
  - All 7 animated EC effects (`breathing`, `neon`, `wave`, `shifting`, `zoom`, `meteor`, `twinkling`) using the PredatorSense 5.2.109 16-byte layout.

## Build & Install

```bash
cd predatorsense-linux
make
make test
sudo make install
```

> Note: If you previously installed `facer`, you may keep or unload it (`sudo rmmod facer && sudo modprobe acer_wmi`); `predator_sense` binds directly to the `AcerGamingFunction` WMI device (`7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56`).

## Usage

```bash
# Check status, temps, and RPMs
python3 -m predatorsense.cli status

# Power mode
python3 -m predatorsense.cli power turbo
powerprofilesctl set performance

# Fan control
python3 -m predatorsense.cli fan custom --cpu 70 --gpu 80
python3 -m predatorsense.cli fan auto

# Keyboard RGB
python3 -m predatorsense.cli rgb static --zones "#FF0000" "#00FF00" "#0000FF" "#FFFFFF" --brightness 100
python3 -m predatorsense.cli rgb effect wave --speed 6 --brightness 90 --direction ltr

# Desktop GUI
python3 -m predatorsense.cli gui
```

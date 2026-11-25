# Changelog

All notable changes to `predatorsense-linux` are documented in this file.

## [1.0.0] - 2026-11-25

### Fixed
- **Kernel fan topology detection (`predator_sense.c`)**: Fixed `GetGamingSysInfo(0)` bit-shift (`>> 24` instead of `>> 16`) that caused `cpu_fans=0` on `Predator PHN16-71` and similar models; added multi-fan `SYS1`, `SYS2`, `GPU1`, and `GPU2` (`0x0801`, `0x0901`, `0x0B01`) detection and hwmon exposure.
- **Udev permission bug (`99-predator-sense.rules`)**: Matched `ACTION=="add|change|bind"` on `SUBSYSTEM=="wmi", DRIVER=="predator_sense"` and added `TAG+="uaccess"` / `MODE="0660"` rules for `hidraw` USB RGB keyboards (`04F2`, `05AF`, `0D62`), resolving `PermissionError` on WMI sysfs attributes.
- **`facer` driver contention**: Added `modprobe.d` blacklist for conflicting `facer` module and `modules-load.d` boot loading so `predator_sense` binds cleanly before `power-profiles-daemon`.
- **Suspended dGPU telemetry**: Handled RTD3-suspended NVIDIA/AMD GPUs cleanly without reporting bogus `0°C` temperatures.

### Added
- **Full Acer Predator / Triton / Nitro hardware coverage**: Built-in capability registry and dynamic live probing for 42+ Predator (`PH*`/`PHN*`), Triton (`PT*`/`PTN*`/`PTX*`), and Nitro (`AN*`/`ANV*`) models, including `OPERATING_MODE` vs Nitro `SYSTEM_USAGE_MODE` / `COVERT` thermal schemes.
- **Extended WMI & Hardware Controls**: Added `APGeAction` (`61EF69EA-865C-4BC3-A502-A0DEBA0CB531`), `APGeEvent` (`676AA15E-6A47-4D9F-A2CC-1E6D18D14026`) hotkey/event handling, `EC\ACPI2` lightbar support, LCD overdrive, GPU mode, 80% battery charge limit, Windows key lock, 30s backlight timeout, USB charging, and boot sound/logo controls.
- **USB HID RGB Controllers (`predatorsense/usb_hid.py`)**: Pure-stdlib `hidraw` `HIDIOCSFEATURE` / `os.write` support for Chicony (`04F2`), Sunrex per-key (`05AF`), and Darfon (`0D62`) keyboards and lightbars.
- **System Daemon (`predatorsensed`)**: Resource-efficient D-Bus (`org.predatorsense.Daemon`) and Unix socket service with systemd unit, D-Bus system policy, and PolicyKit integration.
- **True-Black PySide6 GUI**: Capability-driven, responsive UI (`#000000` primary surface, flat solid series accents, zero gradients, visible-only `2000ms` polling) with desktop entry, AppStream metainfo, and flat SVG icon.
- **Distribution & Packaging**: Added unified `install.sh` (`--host-only`, `--dry-run`, `--check`), `uninstall.sh`, `packaging/arch/PKGBUILD`, and `flatpak/` (`org.predatorsense.PredatorSense.yml` targeting Freedesktop `25.08`, `build-flatpak.sh`, `install-flatpak.sh`).

## [0.1.0] - 2026-11-25

- Initial baseline Linux WMI driver, CLI, and PySide6 GUI for Acer Predator PHN16-71.

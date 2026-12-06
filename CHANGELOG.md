# Changelog

All notable changes to `predatorsense-linux` are documented in this file.

## [1.0.2] - 2026-12-06

### Fixed
- **4-Zone EC RGB Static Color Encoding (`kernel/predator_sense.c`, `predatorsense/protocol.py`)**: Fixed swapped Red and Blue channels in `SetGamingRgbKb` (`(B << 24) | (G << 16) | (R << 8) | BIT(z)` instead of `(R << 24) | (G << 16) | (B << 8) | BIT(z)`), resolving Quick Palette and static zone colors appearing with R/B swapped on hardware.

## [1.0.1] - 2026-12-06

### Fixed
- **Installer (`install.sh`)**: Fixed `FileExistsError: File already exists: /usr/bin/predatorsense` when running `python3 -m installer` over an existing installation by cleaning previous `predatorsense*` scripts and `site-packages`/`dist-packages` entries beforehand and passing `--overwrite-existing` when supported.
- **Uninstaller (`uninstall.sh`)**: Added fallback cleanup of `predatorsense*` scripts and `site-packages`/`dist-packages` files when `pip` is unavailable.

## [1.0.0] - 2026-12-06

### Added
- **Full Acer Predator / Triton / Nitro Hardware Support (`kernel/predator_sense.c`, `predatorsense/models.py`, `predatorsense/protocol.py`)**:
  - Built-in capability registry and live DMI / SMBIOS Type 172 / WMI / `hwmon` / `hidraw` probing for 42+ Predator (`PH*`/`PHN*`), Triton (`PT*`/`PTN*`/`PTX*`), and Nitro (`AN*`/`ANV*`) models.
  - Multi-fan topology (`CPU`, `GPU1`, `GPU2`, `SYS1`, `SYS2`) with `auto`, `turbo`, and custom `0–100%` control, plus RTD3-aware discrete GPU temperature reporting.
  - Extended WMI controls via `APGeAction`, `APGeEvent`, and `BatteryControl`: LCD overdrive, GPU mode, 80% battery charge limit, Windows key lock, 30-second backlight timeout, USB power-off charging, boot sound/logo, and Turbo LED.
  - SMBIOS Type 1 Serial Number and Acer SNID detection (`compute_snid()`).
- **EC & USB HID RGB Lighting (`predatorsense/usb_hid.py`)**:
  - Supports 4-zone EC RGB (`EC\ACPI1`), chassis lightbars (`EC\ACPI2`), and pure-stdlib `hidraw` USB RGB controllers (`04F2` Chicony, `05AF` Sunrex per-key matrix, `0D62` Darfon).
- **System Daemon (`predatorsensed`) & Predator Key Launcher (`predatorsense-hotkey`)**:
  - Idle-zero-CPU D-Bus (`org.predatorsense.Daemon`), PolicyKit, and Unix socket service with definitions for `systemd`, `OpenRC`, `runit`, `s6`, `dinit`, and `sysvinit`.
  - Hardware Predator key (`XF86Launch3` / `KEY_PROG3`) launcher over D-Bus and `evdev` across X11 and Wayland.
- **True-Black PySide6 Desktop GUI (`predatorsense-gui`)**:
  - Capability-driven UI with Overview, Performance & Fans, Lighting (Effects & Zones, Per-Key Matrix, Chassis Lightbar), System Settings, and Diagnostics tabs.
  - System tray integration (`--minimized` / `--tray`), minimize-to-tray on close, and login/boot XDG autostart.
- **Installer & Distribution Packaging**:
  - `install.sh` with automatic distro/init detection and prerequisite installation (`apt-get`, `pacman`, `dnf`, `zypper`, `emerge`), DKMS registration, `facer` blacklisting, `udev` rules, and `uninstall.sh`.
  - Distribution packaging definitions for Debian/Ubuntu (`packaging/debian/`), Fedora (`predatorsense-linux.spec`), openSUSE (`predatorsense-linux.spec`), and Gentoo (`predatorsense-linux-1.0.0.ebuild`), alongside GitHub Release tarballs and Python wheels.
- **Licensing**:
  - Userspace application, daemon, CLI, hotkey launcher, packaging, and tools under `GPL-3.0-or-later` (`LICENSE`); kernel driver (`kernel/predator_sense.c`) under `GPL-2.0-or-later` (`kernel/LICENSE`).

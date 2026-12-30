# Changelog

All notable changes to `predatorsense-linux` are documented in this file.

## [1.1.0] - 2026-12-31

### Added
- **Redesigned Matte Ice GUI (`predatorsense/gui.py`)**:
  - Matte dark charcoal (`#1A1D1D` / `#2B2E2E`) aesthetic with rounded cards, `#D7FEFA` ice-mint accent, crisp `#FFFFFF` readouts, Poppins font stack, slim left icon rail with gliding active indicator, and full-height borderless pages (removed redundant topbar).
  - Full-size interactive Predator PHN16-71 keyboard preview (`830×250`, locked `3.32:1` aspect ratio) with half-height F-row, `⏻` power key, dedicated `PS` key, highlighted `WASD`/arrow rims, 2-row tall `+` and `ENT` numpad keys, live 60 FPS animated effects, RGB crossfades, and click-to-select `Whole Keyboard` / `By Zone` controls.
  - Guided 3-step Lighting page with visual effect tiles, circular swatches, unified brightness slider, contextual speed/direction controls, Quick Looks, preset Save/Delete, optional debounced Auto-Apply, live `LightbarPreviewWidget`, mono-backlight fallback, and empty-state card.
  - Smooth `OutCubic` animations throughout (honoring `Smooth UI Animations` toggle and pausing when hidden), dynamic WCAG luminance contrast, consistent `pt` typography for DPI/font scaling, and genuine `Comfortable`/`Compact` density scaling.
  - Reboot-required notice for GPU MUX changes, startup error theming, and safe single-instance raise socket handling.

### Fixed
- **EC RGB Effect Payload Byte Order (`kernel/predator_sense.c`, `predatorsense/protocol.py`)**: Fixed `SetGamingKBBacklight` (Method 20) 16-byte layout so bytes `[3..7]` match `[0x08(wave)/0x00, direction, R, G, B]` (fixes Breathing, Shifting, Zoom, Meteor, and Twinkling colors and direction).
- **Hardware Controls & Backend Safety (`client.py`, `protocol.py`, `daemon.py`, `cli.py`, `hotkey.py`, `kernel/predator_sense.c`)**:
  - `BackendClient` no longer auto-routes custom `sysfs_root`/`dev_root`/`socket_path` calls to live system D-Bus; socket `TimeoutError` no longer falls back to duplicate writes; added 5s TTL cache on `_dbus_available()`.
  - `battery_charge_limit` normalizes `0→100`/`1→80` on write and parses `0` as unchecked (`False`) in GUI.
  - `gpu_mode` validates `0..2`, rejects `bool`, accepts string aliases, and enforces `dgpu_mode_cap`.
  - Strict boolean parsing (`"0"`/`"false"`/`"off"` → `False`), `usb_charging` `"1 20"` validation/CLI support, `set_lightbar()` static/dynamic gating, `load_presets()` JSON dict guard, `set_fan_mode("auto", speeds=...)` validation, `SetSingleFan` negative `pct` parity, `set_hotkey_launch_enabled()` `OSError` rollback, `kbd_timeout_30s_show` latch fix, and `platform_profile` preference for `predator_sense`.
- **GUI & Responsive Fixes (`predatorsense/gui.py`)**:
  - Eliminated ghost/overlapping widgets on layout rebuilds, `PerKeyKeyboardWidget` `CAPS`/`SHFT` key overlap, `CUSTOM` fan pill writing `0%`, polling resets of unsaved `gpu_mode`/`boot_sound_logo` combos, mono backlight scaling bugs, malformed preset crashes, dynamic color edits overwriting 4-zone Static colors, and `_flash_copy_feedback` deleted-widget `RuntimeError`.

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

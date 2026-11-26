# PredatorSense Linux v1.2.0 Release Notes

**PredatorSense Linux v1.2.0** brings a redesigned true-black PySide6 interface, SMBIOS Type 1 Serial Number & Acer SNID detection, Material 3 Tonal Spot ambient lighting, album-sync audio/palette improvements, Predator key hotkey launching, full X11 & Wayland support, and packaging/init-system support across **6 Linux distributions** and **6 init systems**.

## Highlights

- **Redesigned True-Black PySide6 UI**:
  - Clean multi-tab layout across Overview, Performance, Lighting, Ambient Light, System Settings, and Diagnostics with smooth Qt fade/transition animations and high-contrast readability.
  - Scannable Diagnostics tab featuring Serial Number (SMBIOS Type 1) and Acer SNID cards, Copy/Export actions, health status pills, and sysfs permission badges.
- **SMBIOS Type 1 Serial Number & Acer SNID Detection**:
  - Reads `/sys/class/dmi/id/product_serial` via `predatorsensed` (gracefully returning `None` when unprivileged without the daemon) and computes the Acer SNID in `PredatorSenseBackend`.
- **M3 Tonal Spot Ambient Lighting & Album-Sync Fixes**:
  - New `predatorsense/ambient.py` engine for Material 3 Tonal Spot ambient color extraction, alongside album-sync benchmark tests and fixes.
- **Predator Key Launcher & Full X11/Wayland Support**:
  - `predatorsense-hotkey` listens for the Predator key (`XF86Launch3` / `KEY_PROG3`) and raises or launches `predatorsense-gui` on both X11 and Wayland sessions (Hyprland, Sway, GNOME, KDE, XFCE).
- **6-Distro & 6-Init-System Support**:
  - `install.sh` and `uninstall.sh` auto-detect Debian, Ubuntu, Arch/CachyOS/Manjaro/EndeavourOS, openSUSE, Gentoo, and Fedora, as well as `systemd`, `OpenRC`, `runit`, `s6`, `dinit`, and `sysvinit`.
  - Added packaging templates for Debian/Ubuntu (`packaging/debian/`), Fedora (`packaging/fedora/`), openSUSE (`packaging/opensuse/`), and Gentoo (`packaging/gentoo/`), alongside `packaging/arch/PKGBUILD`.

## Upgrade Notes

- Run `sudo ./install.sh` to update the DKMS driver, Python package (`predatorsense`, `predatorsense-gui`, `predatorsense-hotkey`, `predatorsensed`), service files, and desktop integration.
- For Flatpak setups, run `sudo ./install.sh --host-only` on the host and rebuild/install the Flatpak bundle with `./flatpak/build-flatpak.sh && ./flatpak/install-flatpak.sh`.

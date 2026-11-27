# PredatorSense Linux v1.3.0 Release Notes

**PredatorSense Linux v1.3.0** adds **Minimize to System Tray**, a `--minimized` / `--tray` startup flag, **Autostart on Login & Boot** integration, and **PolyForm Noncommercial 1.0.0** licensing for userspace (with `GPL-2.0-or-later` preserved for `kernel/predator_sense.c`).

## Highlights

- **System Tray & `--minimized` Startup**:
  - `predatorsense-gui` now integrates with the desktop system tray (`QSystemTrayIcon` + dark-styled menu with **Open PredatorSense** and **Quit PredatorSense**).
  - Closing the window minimizes cleanly to the tray (configurable via **Minimize to System Tray on Close** in System Settings, enabled by default), pausing telemetry timers while hidden and restoring immediately via tray click or the Predator key.
  - Launch minimized with `predatorsense-gui --minimized` (or `--tray`).
- **Autostart on Login & Boot**:
  - Added **Start PredatorSense on Login** in System Settings (`~/.config/autostart/org.predatorsense.PredatorSense.desktop`) and system-wide `/etc/xdg/autostart/org.predatorsense.PredatorSense.desktop` across `install.sh`, `uninstall.sh`, and all distro packages.
- **Licensing (`PolyForm-Noncommercial-1.0.0` + `GPL-2.0-or-later`)**:
  - Userspace application, daemon, CLI, hotkey launcher, packaging, and tools are licensed under **PolyForm Noncommercial License 1.0.0** (`LICENSE`).
  - The Linux kernel WMI driver (`kernel/predator_sense.c`) remains **GPL-2.0-or-later** (`kernel/LICENSE`).

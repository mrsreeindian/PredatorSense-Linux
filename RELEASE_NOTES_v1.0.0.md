# PredatorSense Linux V1.0.0 Release Notes

**PredatorSense Linux V1.0.0** is the first stable distribution release bringing native kernel WMI/hwmon/platform_profile support (`predator_sense`), a privileged D-Bus/PolicyKit daemon (`predatorsensed`), CLI (`predatorsense`), Predator key launcher (`predatorsense-hotkey`), and true-black PySide6 GUI (`predatorsense-gui`) to **Acer Predator, Triton, and Nitro** laptops on Linux.

## Highlights

- **Native Kernel WMI Driver (`kernel/predator_sense.c`)**:
  - Multi-fan topology (`CPU`, `GPU1`, `GPU2`, `SYS1`, `SYS2`) via `hwmon` and sysfs (`auto`, `turbo`, and custom `0–100%` targets).
  - `platform_profile` integration with `power-profiles-daemon`, `APGeAction`/`APGeEvent` hotkey & hardware events, `BatteryControl` 80% charge limit, `EC\ACPI1` 4-zone RGB, and `EC\ACPI2` lightbar support.
  - Safe `facer` blacklisting via `/etc/modprobe.d/`, boot loading via `/etc/modules-load.d/`, and `udev` rules (`ACTION=="add|change|bind"` + `hidraw` `uaccess`).
- **42+ Model Profiles + Live Hardware Probing**:
  - Automatically detects Predator (`PH*`/`PHN*`), Triton (`PT*`/`PTN*`/`PTX*`), and Nitro (`AN*`/`ANV*`) capabilities via DMI, SMBIOS Type 172, WMI sysfs, `hwmon`, and USB `hidraw`, with RTD3-aware dGPU reporting and SMBIOS Serial Number / Acer SNID detection.
- **EC & USB HID RGB Lighting**:
  - Supports 4-zone EC RGB, chassis lightbars, and pure-stdlib `hidraw` USB RGB controllers (`04F2` Chicony, `05AF` Sunrex per-key matrix editor, `0D62` Darfon).
- **Privileged `predatorsensed` Service, PolicyKit & Hotkey Launcher**:
  - Idle-zero-CPU D-Bus (`org.predatorsense.Daemon`) and Unix socket daemon supporting `systemd`, `OpenRC`, `runit`, `s6`, `dinit`, and `sysvinit`.
  - `predatorsense-hotkey` listens for the hardware Predator key (`XF86Launch3` / `KEY_PROG3`) and raises or launches `predatorsense-gui` on both X11 and Wayland.
- **True-Black PySide6 Desktop App**:
  - Capability-gated interface with system tray support, `--minimized` / `--tray` startup, minimize-to-tray on close, and login/boot XDG autostart.
- **Distribution-Ready Installer & Packaging**:
  - Unified `sudo ./install.sh` automatically installs required system and Python prerequisites across Debian, Ubuntu, Arch/CachyOS/Manjaro/EndeavourOS, Fedora, openSUSE, and Gentoo, registers DKMS, configures the system daemon, and installs desktop integration (`--host-only`, `--dry-run`, `--check`, `--skip-deps` supported).
  - Distributed via GitHub Releases (`predatorsense-linux-1.0.0.tar.gz`, `predatorsense_linux-1.0.0-py3-none-any.whl`, `SHA256SUMS`), with local packaging definitions for Debian/Ubuntu (`packaging/debian/`), Fedora & openSUSE RPM specs, and Gentoo ebuild.
- **GPL-3.0 Compliant Licensing**:
  - Userspace, daemon, CLI, hotkey launcher, packaging, and tools are licensed under **GNU General Public License v3.0 or later** (`GPL-3.0-or-later`, [`LICENSE`](LICENSE)).
  - The Linux kernel WMI driver (`kernel/predator_sense.c`) is licensed under **GPL-2.0-or-later** (`kernel/LICENSE`), compatible with GPL-3.0 and required by Linux kernel `EXPORT_SYMBOL_GPL` interfaces.

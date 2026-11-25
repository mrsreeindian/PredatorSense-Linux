# PredatorSense Linux v1.0.0 Release Notes

**PredatorSense Linux v1.0.0** is the first stable release bringing unified thermal/power profile control, multi-fan curves and telemetry, EC and USB HID RGB lighting, hardware toggles, a privileged system service (`predatorsensed`), and distribution-ready packaging to **Acer Predator, Triton, and Nitro** laptops on Linux.

## Highlights

- **Root-Cause Kernel Driver Fixes**:
  - Corrected `GetGamingSysInfo(0)` bit decoding (`>> 24`), fixing missing CPU fan detection (`cpu_fans=0`) and unlocking full support for `CPU`, `GPU1`, `GPU2`, `SYS1`, and `SYS2` fans.
  - Added `APGeAction` (`61EF69EA-865C-4BC3-A502-A0DEBA0CB531`), `APGeEvent` (`676AA15E-6A47-4D9F-A2CC-1E6D18D14026`), and `EC\ACPI2` lightbar WMI support.
  - Fixed `udev` rule triggers (`ACTION=="add|change|bind"`) and `hidraw` `uaccess` permissions, plus safe `facer` blacklisting and boot-time loading before `power-profiles-daemon`.
- **42+ Model Profiles + Live Hardware Probing**:
  - Automatically detects Predator (`PH*`/`PHN*`), Triton (`PT*`/`PTN*`/`PTX*`), and Nitro (`AN*`/`ANV*`) capabilities via DMI, WMI sysfs, `hwmon`, and USB `hidraw`, with zero fake telemetry fallback.
  - Reports RTD3-suspended discrete GPUs cleanly instead of `0°C`.
- **USB HID & EC Lighting**:
  - Supports 4-zone EC RGB (`EC\ACPI1`), rear/chassis lightbars (`EC\ACPI2`), and USB HID RGB controllers (`04F2` Chicony, `05AF` Sunrex per-key, `0D62` Darfon) using pure Python stdlib `ioctl` without extra dependencies.
- **Privileged `predatorsensed` Service + PolicyKit**:
  - Idle-zero-CPU `systemd` + D-Bus (`org.predatorsense.Daemon`) daemon allowing both native and Flatpak GUIs/CLIs to apply hardware controls safely without running the UI as root.
- **True-Black PySide6 Desktop App**:
  - Responsive `#000000` interface with series-matched solid accents, capability-gated controls, and automatic timer pausing when minimized or hidden.
- **Packaging & Installers**:
  - Unified `./install.sh` (with `--host-only`, `--dry-run`, `--check`) and `./uninstall.sh`
  - Arch Linux / CachyOS `packaging/arch/PKGBUILD` with DKMS support
  - Flatpak manifest (`flatpak/org.predatorsense.PredatorSense.yml` on Freedesktop `25.08`) plus `build-flatpak.sh` and `install-flatpak.sh`

## Upgrade Notes from v0.1.0

- Uninstall any manual `facer` overrides or legacy `predator_sense.ko` copies and run `sudo ./install.sh` so DKMS, `modprobe.d`, `udev`, and `predatorsensed.service` are registered cleanly.
- If using the Flatpak package, run `sudo ./install.sh --host-only` on the host so the kernel driver and `predatorsensed` D-Bus service are available to the sandboxed app.

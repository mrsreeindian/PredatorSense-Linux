# PredatorSense Linux

Native Linux kernel WMI driver (`predator_sense`), privileged system service (`predatorsensed`), CLI (`predatorsense`), and true-black PySide6 desktop application (`predatorsense-gui`) for **Acer Predator, Triton, and Nitro** laptops.

## Supported Hardware & Features

- **Automatic Model & Capability Detection**: Covers 42+ Predator (`PH*`/`PHN*`), Triton (`PT*`/`PTN*`/`PTX*`), and Nitro (`AN*`/`ANV*`) models via SMBIOS DMI, WMI `AcerGamingFunction` / `APGeAction` / `APGeEvent`, `hwmon`, and USB `hidraw` probing.
- **Thermal & Power Profiles**: Syncs Predator/Triton (`quiet`, `balanced`/`default`, `extreme`/`performance`, `turbo`, `eco`) and Nitro (`quiet`/`silent`, `normal`, `performance`, `turbo`, `eco`) profiles with Linux `platform_profile` and `power-profiles-daemon`.
- **Multi-Fan Control & Telemetry**: Exposes detected `CPU`, `GPU1`, `GPU2`, `SYS1`, and `SYS2` fans via `hwmon` and sysfs (`auto`, `turbo`/`max`, and custom `0–100%` targets), with RTD3-aware GPU temperature reporting (`Suspended (RTD3)` instead of `0°C`).
- **EC & USB HID RGB Lighting**:
  - 4-zone EC RGB keyboards (`EC\ACPI1`) and chassis lightbars (`EC\ACPI2`)
  - USB HID RGB controllers (`04F2` Chicony, `05AF` Sunrex per-key, `0D62` Darfon) via `/dev/hidraw*` with `uaccess` permissions
- **Hardware Toggles**: LCD overdrive, GPU mode, 80% battery charge limit, Windows key lock, 30-second backlight timeout, USB charging, boot sound/logo, and Turbo LED (exposed dynamically when supported by hardware).
- **System Daemon (`predatorsensed`)**: Idle-zero-CPU D-Bus (`org.predatorsense.Daemon`) and PolicyKit service enabling unprivileged native and Flatpak clients.

## Quick Check & Installation

Check host readiness (kernel headers, Python dependencies, loaded modules, DMI/WMI hardware) without root:

```bash
./install.sh --check
./install.sh --dry-run
```

### Standard Host Install (Driver + Daemon + CLI + GUI)

```bash
sudo ./install.sh
```

This registers `predator_sense` via DKMS, blacklists conflicting `facer` in `/etc/modprobe.d/`, enables boot loading in `/etc/modules-load.d/`, installs `udev` rules (`ACTION=="add|change|bind"` + `hidraw` `uaccess`), installs the Python package (`predatorsense`, `predatorsense-gui`, `predatorsensed`), enables `predatorsensed.service`, reloads `power-profiles-daemon`, and installs desktop metadata.

To uninstall cleanly:

```bash
sudo ./uninstall.sh
```

### Flatpak (Sandboxed GUI + Companion Host Driver/Daemon)

Build and install the Flatpak bundle (`org.predatorsense.PredatorSense`, targeting Freedesktop `25.08`) along with the companion host kernel driver and `predatorsensed` service:

```bash
./flatpak/build-flatpak.sh
./flatpak/install-flatpak.sh
```

Or install only the host driver and daemon manually for Flatpak:

```bash
sudo ./install.sh --host-only
```

### Arch Linux / CachyOS (`PKGBUILD`)

Create a source archive and build the package with `makepkg`:

```bash
make dist
cp dist/predatorsense-linux-1.0.0.tar.gz packaging/arch/
cd packaging/arch
makepkg -si
```

Then enable the system daemon and reload `power-profiles-daemon`:

```bash
sudo systemctl enable --now predatorsensed.service
sudo systemctl try-restart power-profiles-daemon.service
```

## CLI Usage

```bash
predatorsense analyze
predatorsense status
predatorsense power turbo
predatorsense fan custom --cpu 70 --gpu 80
predatorsense rgb static --zones "#0EA5E9" "#0EA5E9" "#0EA5E9" "#0EA5E9" --brightness 100
predatorsense-gui
```

## Testing

```bash
make test
```

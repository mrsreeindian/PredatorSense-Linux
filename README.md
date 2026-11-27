# PredatorSense Linux

Native Linux kernel WMI driver (`predator_sense`), privileged system service (`predatorsensed`), CLI (`predatorsense`), Predator key launcher (`predatorsense-hotkey`), and true-black PySide6 desktop application (`predatorsense-gui`) for **Acer Predator, Triton, and Nitro** laptops.

## Supported Hardware & Features

- **Automatic Model & Capability Detection**: Covers 42+ Predator (`PH*`/`PHN*`), Triton (`PT*`/`PTN*`/`PTX*`), and Nitro (`AN*`/`ANV*`) models via SMBIOS DMI, WMI `AcerGamingFunction` / `APGeAction` / `APGeEvent`, `hwmon`, and USB `hidraw` probing.
- **Thermal & Power Profiles**: Syncs Predator/Triton (`quiet`, `balanced`/`default`, `extreme`/`performance`, `turbo`, `eco`) and Nitro (`quiet`/`silent`, `normal`, `performance`, `turbo`, `eco`) profiles with Linux `platform_profile` and `power-profiles-daemon`.
- **Multi-Fan Control & Telemetry**: Exposes detected `CPU`, `GPU1`, `GPU2`, `SYS1`, and `SYS2` fans via `hwmon` and sysfs (`auto`, `turbo`/`max`, and custom `0–100%` targets), with RTD3-aware GPU temperature reporting (`Suspended (RTD3)` instead of `0°C`).
- **EC & USB HID RGB Lighting**:
  - 4-zone EC RGB keyboards (`EC\ACPI1`) and chassis lightbars (`EC\ACPI2`)
  - USB HID RGB controllers (`04F2` Chicony, `05AF` Sunrex per-key, `0D62` Darfon) via `/dev/hidraw*` with `uaccess` permissions
- **Hardware Toggles**: LCD overdrive, GPU mode, 80% battery charge limit, Windows key lock, 30-second backlight timeout, USB charging, boot sound/logo, and Turbo LED (exposed dynamically when supported by hardware).
- **System Daemon (`predatorsensed`)**: Idle-zero-CPU D-Bus (`org.predatorsense.Daemon`) and PolicyKit service enabling unprivileged native and Flatpak clients across **systemd, OpenRC, runit, s6, dinit, and sysvinit**.
- **Predator Key Launcher (`predatorsense-hotkey`)**: Listens for the hardware Predator key (`XF86Launch3` / `KEY_PROG3`) and raises or launches `predatorsense-gui` on both **X11 and Wayland**.

## Quick Check & Standard Installation

Check host readiness (distro, init system, kernel headers, Python dependencies, loaded modules, DMI/WMI hardware) without root:

```bash
./install.sh --check
./install.sh --dry-run
```

### Standard Host Install (Driver + Daemon + CLI + Hotkey + GUI)

```bash
sudo ./install.sh
```

`install.sh` automatically detects your distribution (`/etc/os-release`) and init system (`systemd`, `openrc`, `runit`, `s6`, `dinit`, `sysvinit`; override with `--init <name>`), registers `predator_sense` via DKMS, blacklists conflicting `facer` in `/etc/modprobe.d/`, enables boot loading in `/etc/modules-load.d/`, installs `udev` rules (`ACTION=="add|change|bind"` + `hidraw` `uaccess`), installs the Python package (`predatorsense`, `predatorsense-gui`, `predatorsense-hotkey`, `predatorsensed`), configures and starts the `predatorsensed` service, reloads `power-profiles-daemon`, and installs desktop metadata.

To uninstall cleanly (including `predatorsense-hotkey` user service/autostart):

```bash
sudo ./uninstall.sh
```

---

## Distribution-Specific Installation

### Debian

Install prerequisites:

```bash
sudo apt update && sudo apt install -y \
  build-essential dkms linux-headers-$(uname -r) \
  python3-gi python3-dbus python3-pip python3-build python3-installer \
  python3-setuptools python3-wheel python3-pil python3-numpy \
  polkitd dbus udev
# Debian 13 (Trixie) / Testing / Sid:
sudo apt install -y python3-pyside6.qtwidgets python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtsvg
```

Then run `sudo ./install.sh`, or build a `.deb` package with DKMS:

```bash
./packaging/debian/build-deb.sh
sudo apt install ./dist/predatorsense-linux_1.2.0-1_all.deb
```

### Ubuntu

Install prerequisites:

```bash
sudo apt update && sudo apt install -y \
  build-essential dkms linux-headers-$(uname -r) \
  python3-pyside6.qtwidgets python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtsvg \
  python3-gi python3-dbus python3-pip python3-build python3-installer \
  python3-setuptools python3-wheel python3-pil python3-numpy \
  polkitd dbus udev
```

Then run `sudo ./install.sh`, or build and install the `.deb` package:

```bash
./packaging/debian/build-deb.sh
sudo apt install ./dist/predatorsense-linux_1.2.0-1_all.deb
```

### Arch Linux / CachyOS / Manjaro / EndeavourOS (`PKGBUILD`)

Install prerequisites (replace `linux-headers` with your kernel's headers package, e.g. `linux-cachyos-headers` or `linux-lts-headers`):

```bash
sudo pacman -S --needed base-devel dkms linux-headers \
  pyside6 python-gobject python-dbus python-build python-installer \
  python-setuptools python-wheel python-pillow python-numpy polkit dbus systemd
```

Build and install the Arch package:

```bash
make dist
cp dist/predatorsense-linux-1.2.0.tar.gz packaging/arch/
cd packaging/arch
makepkg -si
```

Enable the system daemon and reload `power-profiles-daemon`:

```bash
sudo systemctl enable --now predatorsensed.service
sudo systemctl try-restart power-profiles-daemon.service
```

### Fedora (RPM + DKMS)

Install prerequisites:

```bash
sudo dnf install -y @development-tools rpm-build dkms kernel-devel kernel-headers \
  python3-pyside6 python3-gobject python3-dbus python3-build python3-devel \
  python3-setuptools python3-wheel python3-pillow python3-numpy polkit dbus systemd-udev \
  pyproject-rpm-macros systemd-rpm-macros
```

Either run `sudo ./install.sh`, or build and install the Fedora RPM:

```bash
make dist
mkdir -p ~/rpmbuild/SOURCES
cp dist/predatorsense-linux-1.2.0.tar.gz ~/rpmbuild/SOURCES/
rpmbuild -bb packaging/fedora/predatorsense-linux.spec
sudo dnf install ~/rpmbuild/RPMS/noarch/predatorsense-linux-1.2.0-1*.rpm
sudo systemctl enable --now predatorsensed.service
```

### openSUSE (Tumbleweed / Leap)

Install prerequisites:

```bash
sudo zypper install -y -t pattern devel_basis
sudo zypper install -y rpm-build dkms kernel-devel kernel-default-devel \
  python3-pyside6 python3-gobject python3-dbus-python python3-build \
  python3-installer python3-setuptools python3-wheel python3-Pillow python3-numpy \
  polkit dbus-1 systemd udev systemd-rpm-macros fdupes
```

Either run `sudo ./install.sh`, or build and install the openSUSE RPM:

```bash
make dist
mkdir -p ~/rpmbuild/SOURCES
cp dist/predatorsense-linux-1.2.0.tar.gz ~/rpmbuild/SOURCES/
rpmbuild -bb packaging/opensuse/predatorsense-linux.spec
sudo zypper install ~/rpmbuild/RPMS/noarch/predatorsense-linux-1.2.0-0.noarch.rpm
sudo systemctl enable --now predatorsensed.service
```

### Gentoo (systemd & OpenRC)

Ensure kernel sources/headers are configured at `/usr/src/linux`, then install prerequisites:

```bash
sudo emerge --ask \
  sys-kernel/dkms dev-python/pyside6 dev-python/pygobject dev-python/dbus-python \
  dev-python/build dev-python/installer dev-python/setuptools dev-python/wheel \
  dev-python/pillow dev-python/numpy sys-auth/polkit sys-apps/dbus virtual/udev
```

Either run `sudo ./install.sh` (auto-detects systemd or OpenRC), or install via the ebuild in `packaging/gentoo/predatorsense-linux-1.2.0.ebuild` (copying `packaging/gentoo/files/predatorsensed.initd` into `files/` in your local overlay).

---

## Supported Init Systems

`install.sh` and `uninstall.sh` auto-detect the active init system (or accept `--init <name>`):

| Init System | Service Definition | Enable & Start |
|---|---|---|
| **systemd** | `daemon/systemd/predatorsensed.service` | `systemctl enable --now predatorsensed.service` |
| **OpenRC** | `daemon/openrc/predatorsensed` | `rc-update add predatorsensed default && rc-service predatorsensed start` |
| **runit** | `daemon/runit/predatorsensed/run` | `ln -s /etc/sv/predatorsensed /var/service/` (or `/run/runit/service/`) |
| **s6** | `daemon/s6/predatorsensed/{run,type}` | `s6-rc -u change predatorsensed` / supervised service dir |
| **dinit** | `daemon/dinit/predatorsensed` | `dinitctl enable predatorsensed && dinitctl start predatorsensed` |
| **sysvinit** | `daemon/sysvinit/predatorsensed` | `update-rc.d predatorsensed defaults && service predatorsensed start` |

---

## Flatpak (Sandboxed GUI + Companion Host Driver/Daemon)

Build and install the Flatpak bundle (`org.predatorsense.PredatorSense`, targeting Freedesktop `25.08`) along with the companion host kernel driver and `predatorsensed` service:

```bash
./flatpak/build-flatpak.sh
./flatpak/install-flatpak.sh
```

Or install only the host driver and daemon manually for Flatpak:

```bash
sudo ./install.sh --host-only
```

## CLI Usage

```bash
predatorsense analyze
predatorsense status
predatorsense power turbo
predatorsense fan custom --cpu 70 --gpu 80
predatorsense rgb static --zones "#0EA5E9" "#0EA5E9" "#0EA5E9" "#0EA5E9" --brightness 100
predatorsense-gui
predatorsense-hotkey
```

## Testing

```bash
make test
```

## License

- **Userspace application, daemon, CLI, hotkey launcher, packaging, and tools**: Licensed under the **PolyForm Noncommercial License 1.0.0** (`PolyForm-Noncommercial-1.0.0`). See [`LICENSE`](LICENSE).
- **Linux kernel driver (`kernel/predator_sense.c`)**: Separately licensed under **GPL-2.0-or-later** (`MODULE_LICENSE("GPL")`), as required by Linux kernel `EXPORT_SYMBOL_GPL` interfaces. See [`kernel/LICENSE`](kernel/LICENSE).

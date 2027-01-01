%define dkms_name predator-sense

Name:           predatorsense-linux
Version:        1.1.1
Release:        0
Summary:        Linux kernel driver, daemon, CLI, hotkey launcher, and PySide6 GUI for Acer Predator/Nitro laptops
License:        GPL-3.0-or-later AND GPL-2.0-or-later
URL:            https://github.com/predatorsense-linux/predatorsense-linux
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  fdupes
BuildRequires:  python3-base >= 3.10
BuildRequires:  python3-build
BuildRequires:  python3-installer
BuildRequires:  python3-setuptools
BuildRequires:  python3-wheel
BuildRequires:  systemd-rpm-macros

Requires:       dbus-1
Requires:       dkms
Requires:       hicolor-icon-theme
Requires:       kernel-devel
Requires:       polkit
Requires:       python3-gobject
Requires:       python3-pyside6
Requires:       udev

Recommends:     power-profiles-daemon

Provides:       predator-sense-dkms = %{version}-%{release}

%description
Native Linux kernel WMI driver (predator_sense via DKMS), privileged D-Bus
system daemon (predatorsensed), CLI (predatorsense), Predator key launcher
(predatorsense-hotkey), and PySide6 desktop application (predatorsense-gui)
for Acer Predator, Triton, and Nitro laptops.

%prep
%autosetup -n %{name}-%{version}

%build
python3 -m build --wheel --no-isolation

%install
python3 -m installer --destdir=%{buildroot} dist/*.whl
%fdupes %{buildroot}%{python3_sitelib}

# DKMS kernel module sources
install -dm755 %{buildroot}%{_usrsrc}/%{dkms_name}-%{version}/kernel
install -Dm644 dkms.conf %{buildroot}%{_usrsrc}/%{dkms_name}-%{version}/dkms.conf
install -Dm644 kernel/Makefile %{buildroot}%{_usrsrc}/%{dkms_name}-%{version}/kernel/Makefile
install -Dm644 kernel/predator_sense.c %{buildroot}%{_usrsrc}/%{dkms_name}-%{version}/kernel/predator_sense.c

# Kernel module loading and conflicting driver blacklist
install -Dm644 kernel/predator-sense.modprobe.conf %{buildroot}%{_modprobedir}/predator-sense.conf
install -Dm644 kernel/predator-sense.modules-load.conf %{buildroot}%{_modulesloaddir}/predator-sense.conf

# Udev permissions
install -Dm644 udev/99-predator-sense.rules %{buildroot}%{_udevrulesdir}/99-predator-sense.rules

# Systemd daemon, D-Bus system policy/service, and PolicyKit policy
install -Dm644 daemon/systemd/predatorsensed.service %{buildroot}%{_unitdir}/predatorsensed.service
install -Dm644 daemon/dbus/org.predatorsense.Daemon.conf %{buildroot}%{_datadir}/dbus-1/system.d/org.predatorsense.Daemon.conf
install -Dm644 daemon/dbus/org.predatorsense.Daemon.service %{buildroot}%{_datadir}/dbus-1/system-services/org.predatorsense.Daemon.service
install -Dm644 daemon/polkit/org.predatorsense.policy %{buildroot}%{_datadir}/polkit-1/actions/org.predatorsense.policy

# Desktop integration
install -Dm644 packaging/desktop/org.predatorsense.PredatorSense.desktop %{buildroot}%{_datadir}/applications/org.predatorsense.PredatorSense.desktop
install -Dm644 packaging/desktop/org.predatorsense.PredatorSense.autostart.desktop %{buildroot}%{_sysconfdir}/xdg/autostart/org.predatorsense.PredatorSense.desktop
install -Dm644 packaging/desktop/org.predatorsense.PredatorSense.metainfo.xml %{buildroot}%{_datadir}/metainfo/org.predatorsense.PredatorSense.metainfo.xml
install -Dm644 predatorsense/assets/org.predatorsense.PredatorSense.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/org.predatorsense.PredatorSense.svg

%pre
%service_add_pre predatorsensed.service

%post
dkms add -m %{dkms_name} -v %{version} >/dev/null 2>&1 || :
dkms build -m %{dkms_name} -v %{version} >/dev/null 2>&1 || :
dkms install -m %{dkms_name} -v %{version} >/dev/null 2>&1 || :
%service_add_post predatorsensed.service
udevadm control --reload-rules >/dev/null 2>&1 || :

%preun
%service_del_preun predatorsensed.service
if [ "$1" = "0" ]; then
    modprobe -r predator_sense >/dev/null 2>&1 || :
    dkms remove -m %{dkms_name} -v %{version} --all >/dev/null 2>&1 || :
fi

%postun
%service_del_postun predatorsensed.service
udevadm control --reload-rules >/dev/null 2>&1 || :

%files
%license LICENSE kernel/LICENSE
%doc README.md
%{_bindir}/predatorsense
%{_bindir}/predatorsense-cli
%{_bindir}/predatorsense-gui
%{_bindir}/predatorsense-hotkey
%{python3_sitelib}/predatorsense/
%{python3_sitelib}/predatorsense_linux-%{version}.dist-info/
%{_usrsrc}/%{dkms_name}-%{version}/
%{_modprobedir}/predator-sense.conf
%{_modulesloaddir}/predator-sense.conf
%{_udevrulesdir}/99-predator-sense.rules
%{_unitdir}/predatorsensed.service
%{_datadir}/dbus-1/system.d/org.predatorsense.Daemon.conf
%{_datadir}/dbus-1/system-services/org.predatorsense.Daemon.service
%{_datadir}/polkit-1/actions/org.predatorsense.policy
%{_datadir}/applications/org.predatorsense.PredatorSense.desktop
%config(noreplace) %{_sysconfdir}/xdg/autostart/org.predatorsense.PredatorSense.desktop
%{_datadir}/metainfo/org.predatorsense.PredatorSense.metainfo.xml
%{_datadir}/icons/hicolor/scalable/apps/org.predatorsense.PredatorSense.svg

%changelog
* Fri Jan 01 2027 mrsreeindian <mrsreeindian@gmail.com> - 1.1.1-0
- V1.1.1: Keyboard navigation, Ctrl+K fuzzy search command palette, OLED Pure Black theme, and unified flowy synced animations.

* Thu Dec 31 2026 mrsreeindian <mrsreeindian@gmail.com> - 1.1.0-0
- V1.1.0: Redesigned Matte Ice GUI, live Predator PHN16-71 keyboard preview, fixed SetGamingKBBacklight byte order, and QA bug fixes.

* Sun Dec 06 2026 mrsreeindian <mrsreeindian@gmail.com> - 1.0.2-0
- Fix SetGamingRgbKb Red/Blue byte order for 4-zone EC RGB keyboard static colors.

* Sun Dec 06 2026 mrsreeindian <mrsreeindian@gmail.com> - 1.0.1-0
- Fix install.sh Python wheel reinstall FileExistsError on existing entrypoints.

* Sun Dec 06 2026 mrsreeindian <mrsreeindian@gmail.com> - 1.0.0-0
- Release V1.0.0 with DKMS driver, predatorsensed, CLI, hotkey launcher, and GUI.

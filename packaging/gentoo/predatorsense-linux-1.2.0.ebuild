# Copyright 2026 PredatorSense Linux Contributors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

DISTUTILS_USE_PEP517=setuptools
PYTHON_COMPAT=( python3_{10..14} )

inherit distutils-r1 optfeature systemd udev xdg

DESCRIPTION="Linux kernel driver, daemon, CLI, hotkey launcher, and PySide6 GUI for Acer Predator/Nitro laptops"
HOMEPAGE="https://github.com/predatorsense-linux/predatorsense-linux"
SRC_URI="https://github.com/predatorsense-linux/predatorsense-linux/archive/refs/tags/v${PV}.tar.gz -> ${P}.tar.gz"

LICENSE="PolyForm-Noncommercial-1.0.0 GPL-2+"
SLOT="0"
KEYWORDS="~amd64"

RDEPEND="
	dev-python/pygobject[${PYTHON_USEDEP}]
	dev-python/pyside6[${PYTHON_USEDEP},gui,svg,widgets]
	sys-apps/dbus
	sys-auth/polkit
	sys-kernel/dkms
	virtual/udev
	x11-themes/hicolor-icon-theme
"

BDEPEND="
	dev-python/setuptools[${PYTHON_USEDEP}]
	dev-python/wheel[${PYTHON_USEDEP}]
"

python_install_all() {
	distutils-r1_python_install_all

	# DKMS kernel module sources
	insinto "/usr/src/predator-sense-${PV}"
	doins dkms.conf
	insinto "/usr/src/predator-sense-${PV}/kernel"
	doins kernel/Makefile kernel/predator_sense.c

	# modprobe.d and modules-load.d
	insinto /etc/modprobe.d
	newins kernel/predator-sense.modprobe.conf predator-sense.conf
	insinto /etc/modules-load.d
	newins kernel/predator-sense.modules-load.conf predator-sense.conf

	# Udev rules
	udev_dorules udev/99-predator-sense.rules

	# Systemd unit and OpenRC init script
	systemd_dounit daemon/systemd/predatorsensed.service
	newinitd "${FILESDIR}/predatorsensed.initd" predatorsensed

	# D-Bus and PolicyKit
	insinto /usr/share/dbus-1/system.d
	doins daemon/dbus/org.predatorsense.Daemon.conf
	insinto /usr/share/dbus-1/system-services
	doins daemon/dbus/org.predatorsense.Daemon.service
	insinto /usr/share/polkit-1/actions
	doins daemon/polkit/org.predatorsense.policy

	# Desktop integration
	insinto /usr/share/applications
	doins packaging/desktop/org.predatorsense.PredatorSense.desktop
	insinto /etc/xdg/autostart
	newins packaging/desktop/org.predatorsense.PredatorSense.autostart.desktop org.predatorsense.PredatorSense.desktop
	insinto /usr/share/metainfo
	doins packaging/desktop/org.predatorsense.PredatorSense.metainfo.xml
	insinto /usr/share/icons/hicolor/scalable/apps
	doins predatorsense/assets/org.predatorsense.PredatorSense.svg
}

pkg_postinst() {
	udev_reload
	xdg_pkg_postinst

	elog "Register and build the predator_sense DKMS kernel module:"
	elog "  dkms add -m predator-sense -v ${PV}"
	elog "  dkms build -m predator-sense -v ${PV}"
	elog "  dkms install -m predator-sense -v ${PV}"
	elog ""
	elog "Enable the hardware daemon:"
	elog "  systemd: systemctl enable --now predatorsensed.service"
	elog "  OpenRC : rc-update add predatorsensed default && rc-service predatorsensed start"

	optfeature "platform_profile power mode integration" sys-power/power-profiles-daemon
	optfeature "audio-reactive music-sync RGB lighting" media-video/pipewire
	optfeature "music-sync FFT spectrum analysis" dev-python/numpy
	optfeature "music-sync album cover palette extraction" dev-python/pillow
}

pkg_postrm() {
	udev_reload
	xdg_pkg_postrm
}

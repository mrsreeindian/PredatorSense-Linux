#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_NAME="predator-sense"
PKG_VERSION="1.0.1"
APP_ID="org.predatorsense.PredatorSense"
OS_RELEASE_PATH="${OS_RELEASE_PATH:-/etc/os-release}"

HOST_ONLY=0
DRY_RUN=0
CHECK_ONLY=0
SKIP_DKMS=0
SKIP_DEPS=0
KVER="$(uname -r)"
PREFIX="/usr"

DISTRO_ID="unknown"
DISTRO_FAMILY="unknown"
DISTRO_PRETTY="Linux"
INIT_SYSTEM="unknown"
INIT_OVERRIDE=""

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Install PredatorSense Linux kernel driver, udev rules, predatorsensed service,
Python package/CLI/hotkey launcher, and desktop integration.

Supported distributions:
  Debian, Ubuntu, Arch Linux (CachyOS/Manjaro/EndeavourOS), openSUSE, Gentoo, Fedora

Supported init systems:
  systemd, openrc, runit, s6, dinit, sysvinit

Options:
  --host-only   Install kernel driver, udev rules, modprobe/modules-load,
                predatorsensed service/D-Bus/polkit, and Python daemon package
                without desktop entry/icon
  --dry-run     Print planned commands and verify source files without modifying
                the system (does not require root)
  --check       Inspect and print host readiness, distro detection, paths, and
                hardware/driver status without modifying anything (no root needed)
  --no-dkms     Build and install kernel module directly via make instead of DKMS
  --skip-deps   Skip automatic installation of system/Python prerequisites
  --init NAME   Override init system detection (systemd|openrc|runit|s6|dinit|sysvinit)
  --kver VER    Target kernel version (default: $(uname -r))
  --prefix DIR  Prefix for desktop/D-Bus/polkit share files (default: /usr)
  -h, --help    Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --host-only)
            HOST_ONLY=1
            shift
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --check)
            CHECK_ONLY=1
            shift
            ;;
        --no-dkms)
            SKIP_DKMS=1
            shift
            ;;
        --skip-deps|--no-deps)
            SKIP_DEPS=1
            shift
            ;;
        --init)
            INIT_OVERRIDE="${2:-}"
            case "${INIT_OVERRIDE}" in
                systemd|openrc|runit|s6|dinit|sysvinit) ;;
                *)
                    echo "Error: --init must be one of: systemd, openrc, runit, s6, dinit, sysvinit" >&2
                    exit 2
                    ;;
            esac
            shift 2
            ;;
        --kver)
            KVER="${2:-}"
            if [[ -z "${KVER}" ]]; then
                echo "Error: --kver requires a kernel version argument." >&2
                exit 2
            fi
            shift 2
            ;;
        --prefix)
            PREFIX="${2:-}"
            if [[ -z "${PREFIX}" ]]; then
                echo "Error: --prefix requires a directory argument." >&2
                exit 2
            fi
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Error: Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

log() {
    printf '==> %s\n' "$*"
}

warn() {
    printf 'Warning: %s\n' "$*" >&2
}

run_cmd() {
    if [[ ${DRY_RUN} -eq 1 ]]; then
        printf '[dry-run]'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

detect_distro() {
    local id="" id_like="" pretty=""
    if [[ -r "${OS_RELEASE_PATH}" ]]; then
        # Parse safely without executing arbitrary shell code
        while IFS='=' read -r key val; do
            val="${val%\"}"
            val="${val#\"}"
            val="${val%\'}"
            val="${val#\'}"
            case "${key}" in
                ID) id="${val,,}" ;;
                ID_LIKE) id_like="${val,,}" ;;
                PRETTY_NAME) pretty="${val}" ;;
            esac
        done < "${OS_RELEASE_PATH}"
    fi

    DISTRO_ID="${id:-unknown}"
    DISTRO_PRETTY="${pretty:-${DISTRO_ID}}"

    case "${DISTRO_ID}" in
        ubuntu|pop|linuxmint|elementary|zorin|neon)
            DISTRO_FAMILY="ubuntu"
            ;;
        debian|raspbian|kali|parrot|mx)
            DISTRO_FAMILY="debian"
            ;;
        arch|cachyos|manjaro|endeavouros|garuda|artix)
            DISTRO_FAMILY="arch"
            ;;
        opensuse*|sles|suse)
            DISTRO_FAMILY="opensuse"
            ;;
        gentoo)
            DISTRO_FAMILY="gentoo"
            ;;
        fedora|nobara|bazzite|rhel|centos|rocky|almalinux)
            DISTRO_FAMILY="fedora"
            ;;
        *)
            if [[ " ${id_like} " == *" ubuntu "* ]]; then
                DISTRO_FAMILY="ubuntu"
            elif [[ " ${id_like} " == *" debian "* ]]; then
                DISTRO_FAMILY="debian"
            elif [[ " ${id_like} " == *" arch "* ]]; then
                DISTRO_FAMILY="arch"
            elif [[ " ${id_like} " == *" suse "* ]] || [[ " ${id_like} " == *" opensuse "* ]]; then
                DISTRO_FAMILY="opensuse"
            elif [[ " ${id_like} " == *" gentoo "* ]]; then
                DISTRO_FAMILY="gentoo"
            elif [[ " ${id_like} " == *" fedora "* ]] || [[ " ${id_like} " == *" rhel "* ]]; then
                DISTRO_FAMILY="fedora"
            else
                DISTRO_FAMILY="unknown"
            fi
            ;;
    esac
}

detect_init_system() {
    if [[ -n "${INIT_OVERRIDE}" ]]; then
        INIT_SYSTEM="${INIT_OVERRIDE}"
        return 0
    fi

    local pid1_comm=""
    pid1_comm="$(ps -p 1 -o comm= 2>/dev/null | tr -d '[:space:]' || true)"

    if [[ -d /run/systemd/system ]] || [[ "${pid1_comm}" == "systemd" ]]; then
        INIT_SYSTEM="systemd"
    elif [[ -d /run/openrc ]] || [[ "${pid1_comm}" == "openrc-init" ]]; then
        INIT_SYSTEM="openrc"
    elif [[ -d /run/runit ]] || [[ "${pid1_comm}" == "runit" ]] || [[ "${pid1_comm}" == "runit-init" ]]; then
        INIT_SYSTEM="runit"
    elif [[ -d /run/s6 ]] || [[ "${pid1_comm}" == "s6-svscan" ]]; then
        INIT_SYSTEM="s6"
    elif [[ -d /run/dinit ]] || [[ -S /run/dinitctl ]] || [[ "${pid1_comm}" == "dinit" ]]; then
        INIT_SYSTEM="dinit"
    elif [[ "${pid1_comm}" == "init" ]] && [[ -d /etc/init.d ]]; then
        if command -v rc-service >/dev/null 2>&1; then
            INIT_SYSTEM="openrc"
        else
            INIT_SYSTEM="sysvinit"
        fi
    elif command -v systemctl >/dev/null 2>&1; then
        INIT_SYSTEM="systemd"
    elif command -v rc-service >/dev/null 2>&1; then
        INIT_SYSTEM="openrc"
    elif command -v sv >/dev/null 2>&1; then
        INIT_SYSTEM="runit"
    elif command -v s6-rc >/dev/null 2>&1 || command -v s6-svc >/dev/null 2>&1; then
        INIT_SYSTEM="s6"
    elif command -v dinitctl >/dev/null 2>&1; then
        INIT_SYSTEM="dinit"
    elif [[ -d /etc/init.d ]]; then
        INIT_SYSTEM="sysvinit"
    else
        INIT_SYSTEM="unknown"
    fi
}

resolve_kernel_headers_dir() {
    local candidate
    for candidate in "/lib/modules/${KVER}/build" "/usr/lib/modules/${KVER}/build"; do
        if [[ -d "${candidate}" ]]; then
            printf '%s\n' "${candidate}"
            return 0
        fi
    done
    return 1
}

resolve_modules_install_dir() {
    if [[ -d "/lib/modules/${KVER}" ]] || [[ -d "/lib/modules" ]]; then
        printf '/lib/modules/%s/updates\n' "${KVER}"
    else
        printf '/usr/lib/modules/%s/updates\n' "${KVER}"
    fi
}

print_distro_install_cmd() {
    local family="$1"
    case "${family}" in
        debian)
            cat <<'EOF'
  Debian:
    sudo apt-get update && sudo apt-get install -y \
      build-essential dkms linux-headers-$(uname -r) \
      python3 python3-gi python3-dbus python3-pip python3-build python3-installer \
      python3-setuptools python3-wheel \
      polkitd dbus udev power-profiles-daemon hicolor-icon-theme desktop-file-utils
    # PySide6 (Debian 13+/Testing):
    sudo apt-get install -y python3-pyside6.qtwidgets python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtsvg
    # (On Debian 12 Bookworm, install.sh falls back to pip for PySide6 if python3-pyside6.* is unavailable)
EOF
            ;;
        ubuntu)
            cat <<'EOF'
  Ubuntu:
    sudo apt-get update && sudo apt-get install -y \
      build-essential dkms linux-headers-$(uname -r) \
      python3 python3-pyside6.qtwidgets python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtsvg \
      python3-gi python3-dbus python3-pip python3-build python3-installer \
      python3-setuptools python3-wheel \
      polkitd dbus udev power-profiles-daemon hicolor-icon-theme desktop-file-utils
EOF
            ;;
        arch)
            cat <<'EOF'
  Arch Linux / CachyOS / Manjaro / EndeavourOS:
    sudo pacman -S --needed \
      base-devel dkms linux-headers \
      pyside6 python python-gobject python-dbus python-build python-installer \
      python-setuptools python-wheel \
      polkit dbus systemd power-profiles-daemon hicolor-icon-theme desktop-file-utils
    # Note: Replace 'linux-headers' with your active kernel headers if needed (e.g. linux-cachyos-headers, linux-lts-headers).
EOF
            ;;
        opensuse)
            cat <<'EOF'
  openSUSE (Tumbleweed / Leap):
    sudo zypper install -y -t pattern devel_basis
    sudo zypper install -y \
      dkms kernel-devel kernel-default-devel \
      python3 python3-pyside6 python3-gobject python3-dbus-python python3-build \
      python3-installer python3-setuptools python3-wheel \
      polkit dbus-1 systemd udev power-profiles-daemon hicolor-icon-theme desktop-file-utils
EOF
            ;;
        gentoo)
            cat <<'EOF'
  Gentoo:
    sudo emerge --ask=n --noreplace \
      sys-kernel/dkms dev-python/pyside6 dev-python/pygobject dev-python/dbus-python \
      dev-python/build dev-python/installer dev-python/setuptools dev-python/wheel \
      sys-auth/polkit sys-apps/dbus virtual/udev \
      x11-themes/hicolor-icon-theme dev-util/desktop-file-utils \
      sys-power/power-profiles-daemon
    # Ensure kernel sources/headers are configured at /usr/src/linux (e.g. sys-kernel/gentoo-sources or gentoo-kernel).
EOF
            ;;
        fedora)
            cat <<'EOF'
  Fedora:
    sudo dnf install -y \
      gcc make binutils elfutils-libelf-devel dkms kernel-devel kernel-headers \
      python3 python3-pyside6 python3-gobject python3-dbus python3-build \
      python3-pip python3-setuptools python3-wheel \
      polkit dbus systemd-udev power-profiles-daemon hicolor-icon-theme desktop-file-utils
EOF
            ;;
        *)
            for f in debian ubuntu arch opensuse gentoo fedora; do
                print_distro_install_cmd "${f}"
            done
            ;;
    esac
}

apt_has_pkg() {
    local pkg="$1"
    if [[ ${DRY_RUN} -eq 1 ]] && ! command -v apt-cache >/dev/null 2>&1; then
        return 0
    fi
    apt-cache show "${pkg}" >/dev/null 2>&1
}

resolve_arch_headers_pkg() {
    local pkgbase_file="" pkgbase="" candidate=""
    for pkgbase_file in "/lib/modules/${KVER}/pkgbase" "/usr/lib/modules/${KVER}/pkgbase"; do
        if [[ -r "${pkgbase_file}" ]]; then
            pkgbase="$(tr -d '[:space:]' < "${pkgbase_file}")"
            break
        fi
    done

    if [[ -n "${pkgbase}" ]]; then
        candidate="${pkgbase}-headers"
        if [[ ${DRY_RUN} -eq 1 ]] || pacman -Si "${candidate}" >/dev/null 2>&1; then
            printf '%s\n' "${candidate}"
            return 0
        fi
    fi

    case "${KVER}" in
        *-cachyos*) candidate="linux-cachyos-headers" ;;
        *-lts*) candidate="linux-lts-headers" ;;
        *-zen*) candidate="linux-zen-headers" ;;
        *-hardened*) candidate="linux-hardened-headers" ;;
        *) candidate="linux-headers" ;;
    esac
    printf '%s\n' "${candidate}"
}

install_pip_pyside6_fallback() {
    if python3 -c "import PySide6" >/dev/null 2>&1; then
        return 0
    fi
    if ! python3 -m pip --help >/dev/null 2>&1; then
        warn "PySide6 is not available via apt and pip is missing; GUI may not launch until PySide6>=6.5 is installed."
        return 0
    fi
    log "Installing PySide6 via pip (system apt package unavailable on this release)..."
    local pip_flags=(install --upgrade "PySide6>=6.5")
    local stdlib_dir=""
    stdlib_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
    if [[ -f "${stdlib_dir}/EXTERNALLY-MANAGED" ]] && \
       python3 -m pip install --help 2>&1 | grep -q -- "--break-system-packages"; then
        pip_flags+=(--break-system-packages)
    fi
    run_cmd python3 -m pip "${pip_flags[@]}"
}

install_prerequisites() {
    if [[ ${SKIP_DEPS} -eq 1 ]]; then
        log "Skipping dependency installation (--skip-deps)."
        return 0
    fi

    log "Installing system & Python dependencies/prerequisites for ${DISTRO_PRETTY} (family=${DISTRO_FAMILY})..."
    local need_headers=0
    if ! resolve_kernel_headers_dir >/dev/null 2>&1; then
        need_headers=1
    fi

    case "${DISTRO_FAMILY}" in
        debian|ubuntu)
            local pkgs=(
                build-essential
                python3
                python3-gi
                python3-dbus
                python3-pip
                python3-build
                python3-installer
                python3-setuptools
                python3-wheel
                dbus
                udev
            )
            local opt_pkgs=()
            local need_pip_pyside6=0

            [[ ${SKIP_DKMS} -eq 0 ]] && pkgs+=(dkms)

            if apt_has_pkg polkitd; then
                pkgs+=(polkitd)
            elif apt_has_pkg policykit-1; then
                pkgs+=(policykit-1)
            else
                pkgs+=(polkitd)
            fi

            if [[ ${need_headers} -eq 1 ]]; then
                if apt_has_pkg "linux-headers-${KVER}"; then
                    pkgs+=("linux-headers-${KVER}")
                elif [[ "${DISTRO_FAMILY}" == "ubuntu" ]] && apt_has_pkg linux-headers-generic; then
                    pkgs+=(linux-headers-generic)
                elif apt_has_pkg linux-headers-amd64; then
                    pkgs+=(linux-headers-amd64)
                else
                    pkgs+=("linux-headers-${KVER}")
                fi
            fi

            apt_has_pkg power-profiles-daemon && opt_pkgs+=(power-profiles-daemon)

            if [[ ${HOST_ONLY} -eq 0 ]]; then
                pkgs+=(hicolor-icon-theme)
                apt_has_pkg desktop-file-utils && opt_pkgs+=(desktop-file-utils)
                if apt_has_pkg python3-pyside6.qtwidgets; then
                    pkgs+=(python3-pyside6.qtwidgets python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtsvg)
                elif apt_has_pkg python3-pyside6; then
                    pkgs+=(python3-pyside6)
                else
                    need_pip_pyside6=1
                fi
            fi

            if [[ ${DRY_RUN} -eq 0 ]] && ! command -v apt-get >/dev/null 2>&1; then
                warn "'apt-get' not found; skipping automatic package installation."
                return 0
            fi
            run_cmd env DEBIAN_FRONTEND=noninteractive apt-get update
            run_cmd env DEBIAN_FRONTEND=noninteractive apt-get install -y "${pkgs[@]}" ${opt_pkgs[@]+"${opt_pkgs[@]}"}
            if [[ ${HOST_ONLY} -eq 0 && ${need_pip_pyside6} -eq 1 && ${DRY_RUN} -eq 0 ]]; then
                install_pip_pyside6_fallback
            elif [[ ${HOST_ONLY} -eq 0 && ${need_pip_pyside6} -eq 1 && ${DRY_RUN} -eq 1 ]]; then
                run_cmd python3 -m pip install --upgrade "PySide6>=6.5"
            fi
            ;;

        arch)
            local pkgs=(
                base-devel
                python
                python-gobject
                python-dbus
                python-build
                python-installer
                python-setuptools
                python-wheel
                polkit
                dbus
                power-profiles-daemon
            )
            [[ "${INIT_SYSTEM}" == "systemd" ]] && pkgs+=(systemd)
            [[ ${SKIP_DKMS} -eq 0 ]] && pkgs+=(dkms)
            if [[ ${need_headers} -eq 1 ]]; then
                pkgs+=("$(resolve_arch_headers_pkg)")
            fi
            if [[ ${HOST_ONLY} -eq 0 ]]; then
                pkgs+=(
                    pyside6
                    hicolor-icon-theme
                    desktop-file-utils
                )
            fi
            if [[ ${DRY_RUN} -eq 0 ]] && ! command -v pacman >/dev/null 2>&1; then
                warn "'pacman' not found; skipping automatic package installation."
                return 0
            fi
            run_cmd pacman -S --needed --noconfirm "${pkgs[@]}"
            ;;

        fedora)
            local pkgs=(
                gcc
                make
                binutils
                elfutils-libelf-devel
                polkit
                dbus
                systemd-udev
                python3
                python3-gobject
                python3-dbus
                python3-build
                python3-pip
                python3-setuptools
                python3-wheel
            )
            local opt_pkgs=(power-profiles-daemon python3-installer)
            [[ ${SKIP_DKMS} -eq 0 ]] && pkgs+=(dkms)
            if [[ ${need_headers} -eq 1 ]]; then
                pkgs+=(kernel-devel kernel-headers)
            fi
            if [[ ${HOST_ONLY} -eq 0 ]]; then
                pkgs+=(
                    python3-pyside6
                    hicolor-icon-theme
                    desktop-file-utils
                )
            fi
            if [[ ${DRY_RUN} -eq 0 ]] && ! command -v dnf >/dev/null 2>&1; then
                warn "'dnf' not found (e.g. immutable/ostree system); skipping automatic package installation."
                return 0
            fi
            run_cmd dnf install -y "${pkgs[@]}"
            if [[ ${#opt_pkgs[@]} -gt 0 ]]; then
                if [[ ${DRY_RUN} -eq 1 ]]; then
                    run_cmd dnf install -y "${opt_pkgs[@]}"
                else
                    for opt in "${opt_pkgs[@]}"; do
                        dnf install -y "${opt}" || warn "Optional package '${opt}' unavailable; skipping."
                    done
                fi
            fi
            ;;

        opensuse)
            local pkgs=(
                polkit
                dbus-1
                systemd
                udev
                python3
                python3-gobject
                python3-dbus-python
                python3-build
                python3-installer
                python3-setuptools
                python3-wheel
            )
            local opt_pkgs=(power-profiles-daemon)
            [[ ${SKIP_DKMS} -eq 0 ]] && pkgs+=(dkms)
            if [[ ${need_headers} -eq 1 ]]; then
                pkgs+=(kernel-devel kernel-default-devel)
            fi
            if [[ ${HOST_ONLY} -eq 0 ]]; then
                pkgs+=(
                    python3-pyside6
                    hicolor-icon-theme
                    desktop-file-utils
                )
            fi
            if [[ ${DRY_RUN} -eq 0 ]] && ! command -v zypper >/dev/null 2>&1; then
                warn "'zypper' not found; skipping automatic package installation."
                return 0
            fi
            if [[ ${DRY_RUN} -eq 1 ]]; then
                run_cmd zypper --non-interactive install -y -t pattern devel_basis
                run_cmd zypper --non-interactive install -y "${pkgs[@]}"
                if [[ ${#opt_pkgs[@]} -gt 0 ]]; then
                    run_cmd zypper --non-interactive install -y "${opt_pkgs[@]}"
                fi
            else
                zypper --non-interactive install -y -t pattern devel_basis || zypper --non-interactive install -y gcc make
                zypper --non-interactive install -y "${pkgs[@]}"
                for opt in "${opt_pkgs[@]}"; do
                    zypper --non-interactive install -y "${opt}" || warn "Optional package '${opt}' unavailable; skipping."
                done
            fi
            ;;

        gentoo)
            local pkgs=(
                dev-python/pygobject
                dev-python/dbus-python
                dev-python/build
                dev-python/installer
                dev-python/setuptools
                dev-python/wheel
                sys-auth/polkit
                sys-apps/dbus
                virtual/udev
            )
            local opt_pkgs=(sys-power/power-profiles-daemon)
            [[ ${SKIP_DKMS} -eq 0 ]] && pkgs+=(sys-kernel/dkms)
            if [[ ${HOST_ONLY} -eq 0 ]]; then
                pkgs+=(
                    dev-python/pyside6
                    x11-themes/hicolor-icon-theme
                    dev-util/desktop-file-utils
                )
            fi
            if [[ ${DRY_RUN} -eq 0 ]] && ! command -v emerge >/dev/null 2>&1; then
                warn "'emerge' not found; skipping automatic package installation."
                return 0
            fi
            run_cmd emerge --ask=n --noreplace "${pkgs[@]}"
            if [[ ${#opt_pkgs[@]} -gt 0 ]]; then
                if [[ ${DRY_RUN} -eq 1 ]]; then
                    run_cmd emerge --ask=n --noreplace "${opt_pkgs[@]}"
                else
                    emerge --ask=n --noreplace "${opt_pkgs[@]}" || warn "One or more optional Gentoo packages could not be emerged; continuing."
                fi
            fi
            ;;

        *)
            warn "Unsupported distribution '${DISTRO_PRETTY}' (${DISTRO_ID}) for automatic package installation."
            print_distro_install_cmd unknown >&2
            ;;
    esac
}

install_init_service() {
    local daemon_bin="$1"
    case "${INIT_SYSTEM}" in
        systemd)
            run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/systemd/predatorsensed.service" /etc/systemd/system/predatorsensed.service
            if [[ ${DRY_RUN} -eq 0 && "${daemon_bin}" != "/usr/bin/predatorsensed" ]]; then
                sed -i "s|/usr/bin/predatorsensed|${daemon_bin}|g" /etc/systemd/system/predatorsensed.service
            fi
            if command -v systemctl >/dev/null 2>&1; then
                run_cmd systemctl daemon-reload
                run_cmd systemctl reload dbus.service || run_cmd systemctl reload dbus-broker.service || true
                run_cmd systemctl enable predatorsensed.service
                run_cmd systemctl restart predatorsensed.service
                if [[ ${DRY_RUN} -eq 1 ]] || systemctl is-active --quiet power-profiles-daemon.service; then
                    log "Reloading power-profiles-daemon so it detects predator_sense platform_profile..."
                    run_cmd systemctl try-restart power-profiles-daemon.service || true
                fi
            fi
            ;;
        openrc)
            log "Installing OpenRC init script (/etc/init.d/predatorsensed)..."
            run_cmd install -Dm755 "${SCRIPT_DIR}/daemon/openrc/predatorsensed" /etc/init.d/predatorsensed
            if [[ ${DRY_RUN} -eq 0 && "${daemon_bin}" != "/usr/bin/predatorsensed" ]]; then
                sed -i "s|/usr/bin/predatorsensed|${daemon_bin}|g" /etc/init.d/predatorsensed
            fi
            if command -v rc-update >/dev/null 2>&1; then
                run_cmd rc-update add predatorsensed default || true
            fi
            if command -v rc-service >/dev/null 2>&1; then
                run_cmd rc-service dbus reload || true
                run_cmd rc-service predatorsensed restart || true
            fi
            ;;
        runit)
            log "Installing runit service (/etc/sv/predatorsensed/run)..."
            local runit_sv_dir="/etc/sv/predatorsensed"
            local runit_active_dir="/var/service"
            [[ -d /etc/runit/sv ]] && runit_sv_dir="/etc/runit/sv/predatorsensed"
            [[ -d /run/runit/service ]] && runit_active_dir="/run/runit/service"
            run_cmd install -Dm755 "${SCRIPT_DIR}/daemon/runit/predatorsensed/run" "${runit_sv_dir}/run"
            if [[ ${DRY_RUN} -eq 0 && "${daemon_bin}" != "/usr/bin/predatorsensed" ]]; then
                sed -i "s|/usr/bin/predatorsensed|${daemon_bin}|g" "${runit_sv_dir}/run"
            fi
            if [[ -d "${runit_active_dir}" ]]; then
                run_cmd ln -sfn "${runit_sv_dir}" "${runit_active_dir}/predatorsensed"
                if command -v sv >/dev/null 2>&1; then
                    run_cmd sv restart predatorsensed || run_cmd sv start predatorsensed || true
                fi
            fi
            ;;
        s6)
            log "Installing s6 service (/etc/s6/sv/predatorsensed)..."
            local s6_dir="/etc/s6/sv/predatorsensed"
            [[ -d /etc/s6/adminsv ]] && s6_dir="/etc/s6/adminsv/predatorsensed"
            run_cmd install -Dm755 "${SCRIPT_DIR}/daemon/s6/predatorsensed/run" "${s6_dir}/run"
            run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/s6/predatorsensed/type" "${s6_dir}/type"
            if [[ ${DRY_RUN} -eq 0 && "${daemon_bin}" != "/usr/bin/predatorsensed" ]]; then
                sed -i "s|/usr/bin/predatorsensed|${daemon_bin}|g" "${s6_dir}/run"
            fi
            if command -v s6-rc >/dev/null 2>&1; then
                run_cmd s6-rc -u change predatorsensed || true
            fi
            ;;
        dinit)
            log "Installing dinit service (/etc/dinit.d/predatorsensed)..."
            run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/dinit/predatorsensed" /etc/dinit.d/predatorsensed
            if [[ ${DRY_RUN} -eq 0 && "${daemon_bin}" != "/usr/bin/predatorsensed" ]]; then
                sed -i "s|/usr/bin/predatorsensed|${daemon_bin}|g" /etc/dinit.d/predatorsensed
            fi
            if command -v dinitctl >/dev/null 2>&1; then
                run_cmd dinitctl enable predatorsensed || true
                run_cmd dinitctl restart predatorsensed || run_cmd dinitctl start predatorsensed || true
            fi
            ;;
        sysvinit)
            log "Installing sysvinit LSB script (/etc/init.d/predatorsensed)..."
            run_cmd install -Dm755 "${SCRIPT_DIR}/daemon/sysvinit/predatorsensed" /etc/init.d/predatorsensed
            if [[ ${DRY_RUN} -eq 0 && "${daemon_bin}" != "/usr/bin/predatorsensed" ]]; then
                sed -i "s|/usr/bin/predatorsensed|${daemon_bin}|g" /etc/init.d/predatorsensed
            fi
            if command -v update-rc.d >/dev/null 2>&1; then
                run_cmd update-rc.d predatorsensed defaults || true
            elif command -v chkconfig >/dev/null 2>&1; then
                run_cmd chkconfig --add predatorsensed || true
            fi
            if command -v service >/dev/null 2>&1; then
                run_cmd service predatorsensed restart || true
            else
                run_cmd /etc/init.d/predatorsensed restart || true
            fi
            ;;
        *)
            warn "Unknown init system '${INIT_SYSTEM}'; skipping service enablement. See daemon/ for service files."
            ;;
    esac
}

check_host_readiness() {
    detect_distro
    detect_init_system

    local missing_deps=0
    local kheaders_dir=""

    log "PredatorSense Linux Host Readiness Check"
    echo "Distro         : ${DISTRO_PRETTY} (id=${DISTRO_ID}, family=${DISTRO_FAMILY})"
    echo "Init system    : ${INIT_SYSTEM}"
    echo "Kernel release : $(uname -r)"
    if kheaders_dir="$(resolve_kernel_headers_dir)"; then
        echo "Kernel headers : FOUND (${kheaders_dir})"
    else
        echo "Kernel headers : MISSING (checked /lib/modules/${KVER}/build and /usr/lib/modules/${KVER}/build)"
        missing_deps=1
    fi

    if [[ -r /sys/class/dmi/id/product_name ]]; then
        local vendor product board
        vendor="$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null || echo 'unknown')"
        product="$(cat /sys/class/dmi/id/product_name 2>/dev/null || echo 'unknown')"
        board="$(cat /sys/class/dmi/id/board_name 2>/dev/null || echo 'unknown')"
        echo "Hardware DMI   : ${vendor} | ${product} | ${board}"
    else
        echo "Hardware DMI   : unreadable (/sys/class/dmi/id/product_name)"
    fi

    echo "Tools:"
    for cmd in dkms make gcc clang python3 systemctl rc-service udevadm pkexec dbus-daemon powerprofilesctl update-desktop-database gtk-update-icon-cache predatorsense-hotkey; do
        if command -v "${cmd}" >/dev/null 2>&1; then
            echo "  [OK] ${cmd} ($(command -v "${cmd}"))"
        else
            echo "  [--] ${cmd} (not found)"
            case "${cmd}" in
                make|python3|udevadm)
                    missing_deps=1
                    ;;
                gcc)
                    command -v clang >/dev/null 2>&1 || missing_deps=1
                    ;;
            esac
        fi
    done

    echo "Python runtime:"
    local py_status=0
    python3 -c '
import importlib.util, sys, sysconfig
print(f"  Python {sys.version.split()[0]}")
purelib = sysconfig.get_path("purelib")
scripts = sysconfig.get_path("scripts")
print(f"  purelib: {purelib}")
print(f"  scripts: {scripts}")
required = ("PySide6", "gi")
optional = ("build", "pip", "installer", "setuptools", "wheel", "dbus")
missing_req = False
for mod in required + optional:
    ok = importlib.util.find_spec(mod) is not None
    status = "OK" if ok else "--"
    tag = "required" if mod in required else "optional"
    print(f"  [{status}] {mod} ({tag})")
    if mod in required and not ok:
        missing_req = True
has_builder = any(importlib.util.find_spec(m) is not None for m in ("build", "pip"))
has_installer = any(importlib.util.find_spec(m) is not None for m in ("installer", "pip"))
if not (has_builder and has_installer):
    missing_req = True
sys.exit(1 if missing_req else 0)
' || py_status=$?
    if [[ ${py_status} -ne 0 ]]; then
        missing_deps=1
    fi

    echo "System integration paths:"
    for p in \
        "/etc/udev/rules.d" \
        "${PREFIX}/share/dbus-1/system.d" \
        "${PREFIX}/share/polkit-1/actions" \
        "/etc/modprobe.d" \
        "/etc/modules-load.d"; do
        if [[ -d "${p}" ]]; then
            echo "  [OK] ${p}"
        else
            echo "  [--] ${p} (will be created on install)"
        fi
    done

    echo "Kernel modules:"
    for mod in predator_sense facer acer_wmi; do
        if grep -qw "^${mod}" /proc/modules 2>/dev/null; then
            echo "  [LOADED] ${mod}"
        else
            echo "  [unloaded] ${mod}"
        fi
    done

    if [[ "${INIT_SYSTEM}" == "systemd" ]] && command -v systemctl >/dev/null 2>&1; then
        echo "Systemd services:"
        for svc in predatorsensed.service power-profiles-daemon.service; do
            local state
            state="$(systemctl is-active "${svc}" 2>/dev/null || true)"
            echo "  ${svc}: ${state:-inactive}"
        done
        if [[ ${EUID} -ne 0 ]] || [[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]]; then
            local user_state
            user_state="$(systemctl --user is-active predatorsense-hotkey.service 2>/dev/null || true)"
            echo "  predatorsense-hotkey.service (user): ${user_state:-inactive}"
        fi
    elif [[ "${INIT_SYSTEM}" == "openrc" ]] && command -v rc-service >/dev/null 2>&1; then
        echo "OpenRC services:"
        for svc in predatorsensed dbus power-profiles-daemon; do
            if [[ -x "/etc/init.d/${svc}" ]]; then
                local state
                state="$(rc-service "${svc}" status 2>/dev/null | head -n 1 || echo 'stopped')"
                echo "  ${svc}: ${state}"
            else
                echo "  ${svc}: not installed"
            fi
        done
    fi

    echo "Hardware sysfs:"
    if compgen -G "/sys/bus/wmi/devices/7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56*" >/dev/null; then
        echo "  [OK] AcerGamingFunction WMI device present"
    else
        echo "  [--] AcerGamingFunction WMI device not found"
    fi
    if compgen -G "/sys/class/hwmon/hwmon*" >/dev/null; then
        local hname
        for h in /sys/class/hwmon/hwmon*; do
            hname="$(cat "${h}/name" 2>/dev/null || true)"
            if [[ "${hname}" == "predator_sense" ]]; then
                echo "  [OK] hwmon predator_sense at ${h}"
            fi
        done
    fi

    if [[ ${missing_deps} -ne 0 ]]; then
        echo ""
        log "Missing dependencies detected. Install command for ${DISTRO_FAMILY}:"
        print_distro_install_cmd "${DISTRO_FAMILY}"
    fi
}

detect_distro
detect_init_system

if [[ ${CHECK_ONLY} -eq 1 ]]; then
    check_host_readiness
    exit 0
fi

if [[ ${DRY_RUN} -eq 0 && ${EUID} -ne 0 ]]; then
    echo "Error: Installation requires root privileges. Re-run with sudo, or pass --dry-run / --check." >&2
    exit 1
fi

require_file() {
    local rel="$1"
    if [[ ! -f "${SCRIPT_DIR}/${rel}" ]]; then
        echo "Error: Required source file missing: ${SCRIPT_DIR}/${rel}" >&2
        exit 1
    fi
}

log "Detected distribution: ${DISTRO_PRETTY} (family=${DISTRO_FAMILY}, init=${INIT_SYSTEM})"
log "Verifying source artifacts in ${SCRIPT_DIR}..."
require_file "dkms.conf"
require_file "LICENSE"
require_file "README.md"
require_file "kernel/LICENSE"
require_file "kernel/predator_sense.c"
require_file "kernel/Makefile"
require_file "kernel/predator-sense.modprobe.conf"
require_file "kernel/predator-sense.modules-load.conf"
require_file "udev/99-predator-sense.rules"
require_file "daemon/systemd/predatorsensed.service"
require_file "daemon/openrc/predatorsensed"
require_file "daemon/runit/predatorsensed/run"
require_file "daemon/s6/predatorsensed/run"
require_file "daemon/s6/predatorsensed/type"
require_file "daemon/dinit/predatorsensed"
require_file "daemon/sysvinit/predatorsensed"
require_file "daemon/dbus/org.predatorsense.Daemon.conf"
require_file "daemon/dbus/org.predatorsense.Daemon.service"
require_file "daemon/polkit/org.predatorsense.policy"
require_file "pyproject.toml"
require_file "predatorsense/__init__.py"
require_file "predatorsense/cli.py"
require_file "predatorsense/client.py"
require_file "predatorsense/daemon.py"
require_file "predatorsense/gui.py"
require_file "predatorsense/hotkey.py"
require_file "predatorsense/models.py"
require_file "predatorsense/protocol.py"
require_file "predatorsense/usb_hid.py"
if [[ ${HOST_ONLY} -eq 0 ]]; then
    require_file "packaging/desktop/${APP_ID}.desktop"
    require_file "packaging/desktop/${APP_ID}.autostart.desktop"
    require_file "packaging/desktop/${APP_ID}.metainfo.xml"
    require_file "predatorsense/assets/${APP_ID}.svg"
    for svg in checkbox-check.svg nav-diagnostics.svg nav-lighting.svg nav-overview.svg nav-performance.svg nav-settings.svg status-battery.svg status-cpu.svg status-fan.svg status-gpu.svg; do
        require_file "predatorsense/assets/${svg}"
    done
fi

install_prerequisites

if ! KHEADERS_DIR="$(resolve_kernel_headers_dir)"; then
    if [[ ${DRY_RUN} -eq 1 ]]; then
        warn "Kernel headers not found for ${KVER} (checked /lib/modules/${KVER}/build and /usr/lib/modules/${KVER}/build)."
    else
        echo "Error: Kernel headers missing for ${KVER}." >&2
        print_distro_install_cmd "${DISTRO_FAMILY}" >&2
        exit 1
    fi
fi

# 1. Kernel module (DKMS preferred, direct make fallback)
if [[ ${SKIP_DKMS} -eq 0 ]] && command -v dkms >/dev/null 2>&1; then
    DKMS_SRC="/usr/src/${PKG_NAME}-${PKG_VERSION}"
    log "Installing kernel driver via DKMS (${PKG_NAME}/${PKG_VERSION})..."
    run_cmd install -dm755 "${DKMS_SRC}/kernel"
    run_cmd install -Dm644 "${SCRIPT_DIR}/dkms.conf" "${DKMS_SRC}/dkms.conf"
    run_cmd install -Dm644 "${SCRIPT_DIR}/kernel/Makefile" "${DKMS_SRC}/kernel/Makefile"
    run_cmd install -Dm644 "${SCRIPT_DIR}/kernel/predator_sense.c" "${DKMS_SRC}/kernel/predator_sense.c"

    if [[ ${DRY_RUN} -eq 1 ]]; then
        run_cmd dkms remove -m "${PKG_NAME}" -v "${PKG_VERSION}" --all
        run_cmd dkms add -m "${PKG_NAME}" -v "${PKG_VERSION}"
        run_cmd dkms build -m "${PKG_NAME}" -v "${PKG_VERSION}" -k "${KVER}"
        run_cmd dkms install -m "${PKG_NAME}" -v "${PKG_VERSION}" -k "${KVER}" --force
    else
        if dkms status -m "${PKG_NAME}" -v "${PKG_VERSION}" 2>/dev/null | grep -q "${PKG_NAME}"; then
            dkms remove -m "${PKG_NAME}" -v "${PKG_VERSION}" --all || true
        fi
        dkms add -m "${PKG_NAME}" -v "${PKG_VERSION}"
        dkms build -m "${PKG_NAME}" -v "${PKG_VERSION}" -k "${KVER}"
        dkms install -m "${PKG_NAME}" -v "${PKG_VERSION}" -k "${KVER}" --force
    fi
else
    MOD_DEST_DIR="$(resolve_modules_install_dir)"
    log "DKMS unavailable or skipped; building and installing kernel module directly for ${KVER}..."
    run_cmd make -C "${SCRIPT_DIR}/kernel" KVER="${KVER}"
    run_cmd install -Dm644 "${SCRIPT_DIR}/kernel/predator_sense.ko" "${MOD_DEST_DIR}/predator_sense.ko"
    run_cmd depmod -a "${KVER}"
fi

# 2. Udev rules (installed before loading module so new devices get rules immediately)
log "Installing udev rules..."
run_cmd install -Dm644 "${SCRIPT_DIR}/udev/99-predator-sense.rules" /etc/udev/rules.d/99-predator-sense.rules
if command -v udevadm >/dev/null 2>&1; then
    run_cmd udevadm control --reload-rules
fi

# 3. modprobe.d (safe blacklist facer) & modules-load.d
log "Installing modprobe.d (blacklist facer) and modules-load.d configuration..."
run_cmd install -Dm644 "${SCRIPT_DIR}/kernel/predator-sense.modprobe.conf" /etc/modprobe.d/predator-sense.conf
run_cmd install -Dm644 "${SCRIPT_DIR}/kernel/predator-sense.modules-load.conf" /etc/modules-load.d/predator-sense.conf

if [[ ${DRY_RUN} -eq 1 ]]; then
    echo "[dry-run] if lsmod | grep -qw facer; then rmmod facer; fi"
    echo "[dry-run] modprobe -r predator_sense || true; modprobe predator_sense"
else
    if grep -qw "^facer" /proc/modules 2>/dev/null; then
        log "Unloading conflicting 'facer' module..."
        rmmod facer || warn "Could not unload facer immediately; reboot may be required."
    fi
    modprobe -r predator_sense 2>/dev/null || true
    modprobe predator_sense || warn "modprobe predator_sense failed; check dmesg and kernel headers."
fi

if command -v udevadm >/dev/null 2>&1; then
    run_cmd udevadm trigger --action=add --subsystem-match=wmi --subsystem-match=hwmon --subsystem-match=leds --subsystem-match=hidraw
    run_cmd udevadm settle || true
fi

# 4. Python package (PEP 517 wheel build + install across site-packages and Debian/Ubuntu dist-packages)
install_python_pkg() {
    log "Installing Python package (predatorsense, predatorsense-gui, predatorsense-hotkey, predatorsensed)..."
    if [[ ${DRY_RUN} -eq 1 ]]; then
        echo "[dry-run] Build PEP517 wheel from ${SCRIPT_DIR} and install into active Python site-packages/dist-packages"
        return 0
    fi

    local tmp_work_dir tmp_src_dir tmp_wheel_dir
    tmp_work_dir="$(mktemp -d)"
    tmp_src_dir="${tmp_work_dir}/src"
    tmp_wheel_dir="${tmp_work_dir}/wheels"
    trap 'rm -rf "${tmp_work_dir}"' RETURN

    mkdir -p "${tmp_src_dir}" "${tmp_wheel_dir}"
    cp "${SCRIPT_DIR}/pyproject.toml" "${SCRIPT_DIR}/README.md" "${SCRIPT_DIR}/LICENSE" "${tmp_src_dir}/"
    cp -a "${SCRIPT_DIR}/predatorsense" "${tmp_src_dir}/"
    find "${tmp_src_dir}" -name '__pycache__' -type d -exec rm -rf {} +

    if python3 -m build --help >/dev/null 2>&1; then
        python3 -m build --wheel --no-isolation --outdir "${tmp_wheel_dir}" "${tmp_src_dir}"
    elif python3 -m pip --help >/dev/null 2>&1; then
        python3 -m pip wheel --no-build-isolation --no-deps --wheel-dir "${tmp_wheel_dir}" "${tmp_src_dir}"
    else
        echo "Error: Neither 'python3 -m build' nor 'python3 -m pip' is available." >&2
        print_distro_install_cmd "${DISTRO_FAMILY}" >&2
        exit 1
    fi

    local wheel_file
    wheel_file="$(find "${tmp_wheel_dir}" -maxdepth 1 -name '*.whl' | head -n 1)"
    if [[ -z "${wheel_file}" ]]; then
        echo "Error: Failed to build wheel package." >&2
        exit 1
    fi

    local scripts_dir purelib_dir platlib_dir
    scripts_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("scripts"))')"
    purelib_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("purelib"))')"
    platlib_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("platlib"))')"

    # Clean previous entrypoints and package files so `python3 -m installer`
    # upgrades cleanly without FileExistsError and leaves no stale modules.
    local bin_name lib_dir
    for bin_name in predatorsense predatorsense-cli predatorsense-gui predatorsense-hotkey predatorsensed; do
        rm -f "${scripts_dir}/${bin_name}" "/usr/bin/${bin_name}" "/usr/local/bin/${bin_name}"
    done
    for lib_dir in "${purelib_dir}" "${platlib_dir}"; do
        [[ -n "${lib_dir}" && -d "${lib_dir}" ]] || continue
        rm -rf "${lib_dir}/predatorsense" "${lib_dir}"/predatorsense_linux-*.dist-info "${lib_dir}"/predatorsense_linux-*.egg-info
    done

    if python3 -m installer --help >/dev/null 2>&1; then
        local installer_flags=(--destdir=/)
        if python3 -m installer --help 2>&1 | grep -q -- "--overwrite-existing"; then
            installer_flags+=(--overwrite-existing)
        fi
        python3 -m installer "${installer_flags[@]}" "${wheel_file}"
    elif python3 -m pip --help >/dev/null 2>&1; then
        local pip_flags=(--no-index --no-deps --no-build-isolation --force-reinstall)
        local stdlib_dir
        stdlib_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
        if [[ -f "${stdlib_dir}/EXTERNALLY-MANAGED" ]] && \
           python3 -m pip install --help 2>&1 | grep -q -- "--break-system-packages"; then
            pip_flags+=(--break-system-packages)
        fi
        python3 -m pip install "${pip_flags[@]}" "${wheel_file}"
    else
        echo "Error: Neither 'python3 -m installer' nor 'python3 -m pip' is available." >&2
        print_distro_install_cmd "${DISTRO_FAMILY}" >&2
        exit 1
    fi
}

install_python_pkg

# 5. Daemon service (systemd / OpenRC / runit / s6 / dinit / sysvinit), D-Bus, and PolicyKit
log "Installing predatorsensed service (${INIT_SYSTEM}), D-Bus policy, and PolicyKit action..."
run_cmd rm -f /etc/dbus-1/system.d/org.predatorsense.Daemon.conf
run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/dbus/org.predatorsense.Daemon.conf" "${PREFIX}/share/dbus-1/system.d/org.predatorsense.Daemon.conf"
run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/dbus/org.predatorsense.Daemon.service" "${PREFIX}/share/dbus-1/system-services/org.predatorsense.Daemon.service"
run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/polkit/org.predatorsense.policy" "${PREFIX}/share/polkit-1/actions/org.predatorsense.policy"

DAEMON_BIN="/usr/bin/predatorsensed"
if [[ ${DRY_RUN} -eq 0 ]]; then
    scripts_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("scripts"))')"
    if [[ -x "${scripts_dir}/predatorsensed" ]]; then
        DAEMON_BIN="${scripts_dir}/predatorsensed"
    elif command -v predatorsensed >/dev/null 2>&1; then
        DAEMON_BIN="$(command -v predatorsensed)"
    fi
    if [[ "${DAEMON_BIN}" != "/usr/bin/predatorsensed" ]]; then
        sed -i "s|/usr/bin/predatorsensed|${DAEMON_BIN}|g" "${PREFIX}/share/dbus-1/system-services/org.predatorsense.Daemon.service"
    fi
fi

install_init_service "${DAEMON_BIN}"

# 6. Desktop entry, AppStream metainfo, and SVG icon (skipped in --host-only)
if [[ ${HOST_ONLY} -eq 0 ]]; then
    log "Installing desktop entry, autostart entry, AppStream metainfo, and SVG icon..."
    run_cmd install -Dm644 "${SCRIPT_DIR}/packaging/desktop/${APP_ID}.desktop" \
        "${PREFIX}/share/applications/${APP_ID}.desktop"
    run_cmd install -Dm644 "${SCRIPT_DIR}/packaging/desktop/${APP_ID}.autostart.desktop" \
        "/etc/xdg/autostart/${APP_ID}.desktop"
    run_cmd install -Dm644 "${SCRIPT_DIR}/packaging/desktop/${APP_ID}.metainfo.xml" \
        "${PREFIX}/share/metainfo/${APP_ID}.metainfo.xml"
    run_cmd install -Dm644 "${SCRIPT_DIR}/predatorsense/assets/${APP_ID}.svg" \
        "${PREFIX}/share/icons/hicolor/scalable/apps/${APP_ID}.svg"
    if command -v update-desktop-database >/dev/null 2>&1; then
        run_cmd update-desktop-database -q "${PREFIX}/share/applications" || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        run_cmd gtk-update-icon-cache -q -t -f "${PREFIX}/share/icons/hicolor" || true
    fi

    if [[ ${DRY_RUN} -eq 0 ]]; then
        hotkey_bin="${scripts_dir}/predatorsense-hotkey"
        if [[ -x "${hotkey_bin}" ]] || command -v predatorsense-hotkey >/dev/null 2>&1; then
            log "Predator key launcher installed (enable in GUI Settings or run: predatorsense-hotkey)."
        fi
    fi
else
    log "Host-only mode: skipped desktop entry, metainfo, and icon."
fi

log "Installation complete."

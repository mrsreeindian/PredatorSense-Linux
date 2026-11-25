#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_NAME="predator-sense"
PKG_VERSION="1.0.0"
APP_ID="org.predatorsense.PredatorSense"

HOST_ONLY=0
DRY_RUN=0
CHECK_ONLY=0
SKIP_DKMS=0
KVER="$(uname -r)"
PREFIX="/usr"

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Install PredatorSense Linux kernel driver, udev rules, predatorsensed service,
Python package/CLI, and desktop integration.

Options:
  --host-only   Install kernel driver, udev rules, modprobe/modules-load,
                predatorsensed service/D-Bus/polkit, and Python daemon package
                without desktop entry/icon (recommended companion for Flatpak)
  --dry-run     Print planned commands and verify source files without modifying
                the system (does not require root)
  --check       Inspect and print host readiness and hardware/driver status
                without modifying anything (does not require root)
  --no-dkms     Build and install kernel module directly via make instead of DKMS
  --kver VER    Target kernel version (default: $(uname -r))
  --prefix DIR  Prefix for desktop/D-Bus share files (default: /usr)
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

check_host_readiness() {
    log "PredatorSense Linux Host Readiness Check"
    echo "Kernel release : $(uname -r)"
    if [[ -d "/lib/modules/${KVER}/build" ]]; then
        echo "Kernel headers : FOUND (/lib/modules/${KVER}/build)"
    else
        echo "Kernel headers : MISSING (/lib/modules/${KVER}/build)"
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
    for cmd in dkms make gcc clang python3 systemctl udevadm powerprofilesctl flatpak; do
        if command -v "${cmd}" >/dev/null 2>&1; then
            echo "  [OK] ${cmd} ($(command -v "${cmd}"))"
        else
            echo "  [--] ${cmd} (not found)"
        fi
    done

    echo "Python runtime:"
    python3 -c '
import importlib.util, sys
print(f"  Python {sys.version.split()[0]}")
for mod in ("PySide6", "gi", "dbus"):
    ok = importlib.util.find_spec(mod) is not None
    status = "OK" if ok else "--"
    print(f"  [{status}] {mod}")
'

    echo "Kernel modules:"
    for mod in predator_sense facer acer_wmi; do
        if grep -qw "^${mod}" /proc/modules 2>/dev/null; then
            echo "  [LOADED] ${mod}"
        else
            echo "  [unloaded] ${mod}"
        fi
    done

    echo "Systemd services:"
    for svc in predatorsensed.service power-profiles-daemon.service; do
        if command -v systemctl >/dev/null 2>&1; then
            local state
            state="$(systemctl is-active "${svc}" 2>/dev/null || true)"
            echo "  ${svc}: ${state:-inactive}"
        fi
    done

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
}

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

log "Verifying source artifacts in ${SCRIPT_DIR}..."
require_file "dkms.conf"
require_file "kernel/predator_sense.c"
require_file "kernel/Makefile"
require_file "kernel/predator-sense.modprobe.conf"
require_file "kernel/predator-sense.modules-load.conf"
require_file "udev/99-predator-sense.rules"
require_file "daemon/systemd/predatorsensed.service"
require_file "daemon/dbus/org.predatorsense.Daemon.conf"
require_file "daemon/dbus/org.predatorsense.Daemon.service"
require_file "daemon/polkit/org.predatorsense.policy"
require_file "pyproject.toml"
if [[ ${HOST_ONLY} -eq 0 ]]; then
    require_file "packaging/desktop/${APP_ID}.desktop"
    require_file "packaging/desktop/${APP_ID}.metainfo.xml"
    require_file "predatorsense/assets/${APP_ID}.svg"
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
    log "DKMS unavailable or skipped; building and installing kernel module directly for ${KVER}..."
    run_cmd make -C "${SCRIPT_DIR}/kernel" KVER="${KVER}"
    run_cmd install -Dm644 "${SCRIPT_DIR}/kernel/predator_sense.ko" "/lib/modules/${KVER}/updates/predator_sense.ko"
    run_cmd depmod -a "${KVER}"
fi

# 2. modprobe.d (safe blacklist facer) & modules-load.d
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

# 3. Udev rules & trigger
log "Installing udev rules and reloading udev..."
run_cmd install -Dm644 "${SCRIPT_DIR}/udev/99-predator-sense.rules" /etc/udev/rules.d/99-predator-sense.rules
if command -v udevadm >/dev/null 2>&1; then
    run_cmd udevadm control --reload-rules
    run_cmd udevadm trigger --action=add --subsystem-match=wmi --subsystem-match=hwmon --subsystem-match=leds --subsystem-match=hidraw
fi

# 4. Python package (PEP 517 wheel build + install without --break-system-packages errors)
install_python_pkg() {
    log "Installing Python package (predatorsense, predatorsense-gui, predatorsensed)..."
    if [[ ${DRY_RUN} -eq 1 ]]; then
        echo "[dry-run] Build PEP517 wheel from ${SCRIPT_DIR} and install into active Python site-packages"
        return 0
    fi

    local tmp_work_dir tmp_src_dir tmp_wheel_dir
    tmp_work_dir="$(mktemp -d)"
    tmp_src_dir="${tmp_work_dir}/src"
    tmp_wheel_dir="${tmp_work_dir}/wheels"
    trap 'rm -rf "${tmp_work_dir}"' RETURN

    mkdir -p "${tmp_src_dir}" "${tmp_wheel_dir}"
    cp "${SCRIPT_DIR}/pyproject.toml" "${SCRIPT_DIR}/README.md" "${tmp_src_dir}/"
    cp -a "${SCRIPT_DIR}/predatorsense" "${tmp_src_dir}/"
    find "${tmp_src_dir}" -name '__pycache__' -type d -exec rm -rf {} +

    if python3 -m build --help >/dev/null 2>&1; then
        python3 -m build --wheel --no-isolation --outdir "${tmp_wheel_dir}" "${tmp_src_dir}"
    elif python3 -m pip --help >/dev/null 2>&1; then
        python3 -m pip wheel --no-build-isolation --no-deps --wheel-dir "${tmp_wheel_dir}" "${tmp_src_dir}"
    else
        echo "Error: Neither 'python3 -m build' nor 'python3 -m pip' is available." >&2
        exit 1
    fi

    local wheel_file
    wheel_file="$(find "${tmp_wheel_dir}" -maxdepth 1 -name '*.whl' | head -n 1)"
    if [[ -z "${wheel_file}" ]]; then
        echo "Error: Failed to build wheel package." >&2
        exit 1
    fi

    if python3 -m installer --help >/dev/null 2>&1; then
        python3 -m installer --destdir=/ "${wheel_file}"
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
        exit 1
    fi
}

install_python_pkg

# 5. Daemon systemd unit, D-Bus system policy/service, and PolicyKit policy
log "Installing predatorsensed systemd service, D-Bus policy, and PolicyKit action..."
run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/systemd/predatorsensed.service" /etc/systemd/system/predatorsensed.service
run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/dbus/org.predatorsense.Daemon.conf" /etc/dbus-1/system.d/org.predatorsense.Daemon.conf
run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/dbus/org.predatorsense.Daemon.service" "${PREFIX}/share/dbus-1/system-services/org.predatorsense.Daemon.service"
run_cmd install -Dm644 "${SCRIPT_DIR}/daemon/polkit/org.predatorsense.policy" "${PREFIX}/share/polkit-1/actions/org.predatorsense.policy"

if [[ ${DRY_RUN} -eq 0 ]]; then
    scripts_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("scripts"))')"
    daemon_bin="${scripts_dir}/predatorsensed"
    if [[ ! -x "${daemon_bin}" ]] && command -v predatorsensed >/dev/null 2>&1; then
        daemon_bin="$(command -v predatorsensed)"
    fi
    if [[ -x "${daemon_bin}" && "${daemon_bin}" != "/usr/bin/predatorsensed" ]]; then
        sed -i "s|/usr/bin/predatorsensed|${daemon_bin}|g" \
            /etc/systemd/system/predatorsensed.service \
            "${PREFIX}/share/dbus-1/system-services/org.predatorsense.Daemon.service"
    fi
fi

if command -v systemctl >/dev/null 2>&1; then
    run_cmd systemctl daemon-reload
    run_cmd systemctl reload dbus.service || true
    run_cmd systemctl enable --now predatorsensed.service
    if [[ ${DRY_RUN} -eq 1 ]] || systemctl is-active --quiet power-profiles-daemon.service; then
        log "Reloading power-profiles-daemon so it detects predator_sense platform_profile..."
        run_cmd systemctl try-restart power-profiles-daemon.service || true
    fi
fi

# 6. Desktop entry, AppStream metainfo, and SVG icon (skipped in --host-only)
if [[ ${HOST_ONLY} -eq 0 ]]; then
    log "Installing desktop entry, AppStream metainfo, and SVG icon..."
    run_cmd install -Dm644 "${SCRIPT_DIR}/packaging/desktop/${APP_ID}.desktop" \
        "${PREFIX}/share/applications/${APP_ID}.desktop"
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
else
    log "Host-only mode: skipped desktop entry, metainfo, and icon (for Flatpak companion setup)."
fi

log "Installation complete."

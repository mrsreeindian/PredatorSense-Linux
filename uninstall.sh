#!/usr/bin/env bash
set -euo pipefail

PKG_NAME="predator-sense"
PKG_VERSION="1.0.0"
APP_ID="org.predatorsense.PredatorSense"
DRY_RUN=0
PREFIX="/usr"

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Uninstall PredatorSense Linux kernel driver, udev rules, predatorsensed service,
Python package, and desktop integration.

Options:
  --dry-run     Print planned removal steps without modifying the system
  --prefix DIR  Prefix used during installation (default: /usr)
  -h, --help    Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --prefix)
            PREFIX="${2:-}"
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

if [[ ${DRY_RUN} -eq 0 && ${EUID} -ne 0 ]]; then
    echo "Error: Uninstallation requires root privileges. Re-run with sudo, or pass --dry-run." >&2
    exit 1
fi

log() {
    printf '==> %s\n' "$*"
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

if command -v systemctl >/dev/null 2>&1; then
    log "Stopping and disabling predatorsensed.service..."
    if [[ ${DRY_RUN} -eq 1 ]]; then
        run_cmd systemctl disable --now predatorsensed.service
    else
        systemctl disable --now predatorsensed.service 2>/dev/null || true
    fi
fi

log "Removing kernel module and DKMS registration..."
if [[ ${DRY_RUN} -eq 1 ]]; then
    run_cmd modprobe -r predator_sense
    run_cmd dkms remove -m "${PKG_NAME}" -v "${PKG_VERSION}" --all
else
    modprobe -r predator_sense 2>/dev/null || true
    if command -v dkms >/dev/null 2>&1; then
        dkms remove -m "${PKG_NAME}" -v "${PKG_VERSION}" --all 2>/dev/null || true
    fi
fi

run_cmd rm -rf "/usr/src/${PKG_NAME}-${PKG_VERSION}"
if [[ ${DRY_RUN} -eq 1 ]]; then
    echo "[dry-run] rm -f /lib/modules/*/updates/predator_sense.ko"
else
    rm -f /lib/modules/*/updates/predator_sense.ko
fi

log "Removing modprobe, modules-load, udev, D-Bus, PolicyKit, and systemd files..."
run_cmd rm -f /etc/modprobe.d/predator-sense.conf
run_cmd rm -f /etc/modules-load.d/predator-sense.conf
run_cmd rm -f /etc/udev/rules.d/99-predator-sense.rules
run_cmd rm -f /etc/systemd/system/predatorsensed.service
run_cmd rm -f /etc/dbus-1/system.d/org.predatorsense.Daemon.conf
run_cmd rm -f "${PREFIX}/share/dbus-1/system-services/org.predatorsense.Daemon.service"
run_cmd rm -f "${PREFIX}/share/polkit-1/actions/org.predatorsense.policy"

log "Removing desktop entry, AppStream metainfo, and SVG icon..."
for base in "${PREFIX}" "/usr/local"; do
    run_cmd rm -f "${base}/share/applications/${APP_ID}.desktop"
    run_cmd rm -f "${base}/share/metainfo/${APP_ID}.metainfo.xml"
    run_cmd rm -f "${base}/share/icons/hicolor/scalable/apps/${APP_ID}.svg"
done

log "Uninstalling Python package predatorsense-linux..."
if [[ ${DRY_RUN} -eq 1 ]]; then
    echo "[dry-run] Uninstall predatorsense-linux Python package via pip"
elif python3 -m pip --help >/dev/null 2>&1; then
    pip_flags=(-y)
    stdlib_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
    if [[ -f "${stdlib_dir}/EXTERNALLY-MANAGED" ]] && \
       python3 -m pip uninstall --help 2>&1 | grep -q -- "--break-system-packages"; then
        pip_flags+=(--break-system-packages)
    fi
    python3 -m pip uninstall "${pip_flags[@]}" predatorsense-linux 2>/dev/null || true
fi

if command -v depmod >/dev/null 2>&1; then
    run_cmd depmod -a "$(uname -r)"
fi
if command -v udevadm >/dev/null 2>&1; then
    run_cmd udevadm control --reload-rules
fi
if command -v systemctl >/dev/null 2>&1; then
    run_cmd systemctl daemon-reload
    if [[ ${DRY_RUN} -eq 1 ]] || systemctl is-active --quiet power-profiles-daemon.service; then
        run_cmd systemctl try-restart power-profiles-daemon.service || true
    fi
fi

log "Uninstallation complete."

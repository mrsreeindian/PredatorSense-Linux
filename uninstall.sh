#!/usr/bin/env bash
set -euo pipefail

PKG_NAME="predator-sense"
PKG_VERSION="1.0.1"
APP_ID="org.predatorsense.PredatorSense"
HOTKEY_SERVICE="predatorsense-hotkey.service"
HOTKEY_DESKTOP="org.predatorsense.PredatorSense.hotkey.desktop"
DRY_RUN=0
PREFIX="/usr"

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Uninstall PredatorSense Linux kernel driver, udev rules, predatorsensed service,
predatorsense-hotkey user service/autostart, Python package, and desktop integration.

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

cleanup_hotkey_user_integration() {
    local target_user="${SUDO_USER:-${USER:-}}"
    local target_home="${HOME:-}"
    if [[ -n "${SUDO_USER:-}" ]]; then
        target_home="$(getent passwd "${SUDO_USER}" 2>/dev/null | cut -d: -f6 || echo "${HOME}")"
    fi

    log "Cleaning up predatorsense-hotkey user service and autostart..."
    if [[ ${DRY_RUN} -eq 1 ]]; then
        if [[ -n "${target_user}" ]]; then
            echo "[dry-run] Disable ${HOTKEY_SERVICE} for user ${target_user} (if active)"
        fi
        echo "[dry-run] pkill -x predatorsense-hotkey || true"
        run_cmd rm -f "${target_home}/.config/systemd/user/${HOTKEY_SERVICE}"
        run_cmd rm -f "${target_home}/.config/autostart/${HOTKEY_DESKTOP}"
        return 0
    fi

    if [[ -n "${target_user}" ]] && command -v systemctl >/dev/null 2>&1; then
        local target_uid
        target_uid="$(id -u "${target_user}" 2>/dev/null || true)"
        if [[ -n "${target_uid}" && -d "/run/user/${target_uid}" ]]; then
            if command -v runuser >/dev/null 2>&1 && [[ ${EUID} -eq 0 ]]; then
                runuser -u "${target_user}" -- env XDG_RUNTIME_DIR="/run/user/${target_uid}" \
                    systemctl --user disable --now "${HOTKEY_SERVICE}" 2>/dev/null || true
                runuser -u "${target_user}" -- env XDG_RUNTIME_DIR="/run/user/${target_uid}" \
                    systemctl --user daemon-reload 2>/dev/null || true
            elif [[ ${EUID} -ne 0 ]]; then
                systemctl --user disable --now "${HOTKEY_SERVICE}" 2>/dev/null || true
                systemctl --user daemon-reload 2>/dev/null || true
            fi
        fi
    fi

    pkill -x predatorsense-hotkey 2>/dev/null || true
    if [[ -n "${target_home}" ]]; then
        rm -f "${target_home}/.config/systemd/user/${HOTKEY_SERVICE}"
        rm -f "${target_home}/.config/autostart/${HOTKEY_DESKTOP}"
    fi
}

cleanup_hotkey_user_integration

if [[ -d /run/systemd/system ]] && command -v systemctl >/dev/null 2>&1; then
    log "Stopping and disabling predatorsensed.service..."
    if [[ ${DRY_RUN} -eq 1 ]]; then
        run_cmd systemctl disable --now predatorsensed.service
    else
        systemctl disable --now predatorsensed.service 2>/dev/null || true
    fi
fi

if [[ -f /etc/init.d/predatorsensed ]]; then
    if command -v rc-service >/dev/null 2>&1 || grep -q "openrc-run" /etc/init.d/predatorsensed 2>/dev/null; then
        log "Stopping and removing OpenRC predatorsensed service..."
        if [[ ${DRY_RUN} -eq 1 ]]; then
            run_cmd rc-service predatorsensed stop
            run_cmd rc-update del predatorsensed default
            run_cmd rm -f /etc/init.d/predatorsensed
        else
            command -v rc-service >/dev/null 2>&1 && rc-service predatorsensed stop 2>/dev/null || true
            command -v rc-update >/dev/null 2>&1 && rc-update del predatorsensed default 2>/dev/null || true
            rm -f /etc/init.d/predatorsensed
        fi
    else
        log "Stopping and removing sysvinit predatorsensed service..."
        if [[ ${DRY_RUN} -eq 1 ]]; then
            run_cmd /etc/init.d/predatorsensed stop
            run_cmd rm -f /etc/init.d/predatorsensed
        else
            /etc/init.d/predatorsensed stop 2>/dev/null || true
            command -v update-rc.d >/dev/null 2>&1 && update-rc.d -f predatorsensed remove 2>/dev/null || true
            command -v chkconfig >/dev/null 2>&1 && chkconfig --del predatorsensed 2>/dev/null || true
            rm -f /etc/init.d/predatorsensed
        fi
    fi
fi

for runit_dir in /etc/sv/predatorsensed /etc/runit/sv/predatorsensed; do
    if [[ -d "${runit_dir}" ]]; then
        log "Stopping and removing runit predatorsensed service..."
        if [[ ${DRY_RUN} -eq 1 ]]; then
            run_cmd sv stop predatorsensed
            run_cmd rm -rf /var/service/predatorsensed /run/runit/service/predatorsensed "${runit_dir}"
        else
            command -v sv >/dev/null 2>&1 && sv stop predatorsensed 2>/dev/null || true
            rm -rf /var/service/predatorsensed /run/runit/service/predatorsensed "${runit_dir}"
        fi
    fi
done

for s6_dir in /etc/s6/sv/predatorsensed /etc/s6/adminsv/predatorsensed; do
    if [[ -d "${s6_dir}" ]]; then
        log "Stopping and removing s6 predatorsensed service..."
        if [[ ${DRY_RUN} -eq 1 ]]; then
            run_cmd s6-rc -d change predatorsensed
            run_cmd rm -rf "${s6_dir}"
        else
            command -v s6-rc >/dev/null 2>&1 && s6-rc -d change predatorsensed 2>/dev/null || true
            rm -rf "${s6_dir}"
        fi
    fi
done

if [[ -f /etc/dinit.d/predatorsensed ]]; then
    log "Stopping and removing dinit predatorsensed service..."
    if [[ ${DRY_RUN} -eq 1 ]]; then
        run_cmd dinitctl stop predatorsensed
        run_cmd dinitctl disable predatorsensed
        run_cmd rm -f /etc/dinit.d/predatorsensed
    else
        if command -v dinitctl >/dev/null 2>&1; then
            dinitctl stop predatorsensed 2>/dev/null || true
            dinitctl disable predatorsensed 2>/dev/null || true
        fi
        rm -f /etc/dinit.d/predatorsensed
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
    echo "[dry-run] rm -f /lib/modules/*/updates/predator_sense.ko /usr/lib/modules/*/updates/predator_sense.ko"
else
    rm -f /lib/modules/*/updates/predator_sense.ko /usr/lib/modules/*/updates/predator_sense.ko
fi

log "Removing modprobe, modules-load, udev, D-Bus, PolicyKit, and systemd files..."
run_cmd rm -f /etc/modprobe.d/predator-sense.conf
run_cmd rm -f /etc/modules-load.d/predator-sense.conf
run_cmd rm -f /etc/udev/rules.d/99-predator-sense.rules
run_cmd rm -f /etc/systemd/system/predatorsensed.service
run_cmd rm -f /etc/dbus-1/system.d/org.predatorsense.Daemon.conf
run_cmd rm -f "${PREFIX}/share/dbus-1/system.d/org.predatorsense.Daemon.conf"
run_cmd rm -f "${PREFIX}/share/dbus-1/system-services/org.predatorsense.Daemon.service"
run_cmd rm -f "${PREFIX}/share/polkit-1/actions/org.predatorsense.policy"

log "Removing desktop entry, autostart entry, AppStream metainfo, and SVG icon..."
run_cmd rm -f "/etc/xdg/autostart/${APP_ID}.desktop"
for base in "${PREFIX}" "/usr/local"; do
    run_cmd rm -f "${base}/share/applications/${APP_ID}.desktop"
    run_cmd rm -f "${base}/share/metainfo/${APP_ID}.metainfo.xml"
    run_cmd rm -f "${base}/share/icons/hicolor/scalable/apps/${APP_ID}.svg"
done

log "Uninstalling Python package predatorsense-linux..."
if [[ ${DRY_RUN} -eq 1 ]]; then
    echo "[dry-run] Uninstall predatorsense-linux Python package and entrypoints"
else
    if python3 -m pip --help >/dev/null 2>&1; then
        pip_flags=(-y)
        stdlib_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
        if [[ -f "${stdlib_dir}/EXTERNALLY-MANAGED" ]] && \
           python3 -m pip uninstall --help 2>&1 | grep -q -- "--break-system-packages"; then
            pip_flags+=(--break-system-packages)
        fi
        python3 -m pip uninstall "${pip_flags[@]}" predatorsense-linux 2>/dev/null || true
    fi
    scripts_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("scripts"))' 2>/dev/null || true)"
    purelib_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("purelib"))' 2>/dev/null || true)"
    platlib_dir="$(python3 -c 'import sysconfig; print(sysconfig.get_path("platlib"))' 2>/dev/null || true)"
    for bin_name in predatorsense predatorsense-cli predatorsense-gui predatorsense-hotkey predatorsensed; do
        rm -f "${scripts_dir}/${bin_name}" "/usr/bin/${bin_name}" "/usr/local/bin/${bin_name}"
    done
    for lib_dir in "${purelib_dir}" "${platlib_dir}"; do
        [[ -n "${lib_dir}" && -d "${lib_dir}" ]] || continue
        rm -rf "${lib_dir}/predatorsense" "${lib_dir}"/predatorsense_linux-*.dist-info "${lib_dir}"/predatorsense_linux-*.egg-info
    done
fi

if command -v depmod >/dev/null 2>&1; then
    run_cmd depmod -a "$(uname -r)"
fi
if command -v udevadm >/dev/null 2>&1; then
    run_cmd udevadm control --reload-rules
fi
if [[ -d /run/systemd/system ]] && command -v systemctl >/dev/null 2>&1; then
    run_cmd systemctl daemon-reload
    if [[ ${DRY_RUN} -eq 1 ]] || systemctl is-active --quiet power-profiles-daemon.service; then
        run_cmd systemctl try-restart power-profiles-daemon.service || true
    fi
fi

log "Uninstallation complete."

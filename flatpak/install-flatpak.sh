#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
APP_ID="org.predatorsense.PredatorSense"
BUNDLE_PATH="${SCRIPT_DIR}/${APP_ID}.flatpak"
SKIP_HOST=0
USER_INSTALL=0
AUTO_BUILD=0

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Install the PredatorSense Flatpak app and companion host driver + predatorsensed daemon.

Options:
  --user         Install the Flatpak bundle for the current user only
  --skip-host    Skip running './install.sh --host-only' (app only)
  --build        Build the Flatpak bundle automatically if missing
  -h, --help     Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --user)
            USER_INSTALL=1
            shift
            ;;
        --skip-host)
            SKIP_HOST=1
            shift
            ;;
        --build)
            AUTO_BUILD=1
            shift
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

if ! command -v flatpak >/dev/null 2>&1; then
    echo "Error: 'flatpak' is not installed." >&2
    exit 1
fi

if [[ ! -f "${BUNDLE_PATH}" ]]; then
    if [[ ${AUTO_BUILD} -eq 1 ]]; then
        "${SCRIPT_DIR}/build-flatpak.sh"
    else
        echo "Error: Bundle not found at ${BUNDLE_PATH}." >&2
        echo "Build it first with: ${SCRIPT_DIR}/build-flatpak.sh (or pass --build)" >&2
        exit 1
    fi
fi

FLATPAK_ARGS=(install -y)
if [[ ${USER_INSTALL} -eq 1 ]]; then
    FLATPAK_ARGS+=(--user)
fi

echo "==> Installing Flatpak bundle: ${BUNDLE_PATH}"
flatpak "${FLATPAK_ARGS[@]}" "${BUNDLE_PATH}"

if [[ ${SKIP_HOST} -eq 0 ]]; then
    echo "==> Installing companion host kernel driver, udev rules, D-Bus/polkit policy, and predatorsensed..."
    if [[ ${EUID} -eq 0 ]]; then
        "${ROOT_DIR}/install.sh" --host-only
    elif command -v sudo >/dev/null 2>&1; then
        sudo "${ROOT_DIR}/install.sh" --host-only
    elif command -v pkexec >/dev/null 2>&1; then
        pkexec "${ROOT_DIR}/install.sh" --host-only
    else
        echo "Warning: Could not elevate privileges automatically. Run manually:" >&2
        echo "  sudo ${ROOT_DIR}/install.sh --host-only" >&2
        exit 1
    fi
fi

echo "==> PredatorSense Flatpak installation complete."
echo "Launch with: flatpak run ${APP_ID}"

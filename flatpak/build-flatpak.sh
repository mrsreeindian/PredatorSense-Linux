#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
APP_ID="org.predatorsense.PredatorSense"
RUNTIME="org.freedesktop.Platform//25.08"
SDK="org.freedesktop.Sdk//25.08"
MANIFEST="${SCRIPT_DIR}/${APP_ID}.yml"
BUILD_DIR="${SCRIPT_DIR}/.build-dir"
REPO_DIR="${SCRIPT_DIR}/repo"
BUNDLE_PATH="${SCRIPT_DIR}/${APP_ID}.flatpak"
AUTO_INSTALL_RUNTIME=0
DO_CLEAN=0
CHECK_ONLY=0

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Build ${APP_ID}.flatpak targeting Freedesktop 25.08.

Options:
  --check          Check Flatpak build prerequisites without building
  --install-deps   Attempt to install missing Freedesktop 25.08 runtime/SDK via flatpak
  --clean          Remove cached Flatpak build/repo directories before building
  -h, --help       Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --check)
            CHECK_ONLY=1
            shift
            ;;
        --install-deps)
            AUTO_INSTALL_RUNTIME=1
            shift
            ;;
        --clean)
            DO_CLEAN=1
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

check_cmd() {
    command -v "$1" >/dev/null 2>&1
}

echo "==> Checking Flatpak build prerequisites..."

if [[ ${CHECK_ONLY} -eq 1 ]]; then
    echo "Manifest       : ${MANIFEST} ($( [[ -f "${MANIFEST}" ]] && echo 'present' || echo 'missing' ))"
    if check_cmd flatpak; then
        echo "flatpak        : OK ($(command -v flatpak))"
    else
        echo "flatpak        : MISSING"
    fi
    if check_cmd flatpak-builder; then
        echo "flatpak-builder: OK ($(command -v flatpak-builder))"
    elif check_cmd flatpak && flatpak info org.flatpak.Builder >/dev/null 2>&1; then
        echo "flatpak-builder: OK (org.flatpak.Builder)"
    else
        echo "flatpak-builder: MISSING (install flatpak-builder or org.flatpak.Builder)"
    fi
    if check_cmd flatpak; then
        if flatpak remotes --columns=name | grep -qx "flathub"; then
            echo "flathub remote : OK"
        else
            echo "flathub remote : MISSING"
        fi
        for ref in "${RUNTIME}" "${SDK}"; do
            if flatpak info "${ref}" >/dev/null 2>&1; then
                echo "Flatpak ref    : OK (${ref})"
            else
                echo "Flatpak ref    : MISSING (${ref})"
            fi
        done
    fi
    exit 0
fi

if ! check_cmd flatpak; then
    echo "Error: 'flatpak' is not installed. Install flatpak via your distro package manager first." >&2
    exit 1
fi

BUILDER_CMD=()
if check_cmd flatpak-builder; then
    BUILDER_CMD=(flatpak-builder)
elif flatpak info org.flatpak.Builder >/dev/null 2>&1; then
    BUILDER_CMD=(flatpak run org.flatpak.Builder)
else
    cat >&2 <<EOF
Error: 'flatpak-builder' is not installed.
Install it with your distribution package manager or via Flathub:
  Arch / CachyOS : sudo pacman -S flatpak-builder
  Debian / Ubuntu: sudo apt install flatpak-builder
  Fedora         : sudo dnf install flatpak-builder
  Flathub        : flatpak install flathub org.flatpak.Builder
EOF
    exit 1
fi

if ! flatpak remotes --columns=name | grep -qx "flathub"; then
    echo "Warning: 'flathub' remote is not configured."
    echo "Add it with: flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo"
fi

MISSING_REFS=()
for ref in "${RUNTIME}" "${SDK}"; do
    if ! flatpak info "${ref}" >/dev/null 2>&1; then
        MISSING_REFS+=("${ref}")
    fi
done

if [[ ${#MISSING_REFS[@]} -gt 0 ]]; then
    if [[ ${AUTO_INSTALL_RUNTIME} -eq 1 ]]; then
        echo "==> Installing missing Flatpak refs: ${MISSING_REFS[*]}"
        flatpak install -y flathub "${MISSING_REFS[@]}"
    else
        cat >&2 <<EOF
Error: Missing required Flatpak runtime/SDK refs:
  ${MISSING_REFS[*]}

Install them from Flathub and re-run:
  flatpak install flathub ${MISSING_REFS[*]}
Or run:
  $0 --install-deps
EOF
        exit 1
    fi
fi

if [[ ${DO_CLEAN} -eq 1 ]]; then
    rm -rf "${BUILD_DIR}" "${REPO_DIR}"
fi

echo "==> Building Flatpak repository with ${BUILDER_CMD[*]}..."
cd "${ROOT_DIR}"
"${BUILDER_CMD[@]}" \
    --force-clean \
    --repo="${REPO_DIR}" \
    "${BUILD_DIR}" \
    "${MANIFEST}"

echo "==> Creating single-file bundle: ${BUNDLE_PATH}"
flatpak build-bundle "${REPO_DIR}" "${BUNDLE_PATH}" "${APP_ID}"

echo "==> Done: ${BUNDLE_PATH}"
echo "Next step: run './flatpak/install-flatpak.sh' to install the Flatpak app and companion host driver/daemon."

#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "${WORK_DIR}"' EXIT

SRC_COPY="${WORK_DIR}/predatorsense-linux-1.0.2"
mkdir -p "${SRC_COPY}"

cp -a \
    "${REPO_ROOT}/dkms.conf" \
    "${REPO_ROOT}/kernel" \
    "${REPO_ROOT}/daemon" \
    "${REPO_ROOT}/udev" \
    "${REPO_ROOT}/packaging" \
    "${REPO_ROOT}/predatorsense" \
    "${REPO_ROOT}/pyproject.toml" \
    "${REPO_ROOT}/LICENSE" \
    "${REPO_ROOT}/README.md" \
    "${SRC_COPY}/"

find "${SRC_COPY}" -name '__pycache__' -type d -exec rm -rf {} +
cp -a "${SCRIPT_DIR}" "${SRC_COPY}/debian"
chmod +x "${SRC_COPY}/debian/rules"

cd "${SRC_COPY}"
dpkg-buildpackage -us -uc -b

mkdir -p "${REPO_ROOT}/dist"
cp -f "${WORK_DIR}"/*.deb "${REPO_ROOT}/dist/"
echo "Built Debian package(s) in ${REPO_ROOT}/dist/"

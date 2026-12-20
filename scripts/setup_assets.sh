#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENDOR_DIR="${ROOT_DIR}/vendor/gridfinity_extended_openscad"
OPENSCAD_DIR="${ROOT_DIR}/tools/openscad"
OPENSCAD_APP="${OPENSCAD_DIR}/squashfs-root/AppRun"

mkdir -p "${ROOT_DIR}/vendor" "${OPENSCAD_DIR}"

if [[ ! -d "${VENDOR_DIR}/.git" ]]; then
    echo "Cloning gridfinity_extended_openscad..."
    git clone --depth 1 https://github.com/ostat/gridfinity_extended_openscad.git "${VENDOR_DIR}"
else
    echo "gridfinity_extended_openscad already present at ${VENDOR_DIR}"
fi

if [[ ! -x "${OPENSCAD_APP}" ]]; then
    echo "Fetching latest OpenSCAD snapshot AppImage metadata..."
    LATEST_APPIMAGE="$(
        curl -fsSL https://files.openscad.org/snapshots/ \
        | grep -oE 'OpenSCAD-[0-9.]+-x86_64\.AppImage' \
        | sort -u \
        | tail -n 1
    )"
    if [[ -z "${LATEST_APPIMAGE}" ]]; then
        echo "Error: could not determine latest OpenSCAD snapshot AppImage." >&2
        exit 1
    fi
    echo "Downloading ${LATEST_APPIMAGE}..."
    TMP_APPIMAGE="${OPENSCAD_DIR}/openscad.AppImage"
    curl -fL "https://files.openscad.org/snapshots/${LATEST_APPIMAGE}" -o "${TMP_APPIMAGE}"
    chmod +x "${TMP_APPIMAGE}"
    echo "Extracting OpenSCAD AppImage (no FUSE required)..."
    rm -rf "${OPENSCAD_DIR}/squashfs-root"
    (cd "${OPENSCAD_DIR}" && "${TMP_APPIMAGE}" --appimage-extract >/dev/null)
    rm -f "${TMP_APPIMAGE}"
    echo "OpenSCAD snapshot extracted to ${OPENSCAD_APP}"
else
    echo "OpenSCAD snapshot already present at ${OPENSCAD_APP}"
fi

echo "Assets ready."

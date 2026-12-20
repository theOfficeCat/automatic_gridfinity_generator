#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${ROOT_DIR}"

if [[ ! -d "${ROOT_DIR}/vendor/gridfinity_extended_openscad" || ! -x "${ROOT_DIR}/tools/openscad/squashfs-root/AppRun" ]]; then
    "${ROOT_DIR}/scripts/setup_assets.sh"
fi

if [[ ! -d "${ROOT_DIR}/.venv" ]]; then
    uv sync --python 3.10 || uv sync --python 3.12
fi

HOST="${GFWRAP_HOST:-127.0.0.1}"
PORT="${GFWRAP_PORT:-8000}"

echo "Starting Gridfinity Wrapper UI at http://${HOST}:${PORT}"
exec uv run gfwrap serve --host "${HOST}" --port "${PORT}"

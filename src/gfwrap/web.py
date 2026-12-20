"""FastAPI web server for the local Gridfinity wrapper UI."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path

import build123d as bd
import gflabel
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from gflabel import fragments
from pydantic import BaseModel

from . import __version__
from .baseplates import (
    PRINTER_PRESETS,
    BaseplateConfig,
    generate_baseplate_batch,
    plan_baseplate,
    render_plan_svg,
)
from .bins import BinBatchConfig, detect_openscad, generate_bin_batch
from .labels import (
    LabelBatchConfig,
    generate_label_batch,
    get_symbol_catalog,
    render_label_svg,
)

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _default_output_dir() -> Path:
    env_out = os.environ.get("GFWRAP_OUTPUT_DIR")
    if env_out:
        return Path(env_out)
    env_root = os.environ.get("GFWRAP_ROOT")
    if env_root:
        return Path(env_root) / "output"
    module_root = Path(__file__).resolve().parents[2]
    if (module_root / "pyproject.toml").is_file():
        return module_root / "output"
    return Path.cwd() / "output"


DEFAULT_OUTPUT_DIR = _default_output_dir()

SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class LabelPreviewRequest(LabelBatchConfig):
    preview_text: str | None = None


def _validate_segment(segment: str, label: str) -> str:
    if (
        not segment
        or segment in {".", ".."}
        or "/" in segment
        or "\\" in segment
        or not SAFE_SEGMENT_RE.match(segment)
    ):
        raise HTTPException(status_code=400, detail=f"Invalid {label}.")
    return segment


def create_app(output_root: Path | None = None) -> FastAPI:
    out_root = (output_root or DEFAULT_OUTPUT_DIR).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    app = FastAPI(title="Gridfinity Cullenect Wrapper", version=__version__)
    app.state.output_root = out_root

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="UI index.html missing.")
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    @app.get("/api/status")
    async def status() -> dict:
        scad = detect_openscad()
        return {
            "version": __version__,
            "gflabel_version": getattr(gflabel, "__version__", "installed"),
            "build123d_version": getattr(bd, "__version__", "installed"),
            "openscad": {
                "found": scad.binary is not None,
                "binary": str(scad.binary) if scad.binary else None,
                "version": scad.version,
                "supports_manifold": scad.supports_manifold,
                "supports_textmetrics": scad.supports_textmetrics,
                "scad_found": scad.scad_exists,
                "scad_path": str(scad.scad_path),
            },
            "output_dir": str(app.state.output_root),
        }

    @app.get("/api/symbols")
    async def symbols() -> dict:
        return get_symbol_catalog()

    @app.post("/api/labels/preview")
    async def preview_label(req: LabelPreviewRequest) -> dict:
        text = req.preview_text
        if text is None:
            text = req.labels[0] if req.labels else ""
        if not text.strip():
            raise HTTPException(status_code=400, detail="Enter label text to preview.")
        try:
            svg = await asyncio.to_thread(render_label_svg, text, req)
        except fragments.InvalidFragmentSpecification as exc:
            raise HTTPException(status_code=400, detail=f"Invalid symbol/fragment: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Preview failed")
            raise HTTPException(status_code=500, detail=f"Preview failed: {exc}") from exc
        return {"svg": svg}

    @app.post("/api/labels/generate")
    async def generate_labels_endpoint(config: LabelBatchConfig) -> dict:
        try:
            result = await asyncio.to_thread(
                generate_label_batch, config, app.state.output_root
            )
        except fragments.InvalidFragmentSpecification as exc:
            raise HTTPException(status_code=400, detail=f"Invalid symbol/fragment: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Label generation failed")
            raise HTTPException(status_code=500, detail=f"Label generation failed: {exc}") from exc

        return {
            "batch_id": result.batch_id,
            "output_dir": str(result.output_dir),
            "warnings": result.warnings,
            "plate_url": (
                f"/api/download/{result.batch_id}/{result.plate_file.name}"
                if result.plate_file
                else None
            ),
            "plate_name": result.plate_file.name if result.plate_file else None,
            "zip_url": f"/api/download/{result.batch_id}/{result.zip_file.name}",
            "zip_name": result.zip_file.name,
            "files": [
                {
                    "name": f.name,
                    "kind": f.kind,
                    "url": f"/api/download/{result.batch_id}/{f.name}",
                    "size_bytes": f.path.stat().st_size,
                }
                for f in result.files
            ],
        }

    @app.post("/api/bins/generate")
    async def generate_bins_endpoint(config: BinBatchConfig) -> dict:
        try:
            result = await asyncio.to_thread(
                generate_bin_batch, config, app.state.output_root
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Bin generation failed")
            raise HTTPException(status_code=500, detail=f"Bin generation failed: {exc}") from exc

        return {
            "batch_id": result.batch_id,
            "output_dir": str(result.output_dir),
            "warnings": result.warnings,
            "zip_url": f"/api/download/{result.batch_id}/{result.zip_file.name}",
            "zip_name": result.zip_file.name,
            "files": [
                {
                    "name": f.name,
                    "kind": f.kind,
                    "url": f"/api/download/{result.batch_id}/{f.name}",
                    "size_bytes": f.path.stat().st_size,
                }
                for f in result.files
            ],
        }

    @app.get("/api/printers")
    async def printers() -> dict:
        return {"default": "bambu_a1", "printers": PRINTER_PRESETS}

    @app.post("/api/baseplates/plan")
    async def baseplates_plan(config: BaseplateConfig) -> dict:
        try:
            plan = plan_baseplate(config)
            svg = render_plan_svg(plan)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Baseplate planning failed")
            raise HTTPException(status_code=500, detail=f"Planning failed: {exc}") from exc
        return {"plan": plan.model_dump(), "svg": svg}

    @app.post("/api/baseplates/generate")
    async def generate_baseplates_endpoint(config: BaseplateConfig) -> dict:
        try:
            result = await asyncio.to_thread(
                generate_baseplate_batch, config, app.state.output_root
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Baseplate generation failed")
            raise HTTPException(status_code=500, detail=f"Baseplate generation failed: {exc}") from exc

        return {
            "batch_id": result.batch_id,
            "output_dir": str(result.output_dir),
            "warnings": result.warnings,
            "plan": result.plan.model_dump(),
            "zip_url": f"/api/download/{result.batch_id}/{result.zip_file.name}",
            "zip_name": result.zip_file.name,
            "files": [
                {
                    "name": f.name,
                    "kind": f.kind,
                    "url": f"/api/download/{result.batch_id}/{f.name}",
                    "size_bytes": f.path.stat().st_size,
                }
                for f in result.files
            ],
        }

    @app.get("/api/download/{batch_id}/{filename}")
    async def download_file(batch_id: str, filename: str) -> FileResponse:
        safe_batch = _validate_segment(batch_id, "batch_id")
        safe_file = _validate_segment(filename, "filename")
        root = app.state.output_root.resolve()
        target = (root / safe_batch / safe_file).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid download path.") from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found.")
        return FileResponse(target, filename=safe_file)

    return app

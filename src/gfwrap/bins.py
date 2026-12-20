"""Batch generator for Gridfinity Extended bins with Cullenect label tab support."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .labels import GeneratedFile

logger = logging.getLogger(__name__)

def _detect_app_root() -> Path:
    env_root = os.environ.get("GFWRAP_ROOT")
    if env_root:
        return Path(env_root)
    module_root = Path(__file__).resolve().parents[2]
    if (module_root / "vendor" / "gridfinity_extended_openscad").exists() or (
        module_root / "tools" / "openscad"
    ).exists():
        return module_root
    return Path.cwd()


REPO_ROOT = _detect_app_root()
VENDOR_SCAD = REPO_ROOT / "vendor" / "gridfinity_extended_openscad" / "gridfinity_basic_cup.scad"
APPIMAGE_OPENSCAD = REPO_ROOT / "tools" / "openscad" / "squashfs-root" / "AppRun"


class BinItemSpec(BaseModel):
    width: float = Field(default=1.0, gt=0.25, le=20.0)
    depth: float = Field(default=1.0, gt=0.25, le=20.0)
    height: float = Field(default=3.0, gt=0.5, le=30.0)
    vertical_chambers: int = Field(default=1, ge=1, le=20)
    horizontal_chambers: int = Field(default=1, ge=1, le=20)
    label_width_u: float | None = Field(default=None, ge=0.0, le=20.0)
    name: str | None = None


class BinBatchConfig(BaseModel):
    bins: list[BinItemSpec] = Field(..., min_length=1)
    output_format: Literal["3mf", "stl"] = "3mf"
    label_style: Literal[
        "cullenect", "cullenect_legacy", "pred", "gflabel", "normal", "disabled"
    ] = "cullenect"
    label_position: Literal[
        "left", "center", "right", "leftchamber", "rightchamber", "centerchamber"
    ] = "left"
    label_width_u: float = Field(default=0.0, ge=0.0, le=20.0)
    label_walls: list[int] = Field(default_factory=lambda: [0, 1, 0, 0], min_length=4, max_length=4)
    label_dividers: Literal["disabled", "horizontal", "vertical", "both"] = "disabled"
    lip_style: Literal["normal", "reduced", "reduced_double", "minimum", "none"] = "normal"
    enable_magnets: bool = False
    magnet_diameter_mm: float = Field(default=6.5, gt=1.0, le=20.0)
    magnet_height_mm: float = Field(default=2.4, gt=0.5, le=10.0)
    enable_screws: bool = False
    box_corner_attachments_only: Literal["enabled", "disabled", "aligned"] = "enabled"
    efficient_floor: Literal["off", "on", "rounded", "smooth"] = "off"
    sub_pitch: Literal[1, 2, 3, 4] = 1
    wall_thickness: float = Field(default=0.0, ge=0.0, le=5.0)
    floor_thickness: float = Field(default=0.7, ge=0.2, le=10.0)
    fingerslide: Literal["none", "rounded", "chamfered"] = "none"


@dataclass
class OpenSCADInfo:
    binary: Path | None
    version: str | None
    supports_manifold: bool
    supports_textmetrics: bool
    scad_path: Path
    scad_exists: bool


@dataclass
class BinBatchResult:
    batch_id: str
    output_dir: Path
    files: list[GeneratedFile]
    zip_file: GeneratedFile
    warnings: list[str]


def detect_openscad() -> OpenSCADInfo:
    """Locate OpenSCAD binary (prefer OPENSCAD_BIN, then extracted snapshot, then system)."""
    candidates: list[Path] = []
    env_bin = os.environ.get("OPENSCAD_BIN")
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.append(APPIMAGE_OPENSCAD)
    sys_bin = shutil.which("openscad")
    if sys_bin:
        candidates.append(Path(sys_bin))

    chosen: Path | None = None
    for cand in candidates:
        if cand.exists() and os.access(cand, os.X_OK):
            chosen = cand
            break

    version: str | None = None
    supports_manifold = False
    supports_textmetrics = False

    if chosen is not None:
        try:
            ver_proc = subprocess.run(
                [str(chosen), "--version"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            combined = (ver_proc.stdout + ver_proc.stderr).strip()
            version = combined.splitlines()[0] if combined else "unknown"
        except Exception as exc:
            logger.warning("Failed to query OpenSCAD version for %s: %s", chosen, exc)

        try:
            help_proc = subprocess.run(
                [str(chosen), "--help"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            help_text = help_proc.stdout + help_proc.stderr
            supports_manifold = "--backend" in help_text
            supports_textmetrics = "--enable" in help_text
        except Exception:
            pass

    return OpenSCADInfo(
        binary=chosen,
        version=version,
        supports_manifold=supports_manifold,
        supports_textmetrics=supports_textmetrics,
        scad_path=VENDOR_SCAD,
        scad_exists=VENDOR_SCAD.is_file(),
    )


def _fmt_num(val: float) -> str:
    if float(val).is_integer():
        return str(int(val))
    return f"{val:g}"


def _scad_str(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _slugify_name(name: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("_.-")
    return cleaned[:50] or fallback


def parse_bin_shorthand(text: str) -> list[BinItemSpec]:
    """
    Parse lines such as:
      1x1x3
      2x1x3 2x1
      2x2x6 2x2 my_screw_bin
    """
    items: list[BinItemSpec] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        tokens = line.split()
        size_match = re.fullmatch(
            r"(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)", tokens[0], re.IGNORECASE
        )
        if not size_match:
            raise ValueError(
                f"Cannot parse bin line {raw_line!r}. Expected format like '2x1x3' or '2x1x3 2x1 my_name'."
            )
        w, d, h = (float(size_match.group(1)), float(size_match.group(2)), float(size_match.group(3)))
        v_chambers = 1
        h_chambers = 1
        name: str | None = None

        rest = tokens[1:]
        if rest:
            ch_match = re.fullmatch(r"(\d+)x(\d+)", rest[0], re.IGNORECASE)
            if ch_match:
                v_chambers = int(ch_match.group(1))
                h_chambers = int(ch_match.group(2))
                rest = rest[1:]
        if rest:
            name = "_".join(rest)

        items.append(
            BinItemSpec(
                width=w,
                depth=d,
                height=h,
                vertical_chambers=v_chambers,
                horizontal_chambers=h_chambers,
                name=name,
            )
        )
    return items


def _build_openscad_defines(spec: BinItemSpec, config: BinBatchConfig) -> list[str]:
    lw = config.label_width_u if spec.label_width_u is None else spec.label_width_u
    walls = [1 if int(v) else 0 for v in config.label_walls[:4]]

    defines = [
        f"width=[{_fmt_num(spec.width)},0]",
        f"depth=[{_fmt_num(spec.depth)},0]",
        f"height=[{_fmt_num(spec.height)},0]",
        f"vertical_chambers={spec.vertical_chambers}",
        f"horizontal_chambers={spec.horizontal_chambers}",
        f"label_style={_scad_str(config.label_style)}",
        f"label_position={_scad_str(config.label_position)}",
        f"label_size=[{_fmt_num(lw)},14,0,0.6]",
        f"label_walls=[{','.join(str(x) for x in walls)}]",
        f"label_dividers={_scad_str(config.label_dividers)}",
        f"lip_style={_scad_str(config.lip_style)}",
        f"enable_magnets={'true' if config.enable_magnets else 'false'}",
        f"magnet_size=[{_fmt_num(config.magnet_diameter_mm)},{_fmt_num(config.magnet_height_mm)}]",
        f"enable_screws={'true' if config.enable_screws else 'false'}",
        f"box_corner_attachments_only={_scad_str(config.box_corner_attachments_only)}",
        f"efficient_floor={_scad_str(config.efficient_floor)}",
        f"sub_pitch={config.sub_pitch}",
        f"wall_thickness={_fmt_num(config.wall_thickness)}",
        f"floor_thickness={_fmt_num(config.floor_thickness)}",
        f"fingerslide={_scad_str(config.fingerslide)}",
    ]
    return defines


def generate_bin_batch(
    config: BinBatchConfig, output_root: Path
) -> BinBatchResult:
    """Generate a batch of Gridfinity Extended bins using OpenSCAD."""
    info = detect_openscad()
    if info.binary is None:
        raise RuntimeError(
            "OpenSCAD binary not found. Run ./scripts/setup_assets.sh to install the OpenSCAD snapshot."
        )
    if not info.scad_exists:
        raise RuntimeError(
            f"Gridfinity Extended SCAD file not found at {info.scad_path}. Run ./scripts/setup_assets.sh."
        )

    warnings: list[str] = []
    if not info.supports_manifold or not info.supports_textmetrics:
        warnings.append(
            f"Detected OpenSCAD ({info.version}) may not support --backend=manifold / textmetrics. "
            "Run ./scripts/setup_assets.sh to use the snapshot build."
        )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    batch_id = f"bins_{timestamp}_{uuid.uuid4().hex[:6]}"
    out_dir = output_root / batch_id
    out_dir.mkdir(parents=True, exist_ok=True)

    ext = config.output_format
    files: list[GeneratedFile] = []

    for idx, spec in enumerate(config.bins):
        default_name = (
            f"bin_{_fmt_num(spec.width)}x{_fmt_num(spec.depth)}x{_fmt_num(spec.height)}"
            f"_c{spec.vertical_chambers}x{spec.horizontal_chambers}_{config.label_style}"
        )
        stem = _slugify_name(spec.name, default_name) if spec.name else default_name
        out_path = out_dir / f"{idx + 1:02d}_{stem}.{ext}"

        cmd: list[str] = [str(info.binary)]
        if info.supports_manifold:
            cmd.append("--backend=manifold")
        if info.supports_textmetrics:
            cmd.append("--enable=textmetrics")
        cmd.extend(["-o", str(out_path)])
        for d in _build_openscad_defines(spec, config):
            cmd.extend(["-D", d])
        cmd.append(str(info.scad_path))

        logger.info("Running OpenSCAD for %s", out_path.name)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=180,
            cwd=str(info.scad_path.parent),
        )
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-1200:]
            raise RuntimeError(
                f"OpenSCAD failed for {out_path.name} (exit {proc.returncode}): {err_tail}"
            )
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise RuntimeError(f"OpenSCAD produced an empty file for {out_path.name}.")

        files.append(GeneratedFile(name=out_path.name, path=out_path, kind="individual"))

    zip_path = out_dir / "batch.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f.path, arcname=f.name)
    zip_file = GeneratedFile(name=zip_path.name, path=zip_path, kind="zip")

    return BinBatchResult(
        batch_id=batch_id,
        output_dir=out_dir,
        files=files,
        zip_file=zip_file,
        warnings=warnings,
    )

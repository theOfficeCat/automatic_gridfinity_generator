"""Batch generator and SVG previewer for Cullenect-compatible Gridfinity labels."""

from __future__ import annotations

import argparse
import importlib.resources
import logging
import math
import re
import threading
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

import build123d as bd
import pint
from gflabel import fragments
from gflabel.bases.cullenect import CullenectBase
from gflabel.label import render_divided_label
from gflabel.options import FontOptions, RenderOptions
from gflabel.util import unit_registry
from pydantic import BaseModel, Field

from . import custom_fragments  # noqa: F401 - registers {sbolt} / {shortbolt}
from .threemf import (
    AssemblyItem,
    MaterialSpec,
    PartMesh,
    normalize_hex_color,
    shape_to_mesh,
    write_3mf,
)

logger = logging.getLogger(__name__)

# build123d / OCCT is not reliably thread-safe across concurrent operations.
_CAD_LOCK = threading.Lock()

FONT_STYLE_MAP = {
    "regular": bd.FontStyle.REGULAR,
    "bold": bd.FontStyle.BOLD,
    "italic": bd.FontStyle.ITALIC,
}


class LabelBatchConfig(BaseModel):
    labels: list[str] = Field(..., min_length=1)
    cullenect_version: Literal["v2.0.0", "v2+", "v1.1"] = "v2.0.0"
    width: str = "1u"
    height_mm: float | None = Field(default=None, gt=2.0, le=100.0)
    style: Literal["embedded", "embossed", "debossed"] = "embedded"
    depth_mm: float = Field(default=0.4, gt=0.05, le=2.0)
    face_down: bool = True
    body_color: str = "#000000"
    text_color: str = "#FFFFFF"
    font: str | None = None
    font_style: Literal["regular", "bold", "italic"] = "bold"
    font_size_mm: float | None = Field(default=None, gt=0.5, le=50.0)
    font_size_max_mm: float | None = Field(default=None, gt=0.5, le=50.0)
    margin_mm: float = Field(default=1.0, ge=0.0, le=20.0)
    divisions: int = Field(default=1, ge=1, le=8)
    column_gap_mm: float = Field(default=0.4, ge=0.0, le=10.0)
    overheight: bool = True
    output_format: Literal["3mf", "stl"] = "3mf"
    plate_gap_mm: float = Field(default=4.0, ge=0.0, le=50.0)
    plate_max_width_mm: float = Field(default=200.0, ge=40.0, le=500.0)
    tessellation_tolerance: float = Field(default=0.015, gt=0.005, le=0.5)


@dataclass
class GeneratedFile:
    name: str
    path: Path
    kind: Literal["individual", "plate", "zip"]


@dataclass
class BatchResult:
    batch_id: str
    output_dir: Path
    files: list[GeneratedFile]
    plate_file: GeneratedFile | None
    zip_file: GeneratedFile
    warnings: list[str]


def _slugify(text: str, max_len: int = 40) -> str:
    cleaned = text.replace("\\n", " ").replace("\n", " ").strip()
    # Strip fragment braces for cleaner filenames while preserving useful text
    cleaned = re.sub(r"\{([^}]+)\}", r"_\1_", cleaned)
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip("_.-")
    if not cleaned:
        return "label"
    return cleaned[:max_len].rstrip("_.-") or "label"


def _normalize_label_text(raw: str) -> str:
    return raw.replace("\\n", "\n")


def _parse_width(width_str: str) -> pint.Quantity:
    text = width_str.strip().lower()
    if not text:
        return pint.Quantity("1u")
    # Support plain integer/float as Gridfinity units unless a unit suffix is provided
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return unit_registry.Quantity(float(text), "u")
    qty = unit_registry.Quantity(text)
    if qty.dimensionless:
        return unit_registry.Quantity(float(qty.magnitude), "u")
    return qty


def _resolve_bundled_font_path(font_style: str) -> Path | None:
    try:
        res_dir = importlib.resources.files("gflabel").joinpath("resources")
        candidate = res_dir.joinpath(f"OpenSans-{font_style.title()}.ttf")
        if candidate.is_file():
            return Path(str(candidate))
    except Exception:
        pass
    return None


def _build_render_options(config: LabelBatchConfig) -> RenderOptions:
    bd_style = FONT_STYLE_MAP[config.font_style]
    font_path = None
    font_name = config.font.strip() if config.font and config.font.strip() else None
    if not font_name:
        bundled = _resolve_bundled_font_path(config.font_style)
        if bundled is not None:
            font_path = bundled

    if config.font_size_mm is not None:
        font_height = config.font_size_mm
        exact = True
    elif config.font_size_max_mm is not None:
        font_height = config.font_size_max_mm
        exact = False
    else:
        font_height = None
        exact = True

    font_opts = FontOptions(
        font=font_name,
        font_style=bd_style,
        font_path=font_path,
        font_height_mm=font_height,
        font_height_exact=exact,
    )
    return RenderOptions(
        margin_mm=config.margin_mm,
        font=font_opts,
        allow_overheight=config.overheight,
        column_gap=config.column_gap_mm,
    )


def _build_cullenect_base(config: LabelBatchConfig) -> tuple[bd.Part, bd.Vector]:
    width_qty = _parse_width(config.width)
    if config.cullenect_version == "v1.1":
        # Upstream gflabel CullenectBase.v1.1 has a quirk comparing width.units == unit_registry.u;
        # call _body_v11 directly for clean 1u handling.
        from gflabel.bases.cullenect import _body_v11

        return _body_v11(height_mm=config.height_mm)

    height_qty = (
        unit_registry.Quantity(config.height_mm, "mm")
        if config.height_mm is not None
        else None
    )
    ns = argparse.Namespace(
        version=config.cullenect_version,
        width=width_qty,
        height=height_qty,
    )
    base = CullenectBase(ns)
    return base.part, base.area


def _render_label_sketch(
    label_text: str, label_area: bd.Vector, config: LabelBatchConfig, options: RenderOptions
) -> bd.Sketch:
    normalized = _normalize_label_text(label_text)
    if config.divisions > 1 and "||" in normalized:
        parts = [p.strip() for p in normalized.split("||")]
        parts = parts[: config.divisions]
    else:
        parts = [normalized]
    return render_divided_label(parts, label_area, divisions=config.divisions, options=options)


def _has_faces(sketch: bd.Sketch | None) -> bool:
    if sketch is None:
        return False
    try:
        return len(sketch.faces()) > 0
    except Exception:
        return False


def _shift_and_orient(
    body_solid: bd.Shape,
    text_solid: bd.Shape | None,
    *,
    face_down: bool,
    style: str,
) -> tuple[bd.Shape, bd.Shape | None]:
    use_face_down = face_down and style == "embedded"
    if use_face_down:
        rot = bd.Rot(180, 0, 0)
        body_solid = body_solid.moved(rot)
        if text_solid is not None:
            text_solid = text_solid.moved(rot)

    min_z = body_solid.bounding_box().min.Z
    if text_solid is not None:
        min_z = min(min_z, text_solid.bounding_box().min.Z)

    if abs(min_z) > 1e-6:
        shift = bd.Location((0.0, 0.0, -min_z))
        body_solid = body_solid.moved(shift)
        if text_solid is not None:
            text_solid = text_solid.moved(shift)

    return body_solid, text_solid


def _compute_plate_positions(
    count: int, item_w: float, item_h: float, gap: float, max_width: float
) -> list[tuple[float, float, float]]:
    if count == 0:
        return []
    cols = max(1, int(math.floor((max_width + gap) / max(item_w + gap, 1.0))))
    cols = min(cols, count)
    rows = math.ceil(count / cols)
    positions: list[tuple[float, float, float]] = []
    for idx in range(count):
        row = idx // cols
        col = idx % cols
        # Center around X=0, Y=0 for tidy slicer placement
        x = col * (item_w + gap) - ((cols - 1) * (item_w + gap)) / 2.0
        y = ((rows - 1) * (item_h + gap)) / 2.0 - row * (item_h + gap)
        positions.append((x, y, 0.0))
    return positions


def _build_label_solids(
    base_part: bd.Part,
    label_sketch: bd.Sketch,
    config: LabelBatchConfig,
) -> tuple[bd.Shape, bd.Shape | None]:
    has_text = _has_faces(label_sketch)
    depth = config.depth_mm

    if not has_text:
        return _shift_and_orient(
            base_part, None, face_down=config.face_down, style=config.style
        )

    if config.style == "embedded":
        text_solid = bd.extrude(label_sketch, amount=-depth)
        body_solid = base_part - text_solid
        return _shift_and_orient(
            body_solid, text_solid, face_down=config.face_down, style=config.style
        )
    elif config.style == "embossed":
        text_solid = bd.extrude(label_sketch, amount=depth)
        return _shift_and_orient(
            base_part, text_solid, face_down=False, style=config.style
        )
    else:  # debossed
        cut_solid = bd.extrude(label_sketch, amount=-depth)
        body_solid = base_part - cut_solid
        return _shift_and_orient(
            body_solid, None, face_down=False, style=config.style
        )


def generate_label_batch(
    config: LabelBatchConfig, output_root: Path
) -> BatchResult:
    """Generate a batch of Cullenect labels as multi-color 3MF or STL files."""
    # Validate colors early
    body_hex = normalize_hex_color(config.body_color)
    text_hex = normalize_hex_color(config.text_color)

    warnings: list[str] = []
    if config.style == "embedded" and config.depth_mm > 0.4 and config.cullenect_version != "v2+":
        warnings.append(
            f"Embedded depth {config.depth_mm:.2f} mm exceeds 0.4 mm; "
            "it may intersect the underside ribs or click groove of Cullenect labels."
        )

    labels = [lbl for lbl in config.labels if lbl.strip()]
    if not labels:
        raise ValueError("Please provide at least one non-empty label.")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    batch_id = f"labels_{timestamp}_{uuid.uuid4().hex[:6]}"
    out_dir = output_root / batch_id
    out_dir.mkdir(parents=True, exist_ok=True)

    materials = [
        MaterialSpec(name="Black" if body_hex == "#000000FF" else "Body", color_hex=body_hex),
        MaterialSpec(name="White" if text_hex == "#FFFFFFFF" else "Text", color_hex=text_hex),
    ]

    files: list[GeneratedFile] = []
    plate_items: list[AssemblyItem] = []
    plate_body_shapes: list[bd.Shape] = []
    plate_text_shapes: list[bd.Shape] = []
    plate_combined_shapes: list[bd.Shape] = []

    with _CAD_LOCK:
        render_opts = _build_render_options(config)
        base_part, label_area = _build_cullenect_base(config)
        bbox = base_part.bounding_box()
        item_w = float(bbox.size.X)
        item_h = float(bbox.size.Y)
        positions = _compute_plate_positions(
            len(labels), item_w, item_h, config.plate_gap_mm, config.plate_max_width_mm
        )

        for idx, raw_label in enumerate(labels):
            slug = _slugify(raw_label)
            prefix = f"{idx + 1:02d}_{slug}"
            sketch = _render_label_sketch(raw_label, label_area, config, render_opts)
            body_solid, text_solid = _build_label_solids(base_part, sketch, config)
            pos = positions[idx]

            if config.output_format == "3mf":
                parts: list[PartMesh] = [
                    PartMesh(
                        name="Body",
                        mesh=shape_to_mesh(body_solid, config.tessellation_tolerance),
                        material_index=0,
                    )
                ]
                if text_solid is not None:
                    text_mesh = shape_to_mesh(text_solid, config.tessellation_tolerance)
                    if not text_mesh.is_empty:
                        parts.append(
                            PartMesh(name="Text", mesh=text_mesh, material_index=1)
                        )
                item = AssemblyItem(name=prefix, parts=parts)
                single_path = out_dir / f"{prefix}.3mf"
                write_3mf(single_path, materials, [item], title=raw_label)
                files.append(GeneratedFile(name=single_path.name, path=single_path, kind="individual"))
                plate_items.append(AssemblyItem(name=prefix, parts=parts, translation=pos))
            else:
                loc = bd.Location(pos)
                if config.style == "embedded" and text_solid is not None:
                    body_path = out_dir / f"{prefix}_body.stl"
                    text_path = out_dir / f"{prefix}_text.stl"
                    bd.export_stl(body_solid, str(body_path), tolerance=config.tessellation_tolerance)
                    bd.export_stl(text_solid, str(text_path), tolerance=config.tessellation_tolerance)
                    files.append(GeneratedFile(name=body_path.name, path=body_path, kind="individual"))
                    files.append(GeneratedFile(name=text_path.name, path=text_path, kind="individual"))
                    plate_body_shapes.append(body_solid.moved(loc))
                    plate_text_shapes.append(text_solid.moved(loc))
                else:
                    combined = (
                        bd.Compound([body_solid, text_solid])
                        if text_solid is not None
                        else body_solid
                    )
                    single_path = out_dir / f"{prefix}.stl"
                    bd.export_stl(combined, str(single_path), tolerance=config.tessellation_tolerance)
                    files.append(GeneratedFile(name=single_path.name, path=single_path, kind="individual"))
                    plate_combined_shapes.append(combined.moved(loc))

        plate_file: GeneratedFile | None = None
        if config.output_format == "3mf" and plate_items:
            plate_path = out_dir / "all_labels.3mf"
            write_3mf(plate_path, materials, plate_items, title="Cullenect Labels Plate")
            plate_file = GeneratedFile(name=plate_path.name, path=plate_path, kind="plate")
            files.insert(0, plate_file)
        elif config.output_format == "stl":
            if config.style == "embedded" and plate_body_shapes and plate_text_shapes:
                body_plate = out_dir / "all_labels_body.stl"
                text_plate = out_dir / "all_labels_text.stl"
                bd.export_stl(
                    bd.Compound(plate_body_shapes),
                    str(body_plate),
                    tolerance=config.tessellation_tolerance,
                )
                bd.export_stl(
                    bd.Compound(plate_text_shapes),
                    str(text_plate),
                    tolerance=config.tessellation_tolerance,
                )
                plate_file = GeneratedFile(name=body_plate.name, path=body_plate, kind="plate")
                files.insert(0, GeneratedFile(name=text_plate.name, path=text_plate, kind="plate"))
                files.insert(0, plate_file)
            elif plate_combined_shapes:
                plate_path = out_dir / "all_labels.stl"
                bd.export_stl(
                    bd.Compound(plate_combined_shapes),
                    str(plate_path),
                    tolerance=config.tessellation_tolerance,
                )
                plate_file = GeneratedFile(name=plate_path.name, path=plate_path, kind="plate")
                files.insert(0, plate_file)

    zip_path = out_dir / "batch.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f.path, arcname=f.name)
    zip_file = GeneratedFile(name=zip_path.name, path=zip_path, kind="zip")

    return BatchResult(
        batch_id=batch_id,
        output_dir=out_dir,
        files=files,
        plate_file=plate_file,
        zip_file=zip_file,
        warnings=warnings,
    )


def render_label_svg(label_text: str, config: LabelBatchConfig) -> str:
    """Render a 2D SVG preview styled with the configured body and text colors."""
    body_hex = normalize_hex_color(config.body_color)[:7]
    text_hex = normalize_hex_color(config.text_color)[:7]

    with _CAD_LOCK:
        render_opts = _build_render_options(config)
        _, label_area = _build_cullenect_base(config)
        sketch = _render_label_sketch(label_text, label_area, config, render_opts)

        scale = 6.0  # px per mm for crisp preview
        exporter = bd.ExportSVG(scale=scale, margin=2.0)
        exporter.add_layer("Body", fill_color=bd.Color(body_hex), line_weight=0.1)
        exporter.add_layer("Text", fill_color=bd.Color(text_hex), line_weight=0.0)

        with bd.BuildSketch(mode=bd.Mode.PRIVATE) as bg:
            bd.RectangleRounded(float(label_area.X), float(label_area.Y), 0.5)
        exporter.add_shape(bg.sketch, layer="Body")

        if _has_faces(sketch):
            exporter.add_shape(sketch, layer="Text")

        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".svg", delete=True) as tmp:
            exporter.write(tmp.name)
            svg_text = Path(tmp.name).read_text(encoding="utf-8")

    # Normalize SVG root for responsive browser rendering while keeping exact aspect ratio.
    try:
        ET.register_namespace("", "http://www.w3.org/2000/svg")
        root = ET.fromstring(svg_text)
        width_attr = root.attrib.get("width", "")
        height_attr = root.attrib.get("height", "")
        if "viewBox" not in root.attrib and width_attr and height_attr:
            w = float(re.sub(r"[^0-9.]", "", width_attr))
            h = float(re.sub(r"[^0-9.]", "", height_attr))
            root.attrib["viewBox"] = f"0 0 {w:g} {h:g}"
        root.attrib["style"] = "width:100%;height:auto;max-height:140px;display:block;"
        return ET.tostring(root, encoding="unicode")
    except Exception:
        return svg_text


def get_symbol_catalog() -> dict:
    """Return gflabel fragments and electronic symbols for the web UI."""
    frag_list = [
        {"names": list(f.names), "description": f.description}
        for f in fragments.fragment_description_table()
    ]
    elec_list = []
    for sym in fragments.electronic_symbols_manifest():
        elec_list.append(
            {
                "id": sym.get("id", ""),
                "category": sym.get("category", ""),
                "name": sym.get("name", ""),
                "standard": sym.get("standard", ""),
            }
        )
    return {"fragments": frag_list, "symbols": elec_list}

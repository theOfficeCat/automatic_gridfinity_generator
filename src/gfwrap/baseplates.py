"""Optimal multi-tile Gridfinity baseplate planner and OpenSCAD generator."""

from __future__ import annotations

import logging
import math
import subprocess
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .bins import detect_openscad
from .labels import GeneratedFile

logger = logging.getLogger(__name__)

PITCH_MM = 42.0
SNAP_TOL_MM = 0.05

PRINTER_PRESETS: list[dict[str, object]] = [
    {"id": "bambu_a1", "name": "Bambu Lab A1", "bed_x_mm": 256.0, "bed_y_mm": 256.0},
    {"id": "bambu_a1_mini", "name": "Bambu Lab A1 mini", "bed_x_mm": 180.0, "bed_y_mm": 180.0},
    {"id": "bambu_p1_x1", "name": "Bambu Lab P1S / P1P / X1C", "bed_x_mm": 256.0, "bed_y_mm": 256.0},
    {"id": "bambu_h2d", "name": "Bambu Lab H2D", "bed_x_mm": 325.0, "bed_y_mm": 320.0},
    {"id": "prusa_mk4", "name": "Prusa MK4 / MK4S / MK3S+", "bed_x_mm": 250.0, "bed_y_mm": 210.0},
    {"id": "prusa_core_one", "name": "Prusa CORE One", "bed_x_mm": 250.0, "bed_y_mm": 220.0},
    {"id": "prusa_mini", "name": "Prusa MINI+", "bed_x_mm": 180.0, "bed_y_mm": 180.0},
    {"id": "prusa_xl", "name": "Prusa XL", "bed_x_mm": 360.0, "bed_y_mm": 360.0},
    {"id": "ender3", "name": "Creality Ender-3", "bed_x_mm": 220.0, "bed_y_mm": 220.0},
    {"id": "voron_300", "name": "Voron 2.4 / Trident 300", "bed_x_mm": 300.0, "bed_y_mm": 300.0},
    {"id": "voron_350", "name": "Voron 2.4 / Trident 350", "bed_x_mm": 350.0, "bed_y_mm": 350.0},
    {"id": "custom", "name": "Custom bed size", "bed_x_mm": 256.0, "bed_y_mm": 256.0},
]
PRINTER_PRESET_MAP = {str(p["id"]): p for p in PRINTER_PRESETS}


class BaseplateConfig(BaseModel):
    printer: str = "bambu_a1"
    custom_bed_x_mm: float = Field(default=256.0, gt=42.0, le=1000.0)
    custom_bed_y_mm: float = Field(default=256.0, gt=42.0, le=1000.0)
    bed_margin_mm: float = Field(default=4.0, ge=0.0, le=50.0)
    area_x_mm: float = Field(default=500.0, gt=20.0, le=3000.0)
    area_y_mm: float = Field(default=400.0, gt=20.0, le=3000.0)
    clearance_mm: float = Field(default=0.0, ge=0.0, le=20.0)
    align_x: Literal["near", "center", "far"] = "near"
    align_y: Literal["near", "center", "far"] = "near"
    output_format: Literal["3mf", "stl"] = "3mf"

    # Joints / connectors
    connector_type: Literal["clip", "butterfly", "filament", "none"] = "clip"
    connector_position: Literal["center_wall", "intersection", "both"] = "center_wall"
    connector_clip_size: float = Field(default=10.0, ge=6.0, le=20.0)
    connector_tolerance: float = Field(default=0.1, ge=0.0, le=0.5)
    include_connectors_file: bool = True

    # Baseplate structural options
    enable_magnets: bool = False
    magnet_diameter_mm: float = Field(default=6.5, gt=1.0, le=20.0)
    magnet_height_mm: float = Field(default=2.4, gt=0.5, le=10.0)
    corner_screws: bool = False
    center_screw: bool = False
    enable_weight: bool = False
    remove_bottom_taper: bool = False


class AxisSegment(BaseModel):
    mm: float
    full_cells: int
    partial_mm: float
    pos_fill: Literal["near", "center", "far"]


class TilePlacement(BaseModel):
    ix: int
    iy: int
    code: str
    x_mm: float
    y_mm: float
    width_mm: float
    depth_mm: float
    full_x: int
    full_y: int
    partial_x_mm: float
    partial_y_mm: float
    pos_fill_x: Literal["near", "center", "far"]
    pos_fill_y: Literal["near", "center", "far"]


class UniqueTileSpec(BaseModel):
    code: str
    width_mm: float
    depth_mm: float
    full_x: int
    full_y: int
    partial_x_mm: float
    partial_y_mm: float
    pos_fill_x: Literal["near", "center", "far"]
    pos_fill_y: Literal["near", "center", "far"]
    quantity: int
    positions: list[tuple[int, int]]


class ConnectorSummary(BaseModel):
    connector_type: str
    connector_position: str
    straight_wall_count: int
    t_intersection_count: int
    cross_intersection_count: int
    total_count: int


class BaseplatePlan(BaseModel):
    printer_id: str
    printer_name: str
    bed_x_mm: float
    bed_y_mm: float
    usable_x_mm: float
    usable_y_mm: float
    bed_rotated: bool
    area_x_mm: float
    area_y_mm: float
    effective_x_mm: float
    effective_y_mm: float
    full_cells_x: int
    full_cells_y: int
    partial_x_mm: float
    partial_y_mm: float
    nx: int
    ny: int
    total_tiles: int
    unique_tile_count: int
    x_segments: list[AxisSegment]
    y_segments: list[AxisSegment]
    tiles: list[TilePlacement]
    unique_tiles: list[UniqueTileSpec]
    connectors: ConnectorSummary
    warnings: list[str]


@dataclass
class BaseplateBatchResult:
    batch_id: str
    output_dir: Path
    plan: BaseplatePlan
    files: list[GeneratedFile]
    zip_file: GeneratedFile
    warnings: list[str]


def _fmt_num(val: float) -> str:
    rounded = round(val, 2)
    if abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    return f"{rounded:.2f}".rstrip("0").rstrip(".")


def _resolve_bed(config: BaseplateConfig) -> tuple[str, str, float, float]:
    preset = PRINTER_PRESET_MAP.get(config.printer)
    if preset is None or config.printer == "custom":
        return "custom", "Custom bed size", config.custom_bed_x_mm, config.custom_bed_y_mm
    return (
        str(preset["id"]),
        str(preset["name"]),
        float(preset["bed_x_mm"]),
        float(preset["bed_y_mm"]),
    )


def _split_full_and_partial(total_mm: float) -> tuple[int, float]:
    full = int(math.floor(total_mm / PITCH_MM))
    rem = total_mm - full * PITCH_MM
    if rem < SNAP_TOL_MM:
        return full, 0.0
    if PITCH_MM - rem < SNAP_TOL_MM:
        return full + 1, 0.0
    return full, round(rem, 3)


def _distribute_balanced(
    total_cells: int, remainders: list[float], caps: list[int]
) -> list[int]:
    """Distribute integer cells across segments to minimize max(mm) - min(mm)."""
    k = len(remainders)
    counts = [0] * k

    # Give at least 1 full cell to every segment when feasible so seams mate cleanly.
    if total_cells >= k and all(c >= 1 for c in caps):
        for i in range(k):
            counts[i] = 1
        remaining = total_cells - k
    else:
        remaining = total_cells

    while remaining > 0:
        candidates = [i for i in range(k) if counts[i] < caps[i]]
        if not candidates:
            raise ValueError("Internal error: segment capacity exhausted during partitioning.")
        # Always add a cell to the currently shortest segment (tie-break left to right).
        best = min(candidates, key=lambda i: (counts[i] * PITCH_MM + remainders[i], i))
        counts[best] += 1
        remaining -= 1

    return counts


def partition_axis(
    total_mm: float, usable_mm: float, align: Literal["near", "center", "far"]
) -> list[AxisSegment]:
    """Partition an axis into the fewest balanced segments keeping internal seams on 42 mm boundaries."""
    if usable_mm < 20.0:
        raise ValueError(f"Usable bed dimension ({usable_mm:.1f} mm) is too small.")

    full_cells, rem = _split_full_and_partial(total_mm)
    snapped_total = round(full_cells * PITCH_MM + rem, 3)

    if snapped_total <= usable_mm + 1e-6:
        return [
            AxisSegment(
                mm=snapped_total,
                full_cells=full_cells,
                partial_mm=rem,
                pos_fill=align,
            )
        ]

    # Need at least 2 segments. Internal seams stay on exact 42 mm integer boundaries.
    min_k = max(2, int(math.ceil(snapped_total / usable_mm)))
    max_k = max(min_k, full_cells + (2 if rem > 0 else 0) + 1)

    for k in range(min_k, max_k + 1):
        if align == "near":
            rems = [0.0] * (k - 1) + [rem]
            fills: list[Literal["near", "center", "far"]] = ["near"] * k
        elif align == "far":
            rems = [rem] + [0.0] * (k - 1)
            fills = ["far"] + ["near"] * (k - 1)
        else:  # center
            half = round(rem / 2.0, 3)
            rems = [half] + [0.0] * (k - 2) + [round(rem - half, 3)]
            fills = ["far"] + ["near"] * (k - 2) + ["near"]

        caps = [int(math.floor((usable_mm - r + 1e-6) / PITCH_MM)) for r in rems]
        if any(c < 0 for c in caps):
            continue
        if sum(caps) < full_cells:
            continue
        # Reject solutions that would produce an empty segment when avoidable
        if any(c == 0 and r == 0 for c, r in zip(caps, rems)):
            continue
        # Avoid zero-full-cell segments unless total full_cells < k (impossible to avoid)
        if full_cells >= k and any(c < 1 for c in caps):
            continue

        counts = _distribute_balanced(full_cells, rems, caps)
        segments = [
            AxisSegment(
                mm=round(c * PITCH_MM + r, 3),
                full_cells=c,
                partial_mm=r,
                pos_fill=f,
            )
            for c, r, f in zip(counts, rems, fills)
        ]
        # Verify every segment is strictly positive and fits the usable bed.
        if all(0 < s.mm <= usable_mm + 1e-6 for s in segments):
            return segments

    raise ValueError(
        f"Cannot fit {total_mm:.1f} mm onto usable bed dimension {usable_mm:.1f} mm "
        "on 42 mm grid boundaries."
    )


def _spread_score(x_segs: list[AxisSegment], y_segs: list[AxisSegment]) -> float:
    x_spread = max(s.mm for s in x_segs) - min(s.mm for s in x_segs)
    y_spread = max(s.mm for s in y_segs) - min(s.mm for s in y_segs)
    return x_spread + y_spread


def _tile_code(index: int) -> str:
    # 0 -> A, 25 -> Z, 26 -> AA, ...
    code = ""
    n = index + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        code = chr(ord("A") + rem) + code
    return code


def plan_baseplate(config: BaseplateConfig) -> BaseplatePlan:
    """Compute the optimal tile layout, deduplicated unique prints, and exact joint counts."""
    printer_id, printer_name, bed_x, bed_y = _resolve_bed(config)
    usable_x = bed_x - config.bed_margin_mm
    usable_y = bed_y - config.bed_margin_mm
    if usable_x < 42.0 or usable_y < 42.0:
        raise ValueError(
            f"Usable bed size ({usable_x:.1f} × {usable_y:.1f} mm after {config.bed_margin_mm:.1f} mm margin) "
            "must be at least 42 × 42 mm."
        )

    eff_x = config.area_x_mm - config.clearance_mm
    eff_y = config.area_y_mm - config.clearance_mm
    if eff_x < 20.0 or eff_y < 20.0:
        raise ValueError("Effective installation area (after clearance) must be at least 20 × 20 mm.")

    # Evaluate normal and rotated bed orientations; pick fewest prints, then most balanced.
    x_norm = partition_axis(eff_x, usable_x, config.align_x)
    y_norm = partition_axis(eff_y, usable_y, config.align_y)
    best = (len(x_norm) * len(y_norm), _spread_score(x_norm, y_norm), False, x_norm, y_norm, usable_x, usable_y)

    if abs(usable_x - usable_y) > 0.01:
        x_rot = partition_axis(eff_x, usable_y, config.align_x)
        y_rot = partition_axis(eff_y, usable_x, config.align_y)
        cand = (len(x_rot) * len(y_rot), _spread_score(x_rot, y_rot), True, x_rot, y_rot, usable_y, usable_x)
        if (cand[0], round(cand[1], 3)) < (best[0], round(best[1], 3)):
            best = cand

    _, _, bed_rotated, x_segs, y_segs, eff_usable_x, eff_usable_y = best
    nx = len(x_segs)
    ny = len(y_segs)
    full_x, part_x = _split_full_and_partial(eff_x)
    full_y, part_y = _split_full_and_partial(eff_y)

    # Deduplicate identical tiles into codes A, B, C...
    unique_map: dict[tuple, UniqueTileSpec] = {}
    tiles: list[TilePlacement] = []

    y_pos = 0.0
    for iy, y_seg in enumerate(y_segs):
        x_pos = 0.0
        for ix, x_seg in enumerate(x_segs):
            pf_x = x_seg.pos_fill if x_seg.partial_mm > 0 else "near"
            pf_y = y_seg.pos_fill if y_seg.partial_mm > 0 else "near"
            key = (round(x_seg.mm, 2), round(y_seg.mm, 2), pf_x, pf_y)
            if key not in unique_map:
                code = _tile_code(len(unique_map))
                unique_map[key] = UniqueTileSpec(
                    code=code,
                    width_mm=x_seg.mm,
                    depth_mm=y_seg.mm,
                    full_x=x_seg.full_cells,
                    full_y=y_seg.full_cells,
                    partial_x_mm=x_seg.partial_mm,
                    partial_y_mm=y_seg.partial_mm,
                    pos_fill_x=pf_x,
                    pos_fill_y=pf_y,
                    quantity=0,
                    positions=[],
                )
            u = unique_map[key]
            u.quantity += 1
            u.positions.append((ix, iy))
            tiles.append(
                TilePlacement(
                    ix=ix,
                    iy=iy,
                    code=u.code,
                    x_mm=round(x_pos, 3),
                    y_mm=round(y_pos, 3),
                    width_mm=x_seg.mm,
                    depth_mm=y_seg.mm,
                    full_x=x_seg.full_cells,
                    full_y=y_seg.full_cells,
                    partial_x_mm=x_seg.partial_mm,
                    partial_y_mm=y_seg.partial_mm,
                    pos_fill_x=pf_x,
                    pos_fill_y=pf_y,
                )
            )
            x_pos += x_seg.mm
        y_pos += y_seg.mm

    unique_tiles = list(unique_map.values())
    total_tiles = nx * ny

    # Compute exact connector counts along internal seams (full 1x1 cells only).
    straight = 0
    t_inter = 0
    cross_inter = 0
    if total_tiles > 1 and config.connector_type != "none":
        if config.connector_position in {"center_wall", "both"}:
            # Each vertical seam crosses full_y full cells; each horizontal seam crosses full_x full cells.
            straight = (nx - 1) * full_y + (ny - 1) * full_x
        if config.connector_position in {"intersection", "both"}:
            cross_inter = (nx - 1) * (ny - 1)
            # Outer endpoints of internal seams only get a T-intersection clip on full-cell borders.
            v_ends = 0
            if y_segs[0].partial_mm == 0 or y_segs[0].pos_fill == "near":
                v_ends += 1
            if y_segs[-1].partial_mm == 0 or y_segs[-1].pos_fill == "far":
                v_ends += 1
            h_ends = 0
            if x_segs[0].partial_mm == 0 or x_segs[0].pos_fill == "near":
                h_ends += 1
            if x_segs[-1].partial_mm == 0 or x_segs[-1].pos_fill == "far":
                h_ends += 1
            t_inter = (nx - 1) * v_ends + (ny - 1) * h_ends

    warnings: list[str] = []
    if config.connector_type in {"butterfly", "filament"} and total_tiles > 1:
        warnings.append(
            f"Upstream Gridfinity Extended notes that '{config.connector_type}' connectors "
            "are experimental; 'clip' connectors are recommended."
        )
    if config.connector_type == "filament" and total_tiles > 1:
        warnings.append("Filament pin joints use short pieces of filament (no separate connector plate needed).")
    if total_tiles > 1 and straight + t_inter + cross_inter == 0 and config.connector_type != "none":
        warnings.append("No full-cell internal seams exist for joint connectors.")

    return BaseplatePlan(
        printer_id=printer_id,
        printer_name=printer_name,
        bed_x_mm=bed_x,
        bed_y_mm=bed_y,
        usable_x_mm=eff_usable_x,
        usable_y_mm=eff_usable_y,
        bed_rotated=bed_rotated,
        area_x_mm=config.area_x_mm,
        area_y_mm=config.area_y_mm,
        effective_x_mm=round(eff_x, 3),
        effective_y_mm=round(eff_y, 3),
        full_cells_x=full_x,
        full_cells_y=full_y,
        partial_x_mm=part_x,
        partial_y_mm=part_y,
        nx=nx,
        ny=ny,
        total_tiles=total_tiles,
        unique_tile_count=len(unique_tiles),
        x_segments=x_segs,
        y_segments=y_segs,
        tiles=tiles,
        unique_tiles=unique_tiles,
        connectors=ConnectorSummary(
            connector_type=config.connector_type if total_tiles > 1 else "none",
            connector_position=config.connector_position,
            straight_wall_count=straight,
            t_intersection_count=t_inter,
            cross_intersection_count=cross_inter,
            total_count=straight + t_inter + cross_inter,
        ),
        warnings=warnings,
    )


def render_plan_svg(plan: BaseplatePlan) -> str:
    """Render an SVG assembly diagram showing tiles, 42 mm grid, partial edges, and joints."""
    max_w, max_h = 680.0, 320.0
    pad = 26.0
    scale = min((max_w - 2 * pad) / plan.effective_x_mm, (max_h - 2 * pad) / plan.effective_y_mm)
    draw_w = plan.effective_x_mm * scale
    draw_h = plan.effective_y_mm * scale
    vb_w = draw_w + 2 * pad
    vb_h = draw_h + 2 * pad

    palette = ["#eef4f1", "#edf1f8", "#f7f1e8", "#f4edf5", "#eaf4f6", "#f5f3e6"]
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb_w:.1f} {vb_h:.1f}" '
        f'style="width:100%;height:auto;max-height:320px;display:block;font-family:system-ui,sans-serif;">'
    ]
    # Background
    parts.append(
        f'<rect x="0" y="0" width="{vb_w:.1f}" height="{vb_h:.1f}" fill="#faf9f6" rx="8"/>'
    )

    code_order = {u.code: i for i, u in enumerate(plan.unique_tiles)}

    # Draw tiles (flip Y visually so y=0 is bottom)
    for t in plan.tiles:
        tx = pad + t.x_mm * scale
        ty = pad + (plan.effective_y_mm - t.y_mm - t.depth_mm) * scale
        tw = t.width_mm * scale
        th = t.depth_mm * scale
        fill = palette[code_order[t.code] % len(palette)]
        parts.append(
            f'<rect x="{tx:.2f}" y="{ty:.2f}" width="{tw:.2f}" height="{th:.2f}" '
            f'fill="{fill}" stroke="#33403b" stroke-width="1.6"/>'
        )

        # Shade partial X / Y edge strips
        if t.partial_x_mm > 0:
            pw = t.partial_x_mm * scale
            px = tx if t.pos_fill_x == "far" else (tx + tw - pw)
            parts.append(
                f'<rect x="{px:.2f}" y="{ty:.2f}" width="{pw:.2f}" height="{th:.2f}" '
                f'fill="#d94e28" fill-opacity="0.16"/>'
            )
        if t.partial_y_mm > 0:
            ph = t.partial_y_mm * scale
            # pos_fill_y=="far" puts partial at y=0 (visual bottom); "near" puts partial at y=depth (visual top)
            py = (ty + th - ph) if t.pos_fill_y == "far" else ty
            parts.append(
                f'<rect x="{tx:.2f}" y="{py:.2f}" width="{tw:.2f}" height="{ph:.2f}" '
                f'fill="#d94e28" fill-opacity="0.16"/>'
            )

        # Draw internal 42 mm grid lines
        x_start = t.partial_x_mm if (t.partial_x_mm > 0 and t.pos_fill_x == "far") else 0.0
        for cx in range(1, t.full_x + (1 if t.partial_x_mm > 0 else 0)):
            lx = tx + (x_start + (cx - (1 if x_start > 0 else 0)) * PITCH_MM) * scale
            if tx + 1.0 < lx < tx + tw - 1.0:
                parts.append(
                    f'<line x1="{lx:.2f}" y1="{ty:.2f}" x2="{lx:.2f}" y2="{ty + th:.2f}" '
                    f'stroke="#7e8d87" stroke-width="0.6" stroke-dasharray="3,2"/>'
                )

        y_start = t.partial_y_mm if (t.partial_y_mm > 0 and t.pos_fill_y == "far") else 0.0
        for cy in range(1, t.full_y + (1 if t.partial_y_mm > 0 else 0)):
            ly = ty + th - (y_start + (cy - (1 if y_start > 0 else 0)) * PITCH_MM) * scale
            if ty + 1.0 < ly < ty + th - 1.0:
                parts.append(
                    f'<line x1="{tx:.2f}" y1="{ly:.2f}" x2="{tx + tw:.2f}" y2="{ly:.2f}" '
                    f'stroke="#7e8d87" stroke-width="0.6" stroke-dasharray="3,2"/>'
                )

        # Tile label
        cx_lbl = tx + tw / 2.0
        cy_lbl = ty + th / 2.0
        fs_code = max(10.0, min(20.0, min(tw, th) * 0.28))
        fs_sub = max(8.0, min(11.5, min(tw, th) * 0.14))
        parts.append(
            f'<text x="{cx_lbl:.1f}" y="{cy_lbl - fs_sub * 0.3:.1f}" '
            f'text-anchor="middle" dominant-baseline="middle" '
            f'font-size="{fs_code:.1f}" font-weight="700" fill="#1f2523">{escape(t.code)}</text>'
        )
        if tw >= 52 and th >= 36:
            parts.append(
                f'<text x="{cx_lbl:.1f}" y="{cy_lbl + fs_code * 0.65:.1f}" '
                f'text-anchor="middle" dominant-baseline="middle" '
                f'font-size="{fs_sub:.1f}" fill="#4a5752">{_fmt_num(t.width_mm)}×{_fmt_num(t.depth_mm)} mm</text>'
            )

    # Highlight joint seams with orange dots
    if plan.total_tiles > 1 and plan.connectors.connector_type != "none":
        seam_xs = []
        acc = 0.0
        for s in plan.x_segments[:-1]:
            acc += s.mm
            seam_xs.append(acc)
        seam_ys = []
        acc = 0.0
        for s in plan.y_segments[:-1]:
            acc += s.mm
            seam_ys.append(acc)

        if plan.connectors.connector_position in {"center_wall", "both"}:
            y_off = plan.y_segments[0].partial_mm if plan.y_segments[0].pos_fill == "far" else 0.0
            for sx in seam_xs:
                for cy in range(plan.full_cells_y):
                    my = pad + (plan.effective_y_mm - (y_off + (cy + 0.5) * PITCH_MM)) * scale
                    mx = pad + sx * scale
                    parts.append(f'<circle cx="{mx:.2f}" cy="{my:.2f}" r="3.2" fill="#d94e28"/>')
            x_off = plan.x_segments[0].partial_mm if plan.x_segments[0].pos_fill == "far" else 0.0
            for sy in seam_ys:
                for cx in range(plan.full_cells_x):
                    mx = pad + (x_off + (cx + 0.5) * PITCH_MM) * scale
                    my = pad + (plan.effective_y_mm - sy) * scale
                    parts.append(f'<circle cx="{mx:.2f}" cy="{my:.2f}" r="3.2" fill="#d94e28"/>')

    # Dimension labels
    parts.append(
        f'<text x="{pad + draw_w / 2.0:.1f}" y="{pad - 9:.1f}" text-anchor="middle" '
        f'font-size="11" font-weight="600" fill="#4a5752">{_fmt_num(plan.effective_x_mm)} mm ({plan.full_cells_x}U'
        + (f' + {_fmt_num(plan.partial_x_mm)} mm' if plan.partial_x_mm > 0 else "")
        + ")</text>"
    )
    parts.append(
        f'<text x="{pad - 10:.1f}" y="{pad + draw_h / 2.0:.1f}" text-anchor="middle" '
        f'font-size="11" font-weight="600" fill="#4a5752" '
        f'transform="rotate(-90 {pad - 10:.1f} {pad + draw_h / 2.0:.1f})">'
        f'{_fmt_num(plan.effective_y_mm)} mm ({plan.full_cells_y}U'
        + (f' + {_fmt_num(plan.partial_y_mm)} mm' if plan.partial_y_mm > 0 else "")
        + ")</text>"
    )

    parts.append("</svg>")
    return "".join(parts)


def _scad_str(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _build_tile_defines(tile: UniqueTileSpec, plan: BaseplatePlan, config: BaseplateConfig) -> list[str]:
    use_conn = plan.total_tiles > 1 and config.connector_type != "none"
    defines = [
        f"Width=[0,{_fmt_num(tile.width_mm)}]",
        f"Depth=[0,{_fmt_num(tile.depth_mm)}]",
        'oversize_method="fill"',
        f"position_fill_grid_x={_scad_str(tile.pos_fill_x)}",
        f"position_fill_grid_y={_scad_str(tile.pos_fill_y)}",
        'build_plate_enabled="disabled"',
        'Render_Position="center"',
        f"Enable_Magnets={'true' if config.enable_magnets else 'false'}",
        f"Magnet_Size=[{_fmt_num(config.magnet_diameter_mm)},{_fmt_num(config.magnet_height_mm)}]",
        f"Corner_Screw_Enabled={'true' if config.corner_screws else 'false'}",
        f"Center_Screw_Enabled={'true' if config.center_screw else 'false'}",
        f"Enable_Weight={'true' if config.enable_weight else 'false'}",
        f"Remove_Bottom_Taper={'true' if config.remove_bottom_taper else 'false'}",
        f"Connector_Position={_scad_str(config.connector_position)}",
        f"Connector_Clip_Enabled={'true' if (use_conn and config.connector_type == 'clip') else 'false'}",
        f"Connector_Clip_Size={_fmt_num(config.connector_clip_size)}",
        f"Connector_Clip_Tolerance={_fmt_num(config.connector_tolerance)}",
        f"Connector_Butterfly_Enabled={'true' if (use_conn and config.connector_type == 'butterfly') else 'false'}",
        f"Connector_Butterfly_Tolerance={_fmt_num(config.connector_tolerance)}",
        f"Connector_Filament_Enabled={'true' if (use_conn and config.connector_type == 'filament') else 'false'}",
    ]
    return defines


def _build_connectors_scad(
    plan: BaseplatePlan, config: BaseplateConfig, vendor_dir: Path | None = None
) -> str:
    """Generate a standalone OpenSCAD file laying out the exact required connectors."""
    c = plan.connectors
    items: list[str] = []
    spacing = max(14.0, config.connector_clip_size + 4.0)
    cols = max(1, int(math.floor((plan.usable_x_mm - 6.0) / spacing)))

    idx = 0
    if config.connector_type == "clip":
        for _ in range(c.straight_wall_count):
            r, col = divmod(idx, cols)
            items.append(
                f"translate([{col * spacing:.2f},{r * spacing:.2f},0]) "
                f"ClipConnector(size={_fmt_num(config.connector_clip_size)}, "
                f"clearance={_fmt_num(config.connector_tolerance)}, straightWall=true);"
            )
            idx += 1
        for _ in range(c.t_intersection_count):
            r, col = divmod(idx, cols)
            items.append(
                f"translate([{col * spacing:.2f},{r * spacing:.2f},0]) "
                f"ClipConnector(size={_fmt_num(config.connector_clip_size)}, "
                f"clearance={_fmt_num(config.connector_tolerance)}, straightIntersection=true);"
            )
            idx += 1
        for _ in range(c.cross_intersection_count):
            r, col = divmod(idx, cols)
            items.append(
                f"translate([{col * spacing:.2f},{r * spacing:.2f},0]) "
                f"ClipConnector(size={_fmt_num(config.connector_clip_size)}, "
                f"clearance={_fmt_num(config.connector_tolerance)}, fullIntersection=true);"
            )
            idx += 1
    elif config.connector_type == "butterfly":
        for _ in range(c.total_count):
            r, col = divmod(idx, cols)
            items.append(
                f"translate([{col * spacing:.2f},{r * spacing:.2f},0]) "
                f"ButterFlyConnector(size=[{5 - config.connector_tolerance:.2f},"
                f"{4 - config.connector_tolerance:.2f},{1.5 - config.connector_tolerance:.2f}], r=0.1);"
            )
            idx += 1

    prefix = f"{vendor_dir.as_posix()}/" if vendor_dir is not None else ""
    body = "\n".join(items)
    return (
        f"include <{prefix}modules/gridfinity_constants.scad>\n"
        f"use <{prefix}modules/module_gridfinity_block.scad>\n"
        f"use <{prefix}modules/module_gridfinity_frame_connectors.scad>\n"
        "$fa = 6;\n$fs = 0.1;\n"
        "set_environment(width=1, depth=1, pitch=[42,42,7])\n"
        "union() {\n"
        f"{body}\n"
        "}\n"
    )


def _format_layout_txt(plan: BaseplatePlan, config: BaseplateConfig) -> str:
    lines = [
        "Gridfinity Baseplate Layout Plan",
        "================================",
        f"Printer: {plan.printer_name} ({_fmt_num(plan.bed_x_mm)} x {_fmt_num(plan.bed_y_mm)} mm)",
        f"Usable bed: {_fmt_num(plan.usable_x_mm)} x {_fmt_num(plan.usable_y_mm)} mm"
        + (" (rotated 90 deg)" if plan.bed_rotated else ""),
        f"Installation area: {_fmt_num(plan.area_x_mm)} x {_fmt_num(plan.area_y_mm)} mm"
        f" (effective: {_fmt_num(plan.effective_x_mm)} x {_fmt_num(plan.effective_y_mm)} mm)",
        f"Grid: {plan.full_cells_x}U"
        + (f" + {_fmt_num(plan.partial_x_mm)} mm partial" if plan.partial_x_mm > 0 else "")
        + f"  x  {plan.full_cells_y}U"
        + (f" + {_fmt_num(plan.partial_y_mm)} mm partial" if plan.partial_y_mm > 0 else ""),
        f"Total prints: {plan.total_tiles} tiles ({plan.unique_tile_count} unique files)",
        "",
        "Unique Tiles to Print:",
    ]
    for u in plan.unique_tiles:
        pos_str = ", ".join(f"({x},{y})" for x, y in u.positions)
        lines.append(
            f"  Tile {u.code}: {_fmt_num(u.width_mm)} x {_fmt_num(u.depth_mm)} mm "
            f"({u.full_x}x{u.full_y}U"
            + (f", partial {_fmt_num(u.partial_x_mm)}x{_fmt_num(u.partial_y_mm)} mm" if (u.partial_x_mm or u.partial_y_mm) else "")
            + f")  -> print x{u.quantity}  [positions: {pos_str}]"
        )
    lines.append("")
    lines.append("Assembly Grid (top row = back / max Y, bottom row = front / Y=0):")
    grid: dict[tuple[int, int], str] = {(t.ix, t.iy): t.code for t in plan.tiles}
    for iy in range(plan.ny - 1, -1, -1):
        lines.append("  " + "  ".join(f"[{grid[(ix, iy)]}]" for ix in range(plan.nx)))
    lines.append("")
    c = plan.connectors
    lines.append(f"Joints / Connectors: {c.connector_type} ({c.connector_position})")
    if c.total_count > 0:
        lines.append(f"  Straight wall clips: {c.straight_wall_count}")
        if c.t_intersection_count:
            lines.append(f"  T-intersection clips: {c.t_intersection_count}")
        if c.cross_intersection_count:
            lines.append(f"  Cross intersection clips: {c.cross_intersection_count}")
        lines.append(f"  Total connectors needed: {c.total_count}")
    return "\n".join(lines) + "\n"


def _run_openscad(info, scad_path: Path, out_path: Path, defines: list[str] | None = None, cwd: Path | None = None) -> None:
    cmd: list[str] = [str(info.binary)]
    if info.supports_manifold:
        cmd.append("--backend=manifold")
    if info.supports_textmetrics:
        cmd.append("--enable=textmetrics")
    cmd.extend(["-o", str(out_path)])
    if defines:
        for d in defines:
            cmd.extend(["-D", d])
    cmd.append(str(scad_path))

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=240,
        cwd=str(cwd or scad_path.parent),
    )
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-1200:]
        raise RuntimeError(f"OpenSCAD failed for {out_path.name} (exit {proc.returncode}): {err_tail}")
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise RuntimeError(f"OpenSCAD produced an empty file for {out_path.name}.")


def generate_baseplate_batch(
    config: BaseplateConfig, output_root: Path
) -> BaseplateBatchResult:
    """Plan and generate all unique baseplate tile files, optional connectors plate, and layout plan."""
    info = detect_openscad()
    if info.binary is None:
        raise RuntimeError(
            "OpenSCAD binary not found. Run ./scripts/setup_assets.sh to install the OpenSCAD snapshot."
        )
    baseplate_scad = info.scad_path.parent / "gridfinity_baseplate.scad"
    if not baseplate_scad.is_file():
        raise RuntimeError(
            f"Gridfinity Extended baseplate SCAD not found at {baseplate_scad}. Run ./scripts/setup_assets.sh."
        )

    plan = plan_baseplate(config)
    warnings = list(plan.warnings)
    if not info.supports_manifold:
        warnings.append(
            f"Detected OpenSCAD ({info.version}) may not support --backend=manifold."
        )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    batch_id = f"baseplates_{timestamp}_{uuid.uuid4().hex[:6]}"
    out_dir = output_root / batch_id
    out_dir.mkdir(parents=True, exist_ok=True)

    ext = config.output_format
    files: list[GeneratedFile] = []

    for u in plan.unique_tiles:
        fname = (
            f"tile_{u.code}_{u.full_x}x{u.full_y}u_"
            f"{_fmt_num(u.width_mm)}x{_fmt_num(u.depth_mm)}mm_x{u.quantity}.{ext}"
        )
        out_path = out_dir / fname
        defines = _build_tile_defines(u, plan, config)
        logger.info("Rendering baseplate tile %s", fname)
        _run_openscad(info, baseplate_scad, out_path, defines=defines, cwd=baseplate_scad.parent)
        files.append(GeneratedFile(name=fname, path=out_path, kind="individual"))

    # Generate connectors plate when requested and applicable.
    if (
        plan.total_tiles > 1
        and config.include_connectors_file
        and config.connector_type in {"clip", "butterfly"}
        and plan.connectors.total_count > 0
    ):
        conn_name = f"connectors_{config.connector_type}_x{plan.connectors.total_count}.{ext}"
        conn_out = out_dir / conn_name
        scad_code = _build_connectors_scad(plan, config, vendor_dir=baseplate_scad.parent)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".scad", dir=str(out_dir), delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write(scad_code)
            tmp_scad = Path(tmp.name)
        try:
            logger.info("Rendering connectors plate %s", conn_name)
            _run_openscad(info, tmp_scad, conn_out, cwd=baseplate_scad.parent)
        finally:
            tmp_scad.unlink(missing_ok=True)
        files.append(GeneratedFile(name=conn_name, path=conn_out, kind="plate"))

    plan_path = out_dir / "layout_plan.txt"
    plan_path.write_text(_format_layout_txt(plan, config), encoding="utf-8")
    files.append(GeneratedFile(name=plan_path.name, path=plan_path, kind="individual"))

    zip_path = out_dir / "batch.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f.path, arcname=f.name)
    zip_file = GeneratedFile(name=zip_path.name, path=zip_path, kind="zip")

    return BaseplateBatchResult(
        batch_id=batch_id,
        output_dir=out_dir,
        plan=plan,
        files=files,
        zip_file=zip_file,
        warnings=warnings,
    )

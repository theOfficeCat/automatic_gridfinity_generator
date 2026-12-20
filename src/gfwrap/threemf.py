"""Pure-Python Core 3MF multi-color writer compatible with Bambu Studio, OrcaSlicer, and PrusaSlicer."""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

NS_3MF = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>
"""
RELS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")


def normalize_hex_color(color: str) -> str:
    """Normalize '#RRGGBB' or '#RRGGBBAA' to uppercase '#RRGGBBAA'."""
    match = HEX_COLOR_RE.match(color.strip())
    if not match:
        raise ValueError(f"Invalid hex color: {color!r}. Expected #RRGGBB or #RRGGBBAA.")
    rgb = match.group(1).upper()
    alpha = (match.group(2) or "FF").upper()
    return f"#{rgb}{alpha}"


@dataclass(frozen=True)
class MaterialSpec:
    name: str
    color_hex: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "color_hex", normalize_hex_color(self.color_hex))


@dataclass
class MeshData:
    vertices: list[tuple[float, float, float]] = field(default_factory=list)
    triangles: list[tuple[int, int, int]] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.vertices or not self.triangles


@dataclass
class PartMesh:
    name: str
    mesh: MeshData
    material_index: int = 0


@dataclass
class AssemblyItem:
    name: str
    parts: list[PartMesh]
    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)


def _fmt_float(value: float) -> str:
    # Avoid "-0" and excessive trailing zeros while retaining precision
    rounded = round(value, 5)
    if rounded == 0.0:
        return "0"
    text = f"{rounded:.5f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def shape_to_mesh(shape, tolerance: float = 0.05, angular_tolerance: float = 0.1) -> MeshData:
    """Tessellate a build123d Shape/Solid/Compound into a watertight, welded MeshData."""
    vertices: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int]] = []
    vertex_map: dict[tuple[float, float, float], int] = {}
    seen_tris: set[tuple[int, int, int]] = set()

    if shape is None:
        return MeshData()

    solids = []
    if hasattr(shape, "solids"):
        try:
            solids = list(shape.solids())
        except Exception:
            solids = []
    if not solids:
        solids = [shape]

    for solid in solids:
        if hasattr(solid, "wrapped") and solid.wrapped is None:
            continue
        try:
            verts, tris = solid.tessellate(tolerance, angular_tolerance)
        except TypeError:
            verts, tris = solid.tessellate(tolerance)
        if not verts or not tris:
            continue

        # Weld coincident vertices across B-Rep faces so the resulting 3MF mesh
        # is watertight/manifold (prevents slicer auto-repair from filling holes).
        local_to_welded: list[int] = []
        for v in verts:
            vx, vy, vz = float(v.X), float(v.Y), float(v.Z)
            key = (round(vx, 4), round(vy, 4), round(vz, 4))
            idx = vertex_map.get(key)
            if idx is None:
                idx = len(vertices)
                vertex_map[key] = idx
                vertices.append((vx, vy, vz))
            local_to_welded.append(idx)

        for tri in tris:
            i0 = local_to_welded[int(tri[0])]
            i1 = local_to_welded[int(tri[1])]
            i2 = local_to_welded[int(tri[2])]
            if i0 == i1 or i1 == i2 or i0 == i2:
                continue
            tri_tuple = (i0, i1, i2)
            if tri_tuple in seen_tris:
                continue
            seen_tris.add(tri_tuple)
            triangles.append(tri_tuple)

    return MeshData(vertices=vertices, triangles=triangles)


def write_3mf(
    path: Path,
    materials: list[MaterialSpec],
    items: list[AssemblyItem],
    title: str | None = None,
) -> None:
    """Write a Core 3MF archive with basematerials and per-object component assemblies."""
    if not materials:
        raise ValueError("At least one MaterialSpec is required.")
    if not items:
        raise ValueError("At least one AssemblyItem is required.")

    ET.register_namespace("", NS_3MF)
    model_el = ET.Element(
        f"{{{NS_3MF}}}model",
        {"unit": "millimeter", "xml:lang": "en-US"},
    )
    if title:
        meta_el = ET.SubElement(model_el, f"{{{NS_3MF}}}metadata", {"name": "Title"})
        meta_el.text = title

    resources_el = ET.SubElement(model_el, f"{{{NS_3MF}}}resources")
    basemat_id = 1
    basemat_el = ET.SubElement(
        resources_el, f"{{{NS_3MF}}}basematerials", {"id": str(basemat_id)}
    )
    for mat in materials:
        ET.SubElement(
            basemat_el,
            f"{{{NS_3MF}}}base",
            {"name": mat.name, "displaycolor": mat.color_hex},
        )

    build_el = ET.SubElement(model_el, f"{{{NS_3MF}}}build")
    next_id = 2
    items_written = 0

    for item in items:
        part_ids: list[int] = []
        for part in item.parts:
            if part.mesh.is_empty:
                continue
            if not (0 <= part.material_index < len(materials)):
                raise ValueError(
                    f"material_index {part.material_index} out of range for {len(materials)} materials."
                )
            obj_id = next_id
            next_id += 1
            obj_el = ET.SubElement(
                resources_el,
                f"{{{NS_3MF}}}object",
                {
                    "id": str(obj_id),
                    "type": "model",
                    "name": part.name,
                    "pid": str(basemat_id),
                    "pindex": str(part.material_index),
                },
            )
            mesh_el = ET.SubElement(obj_el, f"{{{NS_3MF}}}mesh")
            verts_el = ET.SubElement(mesh_el, f"{{{NS_3MF}}}vertices")
            for vx, vy, vz in part.mesh.vertices:
                ET.SubElement(
                    verts_el,
                    f"{{{NS_3MF}}}vertex",
                    {
                        "x": _fmt_float(vx),
                        "y": _fmt_float(vy),
                        "z": _fmt_float(vz),
                    },
                )
            tris_el = ET.SubElement(mesh_el, f"{{{NS_3MF}}}triangles")
            for v1, v2, v3 in part.mesh.triangles:
                ET.SubElement(
                    tris_el,
                    f"{{{NS_3MF}}}triangle",
                    {
                        "v1": str(v1),
                        "v2": str(v2),
                        "v3": str(v3),
                        "pid": str(basemat_id),
                        "pindex": str(part.material_index),
                    },
                )
            part_ids.append(obj_id)

        if not part_ids:
            continue

        assembly_id = next_id
        next_id += 1
        assembly_el = ET.SubElement(
            resources_el,
            f"{{{NS_3MF}}}object",
            {
                "id": str(assembly_id),
                "type": "model",
                "name": item.name,
            },
        )
        components_el = ET.SubElement(assembly_el, f"{{{NS_3MF}}}components")
        for pid in part_ids:
            ET.SubElement(
                components_el,
                f"{{{NS_3MF}}}component",
                {"objectid": str(pid)},
            )

        tx, ty, tz = item.translation
        transform = f"1 0 0 0 1 0 0 0 1 {_fmt_float(tx)} {_fmt_float(ty)} {_fmt_float(tz)}"
        ET.SubElement(
            build_el,
            f"{{{NS_3MF}}}item",
            {"objectid": str(assembly_id), "transform": transform},
        )
        items_written += 1

    if items_written == 0:
        raise ValueError("No non-empty mesh parts to write to 3MF.")

    xml_bytes = ET.tostring(model_el, encoding="utf-8", xml_declaration=True)

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("3D/3dmodel.model", xml_bytes)

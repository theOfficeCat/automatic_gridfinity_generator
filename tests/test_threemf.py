import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from gfwrap.threemf import (
    NS_3MF,
    AssemblyItem,
    MaterialSpec,
    MeshData,
    PartMesh,
    normalize_hex_color,
    write_3mf,
)


def _triangle_cube() -> MeshData:
    verts = [
        (0, 0, 0),
        (1, 0, 0),
        (1, 1, 0),
        (0, 1, 0),
        (0, 0, 1),
        (1, 0, 1),
        (1, 1, 1),
        (0, 1, 1),
    ]
    tris = [
        (0, 2, 1), (0, 3, 2),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (2, 3, 7), (2, 7, 6),
        (0, 4, 7), (0, 7, 3),
        (1, 2, 6), (1, 6, 5),
    ]
    return MeshData(vertices=verts, triangles=tris)


def test_normalize_hex_color():
    assert normalize_hex_color("#000000") == "#000000FF"
    assert normalize_hex_color("ffffff") == "#FFFFFFFF"
    assert normalize_hex_color("#112233aa") == "#112233AA"


def test_write_3mf_structure_and_materials(tmp_path: Path):
    out = tmp_path / "test_multi.3mf"
    mats = [MaterialSpec("Black", "#000000"), MaterialSpec("White", "#FFFFFF")]
    mesh = _triangle_cube()
    items = [
        AssemblyItem(
            name="label_1",
            parts=[PartMesh("Body", mesh, 0), PartMesh("Text", mesh, 1)],
            translation=(0.0, 0.0, 0.0),
        ),
        AssemblyItem(
            name="label_2",
            parts=[PartMesh("Body", mesh, 0), PartMesh("Text", mesh, 1)],
            translation=(40.0, 0.0, 0.0),
        ),
    ]
    write_3mf(out, mats, items, title="Test Plate")

    assert out.is_file()
    with zipfile.ZipFile(out, "r") as zf:
        names = set(zf.namelist())
        assert {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"} <= names
        root = ET.fromstring(zf.read("3D/3dmodel.model"))

    ns = {"m": NS_3MF}
    bases = root.findall(".//m:basematerials/m:base", ns)
    assert [(b.attrib["name"], b.attrib["displaycolor"]) for b in bases] == [
        ("Black", "#000000FF"),
        ("White", "#FFFFFFFF"),
    ]

    build_items = root.findall(".//m:build/m:item", ns)
    assert len(build_items) == 2
    assert build_items[1].attrib["transform"] == "1 0 0 0 1 0 0 0 1 40 0 0"

    objects_by_id = {obj.attrib["id"]: obj for obj in root.findall(".//m:resources/m:object", ns)}
    for bi in build_items:
        asm = objects_by_id[bi.attrib["objectid"]]
        comps = asm.findall(".//m:components/m:component", ns)
        assert len(comps) == 2
        part_objs = [objects_by_id[c.attrib["objectid"]] for c in comps]
        assert {(p.attrib["name"], p.attrib["pindex"]) for p in part_objs} == {
            ("Body", "0"),
            ("Text", "1"),
        }

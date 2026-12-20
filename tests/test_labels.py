import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from gfwrap.labels import LabelBatchConfig, generate_label_batch, render_label_svg
from gfwrap.threemf import NS_3MF


def _assert_3mf_manifold(path: Path) -> None:
    import lib3mf

    wrapper = lib3mf.get_wrapper()
    model = wrapper.CreateModel()
    reader = model.QueryReader("3mf")
    reader.ReadFromBuffer(list(path.read_bytes()))
    it = model.GetMeshObjects()
    count = 0
    while it.MoveNext():
        mesh = it.GetCurrentMeshObject()
        count += 1
        assert mesh.IsManifoldAndOriented(), (
            f"Mesh '{mesh.GetName()}' in {path.name} is not manifold and oriented"
        )
    assert count > 0, f"No mesh objects found in {path.name}"


def _inspect_3mf_parts(path: Path) -> tuple[list[tuple[str, str]], dict[str, int]]:
    with zipfile.ZipFile(path, "r") as zf:
        root = ET.fromstring(zf.read("3D/3dmodel.model"))
    ns = {"m": NS_3MF}
    bases = [
        (b.attrib["name"], b.attrib["displaycolor"])
        for b in root.findall(".//m:basematerials/m:base", ns)
    ]
    tri_counts: dict[str, int] = {}
    for obj in root.findall(".//m:resources/m:object", ns):
        tris = obj.findall(".//m:mesh/m:triangles/m:triangle", ns)
        if tris:
            name = obj.attrib["name"]
            tri_counts[name] = tri_counts.get(name, 0) + len(tris)
    return bases, tri_counts


def test_labels_3mf_embedded_black_white(tmp_path: Path):
    cfg = LabelBatchConfig(
        labels=["M3x8", "M3x12", r"{head(hex)} {bolt(12)}\nM3x12"],
        cullenect_version="v2.0.0",
        style="embedded",
        depth_mm=0.4,
        output_format="3mf",
    )
    result = generate_label_batch(cfg, tmp_path)
    assert not result.warnings
    assert result.plate_file is not None
    assert result.plate_file.path.name == "all_labels.3mf"
    assert result.zip_file.path.is_file()

    # Check combined plate + 3 individual files = 4 entries
    assert len(result.files) == 4
    for f in result.files:
        assert f.path.is_file() and f.path.stat().st_size > 1000
        bases, tris = _inspect_3mf_parts(f.path)
        assert bases == [("Black", "#000000FF"), ("White", "#FFFFFFFF")]
        assert tris.get("Body", 0) > 0
        assert tris.get("Text", 0) > 0
        _assert_3mf_manifold(f.path)


def test_labels_3mf_embossed(tmp_path: Path):
    cfg = LabelBatchConfig(
        labels=["M4 NUT"],
        style="embossed",
        depth_mm=0.4,
        output_format="3mf",
    )
    result = generate_label_batch(cfg, tmp_path)
    assert result.plate_file is not None
    bases, tris = _inspect_3mf_parts(result.plate_file.path)
    assert bases == [("Black", "#000000FF"), ("White", "#FFFFFFFF")]
    assert tris["Body"] > 0
    assert tris["Text"] > 0
    _assert_3mf_manifold(result.plate_file.path)


def test_labels_stl_embedded_exports_body_and_text(tmp_path: Path):
    cfg = LabelBatchConfig(
        labels=["M3", "M4"],
        style="embedded",
        output_format="stl",
    )
    result = generate_label_batch(cfg, tmp_path)
    names = [f.name for f in result.files]
    assert "all_labels_body.stl" in names
    assert "all_labels_text.stl" in names
    assert any(n.endswith("_body.stl") for n in names if not n.startswith("all_labels"))
    assert any(n.endswith("_text.stl") for n in names if not n.startswith("all_labels"))
    for f in result.files:
        assert f.path.stat().st_size > 1000


def test_label_svg_preview():
    cfg = LabelBatchConfig(labels=["M3x12"])
    svg = render_label_svg(r"{head(hex)} {bolt(12)}\nM3x12", cfg)
    assert "<svg" in svg
    assert "</svg>" in svg


def test_shortbolt_variants_and_preview():
    variants = [
        "{sbolt(hex)} M3×20",
        "{sbolt(+)} M3×12",
        "{sbolt(torx)} M4×10",
        "{sbolt(countersunk,hex)} M3×8",
        "{sbolt(socket,hex,flip)} M5×16",
        "{sbolt(round,-,tapping)} M3×10",
        "{sbolt(flanged,+)} M3×6",
        "{sbolt(flanged,hex)} M3×8",
        "{sbolt(mobo,+)} M3×5",
        "{sbolt(cylinder,hex)} M3×16",
        "{sbolt(button,torx)} M3×12",
        "{sbolt(flat,hex)} M3×10",
        "{sbolt(flanged,+,flip)} M3×6",
    ]
    cfg = LabelBatchConfig(labels=variants)
    for text in variants:
        svg = render_label_svg(text, cfg)
        assert "<svg" in svg and "</svg>" in svg


def test_shortbolt_is_compact_and_yields_larger_text():
    from build123d import Vector
    from gflabel import fragments
    from gflabel.label import render_divided_label
    from gfwrap.labels import _build_render_options

    cfg = LabelBatchConfig(labels=["M3x20"])
    opts = _build_render_options(cfg)
    area = Vector(36.0, 11.0)

    sbolt = fragments.fragment_from_spec("sbolt(hex)").render(8.0, 20.0, opts)
    cbolt = fragments.fragment_from_spec("cullbolt(hex)").render(8.0, 20.0, opts)
    assert sbolt.bounding_box().size.X < cbolt.bounding_box().size.X

    sk_short = render_divided_label(["{sbolt(hex)} M3x20"], area, 1, opts)
    sk_old = render_divided_label(["{cullbolt} {head(hex)} M3x20"], area, 1, opts)

    def _rightmost_text_height(sketch):
        # Measure the tallest glyphs on the right half (where "M3x20" sits)
        right_faces = [f for f in sketch.faces() if f.bounding_box().center().X > 2.0]
        assert right_faces
        return max(f.bounding_box().max.Y for f in right_faces) - min(
            f.bounding_box().min.Y for f in right_faces
        )

    assert _rightmost_text_height(sk_short) > _rightmost_text_height(sk_old) * 1.25


def test_shortbolt_3mf_has_socket_cutout_hole(tmp_path: Path):
    cfg = LabelBatchConfig(
        labels=[
            "{sbolt(hex)} M3×20",
            "{sbolt(countersunk,hex)} M3x20",
            "{sbolt(round,hex)} M3x20",
        ],
        cullenect_version="v2.0.0",
        style="embedded",
        depth_mm=0.4,
        output_format="3mf",
    )
    result = generate_label_batch(cfg, tmp_path)
    assert result.plate_file is not None
    bases, tris = _inspect_3mf_parts(result.plate_file.path)
    assert bases == [("Black", "#000000FF"), ("White", "#FFFFFFFF")]
    assert tris["Body"] > 0 and tris["Text"] > 0
    for f in result.files:
        _assert_3mf_manifold(f.path)

    # Verify the rendered 2D sketch actually contains an inner wire (hex socket hole)
    from gflabel import fragments
    from gfwrap.labels import _build_render_options

    opts = _build_render_options(cfg)
    for spec in ("sbolt(hex)", "sbolt(countersunk,hex)", "sbolt(round,hex)"):
        sk = fragments.fragment_from_spec(spec).render(9.0, 20.0, opts)
        assert len(sk.faces()) == 1
        assert len(sk.faces()[0].inner_wires()) == 1


def test_shortbolt_flanged_3mf_and_hole(tmp_path: Path):
    cfg = LabelBatchConfig(
        labels=["{sbolt(flanged,+)} M3×5"],
        cullenect_version="v2.0.0",
        style="embedded",
        depth_mm=0.4,
        output_format="3mf",
    )
    result = generate_label_batch(cfg, tmp_path)
    assert result.plate_file is not None
    bases, tris = _inspect_3mf_parts(result.plate_file.path)
    assert bases == [("Black", "#000000FF"), ("White", "#FFFFFFFF")]
    assert tris["Body"] > 0 and tris["Text"] > 0
    _assert_3mf_manifold(result.plate_file.path)

    from gflabel import fragments
    from gfwrap.labels import _build_render_options

    opts = _build_render_options(cfg)
    sk = fragments.fragment_from_spec("sbolt(flanged,+)").render(9.0, 20.0, opts)
    assert len(sk.faces()) == 1
    assert len(sk.faces()[0].inner_wires()) == 1


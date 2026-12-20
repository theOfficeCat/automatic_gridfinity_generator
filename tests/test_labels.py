import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from gfwrap.labels import LabelBatchConfig, generate_label_batch, render_label_svg
from gfwrap.threemf import NS_3MF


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

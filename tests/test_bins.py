import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from gfwrap.bins import BinBatchConfig, BinItemSpec, generate_bin_batch, parse_bin_shorthand


def test_parse_bin_shorthand():
    specs = parse_bin_shorthand("1x1x3\n2x1x3 2x1\n2x2x6 2x2 my_bin")
    assert len(specs) == 3
    assert specs[0].width == 1 and specs[0].depth == 1 and specs[0].height == 3
    assert specs[1].vertical_chambers == 2 and specs[1].horizontal_chambers == 1
    assert specs[2].name == "my_bin"


def test_generate_bin_3mf_and_stl_cullenect(tmp_path: Path):
    cfg_3mf = BinBatchConfig(
        bins=[BinItemSpec(width=1, depth=1, height=3)],
        output_format="3mf",
        label_style="cullenect",
        label_walls=[0, 1, 0, 0],
    )
    res_3mf = generate_bin_batch(cfg_3mf, tmp_path)
    assert len(res_3mf.files) == 1
    f3 = res_3mf.files[0].path
    assert f3.suffix == ".3mf" and f3.stat().st_size > 1000
    with zipfile.ZipFile(f3, "r") as zf:
        xml_data = zf.read("3D/3dmodel.model")
    root = ET.fromstring(xml_data)
    assert any(el.tag.endswith("triangle") for el in root.iter())
    assert res_3mf.zip_file.path.is_file()

    cfg_stl = BinBatchConfig(
        bins=[BinItemSpec(width=1, depth=1, height=3)],
        output_format="stl",
        label_style="cullenect",
        label_walls=[0, 1, 0, 0],
    )
    res_stl = generate_bin_batch(cfg_stl, tmp_path)
    assert len(res_stl.files) == 1
    fs = res_stl.files[0].path
    assert fs.suffix == ".stl" and fs.stat().st_size > 1000

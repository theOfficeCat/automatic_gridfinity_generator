import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from gfwrap.baseplates import (
    BaseplateConfig,
    generate_baseplate_batch,
    plan_baseplate,
    render_plan_svg,
)


def test_plan_500x400_bambu_a1():
    cfg = BaseplateConfig(printer="bambu_a1", area_x_mm=500, area_y_mm=400)
    plan = plan_baseplate(cfg)
    assert plan.printer_name == "Bambu Lab A1"
    assert plan.usable_x_mm == 252.0 and plan.usable_y_mm == 252.0
    assert plan.nx == 2 and plan.ny == 2
    assert plan.total_tiles == 4
    assert plan.full_cells_x == 11 and plan.full_cells_y == 9
    assert round(plan.partial_x_mm, 2) == 38.0
    assert round(plan.partial_y_mm, 2) == 22.0
    # Balanced split keeps all tiles <= usable bed
    assert all(t.width_mm <= 252.0 and t.depth_mm <= 252.0 for t in plan.tiles)
    assert round(sum(s.mm for s in plan.x_segments), 2) == 500.0
    assert round(sum(s.mm for s in plan.y_segments), 2) == 400.0
    # Exact straight wall clip count along full cells: (2-1)*9 + (2-1)*11 = 20
    assert plan.connectors.straight_wall_count == 20
    assert plan.connectors.total_count == 20

    svg = render_plan_svg(plan)
    assert "<svg" in svg and "</svg>" in svg


def test_plan_single_tile_no_connectors():
    cfg = BaseplateConfig(printer="bambu_a1", area_x_mm=250, area_y_mm=200)
    plan = plan_baseplate(cfg)
    assert plan.total_tiles == 1
    assert plan.unique_tile_count == 1
    assert plan.connectors.total_count == 0


def test_plan_600x600_deduplicates_tiles():
    cfg = BaseplateConfig(printer="bambu_a1", area_x_mm=600, area_y_mm=600)
    plan = plan_baseplate(cfg)
    assert plan.nx == 3 and plan.ny == 3 and plan.total_tiles == 9
    # Expect 4 unique tiles: 4 inner/regular, 2 right-edge, 2 back-edge, 1 corner
    assert plan.unique_tile_count == 4
    assert sorted((u.quantity for u in plan.unique_tiles), reverse=True) == [4, 2, 2, 1]


def test_plan_prusa_mk4_auto_rotates_bed():
    # 420 x 240 mm:
    # - unrotated 246 x 206 -> 2 x 2 = 4 tiles
    # - rotated   206 x 246 -> 3 x 1 = 3 tiles (strictly fewer!)
    cfg = BaseplateConfig(printer="prusa_mk4", area_x_mm=420, area_y_mm=240, bed_margin_mm=4.0)
    plan = plan_baseplate(cfg)
    assert plan.bed_rotated is True
    assert plan.total_tiles == 3
    assert plan.ny == 1 and plan.nx == 3


def test_plan_center_alignment_splits_partial_symmetrically():
    # 500 mm = 11U + 38 mm -> centered (19 mm each side) fits max 5U per outer tile (10 < 11),
    # so optimal integer-seam split is 3 balanced tiles: [19+4U, 4U, 3U+19].
    cfg3 = BaseplateConfig(
        printer="bambu_a1", area_x_mm=500, area_y_mm=200, align_x="center", align_y="near"
    )
    plan3 = plan_baseplate(cfg3)
    assert len(plan3.x_segments) == 3
    assert plan3.x_segments[0].pos_fill == "far"
    assert plan3.x_segments[-1].pos_fill == "near"
    assert round(plan3.x_segments[0].partial_mm, 2) == 19.0
    assert plan3.x_segments[1].partial_mm == 0.0
    assert round(plan3.x_segments[-1].partial_mm, 2) == 19.0

    # 458 mm = 10U + 38 mm -> centered (19 mm each side) fits exactly 2 equal tiles [229, 229].
    cfg2 = BaseplateConfig(
        printer="bambu_a1", area_x_mm=458, area_y_mm=200, align_x="center", align_y="near"
    )
    plan2 = plan_baseplate(cfg2)
    assert len(plan2.x_segments) == 2
    assert plan2.x_segments[0].pos_fill == "far"
    assert plan2.x_segments[-1].pos_fill == "near"
    assert round(plan2.x_segments[0].mm, 2) == 229.0
    assert round(plan2.x_segments[1].mm, 2) == 229.0


def test_generate_baseplate_3mf_and_stl_with_connectors(tmp_path: Path):
    for fmt in ("3mf", "stl"):
        cfg = BaseplateConfig(
            printer="bambu_a1",
            area_x_mm=300,
            area_y_mm=100,
            output_format=fmt,
            connector_type="clip",
            connector_position="center_wall",
            include_connectors_file=True,
        )
        res = generate_baseplate_batch(cfg, tmp_path)
        assert res.plan.nx == 2 and res.plan.ny == 1
        assert res.plan.connectors.total_count == 2  # 1 vertical seam * floor(100/42)=2 full cells
        assert res.zip_file.path.is_file()

        names = [f.name for f in res.files]
        assert "layout_plan.txt" in names
        assert f"connectors_clip_x2.{fmt}" in names
        tile_files = [f for f in res.files if f.name.startswith("tile_")]
        assert len(tile_files) == res.plan.unique_tile_count
        for f in tile_files:
            assert f.path.stat().st_size > 1000
            if fmt == "3mf":
                with zipfile.ZipFile(f.path, "r") as zf:
                    root = ET.fromstring(zf.read("3D/3dmodel.model"))
                assert any(el.tag.endswith("triangle") for el in root.iter())

        conn_file = res.output_dir / f"connectors_clip_x2.{fmt}"
        assert conn_file.stat().st_size > 500
        if fmt == "3mf":
            with zipfile.ZipFile(conn_file, "r") as zf:
                root = ET.fromstring(zf.read("3D/3dmodel.model"))
            assert any(el.tag.endswith("triangle") for el in root.iter())

from pathlib import Path

from fastapi.testclient import TestClient

from gfwrap.web import create_app


def test_web_ui_and_api(tmp_path: Path):
    app = create_app(output_root=tmp_path)
    client = TestClient(app)

    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "Gridfinity Cullenect Wrapper" in r_idx.text
    assert "gfwrap_label_prefs_v1" in r_idx.text
    assert "gfwrap_bin_prefs_v1" in r_idx.text
    assert "gfwrap_active_tab_v1" in r_idx.text

    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    status = r_status.json()
    assert status["openscad"]["found"] is True
    assert status["openscad"]["scad_found"] is True

    r_sym = client.get("/api/symbols")
    assert r_sym.status_code == 200
    sym_data = r_sym.json()
    assert len(sym_data["fragments"]) > 0
    assert len(sym_data["symbols"]) > 0

    r_prev = client.post(
        "/api/labels/preview",
        json={"labels": ["M3x12"], "preview_text": "M3x12"},
    )
    assert r_prev.status_code == 200
    assert "<svg" in r_prev.json()["svg"]

    # 3MF label batch
    r_gen = client.post(
        "/api/labels/generate",
        json={"labels": ["M3x8", "M3x12"], "output_format": "3mf"},
    )
    assert r_gen.status_code == 200
    gen = r_gen.json()
    assert gen["plate_name"] == "all_labels.3mf"
    r_dl = client.get(gen["plate_url"])
    assert r_dl.status_code == 200
    assert len(r_dl.content) > 1000

    # STL label batch
    r_gen_stl = client.post(
        "/api/labels/generate",
        json={"labels": ["M5"], "output_format": "stl"},
    )
    assert r_gen_stl.status_code == 200
    assert r_gen_stl.json()["zip_name"] == "batch.zip"

    # Bin batch (3MF)
    r_bin = client.post(
        "/api/bins/generate",
        json={
            "bins": [{"width": 1, "depth": 1, "height": 3}],
            "output_format": "3mf",
            "label_style": "cullenect",
        },
    )
    assert r_bin.status_code == 200
    r_bin_dl = client.get(r_bin.json()["files"][0]["url"])
    assert r_bin_dl.status_code == 200 and len(r_bin_dl.content) > 1000

    # Path traversal protection
    assert client.get("/api/download/..%2Fetc/passwd").status_code in {400, 404}
    assert client.get("/api/download/foo/..").status_code in {400, 404}

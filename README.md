# Automatic Gridfinity Generator (Cullenect Labels & Bins)

Local web UI and CLI batch generator for:

- **Cullenect-compatible Gridfinity labels** (powered by [`gflabel`](https://github.com/ndevenish/gflabel)):
  - Pre-configured **Black body / White text & symbols** multi-color **3MF** export (compatible with Bambu Studio, OrcaSlicer, PrusaSlicer).
  - Optional **STL** export (for embedded style, exports both `_body.stl` and `_text.stl`).
  - Batch generation from a plain list of label texts (one per line), with live 2D SVG preview and quick-insert hardware/electronic symbols.
  - Generates both individual files and a combined print-plate file plus a `batch.zip` archive.
- **Gridfinity Extended bins** (powered by [`gridfinity_extended_openscad`](https://github.com/ostat/gridfinity_extended_openscad) and OpenSCAD snapshot with Manifold backend):
  - Pre-configured with `label_style="cullenect"` (Cullenect click labels V2).
  - Outputs **3MF** or **STL** (individual files + `batch.zip`).
- **Tiled Gridfinity Baseplates** (powered by `gridfinity_baseplate.scad`):
  - Select your printer bed (default **Bambu Lab A1**, `256 × 256 mm`) and installation dimensions in mm.
  - Automatically splits into the **fewest balanced tiles**, deduplicates identical tiles (`×N`), fills partial edge cells with a wall (`oversize_method="fill"`), cuts matching **joint/connector** sockets along internal seams (default Gridfinity Clips), and exports a ready-to-print connectors plate + `layout_plan.txt` + `batch.zip`.

## Quick Start

```bash
./run.sh
```

Then open **http://127.0.0.1:8000** in your browser.

On first run, `run.sh` downloads `gridfinity_extended_openscad` into `vendor/`, downloads & extracts the latest OpenSCAD snapshot AppImage into `tools/openscad/`, and sets up the Python virtual environment in `.venv/` via `uv`.

## Bambu Studio / Slicer Multi-Color Import

When opening a generated label `.3mf` file in **Bambu Studio** (or OrcaSlicer / PrusaSlicer):
- Use **File -> Import** (or drag and drop the `.3mf` onto the build plate).
- Each label is structured as a multi-part object (`Body` assigned to Black `#000000FF`, `Text` assigned to White `#FFFFFFFF`).
- When prompted about multi-color / Standard 3MF colors, map Black and White to your AMS filament slots.
- For **Embedded (flush multicolor)** labels, **Face down** is enabled by default so the text prints directly against the build plate for a smooth finish.

## Label Symbol Syntax

One label per line in the textarea (use `\n` for multi-line labels):

```text
M3x8
M3x12
{head(hex)} {bolt(16)}\nM3x16
{nut} M3
{washer} M3
```

Click **Symbols** in the web UI to search all built-in fragments and electronic symbols.

## CLI Usage

```bash
# Start the local web UI
uv run gfwrap serve --host 127.0.0.1 --port 8000

# Batch-generate Cullenect labels (3MF, Black/White)
uv run gfwrap labels "M3x8" "M3x12" "{head(hex)} {bolt(16)}\nM3x16" --format 3mf

# Batch-generate Cullenect labels (STL)
uv run gfwrap labels "M3x8" "M3x12" --format stl

# Batch-generate Gridfinity Extended bins with Cullenect V2 label tabs
uv run gfwrap bins "1x1x3" "2x1x3 2x1" --format 3mf
```

Outputs are saved under `output/`.

## License

This project is licensed under the GNU General Public License v3.0. See [LICENSE](LICENSE) for the full text.

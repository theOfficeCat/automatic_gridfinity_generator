"""Command-line interface for gfwrap."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

from .bins import BinBatchConfig, parse_bin_shorthand, generate_bin_batch
from .labels import LabelBatchConfig, generate_label_batch
from .web import DEFAULT_OUTPUT_DIR, create_app


def _cmd_serve(args: argparse.Namespace) -> int:
    output_dir = Path(args.output_dir).resolve() if args.output_dir else DEFAULT_OUTPUT_DIR
    app = create_app(output_root=output_dir)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _cmd_labels(args: argparse.Namespace) -> int:
    labels = list(args.labels)
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
        labels.extend(line.strip() for line in text.splitlines() if line.strip())
    if not labels:
        print("Error: provide at least one label text or --file.", file=sys.stderr)
        return 1

    config = LabelBatchConfig(
        labels=labels,
        cullenect_version=args.cullenect_version,
        width=args.width,
        height_mm=args.height,
        style=args.style,
        depth_mm=args.depth,
        face_down=not args.face_up,
        body_color=args.body_color,
        text_color=args.text_color,
        font=args.font,
        font_style=args.font_style,
        font_size_max_mm=args.font_size_max,
        margin_mm=args.margin,
        divisions=args.divisions,
        output_format=args.format,
    )
    out_root = Path(args.output_dir).resolve() if args.output_dir else DEFAULT_OUTPUT_DIR
    result = generate_label_batch(config, out_root)
    for w in result.warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    print(f"Generated {len(result.files)} file(s) in {result.output_dir}")
    print(f"ZIP: {result.zip_file.path}")
    return 0


def _cmd_bins(args: argparse.Namespace) -> int:
    lines = "\n".join(args.specs)
    if args.file:
        lines = (lines + "\n" + Path(args.file).read_text(encoding="utf-8")).strip()
    specs = parse_bin_shorthand(lines)
    if not specs:
        print("Error: provide at least one bin spec (e.g. 1x1x3) or --file.", file=sys.stderr)
        return 1

    walls = [int(x.strip()) for x in args.label_walls.split(",")]
    if len(walls) != 4:
        print("Error: --label-walls must have 4 values (front,back,left,right).", file=sys.stderr)
        return 1

    config = BinBatchConfig(
        bins=specs,
        output_format=args.format,
        label_style=args.label_style,
        label_position=args.label_position,
        label_width_u=args.label_width,
        label_walls=walls,
        lip_style=args.lip_style,
        enable_magnets=args.magnets,
        enable_screws=args.screws,
        efficient_floor=args.efficient_floor,
        fingerslide=args.fingerslide,
    )
    out_root = Path(args.output_dir).resolve() if args.output_dir else DEFAULT_OUTPUT_DIR
    result = generate_bin_batch(config, out_root)
    for w in result.warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    print(f"Generated {len(result.files)} bin(s) in {result.output_dir}")
    print(f"ZIP: {result.zip_file.path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gfwrap",
        description="Batch generator for Cullenect Gridfinity labels and Gridfinity Extended bins.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Start the local web UI.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.add_argument("--output-dir", default=None)
    p_serve.set_defaults(func=_cmd_serve)

    p_lbl = sub.add_parser("labels", help="Batch-generate Cullenect labels.")
    p_lbl.add_argument("labels", nargs="*", help="Label strings (use \\n for line breaks).")
    p_lbl.add_argument("-f", "--file", help="Text file with one label per line.")
    p_lbl.add_argument("--format", choices=["3mf", "stl"], default="3mf")
    p_lbl.add_argument("--cullenect-version", choices=["v2.0.0", "v2+", "v1.1"], default="v2.0.0")
    p_lbl.add_argument("-w", "--width", default="1u")
    p_lbl.add_argument("--height", type=float, default=None)
    p_lbl.add_argument("--style", choices=["embedded", "embossed", "debossed"], default="embedded")
    p_lbl.add_argument("--depth", type=float, default=0.4)
    p_lbl.add_argument("--face-up", action="store_true", help="Orient embedded labels face-up.")
    p_lbl.add_argument("--body-color", default="#000000")
    p_lbl.add_argument("--text-color", default="#FFFFFF")
    p_lbl.add_argument("--font", default=None)
    p_lbl.add_argument("--font-style", choices=["regular", "bold", "italic"], default="bold")
    p_lbl.add_argument("--font-size-max", type=float, default=None)
    p_lbl.add_argument("--margin", type=float, default=1.0)
    p_lbl.add_argument("--divisions", type=int, default=1)
    p_lbl.add_argument("--output-dir", default=None)
    p_lbl.set_defaults(func=_cmd_labels)

    p_bin = sub.add_parser("bins", help="Batch-generate Gridfinity Extended bins.")
    p_bin.add_argument(
        "specs",
        nargs="*",
        help="Bin specs like '1x1x3' or '2x1x3 2x1 my_name'.",
    )
    p_bin.add_argument("-f", "--file", help="Text file with one bin spec per line.")
    p_bin.add_argument("--format", choices=["3mf", "stl"], default="3mf")
    p_bin.add_argument(
        "--label-style",
        choices=["cullenect", "cullenect_legacy", "pred", "gflabel", "normal", "disabled"],
        default="cullenect",
    )
    p_bin.add_argument(
        "--label-position",
        choices=["left", "center", "right", "leftchamber", "rightchamber", "centerchamber"],
        default="left",
    )
    p_bin.add_argument("--label-width", type=float, default=0.0)
    p_bin.add_argument("--label-walls", default="0,1,0,0", help="front,back,left,right (0/1).")
    p_bin.add_argument(
        "--lip-style",
        choices=["normal", "reduced", "reduced_double", "minimum", "none"],
        default="normal",
    )
    p_bin.add_argument("--magnets", action="store_true")
    p_bin.add_argument("--screws", action="store_true")
    p_bin.add_argument(
        "--efficient-floor",
        choices=["off", "on", "rounded", "smooth"],
        default="off",
    )
    p_bin.add_argument("--fingerslide", choices=["none", "rounded", "chamfered"], default="none")
    p_bin.add_argument("--output-dir", default=None)
    p_bin.set_defaults(func=_cmd_bins)

    return parser


def cli(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    sys.exit(args.func(args))


if __name__ == "__main__":
    cli()

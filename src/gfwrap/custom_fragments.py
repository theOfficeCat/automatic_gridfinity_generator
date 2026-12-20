"""Custom gflabel fragments tuned for clean 0.4 mm nozzle printing on 1U Cullenect labels."""

from __future__ import annotations

import build123d as bd
from build123d import (
    BuildLine,
    BuildSketch,
    CenterArc,
    Circle,
    Line,
    Location,
    Mode,
    Plane,
    PolarLocations,
    Polyline,
    Rectangle,
    RegularPolygon,
    Sketch,
    SlotCenterToCenter,
    Triangle,
    add,
    make_face,
    mirror,
)
from gflabel import fragments
from gflabel.options import RenderOptions


def _dedupe_points(
    pts: list[tuple[float, float]], tol: float = 1e-6
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for p in pts:
        if not out or abs(p[0] - out[-1][0]) > tol or abs(p[1] - out[-1][1]) > tol:
            out.append(p)
    return out


def _bold_drive_sketch(drive: str, radius: float, head_w: float) -> Sketch:
    """Build a bold, oversized drive cutout so it stays crisp on a 0.4 mm nozzle."""
    d = drive.lower()
    with BuildSketch(mode=Mode.PRIVATE) as sk:
        if d == "hex":
            # Large crisp hexagon (circumradius = radius)
            RegularPolygon(radius, side_count=6)
        elif d in {"+", "phillips", "cross"}:
            arm_len = radius * 2.0
            arm_w = max(radius * 0.52, 0.35)
            Rectangle(arm_len, arm_w)
            Rectangle(arm_w, arm_len)
            if d in {"+", "phillips"}:
                Rectangle(arm_w * 1.4, arm_w * 1.4, rotation=45)
        elif d in {"-", "slot"}:
            slot_w = max(head_w * 1.15, radius * 2.2)
            slot_h = max(radius * 0.46, 0.35)
            Rectangle(slot_w, slot_h)
        elif d in {"pozi", "pozidrive", "posidrive", "posi"}:
            arm_len = radius * 2.0
            arm_w = max(radius * 0.46, 0.32)
            Rectangle(arm_len, arm_w)
            Rectangle(arm_w, arm_len)
            Rectangle(arm_w * 1.35, arm_w * 1.35, rotation=45)
            Rectangle(arm_len * 0.9, arm_w * 0.45, rotation=45)
            Rectangle(arm_len * 0.9, arm_w * 0.45, rotation=-45)
        elif d in {"robertson", "sq"}:
            side = radius * 1.35
            Rectangle(side, side)
        elif d in {"triangle", "tri"}:
            Triangle(a=radius * 1.85, b=radius * 1.85, c=radius * 1.85)
        elif d == "torx":
            # Bold 6-lobe star that keeps clear black negative space at 0.4 mm
            Circle(radius * 0.62)
            with PolarLocations(0, 3):
                SlotCenterToCenter(radius * 1.55, radius * 0.42)
        else:
            # Fallback to gflabel's built-in drive shape
            return fragments.drive_shape(drive, radius=radius, outer_radius=head_w / 2.0)

    return sk.sketch


@fragments.fragment(
    "sbolt",
    "shortbolt",
    examples=[
        "{sbolt(round,hex)}",
        "{sbolt(socket,hex)}",
        "{sbolt(countersunk,hex)}",
        "{sbolt(flanged,+)}",
        "{sbolt(flanged,hex)}",
    ],
)
class ShortBoltFragment(fragments.BoltBase):
    """Compact short bolt with oversized drive socket. Heads: round, socket, countersunk, flanged (PC M3), pan. Drives: hex, +, -, torx, pozi, sq."""

    HEAD_SHAPES = {"countersunk", "pan", "round", "socket", "flanged"}
    FEATURE_ALIAS = {
        **fragments.BoltBase.FEATURE_ALIAS,
        "csk": "countersunk",
        "flat": "countersunk",
        "button": "round",
        "dome": "round",
        "cap": "socket",
        "cylinder": "socket",
        "cylindrical": "socket",
        "flange": "flanged",
        "truss": "flanged",
        "washerhead": "flanged",
        "mobo": "flanged",
        "pc": "flanged",
    }

    overheight = 1.0
    examples = [
        "{sbolt(round,hex)}",
        "{sbolt(socket,hex)}",
        "{sbolt(countersunk,hex)}",
        "{sbolt(flanged,+)}",
        "{sbolt(flanged,hex)}",
    ]

    def render(self, height: float, maxsize: float, options: RenderOptions) -> Sketch:
        # Compact proportions tuned for 1U Cullenect labels (36 x 11 mm)
        if self.headshape == "flanged":
            head_w = 0.66 * height
            body_w = 0.42 * height
            width = head_w + body_w  # 1.08 * height
        elif self.headshape == "countersunk":
            head_w = 0.68 * height
            body_w = 0.38 * height
            width = head_w + body_w  # 1.06 * height
        else:
            width = 1.05 * height
            head_w = 0.62 * height
            body_w = width - head_w  # 0.43 * height
        x0 = -width / 2.0
        x_head = x0 + body_w
        x_right = width / 2.0
        half_h = height / 2.0

        # Chunky shaft + 3 bold threads
        shaft_half_h = 0.24 * height
        thread_depth = 0.08 * height
        n_threads = 2 if self.partial else 3
        is_tapping = "tapping" in self.modifiers

        thread_lines: list[tuple[float, float]] = [(x0, 0.0)]
        tx0 = x0
        if is_tapping:
            tip_len = body_w * 0.34
            thread_lines.append((tx0 + tip_len, shaft_half_h))
            tx0 += tip_len
            n_threads = max(1, n_threads - 1)
            pitch = (x_head - tx0) / n_threads
        else:
            pitch = body_w / n_threads

        for i in range(n_threads):
            thread_lines.extend(
                [
                    (tx0 + i * pitch, shaft_half_h),
                    (tx0 + (i + 0.5) * pitch, shaft_half_h + thread_depth),
                ]
            )
        thread_lines.append((x_head, shaft_half_h))

        with BuildSketch(mode=Mode.PRIVATE) as sketch:
            with BuildLine() as half_line:
                if self.headshape == "countersunk":
                    # Tapered flat head (thread_lines already ends at (x_head, shaft_half_h))
                    head_pts = [(x_right, half_h), (x_right, 0.0)]
                elif self.headshape == "socket":
                    # Crisp cylindrical cap head (thread_lines already ends at (x_head, shaft_half_h))
                    head_pts = [
                        (x_head, half_h),
                        (x_right, half_h),
                        (x_right, 0.0),
                    ]
                elif self.headshape == "flanged":
                    # PC motherboard M3 style: wide base flange collar + rounded dome head
                    flange_w = 0.15 * height
                    x_flange = x_head + flange_w
                    dome_half_h = 0.38 * height
                    r_dome = dome_half_h
                    arc_cx = x_right - r_dome
                    flange_pts = [
                        (x_head, half_h),
                        (x_flange, half_h),
                        (x_flange, dome_half_h),
                    ]
                    if arc_cx > x_flange + 1e-4:
                        flange_pts.append((arc_cx, dome_half_h))
                    Polyline(_dedupe_points([*thread_lines, *flange_pts]))
                    CenterArc((arc_cx, 0.0), r_dome, 0.0, 90.0)
                    head_pts = None
                elif self.headshape == "round":
                    # Semicircular dome head (clamped safely to head_w)
                    r_dome = min(half_h, head_w)
                    arc_cx = x_right - r_dome
                    Line([(x_head, shaft_half_h), (x_head, r_dome)])
                    if arc_cx > x_head + 1e-4:
                        arc = CenterArc((arc_cx, 0.0), r_dome, 0.0, 90.0)
                        Line([(x_head, r_dome), arc @ 1])
                    else:
                        CenterArc((arc_cx, 0.0), r_dome, 0.0, 90.0)
                    head_pts = None
                else:
                    # Default "pan" head with proportional corner radius
                    r_pan = min(0.18 * height, head_w * 0.42, half_h * 0.9)
                    arc = CenterArc((x_right - r_pan, half_h - r_pan), r_pan, 0.0, 90.0)
                    Line([(x_head, shaft_half_h), (x_head, half_h)])
                    Line([(x_head, half_h), arc @ 1])
                    Line([arc @ 0, (x_right, 0.0)])
                    head_pts = None

                if head_pts is not None:
                    Polyline(_dedupe_points([*thread_lines, *head_pts]))
                else:
                    Polyline(_dedupe_points(thread_lines))

                mirror(half_line.line, Plane.XZ)
            make_face()

            # Cut oversized drive socket cleanly inside the head
            drives = sorted(self.drives)
            if drives:
                if self.headshape == "countersunk":
                    cx = x_head + head_w * 0.52
                    cut_r = min(head_w * 0.28, height * 0.21)
                elif self.headshape == "flanged":
                    cx = x_head + 0.32 * height
                    cut_r = 0.21 * height
                elif self.headshape == "round":
                    cx = x_head + head_w * 0.45
                    cut_r = min(head_w, height) * 0.31
                else:
                    cx = x_head + head_w / 2.0
                    cut_r = min(head_w, height) * 0.36

                loc = Location((cx, 0.0))
                for drv in drives:
                    if drv == "security":
                        continue
                    drv_sketch = _bold_drive_sketch(drv, radius=cut_r, head_w=head_w)
                    add(drv_sketch.locate(loc), mode=Mode.SUBTRACT)

                if "security" in drives:
                    with BuildSketch(mode=Mode.PRIVATE) as pin:
                        Circle(max(cut_r * 0.22, 0.15))
                    add(pin.sketch.locate(loc), mode=Mode.ADD)

        result = sketch.sketch
        if "flip" in self.modifiers:
            result = result.mirror(Plane.YZ)
        return result

#!/usr/bin/env python3
"""Render a reproducible side-by-side 3D GIF comparing Rev A (Defective) vs Rev B (Fixed).

Visualizes why static "0-collision" CAD is insufficient for shop-floor release:
  1. Phase 1 (Static CAD): Both Rev A and Rev B show 0 undeclared static collisions.
  2. Phase 2 (+Z Assembly Sweep & gap(z)): Rev A cartridge_carrier slams into the
     outer_shroud internal lip (R=28 mm) and pinches gap(z)=0.70 mm; Rev B clears cleanly
     with gap(z)=2.50 mm.
  3. Phase 3 (60 deg Finite-Width Wrench Swing): Rev A wrench collides with the base_flange
     guard wall before reaching the required [-30, +30] deg arc; Rev B sweeps 60 deg cleanly.

Dependencies (optional visualization stack, not required by mechdfx scripts):
  - FreeCAD (Part, Import) to load the shipped STEP files and export cutaway STL meshes
  - ParaView (`pvpython`) for headless offscreen 3D rendering
  - Pillow (`PIL`) for crisp side-by-side status overlays
  - `ffmpeg` for two-pass palette-optimized GIF encoding

Usage:
  python3 examples/flanged-housing-dfa/render_demo_gif.py
  python3 examples/flanged-housing-dfa/render_demo_gif.py --output assets/rev_a_vs_rev_b_demo.gif
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

EXAMPLE_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXAMPLE_DIR.parent.parent
DEFAULT_OUT_GIF = REPO_ROOT / "assets" / "rev_a_vs_rev_b_demo.gif"

# Shared geometric constants matching generate_example.py / assembly_plan.json
PIVOT_X = 52.0
PIVOT_Y = 0.0
PIVOT_Z = 15.0
WRENCH_R_IN = 6.0
WRENCH_R_OUT = 45.0
WRENCH_THICK = 6.0
WRENCH_WIDTH = 10.0

# Render configuration
FPS = 15
PANEL_W = 466
PANEL_H = 384
HEADER_H = 54
FOOTER_H = 92
GUTTER = 10
MARGIN_X = 9
MARGIN_Y = 8
CANVAS_W = MARGIN_X * 2 + PANEL_W * 2 + GUTTER  # 960
CANVAS_H = HEADER_H + MARGIN_Y + PANEL_H + MARGIN_Y + FOOTER_H  # 546

# Timeline frame boundaries (total = 114 frames @ 15 fps = 7.6 s)
F_STATIC_END = 22      # frames 0..21  (1.47 s)
F_SWEEP_END = 66       # frames 22..65 (2.93 s)
F_WRENCH_END = 114     # frames 66..113 (3.20 s)


def _ease_in_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _build_timeline() -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for f in range(F_WRENCH_END):
        if f < F_STATIC_END:
            frames.append({
                "frame": f,
                "phase": "static",
                "phase_idx": 1,
                "phase_progress": f / max(1, F_STATIC_END - 1),
                "dz_a": 0.0,
                "dz_b": 0.0,
                "lip_hit_a": False,
                "sweep_pass_b": False,
                "show_wrench": False,
                "wrench_ang_a": -108.0,
                "wrench_ang_b": -30.0,
                "wrench_hit_a": False,
                "wrench_pass_b": False,
            })
        elif f < F_SWEEP_END:
            u = (f - F_STATIC_END) / max(1, (F_SWEEP_END - F_STATIC_END - 1))
            # Rise 0..0.38, hold/impact 0.38..0.76, return 0.76..1.0
            if u < 0.38:
                s = _ease_in_out(u / 0.38)
                dz_b = 46.0 * s
                # Rev A moves at same velocity until hitting lip at dz=12.0
                dz_a = min(13.2, 46.0 * s)
                lip_hit_a = (46.0 * s) >= 11.8
                sweep_pass_b = dz_b >= 22.0
            elif u < 0.76:
                dz_b = 46.0
                # Visible impact shudder against the overhanging lip
                pulse = math.sin((u - 0.38) / 0.38 * 5.0 * math.pi)
                dz_a = 12.6 + 1.1 * pulse
                lip_hit_a = True
                sweep_pass_b = True
            else:
                s = _ease_in_out((u - 0.76) / 0.24)
                dz_b = 46.0 * (1.0 - s)
                dz_a = 12.6 * (1.0 - s)
                lip_hit_a = s < 0.35
                sweep_pass_b = True

            frames.append({
                "frame": f,
                "phase": "sweep",
                "phase_idx": 2,
                "phase_progress": u,
                "dz_a": round(dz_a, 4),
                "dz_b": round(dz_b, 4),
                "lip_hit_a": lip_hit_a,
                "sweep_pass_b": sweep_pass_b,
                "show_wrench": False,
                "wrench_ang_a": -108.0,
                "wrench_ang_b": -30.0,
                "wrench_hit_a": False,
                "wrench_pass_b": False,
            })
        else:
            u = (f - F_SWEEP_END) / max(1, (F_WRENCH_END - F_SWEEP_END - 1))
            # Swing 0..0.52, hold final impact/pass verdict 0.52..1.0
            if u < 0.52:
                s = _ease_in_out(u / 0.52)
                ang_b = -30.0 + 60.0 * s
                # Rev A approaches from -108 deg and hits guard wall at -83.5 deg
                raw_a = -108.0 + 50.0 * s
                if raw_a >= -83.5:
                    ang_a = -83.5 + 1.4 * math.sin((raw_a + 83.5) * 0.6)
                    wrench_hit_a = True
                else:
                    ang_a = raw_a
                    wrench_hit_a = False
                wrench_pass_b = s >= 0.70
            else:
                ang_b = 30.0
                # Hold at impact with subtle pulse early, then steady for final verdict read
                if u < 0.72:
                    ang_a = -83.5 + 1.0 * math.sin((u - 0.52) / 0.20 * 4.0 * math.pi)
                else:
                    ang_a = -83.2
                wrench_hit_a = True
                wrench_pass_b = True

            frames.append({
                "frame": f,
                "phase": "wrench",
                "phase_idx": 3,
                "phase_progress": u,
                "dz_a": 0.0,
                "dz_b": 0.0,
                "lip_hit_a": False,
                "sweep_pass_b": True,
                "show_wrench": True,
                "wrench_ang_a": round(ang_a, 4),
                "wrench_ang_b": round(ang_b, 4),
                "wrench_hit_a": wrench_hit_a,
                "wrench_pass_b": wrench_pass_b,
            })
    return frames


def _export_stl_meshes(mesh_dir: Path) -> None:
    """Load the shipped Rev A & Rev B STEP files via FreeCAD and export cutaway & hero STLs."""
    for p in ("/usr/lib/freecad/lib", "/usr/lib/freecad/Ext", "/usr/lib64/freecad/lib"):
        if p not in sys.path:
            sys.path.append(p)

    import FreeCAD as FC  # type: ignore
    import Import  # type: ignore
    import Part  # type: ignore

    def make_wedge(r_out: float, z0: float, height: float, ang_start_deg: float, ang_end_deg: float) -> Any:
        # Build a clean pie-slice prism from ang_start_deg to ang_end_deg
        pts = [FC.Vector(0.0, 0.0, z0)]
        steps = 28
        for i in range(steps + 1):
            a = math.radians(ang_start_deg + (ang_end_deg - ang_start_deg) * (i / steps))
            pts.append(FC.Vector(r_out * math.cos(a), r_out * math.sin(a), z0))
        pts.append(pts[0])
        wire = Part.makePolygon(pts)
        face = Part.Face(wire)
        return face.extrude(FC.Vector(0.0, 0.0, height))

    # Front cutaway wedge opening toward our (+X, -Y, +Z) camera
    shroud_cutaway = make_wedge(55.0, 10.0, 90.0, -125.0, 18.0)

    def load_step_parts(step_path: Path) -> dict[str, Any]:
        doc = FC.newDocument("step_load")
        try:
            Import.insert(str(step_path), doc.Name)
            out: dict[str, Any] = {}
            for obj in doc.Objects:
                if hasattr(obj, "Shape") and obj.Shape is not None and not obj.Shape.isNull():
                    if obj.Shape.Solids:
                        out[obj.Label] = obj.Shape.copy()
            return out
        finally:
            FC.closeDocument(doc.Name)

    def write_stl(shape: Any, name: str, deflection: float = 0.18) -> None:
        shape.exportStl(str(mesh_dir / f"{name}.stl"), deflection)

    for rev_tag, step_name in (("a", "rev_a_defective.step"), ("b", "rev_b_fixed.step")):
        parts = load_step_parts(EXAMPLE_DIR / step_name)
        base = parts["base_flange"]
        cover = parts["bottom_service_cover"]
        shroud = parts["outer_shroud"]
        carrier = parts["cartridge_carrier"]
        seat = parts["seat_ring"]
        ball = parts["alignment_ball"]
        bolts = [parts[f"clamp_bolt_{i}"] for i in range(1, 7)]

        # Cutaway outer_shroud so internal lip & carrier collar are unobstructed
        shroud_cut = shroud.cut(shroud_cutaway)

        if rev_tag == "a":
            # Split overhanging internal lip (Z=84..92, R=28..36) for independent collision flash
            lip_zone = Part.makeCylinder(35.95, 8.2, FC.Vector(0, 0, 83.95)).cut(
                Part.makeCylinder(27.5, 8.2, FC.Vector(0, 0, 83.95))
            )
            lip_cut = shroud_cut.common(lip_zone)
            shroud_body = shroud_cut.cut(lip_zone)
            write_stl(shroud_body, "a_shroud")
            write_stl(lip_cut, "a_lip")

            # Split guard wall (X >= 59.0, Y=-18.5..18.5, Z=12.0..23.0) for collision flash
            guard_zone = Part.makeBox(8.0, 37.0, 23.0, FC.Vector(59.0, -18.5, -0.5))
            guard_piece = base.common(guard_zone)
            base_body = base.cut(guard_zone)
            write_stl(base_body, "a_base")
            write_stl(guard_piece, "a_guard")
        else:
            write_stl(shroud_cut, "b_shroud")
            write_stl(base, "b_base")

        write_stl(cover, f"{rev_tag}_cover")
        write_stl(carrier, f"{rev_tag}_carrier")
        write_stl(seat, f"{rev_tag}_seat")
        write_stl(ball, f"{rev_tag}_ball")
        write_stl(bolts[0], f"{rev_tag}_bolt1")
        other_bolts = Part.makeCompound(bolts[1:])
        write_stl(other_bolts, f"{rev_tag}_bolts_rest")

    # Build realistic 3D finite-width box/open wrench in local coords centered at (0,0,0)
    # Handle along +X from R_in=6 to R_out=45, width=10, thickness=6
    half_w = WRENCH_WIDTH / 2.0
    half_t = WRENCH_THICK / 2.0
    head_ring = Part.makeCylinder(8.8, WRENCH_THICK, FC.Vector(0, 0, -half_t)).cut(
        Part.makeCylinder(5.4, WRENCH_THICK + 0.4, FC.Vector(0, 0, -half_t - 0.2))
    )
    handle_bar = Part.makeBox(
        WRENCH_R_OUT - WRENCH_R_IN - half_w,
        WRENCH_WIDTH,
        WRENCH_THICK,
        FC.Vector(WRENCH_R_IN, -half_w, -half_t),
    )
    tail_cap = Part.makeCylinder(
        half_w, WRENCH_THICK, FC.Vector(WRENCH_R_OUT - half_w, 0, -half_t)
    )
    wrench_shape = head_ring.fuse(handle_bar).fuse(tail_cap).cut(
        Part.makeCylinder(5.4, WRENCH_THICK + 0.4, FC.Vector(0, 0, -half_t - 0.2))
    )
    write_stl(wrench_shape, "wrench_local", deflection=0.08)

    # Build exact required 60 deg swept wrench envelope in world coords around pivot (52, 0, 15)
    # Slightly thinner (5.4 mm) than wrench (6.0 mm) to prevent Z-fighting
    sec_h = WRENCH_THICK - 0.6
    sec_z0 = PIVOT_Z - sec_h / 2.0
    ang_pad = math.degrees(math.atan2(half_w, WRENCH_R_OUT))
    pts_outer = [FC.Vector(PIVOT_X, PIVOT_Y, sec_z0)]
    for i in range(25):
        a = math.radians((-30.0 - ang_pad) + (60.0 + 2.0 * ang_pad) * (i / 24.0))
        pts_outer.append(
            FC.Vector(PIVOT_X + WRENCH_R_OUT * math.cos(a), PIVOT_Y + WRENCH_R_OUT * math.sin(a), sec_z0)
        )
    pts_outer.append(pts_outer[0])
    sector_solid = Part.Face(Part.makePolygon(pts_outer)).extrude(FC.Vector(0, 0, sec_h))
    sector_solid = sector_solid.cut(
        Part.makeCylinder(WRENCH_R_IN + 2.0, sec_h + 0.4, FC.Vector(PIVOT_X, PIVOT_Y, sec_z0 - 0.2))
    )
    write_stl(sector_solid, "wrench_sector", deflection=0.10)


PV_RENDER_SCRIPT = r'''
import json
import sys
from pathlib import Path
from paraview.simple import (
    ColorBy,
    CreateRenderView,
    Render,
    ResetSession,
    STLReader,
    SaveScreenshot,
    Show,
    SurfaceNormals,
)

mesh_dir = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
timeline = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
panel_w = int(sys.argv[4])
panel_h = int(sys.argv[5])

# Colors (clean engineering studio palette)
C_BASE = (0.74, 0.78, 0.83)
C_COVER = (0.44, 0.49, 0.56)
C_SHROUD = (0.56, 0.67, 0.79)
C_CARRIER = (0.14, 0.46, 0.80)
C_SEAT = (0.82, 0.57, 0.22)
C_BALL = (0.28, 0.32, 0.38)
C_BOLT1 = (0.24, 0.29, 0.36)
C_BOLTS = (0.20, 0.24, 0.30)
C_WRENCH = (0.94, 0.62, 0.10)
C_HIT = (0.90, 0.14, 0.16)
C_HIT_SOFT = (0.94, 0.25, 0.25)
C_PASS = (0.09, 0.66, 0.36)
C_SECTOR_A = (0.90, 0.15, 0.18)
C_SECTOR_B = (0.09, 0.68, 0.37)

PIVOT = [52.0, 0.0, 15.0]
CAM_FOCAL = [15.0, -4.0, 41.0]
CAM_POS = [224.0, -256.0, 174.0]
CAM_UP = [0.0, 0.0, 1.0]
CAM_ANGLE = 32.0


def make_view():
    view = CreateRenderView()
    view.ViewSize = [panel_w, panel_h]
    view.OrientationAxesVisibility = 0
    view.UseColorPaletteForBackground = 0
    view.BackgroundColorMode = "Gradient"
    view.Background = [0.97, 0.98, 0.99]
    view.Background2 = [0.90, 0.93, 0.97]
    view.UseLight = 1
    view.KeyLightWarmth = 0.52
    view.KeyLightIntensity = 0.88
    view.KeyLightElevation = 50.0
    view.KeyLightAzimuth = 28.0
    view.FillLightWarmth = 0.44
    view.FillLightKFRatio = 2.4
    view.BackLightKBRatio = 3.0
    view.HeadLightKHRatio = 2.8
    return view


def lock_camera(view):
    view.CameraFocalPoint = list(CAM_FOCAL)
    view.CameraPosition = list(CAM_POS)
    view.CameraViewUp = list(CAM_UP)
    view.CameraViewAngle = CAM_ANGLE
    view.CameraParallelProjection = 0


def load_part(view, stl_name, color, opacity=1.0, specular=0.35, spec_power=34.0):
    src = STLReader(FileNames=[str(mesh_dir / f"{stl_name}.stl")])
    normals = SurfaceNormals(Input=src, FeatureAngle=32.0, Splitting=1, Consistency=1)
    disp = Show(normals, view)
    ColorBy(disp, None)
    disp.Representation = "Surface"
    disp.Interpolation = "Gouraud"
    disp.DiffuseColor = list(color)
    disp.AmbientColor = list(color)
    disp.Ambient = 0.16
    disp.Diffuse = 0.84
    disp.Specular = specular
    disp.SpecularPower = spec_power
    disp.Opacity = opacity
    return disp


def render_side(rev_tag):
    ResetSession()
    view = make_view()
    d_base = load_part(view, f"{rev_tag}_base", C_BASE, specular=0.40)
    d_cover = load_part(view, f"{rev_tag}_cover", C_COVER, specular=0.38)
    d_shroud = load_part(view, f"{rev_tag}_shroud", C_SHROUD, specular=0.32)
    d_carrier = load_part(view, f"{rev_tag}_carrier", C_CARRIER, specular=0.42)
    d_seat = load_part(view, f"{rev_tag}_seat", C_SEAT, specular=0.48, spec_power=42.0)
    d_ball = load_part(view, f"{rev_tag}_ball", C_BALL, specular=0.60, spec_power=60.0)
    d_bolt1 = load_part(view, f"{rev_tag}_bolt1", C_BOLT1, specular=0.45)
    d_bolts = load_part(view, f"{rev_tag}_bolts_rest", C_BOLTS, specular=0.42)

    d_lip = None
    d_guard = None
    if rev_tag == "a":
        d_lip = load_part(view, "a_lip", C_SHROUD, specular=0.35)
        d_guard = load_part(view, "a_guard", C_BASE, specular=0.40)

    d_wrench = load_part(view, "wrench_local", C_WRENCH, specular=0.50, spec_power=45.0)
    d_wrench.Translation = list(PIVOT)
    d_wrench.Visibility = 0

    sec_color = C_SECTOR_A if rev_tag == "a" else C_SECTOR_B
    d_sector = load_part(view, "wrench_sector", sec_color, opacity=0.38, specular=0.10)
    d_sector.Visibility = 0

    # Warm up initial auto-camera, then lock our exact framing
    Render(view)
    lock_camera(view)

    for step in timeline:
        idx = step["frame"]
        if rev_tag == "a":
            d_carrier.Translation = [0.0, 0.0, step["dz_a"]]
            if step["lip_hit_a"]:
                d_lip.DiffuseColor = list(C_HIT)
                d_lip.AmbientColor = list(C_HIT)
                d_carrier.DiffuseColor = list(C_HIT_SOFT)
                d_carrier.AmbientColor = list(C_HIT_SOFT)
            else:
                d_lip.DiffuseColor = list(C_SHROUD)
                d_lip.AmbientColor = list(C_SHROUD)
                d_carrier.DiffuseColor = list(C_CARRIER)
                d_carrier.AmbientColor = list(C_CARRIER)

            if step["show_wrench"]:
                d_wrench.Visibility = 1
                d_sector.Visibility = 1
                d_wrench.Orientation = [0.0, 0.0, step["wrench_ang_a"]]
                if step["wrench_hit_a"]:
                    d_guard.DiffuseColor = list(C_HIT)
                    d_guard.AmbientColor = list(C_HIT)
                    d_wrench.DiffuseColor = list(C_HIT_SOFT)
                    d_wrench.AmbientColor = list(C_HIT_SOFT)
                else:
                    d_guard.DiffuseColor = list(C_BASE)
                    d_guard.AmbientColor = list(C_BASE)
                    d_wrench.DiffuseColor = list(C_WRENCH)
                    d_wrench.AmbientColor = list(C_WRENCH)
            else:
                d_wrench.Visibility = 0
                d_sector.Visibility = 0
                d_guard.DiffuseColor = list(C_BASE)
                d_guard.AmbientColor = list(C_BASE)
        else:
            d_carrier.Translation = [0.0, 0.0, step["dz_b"]]
            if step["phase"] == "sweep" and step["sweep_pass_b"]:
                d_carrier.DiffuseColor = list(C_PASS)
                d_carrier.AmbientColor = list(C_PASS)
            else:
                d_carrier.DiffuseColor = list(C_CARRIER)
                d_carrier.AmbientColor = list(C_CARRIER)

            if step["show_wrench"]:
                d_wrench.Visibility = 1
                d_sector.Visibility = 1
                d_wrench.Orientation = [0.0, 0.0, step["wrench_ang_b"]]
                if step["wrench_pass_b"]:
                    d_wrench.DiffuseColor = list(C_PASS)
                    d_wrench.AmbientColor = list(C_PASS)
                else:
                    d_wrench.DiffuseColor = list(C_WRENCH)
                    d_wrench.AmbientColor = list(C_WRENCH)
            else:
                d_wrench.Visibility = 0
                d_sector.Visibility = 0

        lock_camera(view)
        Render(view)
        SaveScreenshot(
            str(out_dir / f"{rev_tag}_{idx:04d}.png"),
            view,
            ImageResolution=[panel_w, panel_h],
            CompressionLevel=1,
        )


render_side("a")
render_side("b")
'''


def _load_font(bold: bool = False, mono: bool = False, size: int = 16) -> Any:
    from PIL import ImageFont

    if mono:
        candidates = (
            "/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf" if bold else "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
            "/usr/share/fonts/liberation/LiberationMono-Bold.ttf" if bold else "/usr/share/fonts/liberation/LiberationMono-Regular.ttf",
        )
    else:
        candidates = (
            "/usr/share/fonts/noto/NotoSans-Bold.ttf" if bold else "/usr/share/fonts/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "/usr/share/fonts/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
        )
    for path in candidates:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _draw_pill(
    draw: Any,
    x: int,
    y: int,
    text: str,
    font: Any,
    bg: tuple[int, int, int],
    fg: tuple[int, int, int],
    pad_x: int = 10,
    pad_y: int = 4,
    radius: int = 6,
    outline: tuple[int, int, int] | None = None,
) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    w = tw + pad_x * 2
    h = th + pad_y * 2
    draw.rounded_rectangle([x, y, x + w, y + h], radius=radius, fill=bg, outline=outline, width=1)
    draw.text((x + pad_x - bbox[0], y + pad_y - bbox[1]), text, font=font, fill=fg)
    return w


def _compose_frames(
    raw_dir: Path,
    comp_dir: Path,
    timeline: list[dict[str, Any]],
    dump_keyframes: Path | None = None,
) -> None:
    from PIL import Image, ImageDraw

    f_title = _load_font(bold=True, size=18)
    f_sub = _load_font(bold=False, size=12)
    f_rev = _load_font(bold=True, size=15)
    f_pill = _load_font(bold=True, size=12)
    f_mono = _load_font(bold=True, mono=True, size=12)
    f_note = _load_font(bold=True, size=12)
    f_verdict = _load_font(bold=True, size=13)

    # Colors
    C_BG = (248, 250, 252)
    C_HDR = (15, 23, 42)
    C_FTR = (241, 245, 249)
    C_BORDER = (203, 213, 225)
    C_WHITE = (255, 255, 255)
    C_SLATE = (148, 163, 184)
    C_INK = (15, 23, 42)
    C_RED = (220, 38, 38)
    C_RED_BG = (254, 226, 226)
    C_RED_TXT = (153, 27, 27)
    C_GRN = (22, 163, 74)
    C_GRN_BG = (220, 252, 231)
    C_GRN_TXT = (22, 101, 52)
    C_BLU = (37, 99, 235)
    C_BLU_BG = (219, 234, 254)
    C_BLU_TXT = (30, 64, 175)
    C_MUTED_BG = (226, 232, 240)
    C_MUTED_TXT = (100, 116, 139)

    keyframe_set = {10, 44, 96, 112}

    for step in timeline:
        idx = step["frame"]
        phase = step["phase"]
        im_a = Image.open(raw_dir / f"a_{idx:04d}.png").convert("RGB")
        im_b = Image.open(raw_dir / f"b_{idx:04d}.png").convert("RGB")

        canvas = Image.new("RGB", (CANVAS_W, CANVAS_H), C_BG)
        draw = ImageDraw.Draw(canvas)

        # Top header bar
        draw.rectangle([0, 0, CANVAS_W, HEADER_H], fill=C_HDR)
        draw.text((16, 8), "mechdfx  ·  3D DfX Gate Audit", font=f_title, fill=C_WHITE)
        draw.text(
            (16, 31),
            'Why static "0-collision" CAD fails on the shop floor  (Rev A vs Rev B)',
            font=f_sub,
            fill=C_SLATE,
        )

        phase_labels = {
            "static": ("PHASE 1 / 3  ·  STATIC CAD", (51, 65, 85), C_WHITE),
            "sweep": ("PHASE 2 / 3  ·  +Z SWEEP & gap(z)", C_BLU, C_WHITE),
            "wrench": ("PHASE 3 / 3  ·  60° WRENCH ARC", (180, 83, 9), C_WHITE),
        }
        p_txt, p_bg, p_fg = phase_labels[phase]
        p_box = draw.textbbox((0, 0), p_txt, font=f_pill)
        p_w = (p_box[2] - p_box[0]) + 22
        _draw_pill(draw, CANVAS_W - p_w - 16, 14, p_txt, f_pill, p_bg, p_fg, pad_x=11, pad_y=6)

        # Paste left (Rev A) and right (Rev B) 3D viewports
        y_panel = HEADER_H + MARGIN_Y
        x_a = MARGIN_X
        x_b = MARGIN_X + PANEL_W + GUTTER
        canvas.paste(im_a, (x_a, y_panel))
        canvas.paste(im_b, (x_b, y_panel))

        # Viewport borders (accent border on active failure/pass)
        border_a = C_RED if (step["lip_hit_a"] or step["wrench_hit_a"]) else C_BORDER
        border_b = C_GRN if (step["sweep_pass_b"] and phase != "static") else C_BORDER
        w_a = 3 if border_a == C_RED else 1
        w_b = 2 if border_b == C_GRN else 1
        draw.rectangle([x_a, y_panel, x_a + PANEL_W - 1, y_panel + PANEL_H - 1], outline=border_a, width=w_a)
        draw.rectangle([x_b, y_panel, x_b + PANEL_W - 1, y_panel + PANEL_H - 1], outline=border_b, width=w_b)

        # Top-left title & top-right live status badge inside each panel
        _draw_pill(draw, x_a + 10, y_panel + 10, "Rev A  (Defective)", f_rev, (255, 255, 255), C_INK, pad_x=10, pad_y=5, outline=C_BORDER)
        _draw_pill(draw, x_b + 10, y_panel + 10, "Rev B  (Fixed)", f_rev, (255, 255, 255), C_INK, pad_x=10, pad_y=5, outline=C_BORDER)

        if phase == "static":
            st_a = ("STATIC: 0 COLLISIONS", C_GRN_BG, C_GRN_TXT)
            st_b = ("STATIC: 0 COLLISIONS", C_GRN_BG, C_GRN_TXT)
            cap_a = ("Seated CAD looks clean — 0 static interferences", C_WHITE, C_INK, C_BORDER)
            cap_b = ("Seated CAD looks clean — 0 static interferences", C_WHITE, C_INK, C_BORDER)
        elif phase == "sweep":
            if step["lip_hit_a"]:
                st_a = ("SWEEP FAIL · COLLISION", C_RED, C_WHITE)
                cap_a = ("Blocked by internal lip (R=28 mm) · gap(z) = 0.70 mm", C_RED_BG, C_RED_TXT, C_RED)
            else:
                st_a = ("TESTING +Z SWEEP...", C_BLU_BG, C_BLU_TXT)
                cap_a = ("Auditing ordered +Z insertion trajectory T(s)...", C_WHITE, C_INK, C_BORDER)
            if step["sweep_pass_b"]:
                st_b = ("SWEEP PASS · CLEAR", C_GRN, C_WHITE)
                cap_b = ("Open bore (R=36 mm) clears +Z path · gap(z) = 2.50 mm", C_GRN_BG, C_GRN_TXT, C_GRN)
            else:
                st_b = ("TESTING +Z SWEEP...", C_BLU_BG, C_BLU_TXT)
                cap_b = ("Auditing ordered +Z insertion trajectory T(s)...", C_WHITE, C_INK, C_BORDER)
        else:
            if step["wrench_hit_a"]:
                st_a = ("WRENCH FAIL · BLOCKED", C_RED, C_WHITE)
                cap_a = ("Guard wall blocks required 60° finite-width wrench arc!", C_RED_BG, C_RED_TXT, C_RED)
            else:
                st_a = ("TESTING 60° WRENCH...", C_BLU_BG, C_BLU_TXT)
                cap_a = ("Sweeping 10 mm wide wrench across [-30°, +30°] arc...", C_WHITE, C_INK, C_BORDER)
            if step["wrench_pass_b"]:
                st_b = ("WRENCH PASS · 60° CLEAR", C_GRN, C_WHITE)
                cap_b = ("Guard wall removed — full 60° finite-width arc clear", C_GRN_BG, C_GRN_TXT, C_GRN)
            else:
                st_b = ("TESTING 60° WRENCH...", C_BLU_BG, C_BLU_TXT)
                cap_b = ("Sweeping 10 mm wide wrench across [-30°, +30°] arc...", C_WHITE, C_INK, C_BORDER)

        for px, st, cap in ((x_a, st_a, cap_a), (x_b, st_b, cap_b)):
            sb = draw.textbbox((0, 0), st[0], font=f_pill)
            sw = (sb[2] - sb[0]) + 20
            _draw_pill(draw, px + PANEL_W - sw - 10, y_panel + 12, st[0], f_pill, st[1], st[2], pad_x=10, pad_y=5)
            # Bottom callout banner inside viewport
            cb = draw.textbbox((0, 0), cap[0], font=f_note)
            cw = (cb[2] - cb[0]) + 22
            cx = px + (PANEL_W - cw) // 2
            _draw_pill(draw, cx, y_panel + PANEL_H - 36, cap[0], f_note, cap[1], cap[2], pad_x=11, pad_y=6, outline=cap[3])

        # Bottom footer strip
        y_ftr = y_panel + PANEL_H + MARGIN_Y
        draw.rectangle([0, y_ftr, CANVAS_W, CANVAS_H], fill=C_FTR)
        draw.line([0, y_ftr, CANVAS_W, y_ftr], fill=C_BORDER, width=1)
        # Thin overall progress bar along top of footer
        prog_w = int(CANVAS_W * (idx + 1) / len(timeline))
        draw.rectangle([0, y_ftr, prog_w, y_ftr + 3], fill=C_BLU)

        # Gate status pills per side
        sweep_done = (phase == "sweep" and (step["lip_hit_a"] or step["sweep_pass_b"])) or phase == "wrench"
        wrench_done_a = phase == "wrench" and step["wrench_hit_a"]
        wrench_done_b = phase == "wrench" and step["wrench_pass_b"]

        pills_a = [
            ("Static: 0", C_GRN_BG, C_GRN_TXT),
            ("Sweep: FAIL", C_RED_BG, C_RED_TXT) if sweep_done else ("Sweep: ...", C_MUTED_BG, C_MUTED_TXT),
            ("gap(z): 0.70", C_RED_BG, C_RED_TXT) if sweep_done else ("gap(z): ...", C_MUTED_BG, C_MUTED_TXT),
            ("Wrench: FAIL", C_RED_BG, C_RED_TXT) if wrench_done_a else ("Wrench: ...", C_MUTED_BG, C_MUTED_TXT),
        ]
        pills_b = [
            ("Static: 0", C_GRN_BG, C_GRN_TXT),
            ("Sweep: PASS", C_GRN_BG, C_GRN_TXT) if sweep_done else ("Sweep: ...", C_MUTED_BG, C_MUTED_TXT),
            ("gap(z): 2.50", C_GRN_BG, C_GRN_TXT) if sweep_done else ("gap(z): ...", C_MUTED_BG, C_MUTED_TXT),
            ("Wrench: PASS", C_GRN_BG, C_GRN_TXT) if wrench_done_b else ("Wrench: ...", C_MUTED_BG, C_MUTED_TXT),
        ]

        for px, pills in ((x_a, pills_a), (x_b, pills_b)):
            cur_x = px + 6
            for txt, bg, fg in pills:
                w = _draw_pill(draw, cur_x, y_ftr + 14, txt, f_mono, bg, fg, pad_x=8, pad_y=4, radius=5)
                cur_x += w + 8

        # Final verdict row
        if sweep_done:
            verd_a = ("VERDICT: CONCEPT / DRAFT  (exit 2 · DO NOT MACHINE)", C_RED, C_WHITE)
        else:
            verd_a = ("VERDICT: AUDITING DETERMINISTIC GATES...", C_MUTED_BG, C_MUTED_TXT)

        if wrench_done_b:
            verd_b = ("VERDICT: RELEASE-CANDIDATE  (exit 0 · READY FOR GATE 0)", C_GRN, C_WHITE)
        elif sweep_done:
            verd_b = ("VERDICT: AUDITING WRENCH ACCESS...", C_BLU_BG, C_BLU_TXT)
        else:
            verd_b = ("VERDICT: AUDITING DETERMINISTIC GATES...", C_MUTED_BG, C_MUTED_TXT)

        _draw_pill(draw, x_a + 6, y_ftr + 50, verd_a[0], f_verdict, verd_a[1], verd_a[2], pad_x=10, pad_y=5)
        _draw_pill(draw, x_b + 6, y_ftr + 50, verd_b[0], f_verdict, verd_b[1], verd_b[2], pad_x=10, pad_y=5)

        # Outer 1px frame border for clean display on both light & dark themes
        draw.rectangle([0, 0, CANVAS_W - 1, CANVAS_H - 1], outline=C_BORDER, width=1)

        out_png = comp_dir / f"frame_{idx:04d}.png"
        canvas.save(out_png)
        if dump_keyframes is not None and idx in keyframe_set:
            dump_keyframes.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out_png, dump_keyframes / f"keyframe_{idx:04d}_{phase}.png")


def _encode_gif(comp_dir: Path, out_gif: Path) -> None:
    out_gif.parent.mkdir(parents=True, exist_ok=True)
    palette = comp_dir / "palette.png"
    pattern = str(comp_dir / "frame_%04d.png")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-framerate",
            str(FPS),
            "-i",
            pattern,
            "-vf",
            "palettegen=max_colors=128:stats_mode=diff",
            str(palette),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-framerate",
            str(FPS),
            "-i",
            pattern,
            "-i",
            str(palette),
            "-lavfi",
            "paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle",
            str(out_gif),
        ],
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Render Rev A vs Rev B 3D DfX demo GIF.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT_GIF, help="Output GIF path.")
    parser.add_argument(
        "--dump-keyframes",
        type=Path,
        default=None,
        help="Optional directory to copy keyframe PNGs for visual inspection.",
    )
    args = parser.parse_args()

    for tool in ("pvpython", "ffmpeg"):
        if shutil.which(tool) is None:
            raise SystemExit(f"ERROR: required binary '{tool}' not found on PATH.")

    timeline = _build_timeline()
    with tempfile.TemporaryDirectory(prefix="mechdfx_gif_") as tmp:
        tmp_path = Path(tmp)
        mesh_dir = tmp_path / "meshes"
        raw_dir = tmp_path / "raw"
        comp_dir = tmp_path / "comp"
        mesh_dir.mkdir()
        raw_dir.mkdir()
        comp_dir.mkdir()

        print("1/4 Exporting cutaway & hero STLs from Rev A / Rev B STEP assemblies via FreeCAD...")
        _export_stl_meshes(mesh_dir)

        tl_path = tmp_path / "timeline.json"
        tl_path.write_text(json.dumps(timeline), encoding="utf-8")
        pv_script = tmp_path / "pv_render.py"
        pv_script.write_text(PV_RENDER_SCRIPT, encoding="utf-8")

        print(f"2/4 Rendering {len(timeline) * 2} 3D frames via pvpython...")
        subprocess.run(
            [
                "pvpython",
                "--force-offscreen-rendering",
                str(pv_script),
                str(mesh_dir),
                str(raw_dir),
                str(tl_path),
                str(PANEL_W),
                str(PANEL_H),
            ],
            check=True,
        )

        print("3/4 Compositing side-by-side overlays via Pillow...")
        _compose_frames(raw_dir, comp_dir, timeline, dump_keyframes=args.dump_keyframes)

        print(f"4/4 Encoding palette-optimized GIF -> {args.output} ...")
        _encode_gif(comp_dir, args.output)

    size_kb = args.output.stat().st_size / 1024.0
    print(f"OK: rendered {args.output} ({len(timeline)} frames @ {FPS} fps, {size_kb:.1f} KiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

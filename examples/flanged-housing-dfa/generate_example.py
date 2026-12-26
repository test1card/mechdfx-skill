#!/usr/bin/env python3
"""Generate NDA-free, physically consistent parametric bolted flanged housing STEP + audit JSON fixtures.

Every mass, 3D center of gravity, part count, fastener count (6 ISO 4762 M6x20 SHCS with true
20 mm under-head length engaging 8 mm into 13 mm blind M6 tap holes in bottom_service_cover),
O-ring face groove (4.80 x 2.70 mm), Rev B chamfered asymmetric guide studs, and Rev B M6
jack-screw tapped holes are physically modeled in the 3D STEP solids. Drawing tolerances and
load inputs are derived transparently alongside the solid dimensions.

FFF interchangeability discipline (ASME Y14.100-2017 / ASME Y14.35-2025 / ISO 10007:2017):
- Rev B assigns new part numbers (`-02`) to the 5 parts whose physical form/fit changed while
  retaining unchanged hardware P/Ns (`BALL-D18`, `SHCS-M6x20`) and STEP solid labels.
- Unmodeled discrete instrumentation (`RTD-STD-100` / `RTD-WIDE-100`) uses
  `cad_status: "unmodeled_discrete"` with `requires_designator: true`, distinct from the
  `bulk_consumable` threadlocker (`TLK-MED-243`, `qty: "AR"`, `uom: "mL"`) linked to `assembly_torques`.

Requires FreeCAD Part/Import (run with system python3 where FreeCAD is installed).
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

for p in ("/usr/lib/freecad/lib", "/usr/lib/freecad/Ext", "/usr/lib64/freecad/lib"):
    if p not in sys.path:
        sys.path.append(p)

import FreeCAD as FC  # type: ignore
import Import  # type: ignore
import Part  # type: ignore

OUT_DIR = Path(__file__).resolve().parent

# Material densities in kg/mm^3
RHO = {
    "Al 6061-T6": 2700e-9,
    "SS 304": 7930e-9,
    "Bronze C932": 8850e-9,
    "Hardened Steel": 7850e-9,
    "Alloy Steel 10.9": 7850e-9,
}

# Shared parametric dimensions (mm)
FLANGE_R_OUT = 62.0
FLANGE_H = 12.0           # 12.0 +/- 0.2 mm base flange + 8 mm nominal thread engagement in cover = 20.0 mm ISO 4762 M6x20 shank
FLANGE_BORE_R = 14.0      # Nominal Ø28.0 +/- 0.25 mm (DIAMETRAL tol -> radial +/- 0.125 mm -> R_bore_max = 14.125 mm)
FLANGE_BORE_DIA_TOL = 0.25
BOLT_CIRCLE_R = 52.0
BOLT_ANGLES_DEG = [0, 60, 120, 180, 240, 300]
COVER_H = 28.0            # SS 304 bottom service cover (~2.5 kg > 2.0 kg third-hand threshold)
TAP_DRILL_R = 2.5         # M6x1.0 standard 5.0 mm tap drill
TAP_DRILL_DEPTH = 13.0    # 13.0 +/- 0.2 mm cylindrical depth (min 12.8 - 4.0 runout/chip = 8.8 mm >= 8.4 mm max bolt penetration)
ORING_R_IN = 36.0         # Machined static face O-ring groove on cover top face (R = 36.0..40.80 mm, depth = 2.70 mm)
ORING_WIDTH_NOM = 4.80
ORING_DEPTH_NOM = 2.70
GUIDE_STUD_ANGLES_DEG = [30.0, 200.0]   # Asymmetric poka-yoke pair
GUIDE_STUD_CIRCLE_R = 47.0              # Hole inner wall at R = 47.0 - 3.4 = 43.60 mm -> +2.80 mm solid wall outside O-ring groove (R_out = 40.80 mm)!
JACK_SCREW_ANGLES_DEG = [90.0, 270.0]   # Between bolt pairs (60/120 and 240/300)


def _mass_and_cog(shape: Any, material: str) -> tuple[float, list[float]]:
    solids = list(shape.Solids)
    vol_mm3 = sum(float(s.Volume) for s in solids)
    mass_kg = round(vol_mm3 * RHO[material], 6)
    cx = sum(float(s.CenterOfMass.x) * float(s.Volume) for s in solids) / vol_mm3
    cy = sum(float(s.CenterOfMass.y) * float(s.Volume) for s in solids) / vol_mm3
    cz = sum(float(s.CenterOfMass.z) * float(s.Volume) for s in solids) / vol_mm3
    return mass_kg, [round(cx, 3), round(cy, 3), round(cz, 3)]


def _make_iso4762_m6x20_bolt(x: float, y: float, z_head_seat: float) -> Any:
    """True ISO 4762 M6x20 SHCS: head (R=5, H=6) above seat + exact 20.0 mm under-head shank (R=3)."""
    head = Part.makeCylinder(5.0, 6.0, FC.Vector(x, y, z_head_seat))
    shank = Part.makeCylinder(3.0, 20.0, FC.Vector(x, y, z_head_seat - 20.0))
    return head.fuse(shank)


def _build_revision(rev: str) -> tuple[list[tuple[str, Any, str, str]], dict[str, Any]]:
    is_rev_b = rev == "b"

    # 1. Base flange plate (Z = 0..12), outer R = 62, central bore R = 14, 6 M6 clearance holes (R=3.3)
    base = Part.makeCylinder(FLANGE_R_OUT, FLANGE_H).cut(Part.makeCylinder(FLANGE_BORE_R, FLANGE_H))
    for ang_deg in BOLT_ANGLES_DEG:
        a = math.radians(ang_deg)
        bx, by = BOLT_CIRCLE_R * math.cos(a), BOLT_CIRCLE_R * math.sin(a)
        base = base.cut(Part.makeCylinder(3.3, FLANGE_H, FC.Vector(bx, by, 0)))

    if not is_rev_b:
        # Rev A defect: guard wall at X = 59..65 (static clear of bolt_1 head at X=47..57),
        # blocks 60 deg finite-width wrench swing!
        guard = Part.makeBox(6.0, 36.0, 22.0, FC.Vector(59.0, -18.0, 0.0))
        base = base.fuse(guard)
    else:
        # Rev B fix: 2 physically chamfered asymmetric guide studs integral to base underside (Z = -24..0)
        for ang_deg in GUIDE_STUD_ANGLES_DEG:
            a = math.radians(ang_deg)
            gx, gy = GUIDE_STUD_CIRCLE_R * math.cos(a), GUIDE_STUD_CIRCLE_R * math.sin(a)
            shank = Part.makeCylinder(3.0, 23.0, FC.Vector(gx, gy, -23.0))
            chamfer_tip = Part.makeCone(2.0, 3.0, 1.0, FC.Vector(gx, gy, -24.0))
            base = base.fuse(shank).fuse(chamfer_tip)

    # 2. Bottom service cover (SS 304, Z = -28..0) with real O-ring face groove + 6 M6 blind tap holes!
    cover = Part.makeCylinder(FLANGE_R_OUT, COVER_H, FC.Vector(0, 0, -COVER_H))
    oring_groove = Part.makeCylinder(
        ORING_R_IN + ORING_WIDTH_NOM, ORING_DEPTH_NOM, FC.Vector(0, 0, -ORING_DEPTH_NOM)
    ).cut(Part.makeCylinder(ORING_R_IN, ORING_DEPTH_NOM, FC.Vector(0, 0, -ORING_DEPTH_NOM)))
    cover = cover.cut(oring_groove)

    # 6 blind M6 tap-drill holes (R=2.5, depth=13 mm from Z=-13..0) receiving 8 mm of the 20 mm M6x20 bolts
    for ang_deg in BOLT_ANGLES_DEG:
        a = math.radians(ang_deg)
        bx, by = BOLT_CIRCLE_R * math.cos(a), BOLT_CIRCLE_R * math.sin(a)
        cover = cover.cut(Part.makeCylinder(TAP_DRILL_R, TAP_DRILL_DEPTH, FC.Vector(bx, by, -TAP_DRILL_DEPTH)))

    if is_rev_b:
        # Matching guide-stud through-clearance holes (R=3.4)
        for ang_deg in GUIDE_STUD_ANGLES_DEG:
            a = math.radians(ang_deg)
            gx, gy = GUIDE_STUD_CIRCLE_R * math.cos(a), GUIDE_STUD_CIRCLE_R * math.sin(a)
            cover = cover.cut(Part.makeCylinder(3.4, COVER_H, FC.Vector(gx, gy, -COVER_H)))
        # 2 real M6 jack-screw through-tapped holes (R=2.5) at 90 deg and 270 deg bearing on base_flange
        for ang_deg in JACK_SCREW_ANGLES_DEG:
            a = math.radians(ang_deg)
            jx, jy = BOLT_CIRCLE_R * math.cos(a), BOLT_CIRCLE_R * math.sin(a)
            cover = cover.cut(Part.makeCylinder(TAP_DRILL_R, COVER_H, FC.Vector(jx, jy, -COVER_H)))

    # 3. Outer shroud (Z = 12..92), R_in = 36, R_out = 42, seated on base_flange at Z = 12
    shroud = Part.makeCylinder(42.0, 80.0, FC.Vector(0, 0, FLANGE_H)).cut(
        Part.makeCylinder(36.0, 80.0, FC.Vector(0, 0, FLANGE_H))
    )
    if not is_rev_b:
        # Rev A defect: internal overhanging lip (Z = 84..92, R = 28..36) blocks +Z insertion of carrier!
        lip = Part.makeCylinder(36.0, 8.0, FC.Vector(0, 0, 84.0)).cut(
            Part.makeCylinder(28.0, 8.0, FC.Vector(0, 0, 84.0))
        )
        shroud = shroud.fuse(lip)

    # 4. Inner cartridge carrier (Z = 12..72), R_in = 20, nominal R_out = 30 (6.0 mm nominal gap)
    # Mid-height collar at Z = 40..48: Rev A R=35.3 (gap=0.70 mm FAIL), Rev B R=33.5 (gap=2.50 mm PASS)
    collar_r = 33.5 if is_rev_b else 35.3
    carrier = Part.makeCylinder(30.0, 60.0, FC.Vector(0, 0, FLANGE_H)).cut(
        Part.makeCylinder(20.0, 60.0, FC.Vector(0, 0, FLANGE_H))
    )
    collar = Part.makeCylinder(collar_r, 8.0, FC.Vector(0, 0, 40.0)).cut(
        Part.makeCylinder(20.0, 8.0, FC.Vector(0, 0, 40.0))
    )
    carrier = carrier.fuse(collar)

    # 5. Seat ring (Z = 12..22), rests on base_flange annular shoulder around Ø28.0 +/- 0.25 mm bore
    # Exact diametral-to-radial tolerance derivation (1/2 of diametral tolerance applies per radial side):
    #   base_flange bore = Ø28.0 +/- 0.25 mm -> R_bore_max = 14.0 + 0.125 = 14.125 mm (D_inner_max = 28.25 mm)
    #   Rev B seat_ring OD = Ø34.5 +/- 0.25 mm -> R_out_min = 17.25 - 0.125 = 17.125 mm -> t_min = 3.00 mm exact!
    #   Rev A seat_ring OD = Ø31.7 +/- 0.25 mm -> R_out_min = 15.85 - 0.125 = 15.725 mm -> t_min = 1.60 mm exact!
    seat_r_out = 17.25 if is_rev_b else 15.85
    seat_r_in = 6.5 if is_rev_b else 10.0
    seat_od_dia_tol = 0.25
    r_bore_max = FLANGE_BORE_R + (FLANGE_BORE_DIA_TOL / 2.0)
    r_seat_out_min = seat_r_out - (seat_od_dia_tol / 2.0)
    t_min_derived = round(r_seat_out_min - r_bore_max, 6)
    seat_ring = Part.makeCylinder(seat_r_out, 10.0, FC.Vector(0, 0, FLANGE_H)).cut(
        Part.makeCylinder(seat_r_in, 10.0, FC.Vector(0, 0, FLANGE_H))
    )

    # 6. Alignment ball (R = 9.0 mm)
    z_ball = (FLANGE_H + 10.0) + math.sqrt(9.0**2 - seat_r_in**2) if is_rev_b else (FLANGE_H + 10.0)
    alignment_ball = Part.makeSphere(9.0, FC.Vector(0, 0, z_ball))

    # 7. Six true ISO 4762 M6x20 SHCS bolts (20 mm under-head shank: 12 mm in base + 8 mm in cover!)
    # FFF rule: non-interchangeable Rev B parts receive new P/Ns (-02); unchanged parts keep original P/Ns.
    suffix = "02" if is_rev_b else "01"
    parts: list[tuple[str, Any, str, str]] = [
        ("base_flange", base, f"FLG-BASE-{suffix}", "Al 6061-T6"),
        ("bottom_service_cover", cover, f"COV-BOT-{suffix}", "SS 304"),
        ("outer_shroud", shroud, f"SHD-OUT-{suffix}", "Al 6061-T6"),
        ("cartridge_carrier", carrier, f"CAR-INN-{suffix}", "SS 304"),
        ("seat_ring", seat_ring, f"SEAT-RNG-{suffix}", "Bronze C932"),
        ("alignment_ball", alignment_ball, "BALL-D18", "Hardened Steel"),
    ]
    for idx, ang_deg in enumerate(BOLT_ANGLES_DEG, start=1):
        a = math.radians(ang_deg)
        bx, by = BOLT_CIRCLE_R * math.cos(a), BOLT_CIRCLE_R * math.sin(a)
        parts.append((f"clamp_bolt_{idx}", _make_iso4762_m6x20_bolt(bx, by, FLANGE_H), "SHCS-M6x20", "Alloy Steel 10.9"))

    meta = {
        "seat_shoulder_d_inner_mm": round(2.0 * r_bore_max, 6),  # 28.25 mm worst-case max bore (Ø28.0 +/- 0.25 mm)
        "seat_shoulder_t_min_mm": t_min_derived,
        "seat_chamfer_in_mm": 0.5 if is_rev_b else 0.8,
        "seat_chamfer_out_mm": 0.5 if is_rev_b else 0.8,
        "rtd_pn": "RTD-WIDE-100" if is_rev_b else "RTD-STD-100",
    }
    return parts, meta


def _export_assembly(parts: list[tuple[str, Any, str, str]], step_path: Path) -> None:
    doc = FC.newDocument("flanged_housing")
    try:
        objs = []
        for label, shape, _, _ in parts:
            obj = doc.addObject("Part::Feature", label)
            obj.Label = label
            obj.Shape = shape
            objs.append(obj)
        doc.recompute()
        Import.export(objs, str(step_path))
    finally:
        FC.closeDocument(doc.Name)


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _emit_revision_artifacts(rev: str) -> None:
    is_rev_b = rev == "b"
    parts, meta = _build_revision(rev)
    step_name = "rev_b_fixed.step" if is_rev_b else "rev_a_defective.step"
    step_path = OUT_DIR / step_name
    _export_assembly(parts, step_path)
    step_sha256 = hashlib.sha256(step_path.read_bytes()).hexdigest()

    part_metrics: dict[str, dict[str, Any]] = {}
    by_pn: dict[str, dict[str, Any]] = {}
    for label, shape, pn, mat in parts:
        m_kg, cog = _mass_and_cog(shape, mat)
        part_metrics[label] = {"mass_kg": m_kg, "cog_mm": cog, "part_number": pn, "material": mat}
        if pn not in by_pn:
            by_pn[pn] = {"part_number": pn, "qty": 0, "mass_each_kg": m_kg, "material": mat}
            if pn == "SHCS-M6x20":
                by_pn[pn]["length_mm"] = 20
        by_pn[pn]["qty"] += 1

    # 1. Tolerance batch (bearing shoulder, machined O-ring groove, M6 blind tap, bolt torque)
    tol_data = {
        "checks": [
            {
                "id": "seat_ring_to_base_thrust_land",
                "type": "bearing_wall",
                "t_min_mm": meta["seat_shoulder_t_min_mm"],
                "d_inner_mm": meta["seat_shoulder_d_inner_mm"],
                "chamfer_in_max_mm": meta["seat_chamfer_in_mm"],
                "chamfer_out_max_mm": meta["seat_chamfer_out_mm"],
                "force_n": 3000,
                "bearing_mode": "annular",
                "allowable_bearing_mpa": 120,
            },
            {
                "id": "flange_oring",
                "type": "oring_groove",
                "cs_nom_mm": 3.53,
                "cs_tol_mm": 0.10,
                "groove_depth_min_mm": 2.65,
                "groove_depth_max_mm": 2.75,
                "groove_width_min_mm": 4.70,
                "groove_width_max_mm": 4.95,
                "groove_corner_radius_max_mm": 0.4,
            },
            {
                "id": "cover_m6_blind_tap",
                "type": "blind_tap",
                "part_thickness_min_mm": 27.8,
                "drill_depth_min_mm": 12.8,
                "drill_depth_max_mm": 13.2,
                "nominal_dia_mm": 6.0,
                "tap_drill_dia_mm": 5.0,
                "pitch_mm": 1.0,
                "tap_chamfer_form": "C",
                "chip_clearance_mm": 1.0,
                "bolt_length_min_mm": 19.8,
                "bolt_length_max_mm": 20.2,
                "clamped_stack_min_mm": 11.8,
                "clamped_stack_max_mm": 12.2,
                "thread_engagement_min_mm": 7.6,
                "min_engagement_factor": 1.0,
                "sealed_or_vacuum": False,
                "vented": False,
            },
            {
                "id": "clamp_bolt_m6",
                "type": "bolt_torque",
                "nominal_dia_mm": 6.0,
                "torque_nm": 4.5,
                "nut_factor_k": 0.20,
                "k_min": 0.16,
                "k_max": 0.24,
                "tool_min_nm": 2.0 if is_rev_b else 5.0,
                "tool_max_nm": 10.0 if is_rev_b else 50.0,
                "stress_area_mm2": 20.1,
                "proof_strength_mpa": 830.0,
                "min_required_preload_n": 2500.0,
            },
        ]
    }
    _write_json(OUT_DIR / f"rev_{rev}_tolerance.json", tol_data)

    # 2. Ergonomics (masses and 3D CoGs computed directly from STEP solids; explicit support_plane_z_mm & component_library)
    comp_lib = {
        lbl: {"mass_kg": info["mass_kg"], "cog_mm": info["cog_mm"]}
        for lbl, info in part_metrics.items()
    }
    all_names = list(part_metrics.keys())
    shroud_removed_names = [lbl for lbl in all_names if lbl != "outer_shroud"]
    cover_mass = part_metrics["bottom_service_cover"]["mass_kg"]

    erg_data = {
        "handling": [
            {
                "part_id": "bottom_service_cover",
                "mass_kg": cover_mass,
                "install_orientation": "overhead",
                "simultaneous_items": 2,
                "has_guide_feature": is_rev_b,
                "guide_engagement_mm": 23.0 if is_rev_b else None,
                "critical_guided_stroke_mm": 10.0 if is_rev_b else None,
                "has_lifting_provision": False,
            }
        ],
        "cog_stability": {
            "support_polygon_mm": [[-62, -62], [62, -62], [62, 62], [-62, 62]],
            "support_plane_z_mm": -COVER_H,
            "component_library": comp_lib,
            "states": [
                {"name": "assembled", "components": all_names},
                {"name": "shroud_removed", "components": shroud_removed_names},
            ],
        },
        "disassembly": [
            {
                "joint_id": "main_oring_flange",
                "estimated_breakaway_force_n": 320,
                "has_jack_screws": is_rev_b,
                "sealing_land_protected": is_rev_b,
                **(
                    {"jack_screw_count": 2, "jack_screw_capacity_n_each": 500}
                    if is_rev_b
                    else {}
                ),
            }
        ],
    }
    _write_json(OUT_DIR / f"rev_{rev}_ergonomics.json", erg_data)

    # 2b. Gate 5 DFM & Metrology inspection (bore TUR + stock cleanup allowance)
    dfm_data = {
        "checks": [
            {
                "id": "seat_bore_tur",
                "type": "metrology_guardband",
                "lsl": 27.75,
                "usl": 28.25,
                "u_expanded": 0.025 if is_rev_b else 0.10,
                "fail_on_low_tur": True,
            },
            {
                "id": "flange_plate_stock",
                "type": "stock_allowance",
                "raw_stock_nom_mm": 15.0 if is_rev_b else 12.0,
                "stock_minus_tol_mm": 0.5,
                "finished_max_mm": 12.2,
                "machined_sides": 2,
                "min_skim_per_side_mm": 0.5,
            },
        ]
    }
    _write_json(OUT_DIR / f"rev_{rev}_dfm.json", dfm_data)

    # 3. COTS envelope (Rev B pins synthetic training datasheet sidecars + SHA-256 + quote)
    cots_item: dict[str, Any] = {
        "id": "SENS-T1",
        "part_number": meta["rtd_pn"],
        "verified": True,
        "source_type": "primary_datasheet",
        "datasheet_source": (
            "Synthetic Training Fixture — Generic Wide-Range RTD Datasheet Rev 4, Table 1"
            if is_rev_b
            else "Synthetic Training Fixture — Generic RTD Datasheet Rev 2, Table 1"
        ),
        "rated": {
            "T_min_K": 200.0 if is_rev_b else 253.15,
            "T_max_K": 450.0 if is_rev_b else 398.15,
            "P_min_Pa": 0.0,
            "P_max_Pa": 500000.0,
            "environments": ["clean_dry_gas", "ambient"],
        },
    }
    if is_rev_b:
        ds_name = "rtd_wide_100_datasheet.txt"
        ds_path = OUT_DIR / ds_name
        ds_path.write_text(
            "[SYNTHETIC EXAMPLE FIXTURE — NOT A REAL MANUFACTURER PDF]\n"
            "Generic Wide-Range RTD Datasheet — Rev 4\n"
            "Part Number: RTD-WIDE-100\n"
            "Table 1 — Environmental & Operating Ratings\n"
            "Operating Temperature Range: 200.0 K to 450.0 K\n"
            "Operating Pressure Range: 0 Pa to 500000 Pa\n"
            "Compatible Media / Environments: clean_dry_gas, ambient\n",
            encoding="utf-8",
        )
        cots_item["evidence_file"] = ds_name
        cots_item["evidence_sha256"] = hashlib.sha256(ds_path.read_bytes()).hexdigest()
        cots_item["evidence_quote"] = "Operating Temperature Range: 200.0 K to 450.0 K"

    cots_data = {
        "operating_envelope": {
            "T_min_K": 233.15,
            "T_max_K": 358.15,
            "P_min_Pa": 100.0,
            "P_max_Pa": 200000.0,
            "environments": ["clean_dry_gas"],
        },
        "items": [cots_item],
    }
    _write_json(OUT_DIR / f"rev_{rev}_cots.json", cots_data)

    # 4. SSOT reconciliation (with FFF P/Ns, unmodeled_discrete RTD & O-ring, bulk AR threadlocker & document_header)
    cad_parts = list(by_pn.values())
    rtd_mass = 0.018
    oring_mass = 0.004
    bom_items = []
    drawing_callouts = []
    for bl_idx, row in enumerate(cad_parts, start=1):
        b_item = dict(row, balloon=str(bl_idx), cad_status="modeled")
        d_item: dict[str, Any] = {
            "balloon": str(bl_idx),
            "part_number": row["part_number"],
            "qty": row["qty"],
            "material": row["material"],
        }
        if row["part_number"] == "SHCS-M6x20":
            b_item["torque_nm"] = 4.5
            d_item["length_mm"] = 20
            d_item["torque_nm"] = 4.5
            if not is_rev_b:
                d_item["qty"] = 8  # Seeded Rev A bolt-count drift
        bom_items.append(b_item)
        drawing_callouts.append(d_item)

    rtd_balloon = str(len(cad_parts) + 1)
    rtd_mat = "Pt100 / SS 316L Sheath"
    bom_items.append({
        "part_number": meta["rtd_pn"],
        "balloon": rtd_balloon,
        "qty": 1,
        "mass_each_kg": rtd_mass,
        "material": rtd_mat,
        "cad_status": "unmodeled_discrete",
        "requires_designator": True,
    })
    drawing_callouts.append({
        "balloon": rtd_balloon,
        "part_number": meta["rtd_pn"],
        "qty": 1,
        "material": rtd_mat,
    })

    oring_balloon = str(len(cad_parts) + 2)
    oring_mat = "FKM 75 Shore A (AS568-234)"
    bom_items.append({
        "part_number": "ORING-AS568-234",
        "balloon": oring_balloon,
        "qty": 1,
        "mass_each_kg": oring_mass,
        "material": oring_mat,
        "cad_status": "unmodeled_discrete",
    })
    drawing_callouts.append({
        "balloon": oring_balloon,
        "part_number": "ORING-AS568-234",
        "qty": 1,
        "material": oring_mat,
    })

    tlk_balloon = str(len(cad_parts) + 3)
    tlk_mat = "Medium-Strength Methacrylate Threadlocker"
    bom_items.append({
        "part_number": "TLK-MED-243",
        "balloon": tlk_balloon,
        "qty": "AR",
        "uom": "mL",
        "material": tlk_mat,
        "cad_status": "bulk_consumable",
    })
    drawing_callouts.append({
        "balloon": tlk_balloon,
        "part_number": "TLK-MED-243",
        "qty": "AR",
        "uom": "mL",
        "material": tlk_mat,
    })

    total_mass = round(
        sum(
            item["qty"] * item["mass_each_kg"]
            for item in bom_items
            if item["qty"] != "AR"
        ),
        6,
    )
    doc_header = {
        "doc_id": "FH-ASM-001",
        "revision": "B" if is_rev_b else "A",
        "date_of_issue": "2026-12-24",
        "owner": "The mechdfx Authors",
        "lifecycle_state": "RELEASE-CANDIDATE" if is_rev_b else "CONCEPT / DRAFT",
        "designation_standard": "ASME Y14.44",
    }
    if is_rev_b:
        doc_header["eco_id"] = "ECO-001"

    ssot_data = {
        "document_header": doc_header,
        "source_artifacts": {
            "cad_step": {"path": step_name, "sha256": step_sha256},
        },
        "cad_parts": cad_parts,
        "bom_items": bom_items,
        "drawing_callouts": drawing_callouts,
        "schematic_designators": [{"designator": "RT1", "part_number": meta["rtd_pn"]}],
        "bom_designators": [{"designator": "RT1", "part_number": meta["rtd_pn"]}],
        "assembly_torques": [
            {
                "part_number": "SHCS-M6x20",
                "qty": 6,
                "torque_nm": 4.5,
                "lube_or_locker_pn": "TLK-MED-243",
                "friction_condition": "medium-strength anaerobic threadlocker",
                "k_factor_assumed": 0.20,
            }
        ],
        "declared_total_mass_kg": total_mass,
    }
    _write_json(OUT_DIR / f"rev_{rev}_ssot.json", ssot_data)


def main() -> None:
    _emit_revision_artifacts("a")
    _emit_revision_artifacts("b")

    # Shared assembly_plan.json — ALL 12 solids grounded with ZERO support_exempt_parts!
    bolt_steps = [
        {"part": f"clamp_bolt_{i}", "approach_vector": [0, 0, 1], "distance_mm": 30.0, "step_mm": 5.0}
        for i in range(1, 7)
    ]
    bolt_supports = [
        {"part": f"clamp_bolt_{i}", "supported_by": ["base_flange"], "contact_tol_mm": 0.05, "drop_axis": [0, 0, -1]}
        for i in range(1, 7)
    ]
    thread_engagements = [
        {
            "parts": [f"clamp_bolt_{i}", "bottom_service_cover"],
            "reason": "ISO M6x1.0 threaded engagement (major D=6.0 mm in D=5.0 mm tap-drill bore)",
            "allow_during_sweep": True,
        }
        for i in range(1, 7)
    ]

    assembly_plan = {
        "vol_tol_mm3": 1e-6,
        "ground_parts": ["base_flange"],
        "allowed_interferences": thread_engagements,
        "assembly_steps": [
            {"part": "base_flange", "distance_mm": 0.0},
            {"part": "bottom_service_cover", "approach_vector": [0, 0, -1], "distance_mm": 40.0, "step_mm": 5.0},
            {"part": "outer_shroud", "approach_vector": [0, 0, 1], "distance_mm": 90.0, "step_mm": 5.0},
            {"part": "seat_ring", "approach_vector": [0, 0, 1], "distance_mm": 90.0, "step_mm": 5.0},
            {"part": "cartridge_carrier", "approach_vector": [0, 0, 1], "distance_mm": 90.0, "step_mm": 5.0},
            {"part": "alignment_ball", "approach_vector": [0, 0, 1], "distance_mm": 90.0, "step_mm": 5.0},
            *bolt_steps,
        ],
        "tool_checks": [
            *[
                {
                    "id": f"clamp_bolt_{idx}_hex_socket",
                    "kind": "cylinder",
                    "stage_after_part": "clamp_bolt_6",
                    "origin_mm": [
                        round(BOLT_CIRCLE_R * math.cos(math.radians(ang_deg)), 4),
                        round(BOLT_CIRCLE_R * math.sin(math.radians(ang_deg)), 4),
                        FLANGE_H + 6.0,
                    ],
                    "axis": [0, 0, 1],
                    "radius_mm": 7.0,
                    "length_mm": 60.0,
                    "ignore_parts": [f"clamp_bolt_{idx}"],
                }
                for idx, ang_deg in enumerate(BOLT_ANGLES_DEG, start=1)
            ],
            {
                "id": "clamp_bolt_1_wrench_60deg",
                "kind": "wrench_arc",
                "stage_after_part": "clamp_bolt_6",
                "pivot_mm": [BOLT_CIRCLE_R, 0.0, FLANGE_H + 3.0],
                "axis": [0, 0, 1],
                "ref_dir": [1, 0, 0],
                "inner_radius_mm": 6.0,
                "outer_radius_mm": 45.0,
                "thickness_mm": 6.0,
                "handle_width_mm": 10.0,
                "start_angle_deg": -30.0,
                "arc_deg": 60.0,
                "ignore_parts": ["clamp_bolt_1"],
            },
        ],
        "support_checks": [
            {"part": "outer_shroud", "supported_by": ["base_flange"], "contact_tol_mm": 0.05, "drop_axis": [0, 0, -1]},
            {"part": "cartridge_carrier", "supported_by": ["base_flange"], "contact_tol_mm": 0.05, "drop_axis": [0, 0, -1]},
            {"part": "seat_ring", "supported_by": ["base_flange"], "contact_tol_mm": 0.05, "drop_axis": [0, 0, -1]},
            {"part": "alignment_ball", "supported_by": ["seat_ring"], "contact_tol_mm": 0.1, "drop_axis": [0, 0, -1]},
            *bolt_supports,
            {
                "part": "bottom_service_cover",
                "supported_by": [f"clamp_bolt_{i}" for i in range(1, 7)],
                "contact_tol_mm": 0.05,
                "drop_axis": [0, 0, -1],
                "bearing_mechanism": "threaded_fastener",
                "verification_ref": "rev_b_tolerance.json#cover_m6_blind_tap",
            },
        ],
        "clearance_profiles": [
            {
                "id": "carrier_to_shroud_radial_gap",
                "group_a": ["cartridge_carrier"],
                "group_b": ["outer_shroud"],
                "axis": "z",
                "z_min_mm": 12.0,
                "z_max_mm": 72.0,
                "step_mm": 4.0,
                "min_required_gap_mm": 2.0,
            }
        ],
    }
    _write_json(OUT_DIR / "assembly_plan.json", assembly_plan)
    print("Generated physically consistent Rev A & Rev B STEP assemblies (0 support exemptions!).")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Generate NDA-free, single-source parametric bolted flanged housing STEP + audit JSON fixtures.

Every mass, 3D center-of-gravity, part count, fastener count, and bearing shoulder dimension
in the generated JSON files is computed directly from the 3D OCCT solid geometry and material
densities — guaranteeing true 1:1 CAD <-> BOM <-> ergonomics <-> tolerance <-> COTS consistency.

Requires FreeCAD Part/Import (run with system python3 where FreeCAD is installed).
"""
from __future__ import annotations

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
FLANGE_H = 14.0
FLANGE_BORE_R = 14.0  # D_in = 28.0 mm -> real flat bearing shoulder for seat_ring!
BOLT_CIRCLE_R = 52.0
BOLT_ANGLES_DEG = [0, 60, 120, 180, 240, 300]
COVER_H = 26.0  # SS 304 bottom service cover (~2.48 kg > 2.0 kg third-hand threshold)
GUIDE_STUD_ANGLES_DEG = [30.0, 200.0]  # Asymmetric poka-yoke pair!
GUIDE_STUD_CIRCLE_R = 44.0


def _mass_and_cog(shape: Any, material: str) -> tuple[float, list[float]]:
    solids = list(shape.Solids)
    vol_mm3 = sum(float(s.Volume) for s in solids)
    mass_kg = round(vol_mm3 * RHO[material], 6)
    cx = sum(float(s.CenterOfMass.x) * float(s.Volume) for s in solids) / vol_mm3
    cy = sum(float(s.CenterOfMass.y) * float(s.Volume) for s in solids) / vol_mm3
    cz = sum(float(s.CenterOfMass.z) * float(s.Volume) for s in solids) / vol_mm3
    return mass_kg, [round(cx, 3), round(cy, 3), round(cz, 3)]


def _make_m6x20_bolt(x: float, y: float, z_head_seat: float) -> Any:
    """Modeled M6x20 socket-head cap screw: head (R=5, H=6) above seat + shank (R=3, L=14) in hole."""
    head = Part.makeCylinder(5.0, 6.0, FC.Vector(x, y, z_head_seat))
    shank = Part.makeCylinder(3.0, 14.0, FC.Vector(x, y, z_head_seat - 14.0))
    return head.fuse(shank)


def _build_revision(rev: str) -> tuple[list[tuple[str, Any, str, str]], dict[str, Any]]:
    """Build 3D OCCT solids for 'a' (defective) or 'b' (fixed) and return (parts, meta)."""
    is_rev_b = rev == "b"

    # 1. Base flange plate (Z = 0..14), outer R = 62, central bore R = 14, 6 bolt clearance holes (R=3.3)
    base = Part.makeCylinder(FLANGE_R_OUT, FLANGE_H).cut(Part.makeCylinder(FLANGE_BORE_R, FLANGE_H))
    for ang_deg in BOLT_ANGLES_DEG:
        a = math.radians(ang_deg)
        bx, by = BOLT_CIRCLE_R * math.cos(a), BOLT_CIRCLE_R * math.sin(a)
        base = base.cut(Part.makeCylinder(3.3, FLANGE_H, FC.Vector(bx, by, 0)))

    if not is_rev_b:
        # Rev A defect: side guard wall at X = 59..65 (static clear of bolt_1 head at X=47..57),
        # but blocks the 60 deg open-end wrench swing arc (with finite handle width)!
        guard = Part.makeBox(6.0, 36.0, 24.0, FC.Vector(59.0, -18.0, 0.0))
        base = base.fuse(guard)
    else:
        # Rev B fix: two asymmetric chamfered guide studs integral to base underside (Z = -24..0)
        for ang_deg in GUIDE_STUD_ANGLES_DEG:
            a = math.radians(ang_deg)
            gx, gy = GUIDE_STUD_CIRCLE_R * math.cos(a), GUIDE_STUD_CIRCLE_R * math.sin(a)
            stud = Part.makeCylinder(3.0, 24.0, FC.Vector(gx, gy, -24.0))
            base = base.fuse(stud)

    # 2. Bottom service cover (SS 304, Z = -26..0, installed overhead from below!)
    cover = Part.makeCylinder(FLANGE_R_OUT, COVER_H, FC.Vector(0, 0, -COVER_H))
    if is_rev_b:
        # Matching clearance holes (R=3.4) for asymmetric guide studs so cover hangs hands-free
        for ang_deg in GUIDE_STUD_ANGLES_DEG:
            a = math.radians(ang_deg)
            gx, gy = GUIDE_STUD_CIRCLE_R * math.cos(a), GUIDE_STUD_CIRCLE_R * math.sin(a)
            cover = cover.cut(Part.makeCylinder(3.4, COVER_H, FC.Vector(gx, gy, -COVER_H)))

    # 3. Outer shroud (Z = 14..94), R_in = 36, R_out = 42, seated on base_flange at Z = 14
    shroud = Part.makeCylinder(42.0, 80.0, FC.Vector(0, 0, FLANGE_H)).cut(
        Part.makeCylinder(36.0, 80.0, FC.Vector(0, 0, FLANGE_H))
    )
    if not is_rev_b:
        # Rev A defect: internal overhanging lip (Z = 86..94, R = 28..36) -> static clear,
        # blocks +Z insertion of cartridge_carrier!
        lip = Part.makeCylinder(36.0, 8.0, FC.Vector(0, 0, 86.0)).cut(
            Part.makeCylinder(28.0, 8.0, FC.Vector(0, 0, 86.0))
        )
        shroud = shroud.fuse(lip)

    # 4. Inner cartridge carrier (Z = 14..74), R_in = 20, nominal R_out = 30 (6.0 mm nominal radial gap)
    # Mid-height collar at Z = 42..50: Rev A R = 35.3 (gap = 0.70 mm FAIL), Rev B R = 33.5 (gap = 2.50 mm PASS)
    collar_r = 33.5 if is_rev_b else 35.3
    carrier = Part.makeCylinder(30.0, 60.0, FC.Vector(0, 0, FLANGE_H)).cut(
        Part.makeCylinder(20.0, 60.0, FC.Vector(0, 0, FLANGE_H))
    )
    collar = Part.makeCylinder(collar_r, 8.0, FC.Vector(0, 0, 42.0)).cut(
        Part.makeCylinder(20.0, 8.0, FC.Vector(0, 0, 42.0))
    )
    carrier = carrier.fuse(collar)

    # 5. Seat ring (Z = 14..24), rests on base_flange annular shoulder around R_bore = 14.0 mm!
    # Rev A: R_out = 15.6 mm (radial bearing shoulder = 1.6 mm, eaten by 0.8 + 0.8 chamfers!)
    #        and R_in = 10.0 mm (alignment_ball R=9 drops straight through!)
    # Rev B: R_out = 17.5 mm (radial shoulder = 3.5 mm nom / 3.0 mm worst-case min; 0.5 + 0.5 chamfers -> 2.0 mm flat land!)
    #        and R_in = 6.5 mm (retains R=9.0 alignment_ball solidly!)
    seat_r_out = 17.5 if is_rev_b else 15.6
    seat_r_in = 6.5 if is_rev_b else 10.0
    seat_ring = Part.makeCylinder(seat_r_out, 10.0, FC.Vector(0, 0, FLANGE_H)).cut(
        Part.makeCylinder(seat_r_in, 10.0, FC.Vector(0, 0, FLANGE_H))
    )

    # 6. Alignment ball (R = 9.0 mm)
    if is_rev_b:
        z_ball = (FLANGE_H + 10.0) + math.sqrt(9.0**2 - seat_r_in**2)
    else:
        z_ball = FLANGE_H + 10.0  # Floating inside oversized R=10 bore -> drops through!
    alignment_ball = Part.makeSphere(9.0, FC.Vector(0, 0, z_ball))

    # 7. Six M6x20 clamp bolts (all 6 physically modeled on R = 52 mm bolt circle!)
    parts: list[tuple[str, Any, str, str]] = [
        ("base_flange", base, "FLG-BASE-01", "Al 6061-T6"),
        ("bottom_service_cover", cover, "COV-BOT-01", "SS 304"),
        ("outer_shroud", shroud, "SHD-OUT-01", "Al 6061-T6"),
        ("cartridge_carrier", carrier, "CAR-INN-01", "SS 304"),
        ("seat_ring", seat_ring, "SEAT-RNG-01", "Bronze C932"),
        ("alignment_ball", alignment_ball, "BALL-D18", "Hardened Steel"),
    ]
    for idx, ang_deg in enumerate(BOLT_ANGLES_DEG, start=1):
        a = math.radians(ang_deg)
        bx, by = BOLT_CIRCLE_R * math.cos(a), BOLT_CIRCLE_R * math.sin(a)
        parts.append((f"clamp_bolt_{idx}", _make_m6x20_bolt(bx, by, FLANGE_H), "SHCS-M6x20", "Alloy Steel 10.9"))

    meta = {
        "seat_shoulder_d_inner_mm": 2.0 * FLANGE_BORE_R,  # 28.0 mm
        "seat_shoulder_t_min_mm": 3.0 if is_rev_b else 1.6,  # Worst-case radial shoulder on base_flange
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
    _export_assembly(parts, OUT_DIR / step_name)

    # Compute exact CAD masses & CoGs directly from solids!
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

    # 1. Tolerance / bearing / O-ring / bolt-torque batch (using actual CAD shoulder geometry!)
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

    # 2. Ergonomics (exact CAD-derived masses and 3D CoGs for ALL states!)
    all_comps = [
        {"name": lbl, "mass_kg": info["mass_kg"], "cog_mm": info["cog_mm"]}
        for lbl, info in part_metrics.items()
    ]
    shroud_removed_comps = [c for c in all_comps if c["name"] != "outer_shroud"]
    cover_mass = part_metrics["bottom_service_cover"]["mass_kg"]

    erg_data = {
        "handling": [
            {
                "part_id": "bottom_service_cover",
                "mass_kg": cover_mass,
                "install_orientation": "overhead",
                "simultaneous_items": 2,
                "has_guide_feature": is_rev_b,
                "has_lifting_provision": False,
            }
        ],
        "cog_stability": {
            "support_polygon_mm": [[-62, -62], [62, -62], [62, 62], [-62, 62]],
            "states": [
                {"name": "assembled", "components": all_comps},
                {"name": "shroud_removed", "components": shroud_removed_comps},
            ],
        },
        "disassembly": [
            {
                "joint_id": "main_oring_flange",
                "estimated_breakaway_force_n": 320,
                "has_jack_screws": is_rev_b,
                **(
                    {"jack_screw_count": 2, "jack_screw_capacity_n_each": 500}
                    if is_rev_b
                    else {}
                ),
            }
        ],
    }
    _write_json(OUT_DIR / f"rev_{rev}_ergonomics.json", erg_data)

    # 3. COTS envelope (consistent P/N with SSOT!)
    cots_data = {
        "operating_envelope": {
            "T_min_K": 233.15,
            "T_max_K": 358.15,
            "P_min_Pa": 100.0,
            "P_max_Pa": 200000.0,
            "environments": ["clean_dry_gas"],
        },
        "items": [
            {
                "id": "SENS-T1",
                "part_number": meta["rtd_pn"],
                "verified": True,
                "datasheet_source": (
                    "Generic Wide-Range RTD Datasheet Rev 4, Table 1"
                    if is_rev_b
                    else "Generic RTD Datasheet Rev 2, Table 1"
                ),
                "rated": {
                    "T_min_K": 200.0 if is_rev_b else 253.15,
                    "T_max_K": 450.0 if is_rev_b else 398.15,
                    "P_min_Pa": 0.0,
                    "P_max_Pa": 500000.0,
                    "environments": ["clean_dry_gas", "ambient"],
                },
            }
        ],
    }
    _write_json(OUT_DIR / f"rev_{rev}_cots.json", cots_data)

    # 4. SSOT reconciliation (100% derived from CAD solids + consistent RTD P/N!)
    cad_parts = list(by_pn.values())
    rtd_mass = 0.018
    bom_items = []
    drawing_callouts = []
    for bl_idx, row in enumerate(cad_parts, start=1):
        b_item = dict(row, balloon=str(bl_idx))
        d_item: dict[str, Any] = {"balloon": str(bl_idx), "part_number": row["part_number"], "qty": row["qty"]}
        if row["part_number"] == "SHCS-M6x20":
            b_item["torque_nm"] = 4.5
            d_item["length_mm"] = 20
            d_item["torque_nm"] = 4.5
            if not is_rev_b:
                d_item["qty"] = 8  # Seeded Rev A bolt-count drift (BOM=6 vs drawing=8)
        bom_items.append(b_item)
        drawing_callouts.append(d_item)

    rtd_balloon = str(len(cad_parts) + 1)
    bom_items.append({
        "part_number": meta["rtd_pn"],
        "balloon": rtd_balloon,
        "qty": 1,
        "mass_each_kg": rtd_mass,
        "non_cad_consumable": True,
    })
    drawing_callouts.append({"balloon": rtd_balloon, "part_number": meta["rtd_pn"], "qty": 1})

    total_mass = round(sum(item["qty"] * item["mass_each_kg"] for item in bom_items), 6)
    ssot_data = {
        "cad_parts": cad_parts,
        "bom_items": bom_items,
        "drawing_callouts": drawing_callouts,
        "schematic_designators": [{"designator": "RT1", "part_number": meta["rtd_pn"]}],
        "bom_designators": [{"designator": "RT1", "part_number": meta["rtd_pn"]}],
        "assembly_torques": [{"part_number": "SHCS-M6x20", "qty": 6, "torque_nm": 4.5}],
        "declared_total_mass_kg": total_mass,
    }
    _write_json(OUT_DIR / f"rev_{rev}_ssot.json", ssot_data)


def main() -> None:
    _emit_revision_artifacts("a")
    _emit_revision_artifacts("b")

    # Shared assembly_plan.json covering FULL grounded support graph (all 12 parts!)
    bolt_steps = [
        {"part": f"clamp_bolt_{i}", "approach_vector": [0, 0, 1], "distance_mm": 30.0, "step_mm": 5.0}
        for i in range(1, 7)
    ]
    bolt_supports = [
        {"part": f"clamp_bolt_{i}", "supported_by": ["base_flange"], "contact_tol_mm": 0.05, "drop_axis": [0, 0, -1]}
        for i in range(1, 7)
    ]

    assembly_plan = {
        "vol_tol_mm3": 1e-6,
        "ground_parts": ["base_flange"],
        "support_exempt_parts": [
            {
                "part": "bottom_service_cover",
                "reason": "Bottom flange cover retained upward in tension by fasteners and guide studs",
            }
        ],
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
            {
                "id": "clamp_bolt_1_hex_socket",
                "kind": "cylinder",
                "stage_after_part": "clamp_bolt_6",
                "origin_mm": [BOLT_CIRCLE_R, 0.0, FLANGE_H + 6.0],
                "axis": [0, 0, 1],
                "radius_mm": 7.0,
                "length_mm": 60.0,
                "ignore_parts": ["clamp_bolt_1"],
            },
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
        ],
        "clearance_profiles": [
            {
                "id": "carrier_to_shroud_radial_gap",
                "group_a": ["cartridge_carrier"],
                "group_b": ["outer_shroud"],
                "axis": "z",
                "z_min_mm": 14.0,
                "z_max_mm": 74.0,
                "step_mm": 4.0,
                "min_required_gap_mm": 2.0,
            }
        ],
    }
    _write_json(OUT_DIR / "assembly_plan.json", assembly_plan)
    print("Generated unified single-source Rev A & Rev B STEP assemblies and JSON fixtures.")


if __name__ == "__main__":
    main()

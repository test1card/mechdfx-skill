#!/usr/bin/env python3
"""Deterministic SSOT 1:1 reconciliation across CAD, BOM, drawing callouts, and schematics.

Catches hardware release drift before machining or procurement using exact Decimal JSON
ingestion and symmetric presence checks (never silently skipping missing attributes):
  - Duplicate part numbers, balloons, or schematic designators
  - CAD <-> BOM 1:1 reconciliation (missing/extra parts, qty, per-part mass, material, length;
    if either side specifies material/length/mass, the other side MUST also specify and match it!)
  - Total mass rollup consistency (fails closed with INCONCLUSIVE if masses are missing)
  - BOM <-> Drawing balloon callouts (balloon ID, P/N, qty, torque, length — symmetric!)
  - Schematic <-> BOM designators (1:1 designator & P/N match, aggregate count == BOM qty)
  - Assembly-manual fastener torques <-> BOM (bidirectional: every BOM torque must appear in
    assembly_torques and vice versa!)

Fail-closed exit codes: 0 = PASS, 1 = INCONCLUSIVE, 2 = FAIL / invalid args, 3 = WARN.
Note: Test-plan and cost-sheet governance reconciliation is tracked via Gate 7 human review.

Stdlib only (Python 3.10+). Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
import json
import math
import numbers
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}


def _is_bool_like(val: object) -> bool:
    return isinstance(val, bool) or type(val).__name__ == "bool_"


def _require_bool(val: object, name: str) -> bool:
    if not isinstance(val, bool):
        raise ValueError(f"{name} must be a JSON boolean (true/false), got {type(val).__name__}")
    return val


def _to_fraction(val: object, name: str) -> Fraction:
    if _is_bool_like(val):
        raise ValueError(f"{name} must be a finite real number (got bool)")
    if isinstance(val, numbers.Integral):
        return Fraction(int(val))
    if isinstance(val, Fraction):
        return val
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError(f"{name} must be finite")
        return Fraction(val)
    if isinstance(val, numbers.Real):
        fv = float(val)
        if not math.isfinite(fv):
            raise ValueError(f"{name} must be finite")
        return Fraction(Decimal(str(fv)))
    raise ValueError(f"{name} must be a finite real number")


def _to_nonneg_int(val: object, name: str) -> int:
    if _is_bool_like(val) or not isinstance(val, int) or val < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return val


def _norm_str(val: Any) -> str:
    return " ".join(str(val).strip().lower().split())


def _reject_constant(val: str) -> Any:
    raise ValueError(f"Non-standard JSON numeric constant not allowed: {val!r}")


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _loads_exact(text: str) -> Any:
    return json.loads(text, parse_float=Decimal, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs)


def _close_exact(a: Fraction, b: Fraction, abs_tol: Fraction, rel_tol: Fraction) -> bool:
    diff = abs(a - b)
    scale = max(abs(a), abs(b))
    bound = max(abs_tol, rel_tol * scale)
    return diff <= bound


def _index_unique(rows: list[dict[str, Any]], key: str, label: str, diffs: list[str]) -> dict[str, dict[str, Any]]:
    idx: dict[str, dict[str, Any]] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"{label}[{i}] must be an object")
        raw = row.get(key)
        if raw is None or not str(raw).strip():
            raise ValueError(f"{label}[{i}] missing non-empty '{key}'")
        k = str(raw).strip()
        if k in idx:
            diffs.append(f"Duplicate {key} '{k}' in {label}.")
        else:
            idx[k] = row
    return idx


def check_ssot_consistency(spec: dict[str, Any]) -> dict[str, Any]:
    """Reconcile CAD, BOM, drawing callouts, schematic designators, and assembly torques."""
    if not isinstance(spec, dict):
        raise ValueError("Specification must be a JSON object")
    allowed_top = {
        "mass_rel_tol", "mass_abs_tol_kg", "torque_abs_tol_nm", "length_abs_tol_mm",
        "cad_parts", "bom_items", "drawing_callouts", "schematic_designators",
        "bom_designators", "assembly_torques", "declared_total_mass_kg",
    }
    extra_top = set(spec.keys()) - allowed_top
    if extra_top:
        raise ValueError(f"Unknown top-level key(s) in SSOT spec: {sorted(extra_top)}")

    mass_rel_tol = _to_fraction(spec.get("mass_rel_tol", Fraction(1, 50)), "mass_rel_tol")
    mass_abs_tol = _to_fraction(spec.get("mass_abs_tol_kg", Fraction(5, 1000)), "mass_abs_tol_kg")
    torque_tol = _to_fraction(spec.get("torque_abs_tol_nm", 0), "torque_abs_tol_nm")
    length_tol = _to_fraction(spec.get("length_abs_tol_mm", 0), "length_abs_tol_mm")
    if mass_rel_tol < 0 or mass_abs_tol < 0 or torque_tol < 0 or length_tol < 0:
        raise ValueError("Tolerances must be >= 0")

    cad_rows = spec.get("cad_parts")
    bom_rows = spec.get("bom_items")
    if not isinstance(cad_rows, list) or not isinstance(bom_rows, list):
        raise ValueError("Both 'cad_parts' and 'bom_items' lists are required")
    if not cad_rows and not bom_rows:
        raise ValueError("'cad_parts' and 'bom_items' cannot both be empty")

    diffs: dict[str, list[str]] = {
        "duplicates": [],
        "cad_vs_bom": [],
        "mass_rollup": [],
        "bom_vs_drawing": [],
        "schematic_vs_bom": [],
        "assembly_torques": [],
    }
    inconclusive_reasons: list[str] = []
    checked_sections = ["cad_vs_bom"]
    unchecked_sections: list[str] = []

    cad_by_pn = _index_unique(cad_rows, "part_number", "cad_parts", diffs["duplicates"])
    bom_by_pn = _index_unique(bom_rows, "part_number", "bom_items", diffs["duplicates"])

    # 1. CAD <-> BOM 1:1 reconciliation (symmetric attribute presence!)
    cad_total_mass = Fraction(0)
    bom_total_mass = Fraction(0)
    cad_has_all_masses = True
    bom_has_all_masses = True

    for pn, c_row in sorted(cad_by_pn.items()):
        c_qty = _to_nonneg_int(c_row["qty"], f"cad_parts[{pn}].qty")
        if c_row.get("mass_each_kg") is not None:
            cm = _to_fraction(c_row["mass_each_kg"], f"cad_parts[{pn}].mass_each_kg")
            if cm < 0:
                raise ValueError(f"cad_parts[{pn}].mass_each_kg must be >= 0")
            cad_total_mass += c_qty * cm
        else:
            cad_has_all_masses = False
        if pn not in bom_by_pn:
            diffs["cad_vs_bom"].append(f"Part '{pn}' present in CAD (qty={c_qty}) but missing from BOM.")

    for pn, b_row in sorted(bom_by_pn.items()):
        b_qty = _to_nonneg_int(b_row["qty"], f"bom_items[{pn}].qty")
        non_cad_raw = b_row.get("non_cad_consumable", False)
        non_cad = _require_bool(non_cad_raw, f"bom_items[{pn}].non_cad_consumable")
        if b_row.get("mass_each_kg") is not None:
            bm = _to_fraction(b_row["mass_each_kg"], f"bom_items[{pn}].mass_each_kg")
            if bm < 0:
                raise ValueError(f"bom_items[{pn}].mass_each_kg must be >= 0")
            bom_total_mass += b_qty * bm
        else:
            bom_has_all_masses = False

        if pn not in cad_by_pn:
            if not non_cad:
                diffs["cad_vs_bom"].append(
                    f"Part '{pn}' present in BOM (qty={b_qty}) but missing from CAD "
                    "(not marked non_cad_consumable=true)."
                )
            continue

        c_row = cad_by_pn[pn]
        c_qty = _to_nonneg_int(c_row["qty"], f"cad_parts[{pn}].qty")
        if c_qty != b_qty:
            diffs["cad_vs_bom"].append(f"Qty mismatch for '{pn}': CAD={c_qty} vs BOM={b_qty}.")

        # Symmetric mass check
        c_mass, b_mass = c_row.get("mass_each_kg"), b_row.get("mass_each_kg")
        if (c_mass is None) != (b_mass is None):
            diffs["cad_vs_bom"].append(
                f"Mass specified on only one side for '{pn}': CAD={c_mass} vs BOM={b_mass}."
            )
        elif c_mass is not None and b_mass is not None:
            cm = _to_fraction(c_mass, f"cad_parts[{pn}].mass_each_kg")
            bm = _to_fraction(b_mass, f"bom_items[{pn}].mass_each_kg")
            if not _close_exact(cm, bm, mass_abs_tol, mass_rel_tol):
                diffs["cad_vs_bom"].append(
                    f"Mass mismatch for '{pn}': CAD={float(cm):.4f} kg vs BOM={float(bm):.4f} kg."
                )

        # Symmetric material check
        c_mat, b_mat = c_row.get("material"), b_row.get("material")
        if (c_mat is None) != (b_mat is None):
            diffs["cad_vs_bom"].append(
                f"Material specified on only one side for '{pn}': CAD={c_mat!r} vs BOM={b_mat!r}."
            )
        elif c_mat is not None and b_mat is not None:
            if _norm_str(c_mat) != _norm_str(b_mat):
                diffs["cad_vs_bom"].append(
                    f"Material mismatch for '{pn}': CAD='{c_mat}' vs BOM='{b_mat}'."
                )

        # Symmetric length check
        c_len, b_len = c_row.get("length_mm"), b_row.get("length_mm")
        if (c_len is None) != (b_len is None):
            diffs["cad_vs_bom"].append(
                f"Length specified on only one side for '{pn}': CAD={c_len} vs BOM={b_len}."
            )
        elif c_len is not None and b_len is not None:
            cl = _to_fraction(c_len, f"cad_parts[{pn}].length_mm")
            bl = _to_fraction(b_len, f"bom_items[{pn}].length_mm")
            if abs(cl - bl) > length_tol:
                diffs["cad_vs_bom"].append(
                    f"Length mismatch for '{pn}': CAD={float(cl):.3g} mm vs BOM={float(bl):.3g} mm."
                )

    # 2. Mass rollup consistency (fail-closed if masses missing)
    if cad_has_all_masses and bom_has_all_masses:
        checked_sections.append("mass_rollup")
        bom_cad_only_mass = Fraction(0)
        for pn, b_row in bom_by_pn.items():
            if not _require_bool(b_row.get("non_cad_consumable", False), f"bom_items[{pn}].non_cad_consumable"):
                bom_cad_only_mass += _to_nonneg_int(b_row["qty"], "qty") * _to_fraction(
                    b_row["mass_each_kg"], "mass"
                )
        if not _close_exact(cad_total_mass, bom_cad_only_mass, mass_abs_tol, mass_rel_tol):
            diffs["mass_rollup"].append(
                f"Total modeled mass mismatch: CAD={float(cad_total_mass):.4f} kg vs "
                f"BOM(modeled)={float(bom_cad_only_mass):.4f} kg."
            )
    else:
        inconclusive_reasons.append("Mass rollup skipped because one or more CAD/BOM rows omit mass_each_kg.")

    if spec.get("declared_total_mass_kg") is not None:
        decl = _to_fraction(spec["declared_total_mass_kg"], "declared_total_mass_kg")
        if decl < 0:
            raise ValueError("declared_total_mass_kg must be >= 0")
        if not bom_has_all_masses:
            diffs["mass_rollup"].append(
                "declared_total_mass_kg provided, but some BOM items lack mass_each_kg."
            )
        elif not _close_exact(bom_total_mass, decl, mass_abs_tol, mass_rel_tol):
            diffs["mass_rollup"].append(
                f"Declared total mass {float(decl):.4f} kg != BOM rollup {float(bom_total_mass):.4f} kg."
            )

    # 3. BOM <-> Drawing balloon callouts
    if "drawing_callouts" in spec and spec["drawing_callouts"] is not None:
        checked_sections.append("bom_vs_drawing")
        drw_rows = spec["drawing_callouts"]
        if not isinstance(drw_rows, list):
            raise ValueError("'drawing_callouts' must be a list")
        bom_by_balloon = _index_unique(
            [r for r in bom_rows if r.get("balloon") is not None],
            "balloon", "bom_items", diffs["duplicates"],
        )
        for r in bom_rows:
            if r.get("balloon") is None:
                diffs["bom_vs_drawing"].append(
                    f"BOM item '{r['part_number']}' has no balloon number while drawing_callouts are audited."
                )
        drw_by_balloon = _index_unique(drw_rows, "balloon", "drawing_callouts", diffs["duplicates"])

        for bl, b_row in sorted(bom_by_balloon.items()):
            if bl not in drw_by_balloon:
                diffs["bom_vs_drawing"].append(
                    f"BOM balloon '{bl}' ({b_row['part_number']}) missing from drawing callouts."
                )
                continue
            d_row = drw_by_balloon[bl]
            if str(d_row.get("part_number", "")).strip() != str(b_row["part_number"]).strip():
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' P/N mismatch: BOM='{b_row['part_number']}' vs drawing='{d_row.get('part_number')}'."
                )
            b_qty = _to_nonneg_int(b_row["qty"], "bom.qty")
            d_qty = _to_nonneg_int(d_row["qty"], f"drawing_callouts[{bl}].qty")
            if b_qty != d_qty:
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({b_row['part_number']}) qty mismatch: BOM={b_qty} vs drawing={d_qty}."
                )
            b_tq, d_tq = b_row.get("torque_nm"), d_row.get("torque_nm")
            if (b_tq is None) != (d_tq is None):
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({b_row['part_number']}) torque specified on only one side "
                    f"(BOM={b_tq}, drawing={d_tq})."
                )
            elif b_tq is not None and d_tq is not None:
                if abs(_to_fraction(b_tq, "bom.torque") - _to_fraction(d_tq, "drw.torque")) > torque_tol:
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({b_row['part_number']}) torque mismatch: "
                        f"BOM={b_tq} N*m vs drawing={d_tq} N*m."
                    )
            b_len, d_len = b_row.get("length_mm"), d_row.get("length_mm")
            if (b_len is None) != (d_len is None):
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({b_row['part_number']}) length_mm specified on only one side "
                    f"(BOM={b_len}, drawing={d_len})."
                )
            elif b_len is not None and d_len is not None:
                if abs(_to_fraction(b_len, "bom.length") - _to_fraction(d_len, "drw.length")) > length_tol:
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({b_row['part_number']}) length mismatch: "
                        f"BOM={b_len} mm vs drawing={d_len} mm."
                    )

        for bl, d_row in sorted(drw_by_balloon.items()):
            if bl not in bom_by_balloon:
                diffs["bom_vs_drawing"].append(
                    f"Drawing balloon '{bl}' ({d_row.get('part_number')}) missing from BOM."
                )
    else:
        unchecked_sections.append("bom_vs_drawing")

    # 4. Schematic <-> BOM designators
    if spec.get("schematic_designators") is not None or spec.get("bom_designators") is not None:
        checked_sections.append("schematic_vs_bom")
        sch_rows = spec.get("schematic_designators") or []
        bdes_rows = spec.get("bom_designators") or []
        if not isinstance(sch_rows, list) or not isinstance(bdes_rows, list):
            raise ValueError("'schematic_designators' and 'bom_designators' must be lists")
        sch_by_des = _index_unique(sch_rows, "designator", "schematic_designators", diffs["duplicates"])
        bom_by_des = _index_unique(bdes_rows, "designator", "bom_designators", diffs["duplicates"])

        counts_by_pn: dict[str, int] = {}
        for des, s_row in sorted(sch_by_des.items()):
            s_pn = str(s_row.get("part_number", "")).strip()
            if not s_pn:
                raise ValueError(f"schematic_designators[{des}] missing part_number")
            counts_by_pn[s_pn] = counts_by_pn.get(s_pn, 0) + 1
            if des not in bom_by_des:
                diffs["schematic_vs_bom"].append(
                    f"Schematic designator '{des}' ({s_pn}) missing from bom_designators."
                )
            else:
                b_pn = str(bom_by_des[des].get("part_number", "")).strip()
                if b_pn != s_pn:
                    diffs["schematic_vs_bom"].append(
                        f"Designator '{des}' P/N mismatch: schematic='{s_pn}' vs BOM='{b_pn}'."
                    )
            if s_pn not in bom_by_pn:
                diffs["schematic_vs_bom"].append(
                    f"Schematic designator '{des}' references P/N '{s_pn}' absent from bom_items."
                )

        for des in sorted(bom_by_des):
            if des not in sch_by_des:
                diffs["schematic_vs_bom"].append(
                    f"BOM designator '{des}' ({bom_by_des[des].get('part_number')}) missing from schematic."
                )

        for pn, sch_count in sorted(counts_by_pn.items()):
            if pn in bom_by_pn:
                b_qty = _to_nonneg_int(bom_by_pn[pn]["qty"], f"bom_items[{pn}].qty")
                if sch_count != b_qty:
                    diffs["schematic_vs_bom"].append(
                        f"Designator count mismatch for '{pn}': schematic has {sch_count} instance(s), BOM qty={b_qty}."
                    )
    else:
        unchecked_sections.append("schematic_vs_bom")

    # 5. Assembly-manual fastener/torque cross-check (BIDIRECTIONAL!)
    if spec.get("assembly_torques") is not None:
        checked_sections.append("assembly_torques")
        at_rows = spec["assembly_torques"]
        if not isinstance(at_rows, list):
            raise ValueError("'assembly_torques' must be a list")
        at_by_pn = _index_unique(at_rows, "part_number", "assembly_torques", diffs["duplicates"])
        for pn, a_row in sorted(at_by_pn.items()):
            if pn not in bom_by_pn:
                diffs["assembly_torques"].append(f"Assembly torque entry '{pn}' missing from BOM.")
                continue
            b_row = bom_by_pn[pn]
            if a_row.get("qty") is None:
                diffs["assembly_torques"].append(f"Assembly torque entry '{pn}' omits 'qty'.")
            else:
                aq = _to_nonneg_int(a_row["qty"], f"assembly_torques[{pn}].qty")
                bq = _to_nonneg_int(b_row["qty"], f"bom_items[{pn}].qty")
                if aq != bq:
                    diffs["assembly_torques"].append(
                        f"Fastener count mismatch for '{pn}': assembly_torques={aq} vs BOM={bq}."
                    )
            a_tq, b_tq = a_row.get("torque_nm"), b_row.get("torque_nm")
            if (a_tq is None) != (b_tq is None):
                diffs["assembly_torques"].append(
                    f"Torque specified on only one side for '{pn}': assembly={a_tq} vs BOM={b_tq}."
                )
            elif a_tq is not None and b_tq is not None:
                atq = _to_fraction(a_tq, "assembly.torque")
                btq = _to_fraction(b_tq, "bom.torque")
                if abs(atq - btq) > torque_tol:
                    diffs["assembly_torques"].append(
                        f"Torque mismatch for '{pn}': assembly={float(atq):.4g} N*m vs BOM={float(btq):.4g} N*m."
                    )
            elif a_tq is None and b_tq is None:
                diffs["assembly_torques"].append(f"Assembly torque entry '{pn}' has no torque_nm value.")

        # Reverse direction: every BOM item carrying torque_nm MUST appear in assembly_torques!
        for pn, b_row in sorted(bom_by_pn.items()):
            if b_row.get("torque_nm") is not None and pn not in at_by_pn:
                diffs["assembly_torques"].append(
                    f"Torque-controlled BOM item '{pn}' ({b_row['torque_nm']} N*m) is missing from assembly_torques."
                )
    else:
        # B09: Never silently skip assembly_torques when BOM contains torque-controlled fasteners!
        tq_bom_pns = sorted(pn for pn, r in bom_by_pn.items() if r.get("torque_nm") is not None)
        if tq_bom_pns:
            checked_sections.append("assembly_torques")
            diffs["assembly_torques"].append(
                f"BOM contains torque-controlled item(s) {tq_bom_pns}, but 'assembly_torques' is missing or null."
            )
        else:
            unchecked_sections.append("assembly_torques")

    total_diffs = sum(len(v) for v in diffs.values())
    if total_diffs > 0:
        status = "FAIL"
    elif inconclusive_reasons:
        status = "INCONCLUSIVE"
    else:
        status = "PASS"

    return {
        "check": "ssot_bom",
        "status": status,
        "total_discrepancies": total_diffs,
        "checked_sections": checked_sections,
        "unchecked_sections": unchecked_sections,
        "inconclusive_reasons": inconclusive_reasons,
        "cad_total_mass_kg": float(cad_total_mass) if cad_has_all_masses else None,
        "bom_total_mass_kg": float(bom_total_mass) if bom_has_all_masses else None,
        "discrepancies": diffs,
    }


def _self_test() -> int:
    clean = {
        "cad_parts": [
            {"part_number": "HSG-01", "qty": 1, "mass_each_kg": Decimal("1.2"), "material": "Al 6061-T6"},
            {"part_number": "SHCS-M6x20", "qty": 6, "mass_each_kg": Decimal("0.008"), "length_mm": 20},
        ],
        "bom_items": [
            {"part_number": "HSG-01", "balloon": "1", "qty": 1, "mass_each_kg": Decimal("1.2"), "material": "al 6061-t6"},
            {"part_number": "SHCS-M6x20", "balloon": "2", "qty": 6, "mass_each_kg": Decimal("0.008"), "length_mm": 20, "torque_nm": Decimal("9.5")},
            {"part_number": "J1-CONN", "balloon": "3", "qty": 1, "mass_each_kg": Decimal("0.05"), "non_cad_consumable": True},
        ],
        "drawing_callouts": [
            {"balloon": "1", "part_number": "HSG-01", "qty": 1},
            {"balloon": "2", "part_number": "SHCS-M6x20", "qty": 6, "length_mm": 20, "torque_nm": Decimal("9.5")},
            {"balloon": "3", "part_number": "J1-CONN", "qty": 1},
        ],
        "schematic_designators": [{"designator": "J1", "part_number": "J1-CONN"}],
        "bom_designators": [{"designator": "J1", "part_number": "J1-CONN"}],
        "assembly_torques": [{"part_number": "SHCS-M6x20", "qty": 6, "torque_nm": Decimal("9.5")}],
        "declared_total_mass_kg": Decimal("1.298"),
    }
    assert check_ssot_consistency(clean)["status"] == "PASS"

    # Exact Decimal length boundary via raw JSON ingestion: 20 vs 20.0000000000000001 -> FAIL
    import copy

    dirty_len = copy.deepcopy(clean)
    dirty_len["bom_items"][1]["length_mm"] = _loads_exact('{"v": 20.0000000000000001}')["v"]
    assert check_ssot_consistency(dirty_len)["status"] == "FAIL"

    # Reverse assembly_torques omission -> FAIL
    dirty_tq = copy.deepcopy(clean)
    dirty_tq["assembly_torques"] = []
    assert check_ssot_consistency(dirty_tq)["status"] == "FAIL"
    print("OK: ssot_bom_check self-test passed (symmetric fields, bidirectional torques, exact Decimal).")
    return 0


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        return _self_test()
    want_json = "--json" in args_list
    p = argparse.ArgumentParser(description="1:1 SSOT reconciliation across CAD, BOM, drawings, and schematics.")
    p.add_argument("--input", type=Path, required=True, help="JSON SSOT package file")
    p.add_argument("--json", action="store_true", help="Emit strict JSON output")
    try:
        ns = p.parse_args(args_list)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        if want_json:
            print(json.dumps({"status": "FAIL", "error": "Invalid CLI arguments"}, indent=2, allow_nan=False))
        return 2

    try:
        raw = _loads_exact(ns.input.read_text(encoding="utf-8"))
        payload = check_ssot_consistency(raw)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if ns.json:
            print(json.dumps({"status": "FAIL", "error": str(exc)}, indent=2, allow_nan=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if ns.json:
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(f"STATUS: {payload['status']} (discrepancies={payload['total_discrepancies']})")
        for group, items in payload["discrepancies"].items():
            for msg in items:
                print(f"  - [{group}] {msg}")
        for msg in payload.get("inconclusive_reasons", []):
            print(f"  - [inconclusive] {msg}")
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

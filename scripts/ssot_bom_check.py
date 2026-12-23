#!/usr/bin/env python3
"""Deterministic SSOT 1:1 reconciliation across CAD, BOM, drawing callouts, schematics, and ECO baselines.

Catches hardware release drift before machining or procurement using exact Decimal JSON
ingestion and symmetric presence checks (never silently skipping missing attributes):
  - Duplicate part numbers, balloons, or schematic designators
  - CAD <-> BOM 1:1 reconciliation: cad_status ('modeled' | 'unmodeled_discrete' | 'bulk_consumable'),
    qty (including 'AR' for bulk_consumable), uom, per-part mass (tight default 0.2 g / 1%), material,
    length; rejects contradictions where a non-modeled BOM item also appears in cad_parts
  - Separate mass rollups (modeled, unmodeled_discrete, consumable, unquantified 'AR') with 0.5% rollup default
  - BOM <-> Drawing callouts (balloon, P/N, qty/'AR', uom, torque, length, and material)
  - Schematic <-> BOM designators (enforcing requires_designator=true items cannot be skipped)
  - Assembly-manual fastener torques <-> BOM (bidirectional + optional lube_or_locker_pn BOM presence)
  - Optional --baseline <prev_ssot.json> FFF interchangeability delta check (flags physical deltas
    under an unchanged P/N unless explicitly signed off with fff_interchangeable=true + fff_rationale)

Fail-closed exit codes:
  0  : PASS
  1  : INCONCLUSIVE (missing mass on modeled/unmodeled_discrete rows)
  2  : FAIL / REJECT (genuine SSOT / FFF discrepancy)
  3  : WARN / MARGINAL
  64 : USAGE_ERROR (invalid CLI arguments, missing file, invalid JSON, or schema error)

Stdlib only (Python 3.10+). Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import numbers
import re
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
CHECK_NAME = "ssot_bom"
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
VERIFICATION_BOUNDARY = (
    "Calculator verifies 1:1 tabular consistency across supplied JSON exports and optional SHA-256 artifact digests; "
    "human verification that JSON tables faithfully reflect native CAD/PDF drawings remains mandatory."
)
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}
CAD_STATUSES = {"modeled", "unmodeled_discrete", "bulk_consumable"}


class _CLIUsageError(Exception):
    pass


class _JSONFormatError(ValueError):
    pass


class _SilentArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _CLIUsageError(message)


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
    raise _JSONFormatError(f"Non-standard JSON numeric constant not allowed: {val!r}")


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _JSONFormatError(f"Duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _loads_exact(text: str) -> Any:
    try:
        return json.loads(
            text, parse_float=Decimal, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs
        )
    except json.JSONDecodeError as exc:
        raise _JSONFormatError(str(exc)) from exc


def _close_exact(a: Fraction, b: Fraction, abs_tol: Fraction, rel_tol: Fraction) -> bool:
    diff = abs(a - b)
    scale = max(abs(a), abs(b))
    bound = max(abs_tol, rel_tol * scale)
    return diff <= bound


def _resolve_cad_status(row: dict[str, Any], label: str) -> str:
    has_status = "cad_status" in row and row["cad_status"] is not None
    has_legacy = "non_cad_consumable" in row and row["non_cad_consumable"] is not None
    status = "modeled"
    if has_status:
        st = row["cad_status"]
        if not isinstance(st, str) or st not in CAD_STATUSES:
            raise ValueError(f"{label}.cad_status must be one of {sorted(CAD_STATUSES)}")
        status = st
    if has_legacy:
        legacy = _require_bool(row["non_cad_consumable"], f"{label}.non_cad_consumable")
        if has_status:
            if legacy and status == "modeled":
                raise ValueError(f"{label}: conflicting cad_status='modeled' and non_cad_consumable=true")
            if (not legacy) and status != "modeled":
                raise ValueError(f"{label}: conflicting cad_status={status!r} and non_cad_consumable=false")
        elif legacy:
            status = "bulk_consumable"
    return status


def _parse_bom_qty(raw_qty: Any, cad_status: str, uom: Any, label: str) -> tuple[str | Fraction, bool]:
    """Return (qty_val, is_ar). Exact 'AR' allowed strictly for bulk_consumable."""
    if isinstance(raw_qty, str):
        if raw_qty == "AR":
            if cad_status != "bulk_consumable":
                raise ValueError(f"{label}.qty='AR' is allowed only for cad_status='bulk_consumable'")
            return "AR", True
        raise ValueError(f"{label}.qty string must be exact 'AR', got {raw_qty!r}")
    if cad_status == "bulk_consumable":
        q_frac = _to_fraction(raw_qty, f"{label}.qty")
        if q_frac < 0:
            raise ValueError(f"{label}.qty must be >= 0")
        if q_frac.denominator != 1:
            if not isinstance(uom, str) or not uom.strip():
                raise ValueError(f"{label}: non-integer bulk_consumable qty requires non-empty 'uom'")
        return q_frac, False
    return Fraction(_to_nonneg_int(raw_qty, f"{label}.qty")), False


def _parse_drawing_qty(raw_qty: Any, label: str) -> tuple[str | Fraction, bool]:
    if isinstance(raw_qty, str):
        if raw_qty == "AR":
            return "AR", True
        raise ValueError(f"{label}.qty string must be exact 'AR', got {raw_qty!r}")
    q = _to_fraction(raw_qty, f"{label}.qty")
    if q < 0:
        raise ValueError(f"{label}.qty must be >= 0")
    return q, False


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


def _validate_document_header(hdr: Any) -> dict[str, str] | None:
    if hdr is None:
        return None
    if not isinstance(hdr, dict):
        raise ValueError("'document_header' must be an object")
    out: dict[str, str] = {}
    for k, v in hdr.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError("document_header keys must be non-empty strings")
        if not isinstance(v, str) or not v.strip():
            raise ValueError(f"document_header.{k} must be a non-empty string")
        out[k] = v.strip()
    return out


def check_ssot_consistency(
    spec: dict[str, Any],
    baseline: dict[str, Any] | None = None,
    *,
    base_dir: Path | None = None,
    require_source_artifacts: bool = False,
) -> dict[str, Any]:
    """Reconcile CAD, BOM, drawings, schematics, torques, ECO baseline & optional SHA-256 source artifacts."""
    if not isinstance(spec, dict):
        raise ValueError("Specification must be a JSON object")
    allowed_top = {
        "document_header",
        "source_artifacts",
        "mass_rel_tol", "mass_abs_tol_kg", "mass_rollup_rel_tol", "mass_rollup_abs_tol_kg",
        "torque_abs_tol_nm", "length_abs_tol_mm", "require_drawing_material",
        "cad_parts", "bom_items", "drawing_callouts", "schematic_designators",
        "bom_designators", "assembly_torques", "declared_total_mass_kg",
    }
    extra_top = set(spec.keys()) - allowed_top
    if extra_top:
        raise ValueError(f"Unknown top-level key(s) in SSOT spec: {sorted(extra_top)}")

    doc_header = _validate_document_header(spec.get("document_header"))
    mass_rel_tol = _to_fraction(spec.get("mass_rel_tol", Fraction(1, 100)), "mass_rel_tol")
    mass_abs_tol = _to_fraction(spec.get("mass_abs_tol_kg", Fraction(2, 10000)), "mass_abs_tol_kg")
    default_rollup_rel = min(mass_rel_tol, Fraction(5, 1000))
    rollup_rel_tol = _to_fraction(spec.get("mass_rollup_rel_tol", default_rollup_rel), "mass_rollup_rel_tol")
    rollup_abs_tol = _to_fraction(spec.get("mass_rollup_abs_tol_kg", mass_abs_tol), "mass_rollup_abs_tol_kg")
    torque_tol = _to_fraction(spec.get("torque_abs_tol_nm", 0), "torque_abs_tol_nm")
    length_tol = _to_fraction(spec.get("length_abs_tol_mm", 0), "length_abs_tol_mm")
    req_drw_mat = _require_bool(spec.get("require_drawing_material", False), "require_drawing_material")
    if any(x < 0 for x in (mass_rel_tol, mass_abs_tol, rollup_rel_tol, rollup_abs_tol, torque_tol, length_tol)):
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
        "fff_baseline_delta": [],
        "source_artifacts": [],
    }
    inconclusive_reasons: list[str] = []
    fff_signoffs: list[dict[str, str]] = []
    checked_sections = ["cad_vs_bom"]
    unchecked_sections: list[str] = []

    cad_by_pn = _index_unique(cad_rows, "part_number", "cad_parts", diffs["duplicates"])
    bom_by_pn = _index_unique(bom_rows, "part_number", "bom_items", diffs["duplicates"])

    # 1. CAD <-> BOM 1:1 reconciliation (symmetric attribute presence + cad_status)
    cad_total_mass = Fraction(0)
    bom_modeled_mass = Fraction(0)
    bom_unmodeled_mass = Fraction(0)
    bom_consumable_mass = Fraction(0)
    unquantified_ar_items: list[str] = []
    cad_has_all_masses = True
    bom_has_all_required_masses = True
    bom_meta: dict[str, dict[str, Any]] = {}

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
        status = _resolve_cad_status(b_row, f"bom_items[{pn}]")
        uom = b_row.get("uom")
        if uom is not None and (not isinstance(uom, str) or not uom.strip()):
            raise ValueError(f"bom_items[{pn}].uom must be a non-empty string when provided")
        b_qty_val, is_ar = _parse_bom_qty(b_row["qty"], status, uom, f"bom_items[{pn}]")
        req_des = _require_bool(b_row.get("requires_designator", False), f"bom_items[{pn}].requires_designator")
        if "fff_interchangeable" in b_row:
            _require_bool(b_row["fff_interchangeable"], f"bom_items[{pn}].fff_interchangeable")
        bom_meta[pn] = {"cad_status": status, "qty": b_qty_val, "is_ar": is_ar, "uom": uom, "requires_designator": req_des}

        if is_ar:
            unquantified_ar_items.append(pn)
            if b_row.get("mass_each_kg") is not None:
                bm = _to_fraction(b_row["mass_each_kg"], f"bom_items[{pn}].mass_each_kg")
                if bm < 0:
                    raise ValueError(f"bom_items[{pn}].mass_each_kg must be >= 0")
        elif b_row.get("mass_each_kg") is not None:
            bm = _to_fraction(b_row["mass_each_kg"], f"bom_items[{pn}].mass_each_kg")
            if bm < 0:
                raise ValueError(f"bom_items[{pn}].mass_each_kg must be >= 0")
            assert isinstance(b_qty_val, Fraction)
            m_contrib = b_qty_val * bm
            if status == "modeled":
                bom_modeled_mass += m_contrib
            elif status == "unmodeled_discrete":
                bom_unmodeled_mass += m_contrib
            else:
                bom_consumable_mass += m_contrib
        else:
            if status in ("modeled", "unmodeled_discrete"):
                bom_has_all_required_masses = False

        if pn not in cad_by_pn:
            if status == "modeled":
                diffs["cad_vs_bom"].append(
                    f"Part '{pn}' present in BOM (qty={b_row['qty']}) but missing from CAD "
                    "(cad_status='modeled')."
                )
            continue

        if status != "modeled":
            diffs["cad_vs_bom"].append(
                f"Contradiction for '{pn}': part appears in cad_parts but BOM marks cad_status='{status}'."
            )
            continue

        c_row = cad_by_pn[pn]
        c_qty = _to_nonneg_int(c_row["qty"], f"cad_parts[{pn}].qty")
        if Fraction(c_qty) != b_qty_val:
            diffs["cad_vs_bom"].append(f"Qty mismatch for '{pn}': CAD={c_qty} vs BOM={b_row['qty']}.")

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
                    f"Mass mismatch for '{pn}': CAD={float(cm):.6g} kg vs BOM={float(bm):.6g} kg."
                )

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

    bom_total_mass = bom_modeled_mass + bom_unmodeled_mass + bom_consumable_mass

    # 2. Mass rollup consistency
    if cad_has_all_masses and bom_has_all_required_masses:
        checked_sections.append("mass_rollup")
        if not _close_exact(cad_total_mass, bom_modeled_mass, rollup_abs_tol, rollup_rel_tol):
            diffs["mass_rollup"].append(
                f"Total modeled mass mismatch: CAD={float(cad_total_mass):.6g} kg vs "
                f"BOM(modeled)={float(bom_modeled_mass):.6g} kg."
            )
    else:
        inconclusive_reasons.append(
            "Mass rollup skipped because one or more CAD or modeled/unmodeled_discrete BOM rows omit mass_each_kg."
        )

    if spec.get("declared_total_mass_kg") is not None:
        decl = _to_fraction(spec["declared_total_mass_kg"], "declared_total_mass_kg")
        if decl < 0:
            raise ValueError("declared_total_mass_kg must be >= 0")
        if not bom_has_all_required_masses:
            diffs["mass_rollup"].append(
                "declared_total_mass_kg provided, but some modeled/unmodeled_discrete BOM items lack mass_each_kg."
            )
        elif not _close_exact(bom_total_mass, decl, rollup_abs_tol, rollup_rel_tol):
            diffs["mass_rollup"].append(
                f"Declared total mass {float(decl):.6g} kg != BOM rollup {float(bom_total_mass):.6g} kg."
            )

    # 3. BOM <-> Drawing balloon callouts
    if "drawing_callouts" in spec and spec["drawing_callouts"] is not None:
        checked_sections.append("bom_vs_drawing")
        drw_rows = spec["drawing_callouts"]
        if not isinstance(drw_rows, list):
            raise ValueError("'drawing_callouts' must be a list")
        any_drw_mat = req_drw_mat or any(isinstance(r, dict) and r.get("material") is not None for r in drw_rows)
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
            pn = str(b_row["part_number"]).strip()
            if str(d_row.get("part_number", "")).strip() != pn:
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' P/N mismatch: BOM='{pn}' vs drawing='{d_row.get('part_number')}'."
                )
            b_qty_val = bom_meta[pn]["qty"]
            d_qty_val, _ = _parse_drawing_qty(d_row["qty"], f"drawing_callouts[{bl}]")
            if b_qty_val != d_qty_val:
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({pn}) qty mismatch: BOM={b_row['qty']} vs drawing={d_row['qty']}."
                )
            # UOM check when drawing specifies uom
            d_uom = d_row.get("uom")
            b_uom = bom_meta[pn]["uom"]
            if d_uom is not None:
                if not isinstance(d_uom, str) or not d_uom.strip():
                    raise ValueError(f"drawing_callouts[{bl}].uom must be a non-empty string")
                if b_uom is None or _norm_str(d_uom) != _norm_str(b_uom):
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) uom mismatch: BOM={b_uom!r} vs drawing={d_uom!r}."
                    )
            # Material check: always match if drawing specifies material; symmetric if any row/flag uses material
            b_mat, d_mat = b_row.get("material"), d_row.get("material")
            if d_mat is not None:
                if b_mat is None:
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) material '{d_mat}' present on drawing but missing from BOM."
                    )
                elif _norm_str(b_mat) != _norm_str(d_mat):
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) material mismatch: BOM='{b_mat}' vs drawing='{d_mat}'."
                    )
            elif any_drw_mat and b_mat is not None:
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({pn}) material '{b_mat}' present in BOM but missing from drawing callout."
                )

            b_tq, d_tq = b_row.get("torque_nm"), d_row.get("torque_nm")
            if (b_tq is None) != (d_tq is None):
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({pn}) torque specified on only one side "
                    f"(BOM={b_tq}, drawing={d_tq})."
                )
            elif b_tq is not None and d_tq is not None:
                if abs(_to_fraction(b_tq, "bom.torque") - _to_fraction(d_tq, "drw.torque")) > torque_tol:
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) torque mismatch: BOM={b_tq} N*m vs drawing={d_tq} N*m."
                    )
            b_len, d_len = b_row.get("length_mm"), d_row.get("length_mm")
            if (b_len is None) != (d_len is None):
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({pn}) length_mm specified on only one side "
                    f"(BOM={b_len}, drawing={d_len})."
                )
            elif b_len is not None and d_len is not None:
                if abs(_to_fraction(b_len, "bom.length") - _to_fraction(d_len, "drw.length")) > length_tol:
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) length mismatch: BOM={b_len} mm vs drawing={d_len} mm."
                    )

        for bl, d_row in sorted(drw_by_balloon.items()):
            if bl not in bom_by_balloon:
                diffs["bom_vs_drawing"].append(
                    f"Drawing balloon '{bl}' ({d_row.get('part_number')}) missing from BOM."
                )
    else:
        unchecked_sections.append("bom_vs_drawing")

    # 4. Schematic <-> BOM designators (honoring requires_designator=true!)
    req_des_pns = sorted(pn for pn, m in bom_meta.items() if m["requires_designator"])
    has_sch_section = spec.get("schematic_designators") is not None or spec.get("bom_designators") is not None
    if has_sch_section or req_des_pns:
        checked_sections.append("schematic_vs_bom")
        sch_rows = spec.get("schematic_designators")
        bdes_rows = spec.get("bom_designators")
        if not has_sch_section:
            diffs["schematic_vs_bom"].append(
                f"BOM item(s) {req_des_pns} set requires_designator=true, but schematic_designators / bom_designators are missing."
            )
            sch_rows = []
            bdes_rows = []
        else:
            sch_rows = sch_rows or []
            bdes_rows = bdes_rows or []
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
            if pn in bom_by_pn and not bom_meta[pn]["is_ar"]:
                if Fraction(sch_count) != bom_meta[pn]["qty"]:
                    diffs["schematic_vs_bom"].append(
                        f"Designator count mismatch for '{pn}': schematic has {sch_count} instance(s), BOM qty={bom_by_pn[pn]['qty']}."
                    )

        for pn in req_des_pns:
            if has_sch_section:
                sch_count = counts_by_pn.get(pn, 0)
                if sch_count == 0:
                    diffs["schematic_vs_bom"].append(
                        f"BOM item '{pn}' has requires_designator=true but zero entries in schematic_designators."
                    )
                elif not bom_meta[pn]["is_ar"] and Fraction(sch_count) != bom_meta[pn]["qty"]:
                    if not any(f"'{pn}'" in msg for msg in diffs["schematic_vs_bom"]):
                        diffs["schematic_vs_bom"].append(
                            f"Designator count mismatch for '{pn}': schematic has {sch_count}, BOM qty={bom_by_pn[pn]['qty']}."
                        )
    else:
        unchecked_sections.append("schematic_vs_bom")

    # 5. Assembly-manual fastener/torque cross-check (BIDIRECTIONAL + lube_or_locker_pn)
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
                if bom_meta[pn]["is_ar"] or Fraction(aq) != bom_meta[pn]["qty"]:
                    diffs["assembly_torques"].append(
                        f"Fastener count mismatch for '{pn}': assembly_torques={aq} vs BOM={b_row['qty']}."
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

            if "lube_or_locker_pn" in a_row and a_row["lube_or_locker_pn"] is not None:
                lpn = a_row["lube_or_locker_pn"]
                if not isinstance(lpn, str) or not lpn.strip():
                    raise ValueError(f"assembly_torques[{pn}].lube_or_locker_pn must be a non-empty string")
                if lpn.strip() not in bom_by_pn:
                    diffs["assembly_torques"].append(
                        f"Assembly torque '{pn}' calls out lube_or_locker_pn='{lpn.strip()}' missing from bom_items."
                    )
            if "friction_condition" in a_row and a_row["friction_condition"] is not None:
                fc = a_row["friction_condition"]
                if not isinstance(fc, str) or not fc.strip():
                    raise ValueError(f"assembly_torques[{pn}].friction_condition must be a non-empty string")
            if "k_factor_assumed" in a_row and a_row["k_factor_assumed"] is not None:
                kf = _to_fraction(a_row["k_factor_assumed"], f"assembly_torques[{pn}].k_factor_assumed")
                if kf <= 0:
                    raise ValueError(f"assembly_torques[{pn}].k_factor_assumed must be > 0")

        for pn, b_row in sorted(bom_by_pn.items()):
            if b_row.get("torque_nm") is not None and pn not in at_by_pn:
                diffs["assembly_torques"].append(
                    f"Torque-controlled BOM item '{pn}' ({b_row['torque_nm']} N*m) is missing from assembly_torques."
                )
    else:
        tq_bom_pns = sorted(pn for pn, r in bom_by_pn.items() if r.get("torque_nm") is not None)
        if tq_bom_pns:
            checked_sections.append("assembly_torques")
            diffs["assembly_torques"].append(
                f"BOM contains torque-controlled item(s) {tq_bom_pns}, but 'assembly_torques' is missing or null."
            )
        else:
            unchecked_sections.append("assembly_torques")

    # 6. Optional baseline FFF interchangeability delta check
    if baseline is not None:
        if not isinstance(baseline, dict) or not isinstance(baseline.get("bom_items"), list):
            raise ValueError("Baseline SSOT must be a JSON object with a 'bom_items' list")
        checked_sections.append("fff_baseline_delta")
        base_dups: list[str] = []
        base_by_pn = _index_unique(baseline["bom_items"], "part_number", "baseline.bom_items", base_dups)
        if base_dups:
            raise ValueError(f"Invalid baseline BOM: {'; '.join(base_dups)}")
        fff_mass_abs = Fraction(2, 10000)
        fff_mass_rel = Fraction(5, 1000)
        for pn, b_row in sorted(bom_by_pn.items()):
            if pn not in base_by_pn:
                continue
            prev = base_by_pn[pn]
            changed_fields: list[str] = []

            prev_status = _resolve_cad_status(prev, f"baseline.bom_items[{pn}]")
            cur_status = bom_meta[pn]["cad_status"]
            if prev_status != cur_status:
                changed_fields.append(f"cad_status ({prev_status} -> {cur_status})")

            p_mat, c_mat = prev.get("material"), b_row.get("material")
            if (p_mat is None) != (c_mat is None) or (
                p_mat is not None and c_mat is not None and _norm_str(p_mat) != _norm_str(c_mat)
            ):
                changed_fields.append(f"material ({p_mat!r} -> {c_mat!r})")

            p_len, c_len = prev.get("length_mm"), b_row.get("length_mm")
            if (p_len is None) != (c_len is None):
                changed_fields.append(f"length_mm ({p_len} -> {c_len})")
            elif p_len is not None and c_len is not None:
                if abs(_to_fraction(p_len, "base.len") - _to_fraction(c_len, "cur.len")) > length_tol:
                    changed_fields.append(f"length_mm ({p_len} -> {c_len})")

            p_m, c_m = prev.get("mass_each_kg"), b_row.get("mass_each_kg")
            if (p_m is None) != (c_m is None):
                changed_fields.append(f"mass_each_kg ({p_m} -> {c_m})")
            elif p_m is not None and c_m is not None:
                pm_f = _to_fraction(p_m, "base.mass")
                cm_f = _to_fraction(c_m, "cur.mass")
                if abs(cm_f - pm_f) > max(fff_mass_abs, fff_mass_rel * abs(pm_f)):
                    changed_fields.append(f"mass_each_kg ({float(pm_f):.6g} -> {float(cm_f):.6g})")

            p_tq, c_tq = prev.get("torque_nm"), b_row.get("torque_nm")
            if (p_tq is None) != (c_tq is None):
                changed_fields.append(f"torque_nm ({p_tq} -> {c_tq})")
            elif p_tq is not None and c_tq is not None:
                if abs(_to_fraction(p_tq, "base.torque") - _to_fraction(c_tq, "cur.torque")) > torque_tol:
                    changed_fields.append(f"torque_nm ({p_tq} -> {c_tq})")

            if changed_fields:
                fff_ok = (
                    _require_bool(b_row["fff_interchangeable"], f"bom_items[{pn}].fff_interchangeable")
                    if "fff_interchangeable" in b_row
                    else False
                )
                rationale = b_row.get("fff_rationale")
                if fff_ok:
                    if not isinstance(rationale, str) or not rationale.strip():
                        diffs["fff_baseline_delta"].append(
                            f"Part '{pn}' sets fff_interchangeable=true for delta [{', '.join(changed_fields)}] "
                            "without a non-empty 'fff_rationale'."
                        )
                    else:
                        fff_signoffs.append({
                            "part_number": pn,
                            "deltas": ", ".join(changed_fields),
                            "fff_rationale": rationale.strip(),
                        })
                else:
                    diffs["fff_baseline_delta"].append(
                        f"Unchanged P/N '{pn}' modified across baseline [{', '.join(changed_fields)}]: "
                        "assign a new P/N if two-way FFF interchangeability is broken, or record "
                        "fff_interchangeable=true with fff_rationale."
                    )
    else:
        unchecked_sections.append("fff_baseline_delta")

    tabular_diff_count = sum(len(v) for k, v in diffs.items() if k != "source_artifacts")
    if tabular_diff_count > 0:
        tabular_status = "FAIL"
    elif inconclusive_reasons:
        tabular_status = "INCONCLUSIVE"
    else:
        tabular_status = "PASS"

    # 6. Optional SHA-256 source-artifact provenance pinning (STEP / PDF drawings / BOM exports)
    resolved_base = Path(base_dir).resolve() if base_dir is not None else Path.cwd()
    verified_artifacts: dict[str, dict[str, Any]] = {}
    sa_raw = spec.get("source_artifacts")
    provenance_status = "unpinned_json_only"
    if sa_raw is not None:
        if not isinstance(sa_raw, dict) or not sa_raw:
            raise ValueError("'source_artifacts' must be a non-empty object mapping role -> {path, sha256}")
        checked_sections.append("source_artifacts")
        any_missing = False
        any_mismatch = False
        for role, info in sorted(sa_raw.items()):
            if not isinstance(role, str) or not role.strip():
                raise ValueError("source_artifacts keys must be non-empty strings")
            if not isinstance(info, dict):
                raise ValueError(f"source_artifacts.{role} must be an object with 'path' and 'sha256'")
            extra_sa = set(info.keys()) - {"path", "sha256"}
            if extra_sa:
                raise ValueError(f"source_artifacts.{role}: unknown key(s) {sorted(extra_sa)}")
            rel_p = info.get("path")
            exp_sha = info.get("sha256")
            if not isinstance(rel_p, str) or not rel_p.strip():
                raise ValueError(f"source_artifacts.{role}.path must be a non-empty string")
            if not isinstance(exp_sha, str) or not SHA256_RE.fullmatch(exp_sha.strip()):
                raise ValueError(f"source_artifacts.{role}.sha256 must be a 64-character hex SHA-256 digest")
            p_obj = Path(rel_p.strip())
            full_p = p_obj if p_obj.is_absolute() else (resolved_base / p_obj)
            if not full_p.is_file():
                any_missing = True
                inconclusive_reasons.append(f"source_artifacts.{role} file not found on disk: {rel_p.strip()}")
                verified_artifacts[role] = {
                    "path": rel_p.strip(), "expected_sha256": exp_sha.strip().lower(), "status": "missing",
                }
            else:
                act_sha = hashlib.sha256(full_p.read_bytes()).hexdigest()
                if act_sha != exp_sha.strip().lower():
                    any_mismatch = True
                    diffs["source_artifacts"].append(
                        f"source_artifacts.{role} ('{rel_p.strip()}') SHA-256 mismatch: "
                        f"expected {exp_sha.strip().lower()}, actual {act_sha}."
                    )
                    verified_artifacts[role] = {
                        "path": rel_p.strip(),
                        "expected_sha256": exp_sha.strip().lower(),
                        "actual_sha256": act_sha,
                        "status": "hash_mismatch",
                    }
                else:
                    verified_artifacts[role] = {
                        "path": rel_p.strip(),
                        "sha256": act_sha,
                        "status": "verified",
                    }
        if any_mismatch:
            provenance_status = "hash_mismatch"
        elif any_missing:
            provenance_status = "missing_artifact"
        else:
            provenance_status = "artifact_hashed"
    else:
        unchecked_sections.append("source_artifacts")
        if require_source_artifacts:
            inconclusive_reasons.append(
                "--require-source-artifacts active: SSOT JSON has no SHA-256 pinned 'source_artifacts'."
            )

    total_diffs = sum(len(v) for v in diffs.values())
    if total_diffs > 0:
        status = "FAIL"
    elif inconclusive_reasons:
        status = "INCONCLUSIVE"
    else:
        status = "PASS"

    return {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": status,
        "tabular_consistency_status": tabular_status,
        "provenance_status": provenance_status,
        "verification_boundary": VERIFICATION_BOUNDARY,
        "document_header": doc_header,
        "total_discrepancies": total_diffs,
        "checked_sections": checked_sections,
        "unchecked_sections": unchecked_sections,
        "inconclusive_reasons": inconclusive_reasons,
        "verified_source_artifacts": verified_artifacts,
        "cad_total_mass_kg": float(cad_total_mass) if cad_has_all_masses else None,
        "bom_total_mass_kg": float(bom_total_mass) if bom_has_all_required_masses else None,
        "bom_modeled_mass_kg": float(bom_modeled_mass) if bom_has_all_required_masses else None,
        "bom_unmodeled_discrete_mass_kg": float(bom_unmodeled_mass) if bom_has_all_required_masses else None,
        "bom_consumable_mass_kg": float(bom_consumable_mass),
        "unquantified_ar_items": sorted(unquantified_ar_items),
        "fff_interchangeability_signoffs": fff_signoffs,
        "discrepancies": diffs,
    }


def _self_test() -> int:
    clean = {
        "document_header": {"doc_id": "ASSY-001", "revision": "A", "designation_standard": "ASME Y14.44"},
        "cad_parts": [
            {"part_number": "HSG-01", "qty": 1, "mass_each_kg": Decimal("1.2"), "material": "Al 6061-T6"},
            {"part_number": "SHCS-M6x20", "qty": 6, "mass_each_kg": Decimal("0.008"), "length_mm": 20},
        ],
        "bom_items": [
            {"part_number": "HSG-01", "balloon": "1", "qty": 1, "mass_each_kg": Decimal("1.2"), "material": "al 6061-t6"},
            {"part_number": "SHCS-M6x20", "balloon": "2", "qty": 6, "mass_each_kg": Decimal("0.008"), "length_mm": 20, "torque_nm": Decimal("9.5")},
            {"part_number": "J1-CONN", "balloon": "3", "qty": 1, "mass_each_kg": Decimal("0.05"), "cad_status": "unmodeled_discrete", "requires_designator": True},
            {"part_number": "LOCK-MED-243", "balloon": "4", "qty": "AR", "uom": "mL", "cad_status": "bulk_consumable"},
        ],
        "drawing_callouts": [
            {"balloon": "1", "part_number": "HSG-01", "qty": 1, "material": "Al 6061-T6"},
            {"balloon": "2", "part_number": "SHCS-M6x20", "qty": 6, "length_mm": 20, "torque_nm": Decimal("9.5")},
            {"balloon": "3", "part_number": "J1-CONN", "qty": 1},
            {"balloon": "4", "part_number": "LOCK-MED-243", "qty": "AR", "uom": "mL"},
        ],
        "schematic_designators": [{"designator": "J1", "part_number": "J1-CONN"}],
        "bom_designators": [{"designator": "J1", "part_number": "J1-CONN"}],
        "assembly_torques": [
            {"part_number": "SHCS-M6x20", "qty": 6, "torque_nm": Decimal("9.5"), "lube_or_locker_pn": "LOCK-MED-243"}
        ],
        "declared_total_mass_kg": Decimal("1.298"),
    }
    assert check_ssot_consistency(clean)["status"] == "PASS"

    # Tight mass tolerance catches 61% error on M6 bolt (0.008 vs 0.0032 kg)
    bad_bolt = copy.deepcopy(clean)
    bad_bolt["bom_items"][1]["mass_each_kg"] = Decimal("0.0032")
    assert check_ssot_consistency(bad_bolt)["status"] == "FAIL"

    # Baseline FFF delta under unchanged P/N fails without fff_interchangeable sign-off
    mut = copy.deepcopy(clean)
    mut["cad_parts"][0]["mass_each_kg"] = Decimal("1.35")
    mut["bom_items"][0]["mass_each_kg"] = Decimal("1.35")
    mut["declared_total_mass_kg"] = Decimal("1.448")
    assert check_ssot_consistency(mut, baseline=clean)["status"] == "FAIL"

    print("OK: ssot_bom_check self-test passed (tiered mass, cad_status/AR, material, FFF baseline).")
    return 0


def _emit_error(as_json: bool, error_code: str, msg: str, status: str = "USAGE_ERROR") -> int:
    if as_json:
        print(json.dumps({
            "schema_version": SCHEMA_VERSION,
            "check": CHECK_NAME,
            "status": status,
            "error_code": error_code,
            "error": msg,
        }, indent=2, allow_nan=False))
    else:
        print(f"ERROR [{error_code}]: {msg}", file=sys.stderr)
    return EXIT_CODES[status]


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        return _self_test()
    want_json = "--json" in args_list
    p = _SilentArgParser(
        description="1:1 SSOT reconciliation across CAD, BOM, drawings, schematics, and optional ECO baseline."
    )
    p.add_argument("--input", required=True, help="JSON SSOT package file (or '-' for stdin)")
    p.add_argument("--baseline", default=None, help="Optional previous-release SSOT JSON for FFF delta audit")
    p.add_argument("--base-dir", default=None, help="Base directory for resolving relative source_artifacts paths")
    p.add_argument(
        "--require-source-artifacts",
        action="store_true",
        help="Fail closed (INCONCLUSIVE) unless source_artifacts pins local files with verified SHA-256 digests",
    )
    p.add_argument("--json", action="store_true", help="Emit strict JSON output")
    try:
        ns = p.parse_args(args_list)
    except SystemExit as exc:
        return 0 if exc.code == 0 else _emit_error(want_json, "INVALID_ARGS", "Invalid CLI arguments")
    except _CLIUsageError as exc:
        return _emit_error(want_json, "INVALID_ARGS", str(exc))

    try:
        if ns.input == "-":
            text = sys.stdin.read()
            base_dir = Path(ns.base_dir) if ns.base_dir else Path.cwd()
        else:
            in_path = Path(ns.input)
            text = in_path.read_text(encoding="utf-8")
            base_dir = Path(ns.base_dir) if ns.base_dir else in_path.resolve().parent
        raw = _loads_exact(text)
        base_raw = _loads_exact(Path(ns.baseline).read_text(encoding="utf-8")) if ns.baseline else None
        payload = check_ssot_consistency(
            raw,
            baseline=base_raw,
            base_dir=base_dir,
            require_source_artifacts=bool(ns.require_source_artifacts),
        )
    except FileNotFoundError as exc:
        return _emit_error(ns.json, "MISSING_FILE", str(exc))
    except OSError as exc:
        return _emit_error(ns.json, "IO_ERROR", str(exc))
    except _JSONFormatError as exc:
        return _emit_error(ns.json, "INVALID_JSON", str(exc))
    except (ValueError, KeyError, TypeError) as exc:
        return _emit_error(ns.json, "SCHEMA_ERROR", str(exc))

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

#!/usr/bin/env python3
"""Deterministic Gate 5 DFM & metrology inspection screening gate (exact rational math, stdlib-only).

Enforces three narrow, fail-closed Gate 5 mathematical checks:
  1. metrology-guardband : ISO 14253-1:2017 default 95% guard band (g = 1.65*u_c for normal
                           (USL-LSL) >> u_c) vs conservative g = U = k*u_c (legacy ISO 14253-1:1998/2013
                           / ASME B89.7.3.1 stringent acceptance) vs simple acceptance; two-sided
                           TUR = (USL - LSL)/(2*U) vs one-sided USL/U; missing uncertainty -> INCONCLUSIVE.
  2. pocket-tool         : internal corner radius vs cutter radius (chatter), L/D overhang screen,
                           and exact Euler-Bernoulli cantilever deflection ratio (L/L_ref)^3 * (D_ref/D)^4.
  3. sheet-metal         : inside bend radius, min flange length (4*t + R), hole-to-bend distance
                           (2.5*t + R), bend relief notch (width >= t, depth >= R + t), and user-supplied
                           self-clinching fastener edge distance (no embedded vendor tables).

Fail-closed exit codes:
  0  : PASS
  1  : INCONCLUSIVE (missing measurement uncertainty or reading inside uncertainty zone)
  2  : FAIL / REJECT (genuine DFM or metrology failure)
  3  : WARN / MARGINAL
  64 : USAGE_ERROR (invalid CLI arguments, missing file, invalid JSON, or schema error)

Stdlib only (Python 3.10+). Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
import difflib
import inspect
import json
import math
import numbers
import sys
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
CHECK_NAME = "dfm_inspection"
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schemas" / "dfm_inspection.schema.json"
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}
GUARD_RULES = {"iso14253_95", "conservative_U", "simple"}


def _validate_allowed_keys(obj: dict[str, Any], allowed: set[str], context: str) -> None:
    extra = sorted(set(obj.keys()) - allowed)
    if not extra:
        return
    allowed_sorted = sorted(allowed)
    hints = []
    for k in extra:
        close = difflib.get_close_matches(k, allowed_sorted, n=1, cutoff=0.5)
        hints.append(f"{k!r} (did you mean {close[0]!r}?)" if close else repr(k))
    raise ValueError(f"{context}: unknown key(s) {', '.join(hints)}; allowed keys: {allowed_sorted}")


def _print_schema() -> int:
    if not SCHEMA_FILE.is_file():
        raise FileNotFoundError(f"Schema file not found: {SCHEMA_FILE}")
    print(SCHEMA_FILE.read_text(encoding="utf-8"), end="")
    return 0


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
            raise ValueError(f"{name} must be finite (got {val!r})")
        return Fraction(val)
    if isinstance(val, numbers.Real):
        fv = float(val)
        if not math.isfinite(fv):
            raise ValueError(f"{name} must be finite (got {val!r})")
        return Fraction(Decimal(str(fv)))
    raise ValueError(f"{name} must be a finite real number (got {type(val).__name__})")


def _parse_cli_decimal(tok: str | None, name: str) -> Decimal | None:
    if tok is None:
        return None
    try:
        dec = Decimal(tok)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric value for {name}: {tok!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"{name} must be finite (got {tok!r})")
    return dec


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


def _worst_status(statuses: list[str]) -> str:
    if not statuses:
        return "INCONCLUSIVE"
    return max(statuses, key=lambda s: SEVERITY_ORDER[s])


def check_metrology_guardband(
    *,
    usl: Any = None,
    lsl: Any = None,
    one_sided: bool = False,
    reference_span: Any = None,
    u_expanded: Any = None,
    u_c: Any = None,
    k_factor: Any = 2,
    rule: str = "iso14253_95",
    min_tur: Any = 4,
    fail_on_low_tur: bool = False,
    measured_value: Any = None,
) -> dict[str, Any]:
    """Verify metrology TUR and ISO 14253-1:2017 / conservative-U guard band (two-sided, one-sided upper OR lower)."""
    is_one = _require_bool(one_sided, "one_sided")
    strict_tur = _require_bool(fail_on_low_tur, "fail_on_low_tur")
    if rule not in GUARD_RULES:
        raise ValueError(f"rule must be one of {sorted(GUARD_RULES)}")

    k_f = _to_fraction(k_factor, "k_factor")
    tur_req = _to_fraction(min_tur, "min_tur")
    if k_f <= 0 or tur_req <= 0:
        raise ValueError("k_factor and min_tur must be > 0")

    usl_f: Fraction | None = _to_fraction(usl, "usl") if usl is not None else None
    lsl_f: Fraction | None = _to_fraction(lsl, "lsl") if lsl is not None else None
    one_sided_dir: str | None = None

    if is_one:
        if (usl_f is None) == (lsl_f is None):
            raise ValueError("one_sided metrology check requires exactly one of usl (upper limit) or lsl (lower limit)")
        if usl_f is not None:
            if usl_f <= 0:
                raise ValueError("one_sided upper metrology check requires usl > 0")
            one_sided_dir = "upper"
        else:
            assert lsl_f is not None
            if lsl_f <= 0:
                raise ValueError("one_sided lower metrology check requires lsl > 0")
            one_sided_dir = "lower"
    else:
        if usl_f is None or lsl_f is None:
            raise ValueError("Two-sided metrology check requires both usl and lsl (or set one_sided=true)")
        if usl_f <= lsl_f:
            raise ValueError("Require usl > lsl")

    meas_f = _to_fraction(measured_value, "measured_value") if measured_value is not None else None
    if one_sided_dir == "upper" and meas_f is not None and meas_f < 0:
        raise ValueError("measured_value must be >= 0 for one_sided upper limit")

    if u_expanded is None and u_c is None:
        return {
            "schema_version": SCHEMA_VERSION,
            "check": "metrology_guardband",
            "status": "INCONCLUSIVE",
            "rule": rule,
            "one_sided": is_one,
            "one_sided_direction": one_sided_dir,
            "tur": None,
            "guard_band": None,
            "acceptance_zone": None,
            "reasons": ["Measurement uncertainty (u_expanded or u_c) omitted; cannot verify TUR or conformity."],
        }

    u_exp_f = _to_fraction(u_expanded, "u_expanded") if u_expanded is not None else None
    u_c_f = _to_fraction(u_c, "u_c") if u_c is not None else None
    if u_exp_f is not None and u_exp_f <= 0:
        raise ValueError("u_expanded must be > 0")
    if u_c_f is not None and u_c_f <= 0:
        raise ValueError("u_c must be > 0")
    if u_exp_f is not None and u_c_f is not None:
        if u_exp_f != k_f * u_c_f:
            raise ValueError("Conflicting u_expanded and k_factor * u_c provided")
    elif u_exp_f is None:
        assert u_c_f is not None
        u_exp_f = k_f * u_c_f
    else:
        u_c_f = u_exp_f / k_f

    if rule == "iso14253_95":
        g = Fraction(165, 100) * u_c_f
        guard_basis = "ISO_14253_1_2017_default_95pct_normal_1.65_uc"
    elif rule == "conservative_U":
        g = u_exp_f
        guard_basis = "conservative_U_k_uc"
    else:
        g = Fraction(0)
        guard_basis = "simple_acceptance_zero_guardband"

    accept_lo: Fraction | None = None
    accept_hi: Fraction | None = None
    reject_lo: Fraction | None = None
    reject_hi: Fraction | None = None
    tur: Fraction | None = None
    tur_status: str = "defined"

    if one_sided_dir == "upper":
        assert usl_f is not None
        tur = usl_f / u_exp_f
        accept_lo = Fraction(0)
        accept_hi = usl_f - g
        reject_hi = usl_f + g
        collapsed = accept_hi <= 0
    elif one_sided_dir == "lower":
        assert lsl_f is not None
        if reference_span is not None:
            ref_sp = _to_fraction(reference_span, "reference_span")
            if ref_sp <= 0:
                raise ValueError("reference_span must be > 0")
            tur = ref_sp / u_exp_f
        else:
            tur = None
            tur_status = "not_defined"
        accept_lo = lsl_f + g
        reject_lo = lsl_f - g
        collapsed = False
    else:
        assert usl_f is not None and lsl_f is not None
        tur = (usl_f - lsl_f) / (2 * u_exp_f)
        accept_lo = lsl_f + g
        accept_hi = usl_f - g
        reject_lo = lsl_f - g
        reject_hi = usl_f + g
        collapsed = accept_hi <= accept_lo

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []

    if collapsed:
        statuses.append("FAIL")
        tur_txt = f"TUR={float(tur):.3g}" if tur is not None else "TUR=not_defined"
        reasons.append(
            f"Guard-banded acceptance zone collapsed (guard band g={float(g):.6g} consumes specification width; "
            f"{tur_txt})."
        )
    elif tur is not None and tur < tur_req:
        statuses.append("FAIL" if strict_tur else "WARN")
        reasons.append(
            f"TUR = {float(tur):.3g}:1 < minimum {float(tur_req):.3g}:1 (instrument uncertainty too large for tolerance)."
        )

    meas_verdict: str | None = None
    if meas_f is not None:
        if one_sided_dir == "upper":
            assert accept_hi is not None and reject_hi is not None
            if not collapsed and meas_f <= accept_hi:
                meas_verdict = "PASS"
            elif meas_f > reject_hi:
                meas_verdict = "FAIL"
                statuses.append("FAIL")
                reasons.append(
                    f"Measured value {float(meas_f):.6g} exceeds upper rejection limit {float(reject_hi):.6g}."
                )
            else:
                meas_verdict = "INCONCLUSIVE"
                statuses.append("INCONCLUSIVE")
                reasons.append(
                    f"Measured value {float(meas_f):.6g} lies in uncertainty zone ({float(accept_hi):.6g}, {float(reject_hi):.6g}]."
                )
        elif one_sided_dir == "lower":
            assert accept_lo is not None and reject_lo is not None
            if meas_f >= accept_lo:
                meas_verdict = "PASS"
            elif meas_f < reject_lo:
                meas_verdict = "FAIL"
                statuses.append("FAIL")
                reasons.append(
                    f"Measured value {float(meas_f):.6g} falls below lower rejection limit {float(reject_lo):.6g}."
                )
            else:
                meas_verdict = "INCONCLUSIVE"
                statuses.append("INCONCLUSIVE")
                reasons.append(
                    f"Measured value {float(meas_f):.6g} lies in lower uncertainty zone [{float(reject_lo):.6g}, {float(accept_lo):.6g})."
                )
        else:
            assert accept_lo is not None and accept_hi is not None and reject_lo is not None and reject_hi is not None
            if not collapsed and accept_lo <= meas_f <= accept_hi:
                meas_verdict = "PASS"
            elif meas_f < reject_lo or meas_f > reject_hi:
                meas_verdict = "FAIL"
                statuses.append("FAIL")
                reasons.append(
                    f"Measured value {float(meas_f):.6g} outside rejection limits [{float(reject_lo):.6g}, {float(reject_hi):.6g}]."
                )
            else:
                meas_verdict = "INCONCLUSIVE"
                statuses.append("INCONCLUSIVE")
                reasons.append(
                    f"Measured value {float(meas_f):.6g} lies in ISO 14253-1 uncertainty zone (neither pass nor fail proven)."
                )

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "metrology_guardband",
        "status": _worst_status(statuses),
        "rule": rule,
        "guard_basis": guard_basis,
        "one_sided": is_one,
        "one_sided_direction": one_sided_dir,
        "u_c": float(u_c_f),
        "u_expanded": float(u_exp_f),
        "k_factor": float(k_f),
        "guard_band": float(g),
        "tur": float(tur) if tur is not None else None,
        "tur_status": tur_status,
        "min_tur": float(tur_req),
        "acceptance_zone": (
            None
            if collapsed
            else [
                float(accept_lo) if accept_lo is not None else None,
                float(accept_hi) if accept_hi is not None else None,
            ]
        ),
        "measured_value": float(meas_f) if meas_f is not None else None,
        "measured_verdict": meas_verdict,
        "reasons": reasons,
    }


def check_pocket_tool(
    *,
    pocket_depth_mm: Any,
    corner_radius_mm: Any,
    cutter_dia_mm: Any,
    tool_overhang_mm: Any = None,
    holder_clearance_verified: bool | None = None,
    ref_overhang_mm: Any = None,
    ref_cutter_dia_mm: Any = None,
    min_radial_clearance_mm: Any = Fraction(1, 5),
    warn_l_over_d: Any = 4,
    fail_l_over_d: Any = 6,
) -> dict[str, Any]:
    """Check internal pocket corner clearance, tool reach, endmill L/D, and exact (L/L_ref)^3 * (D_ref/D)^4 deflection ratio."""
    depth = _to_fraction(pocket_depth_mm, "pocket_depth_mm")
    r_corner = _to_fraction(corner_radius_mm, "corner_radius_mm")
    d_cut = _to_fraction(cutter_dia_mm, "cutter_dia_mm")
    overhang = _to_fraction(tool_overhang_mm, "tool_overhang_mm") if tool_overhang_mm is not None else depth
    h_clr: bool | None = None
    if holder_clearance_verified is not None:
        h_clr = _require_bool(holder_clearance_verified, "holder_clearance_verified")
    d_ref = _to_fraction(ref_cutter_dia_mm, "ref_cutter_dia_mm") if ref_cutter_dia_mm is not None else d_cut
    l_ref = _to_fraction(ref_overhang_mm, "ref_overhang_mm") if ref_overhang_mm is not None else 3 * d_ref
    min_clr = _to_fraction(min_radial_clearance_mm, "min_radial_clearance_mm")
    warn_ld = _to_fraction(warn_l_over_d, "warn_l_over_d")
    fail_ld = _to_fraction(fail_l_over_d, "fail_l_over_d")

    if depth <= 0 or r_corner < 0 or d_cut <= 0 or overhang <= 0 or d_ref <= 0 or l_ref <= 0:
        raise ValueError("Pocket depth, cutter diameters, and overhangs must be > 0; corner_radius_mm >= 0")
    if min_clr < 0 or not (0 < warn_ld <= fail_ld):
        raise ValueError("Require min_radial_clearance_mm >= 0 and 0 < warn_l_over_d <= fail_l_over_d")

    r_cut = d_cut / 2
    rad_clr = r_corner - r_cut
    l_over_d = overhang / d_cut
    defl_ratio = ((overhang / l_ref) ** 3) * ((d_ref / d_cut) ** 4)

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []

    if overhang < depth:
        if h_clr is False:
            statuses.append("FAIL")
            reasons.append(
                f"tool_overhang_mm ({float(overhang):.4g} mm) < pocket_depth_mm ({float(depth):.4g} mm) "
                "with holder_clearance_verified=false (tool holder/collet cannot reach pocket floor)."
            )
        elif h_clr is None:
            statuses.append("INCONCLUSIVE")
            reasons.append(
                f"tool_overhang_mm ({float(overhang):.4g} mm) < pocket_depth_mm ({float(depth):.4g} mm): "
                "cannot verify cutter reach without holder/collet entry geometry (set holder_clearance_verified or overhang >= depth)."
            )

    if r_corner <= r_cut:
        statuses.append("FAIL")
        reasons.append(
            f"corner_radius_mm ({float(r_corner):.4g}) <= cutter radius ({float(r_cut):.4g} mm): "
            "full-wrap engagement / chatter or uncut corner."
        )
    elif rad_clr < min_clr:
        statuses.append("WARN")
        reasons.append(
            f"Radial corner clearance ({float(rad_clr):.4g} mm) < recommended {float(min_clr):.4g} mm."
        )

    if l_over_d > fail_ld:
        statuses.append("FAIL")
        reasons.append(f"Endmill overhang ratio L/D = {float(l_over_d):.3g} > fail limit {float(fail_ld):.3g}.")
    elif l_over_d > warn_ld:
        statuses.append("WARN")
        reasons.append(f"Endmill overhang ratio L/D = {float(l_over_d):.3g} > warn limit {float(warn_ld):.3g}.")

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "pocket_tool",
        "status": _worst_status(statuses),
        "pocket_depth_mm": float(depth),
        "corner_radius_mm": float(r_corner),
        "cutter_dia_mm": float(d_cut),
        "radial_clearance_mm": float(rad_clr),
        "tool_overhang_mm": float(overhang),
        "holder_clearance_verified": h_clr,
        "l_over_d": float(l_over_d),
        "cantilever_deflection_ratio": float(defl_ratio),
        "reasons": reasons,
    }


def check_sheet_metal(
    *,
    thickness_mm: Any,
    bend_radius_mm: Any,
    flange_length_mm: Any = None,
    hole_to_bend_mm: Any = None,
    bend_relief_width_mm: Any = None,
    bend_relief_depth_mm: Any = None,
    pem_edge_mm: Any = None,
    pem_min_edge_mm: Any = None,
    min_bend_radius_factor: Any = 1,
) -> dict[str, Any]:
    """Check sheet-metal bend radius, flange, hole-to-bend, bend relief, and user-supplied PEM edge distance."""
    t = _to_fraction(thickness_mm, "thickness_mm")
    r = _to_fraction(bend_radius_mm, "bend_radius_mm")
    k_mat = _to_fraction(min_bend_radius_factor, "min_bend_radius_factor")
    if t <= 0 or r < 0 or k_mat <= 0:
        raise ValueError("Require thickness_mm > 0, bend_radius_mm >= 0, min_bend_radius_factor > 0")
    if (pem_edge_mm is None) != (pem_min_edge_mm is None):
        raise ValueError("Provide both pem_edge_mm and pem_min_edge_mm together (user/datasheet-supplied)")

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []

    if r < k_mat * t:
        statuses.append("FAIL")
        reasons.append(
            f"Inside bend radius {float(r):.4g} mm < min {float(k_mat * t):.4g} mm ({float(k_mat):.3g}*t)."
        )
    if flange_length_mm is not None:
        fl = _to_fraction(flange_length_mm, "flange_length_mm")
        if fl <= 0:
            raise ValueError("flange_length_mm must be > 0")
        req_fl = 4 * t + r
        if fl < req_fl:
            statuses.append("FAIL")
            reasons.append(f"Flange length {float(fl):.4g} mm < min 4*t + R = {float(req_fl):.4g} mm.")
    if hole_to_bend_mm is not None:
        hb = _to_fraction(hole_to_bend_mm, "hole_to_bend_mm")
        if hb < 0:
            raise ValueError("hole_to_bend_mm must be >= 0")
        req_hb = Fraction(5, 2) * t + r
        if hb < req_hb:
            statuses.append("FAIL")
            reasons.append(f"Hole-to-bend distance {float(hb):.4g} mm < min 2.5*t + R = {float(req_hb):.4g} mm.")
    if bend_relief_width_mm is not None:
        rw = _to_fraction(bend_relief_width_mm, "bend_relief_width_mm")
        if rw < 0:
            raise ValueError("bend_relief_width_mm must be >= 0")
        if rw < t:
            statuses.append("FAIL")
            reasons.append(f"Bend relief width {float(rw):.4g} mm < sheet thickness t = {float(t):.4g} mm.")
    if bend_relief_depth_mm is not None:
        rd = _to_fraction(bend_relief_depth_mm, "bend_relief_depth_mm")
        if rd < 0:
            raise ValueError("bend_relief_depth_mm must be >= 0")
        req_rd = r + t
        if rd < req_rd:
            statuses.append("FAIL")
            reasons.append(f"Bend relief depth {float(rd):.4g} mm < R + t = {float(req_rd):.4g} mm.")
    if pem_edge_mm is not None and pem_min_edge_mm is not None:
        pe = _to_fraction(pem_edge_mm, "pem_edge_mm")
        pmin = _to_fraction(pem_min_edge_mm, "pem_min_edge_mm")
        if pe < 0 or pmin <= 0:
            raise ValueError("pem_edge_mm >= 0 and pem_min_edge_mm > 0")
        if pe < pmin:
            statuses.append("FAIL")
            reasons.append(
                f"Self-clinching fastener centerline-to-edge {float(pe):.4g} mm < catalog min {float(pmin):.4g} mm."
            )

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "sheet_metal",
        "status": _worst_status(statuses),
        "thickness_mm": float(t),
        "bend_radius_mm": float(r),
        "min_bend_radius_mm": float(k_mat * t),
        "reasons": reasons,
    }


def check_stock_allowance(
    *,
    raw_stock_nom_mm: Any,
    finished_max_mm: Any,
    stock_minus_tol_mm: Any = 0,
    warp_allowance_mm: Any = 0,
    machined_sides: int = 2,
    min_skim_per_side_mm: Any = Fraction(1, 2),
) -> dict[str, Any]:
    """Verify raw stock thickness/diameter guarantees positive cleanup allowance after mill minus tolerance & warp (U4)."""
    if _is_bool_like(machined_sides) or not isinstance(machined_sides, int) or machined_sides not in (1, 2):
        raise ValueError("machined_sides must be integer 1 or 2")
    raw_nom = _to_fraction(raw_stock_nom_mm, "raw_stock_nom_mm")
    fin_max = _to_fraction(finished_max_mm, "finished_max_mm")
    minus_tol = _to_fraction(stock_minus_tol_mm, "stock_minus_tol_mm")
    warp = _to_fraction(warp_allowance_mm, "warp_allowance_mm")
    skim = _to_fraction(min_skim_per_side_mm, "min_skim_per_side_mm")
    if raw_nom <= 0 or fin_max <= 0:
        raise ValueError("raw_stock_nom_mm and finished_max_mm must be > 0")
    if minus_tol < 0 or warp < 0 or skim < 0:
        raise ValueError("stock_minus_tol_mm, warp_allowance_mm, and min_skim_per_side_mm must be >= 0")

    raw_min = raw_nom - minus_tol - warp
    req_raw = fin_max + machined_sides * skim
    margin = raw_min - req_raw

    statuses = ["PASS"]
    reasons: list[str] = []
    if raw_min < fin_max:
        statuses.append("FAIL")
        reasons.append(
            f"Negative stock allowance: worst-case raw stock {float(raw_min):.4g} mm "
            f"(nom {float(raw_nom):g} - tol {float(minus_tol):g} - warp {float(warp):g}) "
            f"< finished_max_mm {float(fin_max):.4g} mm — select next larger stock gauge."
        )
    elif margin < 0:
        statuses.append("FAIL")
        reasons.append(
            f"Insufficient cleanup allowance: raw_min {float(raw_min):.4g} mm < required "
            f"{float(req_raw):.4g} mm (finished_max {float(fin_max):g} + {machined_sides}*{float(skim):g} mm)."
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "stock_allowance",
        "status": _worst_status(statuses),
        "raw_stock_nom_mm": float(raw_nom),
        "raw_stock_min_mm": float(raw_min),
        "finished_max_mm": float(fin_max),
        "machined_sides": machined_sides,
        "required_raw_min_mm": float(req_raw),
        "allowance_margin_mm": float(margin),
        "reasons": reasons,
    }


def evaluate_batch(spec: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("Batch input must be a JSON object")
    _validate_allowed_keys(spec, {"checks"}, "dfm_inspection")
    dispatch = {
        "metrology_guardband": check_metrology_guardband,
        "pocket_tool": check_pocket_tool,
        "sheet_metal": check_sheet_metal,
        "stock_allowance": check_stock_allowance,
    }
    checks = spec.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError("Batch JSON must contain a non-empty 'checks' list")
    results = []
    for idx, item in enumerate(checks):
        if not isinstance(item, dict):
            raise ValueError(f"checks[{idx}] must be an object")
        kind = item.get("type")
        if kind not in dispatch:
            raise ValueError(f"checks[{idx}].type must be one of {sorted(dispatch)}")
        fn = dispatch[kind]
        allowed_params = set(inspect.signature(fn).parameters.keys()) | {"type", "id"}
        _validate_allowed_keys(item, allowed_params, f"checks[{idx}] ({kind})")
        params = {k: v for k, v in item.items() if k not in ("type", "id")}
        res = fn(**params)
        if "id" in item:
            res["id"] = item["id"]
        results.append(res)
    return {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": _worst_status([r["status"] for r in results]),
        "count": len(results),
        "results": results,
    }


def _self_test() -> int:
    # 1. Metrology guardband: missing U -> INCONCLUSIVE, collapsed caliper -> FAIL, 4:1 mic -> PASS, lower one-sided
    assert check_metrology_guardband(lsl=Decimal("9.98"), usl=Decimal("10.02"))["status"] == "INCONCLUSIVE"
    assert check_metrology_guardband(
        lsl=Decimal("9.98"), usl=Decimal("10.02"), u_expanded=Decimal("0.02"), rule="conservative_U"
    )["status"] == "FAIL"
    r_ok = check_metrology_guardband(
        lsl=Decimal("9.98"), usl=Decimal("10.02"), u_expanded=Decimal("0.005"),
        rule="iso14253_95", measured_value=Decimal("10.01"),
    )
    assert r_ok["status"] == "PASS" and r_ok["tur"] == 4.0
    r_low = check_metrology_guardband(
        lsl=Decimal("4.0"), one_sided=True, u_expanded=Decimal("0.5"), measured_value=Decimal("4.6"),
    )
    assert r_low["status"] == "PASS" and r_low["one_sided_direction"] == "lower"
    # 2. Pocket tool: halving D at fixed L gives exact 16x deflection
    r_pt = check_pocket_tool(
        pocket_depth_mm=12, corner_radius_mm=3, cutter_dia_mm=4,
        ref_overhang_mm=12, ref_cutter_dia_mm=8,
    )
    assert r_pt["cantilever_deflection_ratio"] == 16.0 and r_pt["status"] == "PASS"
    # 3. Sheet metal
    assert check_sheet_metal(thickness_mm=2, bend_radius_mm=2, flange_length_mm=10, hole_to_bend_mm=7)["status"] == "PASS"
    assert check_sheet_metal(thickness_mm=2, bend_radius_mm=2, pem_edge_mm=4, pem_min_edge_mm=Decimal("5.6"))["status"] == "FAIL"
    # 4. Stock allowance: 16 mm plate (-0.8 mm) -> 16.1 mm finished fails; 20 mm plate passes
    assert check_stock_allowance(raw_stock_nom_mm=16, stock_minus_tol_mm=Decimal("0.8"), finished_max_mm=Decimal("16.1"))["status"] == "FAIL"
    assert check_stock_allowance(raw_stock_nom_mm=20, stock_minus_tol_mm=Decimal("0.8"), finished_max_mm=Decimal("16.1"))["status"] == "PASS"
    print("OK: dfm_inspection_check self-test passed (metrology-guardband, pocket-tool, sheet-metal, stock-allowance).")
    return 0


def _build_parser() -> _SilentArgParser:
    p = _SilentArgParser(description="Deterministic Gate 5 DFM & metrology inspection screening gate.")
    p.add_argument("--input", help="Batch JSON input file or '-' for stdin (mutually exclusive with subcommands)")
    p.add_argument("--print-schema", action="store_true", help="Print the Draft 2020-12 JSON Schema and exit 0")
    p.add_argument("--json", action="store_true", dest="as_json", default=False, help="Emit strict JSON output")
    sub = p.add_subparsers(dest="cmd")

    def add_json(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", dest="as_json", default=argparse.SUPPRESS)

    mg = sub.add_parser("metrology-guardband", help="ISO 14253-1:2017 / conservative-U guard band & TUR check")
    mg.add_argument("--usl", default=None)
    mg.add_argument("--lsl", default=None)
    mg.add_argument("--one-sided", action="store_true")
    mg.add_argument("--reference-span", default=None)
    mg.add_argument("--u-expanded", default=None)
    mg.add_argument("--u-c", default=None)
    mg.add_argument("--k-factor", default="2")
    mg.add_argument("--rule", default="iso14253_95")
    mg.add_argument("--min-tur", default="4")
    mg.add_argument("--fail-on-low-tur", action="store_true")
    mg.add_argument("--measured", default=None)
    add_json(mg)

    pt = sub.add_parser("pocket-tool", help="Internal pocket corner clearance, L/D & L^3/D^4 deflection screen")
    pt.add_argument("--pocket-depth", required=True)
    pt.add_argument("--corner-radius", required=True)
    pt.add_argument("--cutter-dia", required=True)
    pt.add_argument("--tool-overhang", default=None)
    pt.add_argument("--holder-clearance-verified", choices=("true", "false"), default=None)
    pt.add_argument("--ref-overhang", default=None)
    pt.add_argument("--ref-cutter-dia", default=None)
    pt.add_argument("--min-radial-clearance", default="0.2")
    pt.add_argument("--warn-ld", default="4")
    pt.add_argument("--fail-ld", default="6")
    add_json(pt)

    sm = sub.add_parser("sheet-metal", help="Sheet-metal bend, flange, hole-to-bend, relief & PEM edge screen")
    sm.add_argument("--thickness", required=True)
    sm.add_argument("--bend-radius", required=True)
    sm.add_argument("--flange-length", default=None)
    sm.add_argument("--hole-to-bend", default=None)
    sm.add_argument("--relief-width", default=None)
    sm.add_argument("--relief-depth", default=None)
    sm.add_argument("--pem-edge", default=None)
    sm.add_argument("--pem-min-edge", default=None)
    sm.add_argument("--min-bend-factor", default="1")
    add_json(sm)

    sa = sub.add_parser("stock-allowance", help="Raw stock minus-tolerance & warp vs finished max + skim allowance")
    sa.add_argument("--raw-stock-nom", required=True)
    sa.add_argument("--finished-max", required=True)
    sa.add_argument("--stock-minus-tol", default="0")
    sa.add_argument("--warp-allowance", default="0")
    sa.add_argument("--machined-sides", type=int, default=2)
    sa.add_argument("--min-skim-per-side", default="0.5")
    add_json(sa)
    return p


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
    parser = _build_parser()
    try:
        ns = parser.parse_args(args_list)
    except SystemExit as exc:
        return 0 if exc.code == 0 else _emit_error(want_json, "INVALID_ARGS", "Invalid CLI arguments")
    except _CLIUsageError as exc:
        return _emit_error(want_json, "INVALID_ARGS", str(exc))

    as_json = bool(getattr(ns, "as_json", False) or want_json)
    try:
        if ns.print_schema:
            return _print_schema()
        if ns.input is not None and ns.cmd is not None:
            return _emit_error(as_json, "INVALID_ARGS", "Cannot combine --input batch file with a subcommand")
        if ns.input is not None:
            text = sys.stdin.read() if ns.input == "-" else Path(ns.input).read_text(encoding="utf-8")
            raw = _loads_exact(text)
            payload = evaluate_batch(raw)
        elif ns.cmd == "metrology-guardband":
            payload = check_metrology_guardband(
                usl=_parse_cli_decimal(ns.usl, "--usl"),
                lsl=_parse_cli_decimal(ns.lsl, "--lsl"),
                one_sided=ns.one_sided,
                reference_span=_parse_cli_decimal(ns.reference_span, "--reference-span"),
                u_expanded=_parse_cli_decimal(ns.u_expanded, "--u-expanded"),
                u_c=_parse_cli_decimal(ns.u_c, "--u-c"),
                k_factor=_parse_cli_decimal(ns.k_factor, "--k-factor"),
                rule=ns.rule,
                min_tur=_parse_cli_decimal(ns.min_tur, "--min-tur"),
                fail_on_low_tur=ns.fail_on_low_tur,
                measured_value=_parse_cli_decimal(ns.measured, "--measured"),
            )
        elif ns.cmd == "pocket-tool":
            payload = check_pocket_tool(
                pocket_depth_mm=_parse_cli_decimal(ns.pocket_depth, "--pocket-depth"),
                corner_radius_mm=_parse_cli_decimal(ns.corner_radius, "--corner-radius"),
                cutter_dia_mm=_parse_cli_decimal(ns.cutter_dia, "--cutter-dia"),
                tool_overhang_mm=_parse_cli_decimal(ns.tool_overhang, "--tool-overhang"),
                holder_clearance_verified=(
                    None if ns.holder_clearance_verified is None else (ns.holder_clearance_verified == "true")
                ),
                ref_overhang_mm=_parse_cli_decimal(ns.ref_overhang, "--ref-overhang"),
                ref_cutter_dia_mm=_parse_cli_decimal(ns.ref_cutter_dia, "--ref-cutter-dia"),
                min_radial_clearance_mm=_parse_cli_decimal(ns.min_radial_clearance, "--min-radial-clearance"),
                warn_l_over_d=_parse_cli_decimal(ns.warn_ld, "--warn-ld"),
                fail_l_over_d=_parse_cli_decimal(ns.fail_ld, "--fail-ld"),
            )
        elif ns.cmd == "sheet-metal":
            payload = check_sheet_metal(
                thickness_mm=_parse_cli_decimal(ns.thickness, "--thickness"),
                bend_radius_mm=_parse_cli_decimal(ns.bend_radius, "--bend-radius"),
                flange_length_mm=_parse_cli_decimal(ns.flange_length, "--flange-length"),
                hole_to_bend_mm=_parse_cli_decimal(ns.hole_to_bend, "--hole-to-bend"),
                bend_relief_width_mm=_parse_cli_decimal(ns.relief_width, "--relief-width"),
                bend_relief_depth_mm=_parse_cli_decimal(ns.relief_depth, "--relief-depth"),
                pem_edge_mm=_parse_cli_decimal(ns.pem_edge, "--pem-edge"),
                pem_min_edge_mm=_parse_cli_decimal(ns.pem_min_edge, "--pem-min-edge"),
                min_bend_radius_factor=_parse_cli_decimal(ns.min_bend_factor, "--min-bend-factor"),
            )
        elif ns.cmd == "stock-allowance":
            payload = check_stock_allowance(
                raw_stock_nom_mm=_parse_cli_decimal(ns.raw_stock_nom, "--raw-stock-nom"),
                finished_max_mm=_parse_cli_decimal(ns.finished_max, "--finished-max"),
                stock_minus_tol_mm=_parse_cli_decimal(ns.stock_minus_tol, "--stock-minus-tol"),
                warp_allowance_mm=_parse_cli_decimal(ns.warp_allowance, "--warp-allowance"),
                machined_sides=ns.machined_sides,
                min_skim_per_side_mm=_parse_cli_decimal(ns.min_skim_per_side, "--min-skim-per-side"),
            )
        else:
            return _emit_error(
                as_json,
                "INVALID_ARGS",
                "Provide --input <batch.json|->, --print-schema, or one of: metrology-guardband, pocket-tool, sheet-metal, stock-allowance",
            )
    except FileNotFoundError as exc:
        return _emit_error(as_json, "MISSING_FILE", str(exc))
    except OSError as exc:
        return _emit_error(as_json, "IO_ERROR", str(exc))
    except _JSONFormatError as exc:
        return _emit_error(as_json, "INVALID_JSON", str(exc))
    except (ValueError, InvalidOperation, KeyError, TypeError) as exc:
        return _emit_error(as_json, "SCHEMA_ERROR", str(exc))

    if as_json:
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(f"STATUS: {payload['status']}")
        if "results" in payload:
            for item in payload["results"]:
                print(f"  - [{item['status']}] {item.get('id') or item['check']}")
                for r in item.get("reasons", []):
                    print(f"      * {r}")
        else:
            for r in payload.get("reasons", []):
                print(f"  REASON: {r}")
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

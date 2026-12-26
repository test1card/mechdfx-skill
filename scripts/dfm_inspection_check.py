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

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import triad_contract as tc  # noqa: E402

SCHEMA_VERSION = "1.0"
CHECK_NAME = "dfm_inspection"
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schemas" / "dfm_inspection.schema.json"
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}
GUARD_RULES = {"iso14253_95", "conservative_U", "simple"}
STOCK_AXES = {"min", "max", "x", "y", "z"}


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
    provenance: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify metrology TUR and ISO 14253-1:2017 / conservative-U guard band (two-sided, one-sided upper OR lower)."""
    prov = tc.validate_provenance_map(provenance, "metrology_guardband.provenance")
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
        base_lims = ["Measurement uncertainty (u_expanded or u_c) omitted; cannot verify TUR or conformity."]
        st_u, assumed_u, open_lims_u = tc.apply_provenance_gate("INCONCLUSIVE", prov, prefix="metrology_guardband", open_limitations=base_lims)
        res_u: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "check": "metrology_guardband",
            "status": st_u,
            "rule": rule,
            "one_sided": is_one,
            "one_sided_direction": one_sided_dir,
            "tur": None,
            "guard_band": None,
            "acceptance_zone": None,
            "reasons": open_lims_u,
            "open_limitations": open_lims_u,
        }
        if prov:
            res_u["provenance"] = prov
        if assumed_u:
            res_u["assumed_parameters"] = assumed_u
        return res_u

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

    st_final, assumed, open_lims = tc.apply_provenance_gate(
        _worst_status(statuses), prov, prefix="metrology_guardband",
        open_limitations=[r for r in reasons if meas_verdict == "INCONCLUSIVE"],
    )
    if assumed:
        reasons.extend(tc.assumption_limitations(assumed))

    out_mg: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": "metrology_guardband",
        "status": st_final,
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
        "reasons": tc.dedupe_strings(reasons),
        "open_limitations": open_lims,
    }
    if prov:
        out_mg["provenance"] = prov
    if assumed:
        out_mg["assumed_parameters"] = assumed
    return out_mg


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
    provenance: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Check internal pocket corner clearance, tool reach, endmill L/D, and exact (L/L_ref)^3 * (D_ref/D)^4 deflection ratio."""
    prov = tc.validate_provenance_map(provenance, "pocket_tool.provenance")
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

    st_final, assumed, open_lims = tc.apply_provenance_gate(
        _worst_status(statuses), prov, prefix="pocket_tool",
        open_limitations=[r for r in reasons if "holder/collet" in r],
    )
    if assumed:
        reasons.extend(tc.assumption_limitations(assumed))

    out_pt: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": "pocket_tool",
        "status": st_final,
        "pocket_depth_mm": float(depth),
        "corner_radius_mm": float(r_corner),
        "cutter_dia_mm": float(d_cut),
        "radial_clearance_mm": float(rad_clr),
        "tool_overhang_mm": float(overhang),
        "holder_clearance_verified": h_clr,
        "l_over_d": float(l_over_d),
        "cantilever_deflection_ratio": float(defl_ratio),
        "reasons": tc.dedupe_strings(reasons),
        "open_limitations": open_lims,
    }
    if prov:
        out_pt["provenance"] = prov
    if assumed:
        out_pt["assumed_parameters"] = assumed
    return out_pt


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
    provenance: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Check sheet-metal bend radius, flange, hole-to-bend, bend relief, and user-supplied PEM edge distance."""
    prov = tc.validate_provenance_map(provenance, "sheet_metal.provenance")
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

    st_final, assumed, open_lims = tc.apply_provenance_gate(_worst_status(statuses), prov, prefix="sheet_metal")
    if assumed:
        reasons.extend(tc.assumption_limitations(assumed))

    out_sm: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": "sheet_metal",
        "status": st_final,
        "thickness_mm": float(t),
        "bend_radius_mm": float(r),
        "min_bend_radius_mm": float(k_mat * t),
        "reasons": tc.dedupe_strings(reasons),
        "open_limitations": open_lims,
    }
    if prov:
        out_sm["provenance"] = prov
    if assumed:
        out_sm["assumed_parameters"] = assumed
    return out_sm


def _parse_cad_dims_from_bbox(raw_bbox: Any, label: str) -> tuple[Fraction, Fraction, Fraction]:
    if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 6:
        raise ValueError(f"{label} must be a 6-element [xmin, ymin, zmin, xmax, ymax, zmax] list")
    vals = [_to_fraction(v, f"{label}[{i}]") for i, v in enumerate(raw_bbox)]
    dx, dy, dz = vals[3] - vals[0], vals[4] - vals[1], vals[5] - vals[2]
    if dx <= 0 or dy <= 0 or dz <= 0:
        raise ValueError(f"{label} must define positive extents (dx={float(dx):g}, dy={float(dy):g}, dz={float(dz):g})")
    return dx, dy, dz


def _parse_cad_dims_from_envelope(raw_env: Any, label: str) -> tuple[Fraction, Fraction, Fraction]:
    if not isinstance(raw_env, (list, tuple)) or len(raw_env) != 3:
        raise ValueError(f"{label} must be a 3-element [dx, dy, dz] list")
    dx = _to_fraction(raw_env[0], f"{label}[0]")
    dy = _to_fraction(raw_env[1], f"{label}[1]")
    dz = _to_fraction(raw_env[2], f"{label}[2]")
    if dx <= 0 or dy <= 0 or dz <= 0:
        raise ValueError(f"{label} dimensions must all be > 0")
    return dx, dy, dz


def check_stock_allowance(
    *,
    raw_stock_nom_mm: Any = None,
    stock_thickness_mm: Any = None,
    raw_stock_mm: Any = None,
    finished_max_mm: Any = None,
    cad_bbox_mm: list[Any] | None = None,
    part_envelope_mm: list[Any] | None = None,
    cad_facts_file: str | None = None,
    part_name: str | None = None,
    stock_axis: str = "min",
    stock_minus_tol_mm: Any = 0,
    warp_allowance_mm: Any = 0,
    machined_sides: int = 2,
    min_skim_per_side_mm: Any = Fraction(1, 2),
    cad_sha256: str | None = None,
    provenance: dict[str, str] | None = None,
    base_dir: Path | None = None,
    require_provenance: bool = False,
) -> dict[str, Any]:
    """Verify raw stock thickness/billet guarantees positive cleanup allowance vs finished_max AND actual 3D CAD envelope."""
    prov = tc.validate_provenance_map(provenance, "stock_allowance.provenance")
    # M1: forbid forged 'measured_cad' on manual inputs (only verified cad_facts_file measurements may carry measured_cad!)
    _manual_stock_keys = frozenset({
        "raw_stock_nom_mm", "stock_thickness_mm", "raw_stock_mm",
        "finished_max_mm", "cad_bbox_mm", "part_envelope_mm",
        "stock_minus_tol_mm", "warp_allowance_mm", "min_skim_per_side_mm",
    })
    for pk, pv in prov.items():
        if pv == "measured_cad":
            if cad_facts_file is None:
                raise ValueError(
                    f"stock_allowance.provenance[{pk!r}]='measured_cad' is forbidden without a verified 'cad_facts_file'; "
                    "extract from CAD or declare an honest source ('extracted_drawing' / 'confirmed_engineer')."
                )
            if pk in _manual_stock_keys:
                raise ValueError(
                    f"stock_allowance.provenance[{pk!r}]='measured_cad' is forbidden for manually supplied parameter {pk!r}; "
                    "only dimensions extracted from a verified 'cad_facts_file' may carry 'measured_cad'."
                )
    if _is_bool_like(machined_sides) or not isinstance(machined_sides, int) or machined_sides not in (1, 2):
        raise ValueError("machined_sides must be integer 1 or 2")
    if not isinstance(stock_axis, str) or stock_axis not in STOCK_AXES:
        raise ValueError(f"stock_axis must be one of {sorted(STOCK_AXES)}")
    if part_name is not None and (not isinstance(part_name, str) or not part_name.strip()):
        raise ValueError("part_name must be a non-empty string or null")

    minus_tol = _to_fraction(stock_minus_tol_mm, "stock_minus_tol_mm")
    warp = _to_fraction(warp_allowance_mm, "warp_allowance_mm")
    skim = _to_fraction(min_skim_per_side_mm, "min_skim_per_side_mm")
    if minus_tol < 0 or warp < 0 or skim < 0:
        raise ValueError("stock_minus_tol_mm, warp_allowance_mm, and min_skim_per_side_mm must be >= 0")

    explicit_sha = tc.normalize_sha256(cad_sha256, "stock_allowance.cad_sha256")
    resolved_sha = explicit_sha

    # Resolve raw stock (scalar thickness/diameter OR 3D billet [sx, sy, sz])
    scalar_stock_candidates: list[Fraction] = []
    stock_3d: tuple[Fraction, Fraction, Fraction] | None = None
    if raw_stock_nom_mm is not None:
        v = _to_fraction(raw_stock_nom_mm, "raw_stock_nom_mm")
        if v <= 0:
            raise ValueError("raw_stock_nom_mm must be > 0")
        scalar_stock_candidates.append(v)
    if stock_thickness_mm is not None:
        v = _to_fraction(stock_thickness_mm, "stock_thickness_mm")
        if v <= 0:
            raise ValueError("stock_thickness_mm must be > 0")
        scalar_stock_candidates.append(v)
    if raw_stock_mm is not None:
        if isinstance(raw_stock_mm, (list, tuple)):
            stock_3d = _parse_cad_dims_from_envelope(raw_stock_mm, "raw_stock_mm")
        else:
            v = _to_fraction(raw_stock_mm, "raw_stock_mm")
            if v <= 0:
                raise ValueError("raw_stock_mm must be > 0")
            scalar_stock_candidates.append(v)

    if len(set(scalar_stock_candidates)) > 1:
        raise ValueError("Conflicting scalar raw stock dimensions provided (raw_stock_nom_mm / stock_thickness_mm / raw_stock_mm)")
    if not scalar_stock_candidates and stock_3d is None:
        raise ValueError("Provide raw_stock_nom_mm, stock_thickness_mm, or raw_stock_mm")
    if scalar_stock_candidates and stock_3d is not None:
        raise ValueError("Provide either scalar raw_stock_nom_mm/stock_thickness_mm OR 3D billet raw_stock_mm=[sx,sy,sz], not both")

    # Resolve CAD overall envelope dimensions (includes all bosses, necks, collars, ports)
    cad_dims_candidates: list[tuple[Fraction, Fraction, Fraction]] = []
    upstream_lims: list[str] = []
    upstream_status = "PASS"
    if cad_bbox_mm is not None:
        cad_dims_candidates.append(_parse_cad_dims_from_bbox(cad_bbox_mm, "cad_bbox_mm"))
    if part_envelope_mm is not None:
        cad_dims_candidates.append(_parse_cad_dims_from_envelope(part_envelope_mm, "part_envelope_mm"))
    if cad_facts_file is not None:
        if not isinstance(cad_facts_file, str) or not cad_facts_file.strip():
            raise ValueError("cad_facts_file must be a non-empty path string")
        resolved_base = Path(base_dir).resolve() if base_dir is not None else Path.cwd()
        fp = Path(cad_facts_file.strip())
        full_fp = fp if fp.is_absolute() else (resolved_base / fp)
        if not full_fp.is_file():
            raise FileNotFoundError(f"cad_facts_file not found: {full_fp}")
        facts_obj = _loads_exact(full_fp.read_text(encoding="utf-8"))
        facts_sha, raw_up_st, raw_up_lims = tc.validate_upstream_cad_artifact(
            facts_obj,
            required_checked_item="bounding_boxes",
            allowed_modes={"export_cad_facts", "export_mass_props"},
            allowed_statuses={"DIAGNOSTIC", "PASS"},
            label="cad_facts_file",
        )
        upstream_lims = [
            lim for lim in raw_up_lims
            if not (raw_up_st == "DIAGNOSTIC" and lim.startswith("Geometry extraction only"))
        ]
        upstream_status = "PASS" if raw_up_st == "DIAGNOSTIC" else raw_up_st
        if explicit_sha is not None and explicit_sha != facts_sha:
            raise ValueError(f"cad_sha256 mismatch: supplied {explicit_sha} != cad_facts_file {facts_sha}")
        resolved_sha = facts_sha

        parts_map = facts_obj.get("parts")
        if not isinstance(parts_map, dict) or not parts_map:
            raise ValueError("cad_facts_file missing non-empty 'parts' mapping")
        if part_name is None:
            if len(parts_map) == 1:
                chosen_part = next(iter(parts_map))
            else:
                raise ValueError(f"cad_facts_file contains {len(parts_map)} parts; specify 'part_name'")
        else:
            chosen_part = part_name.strip()
            if chosen_part not in parts_map:
                raise ValueError(f"part_name {chosen_part!r} not found in cad_facts_file parts {sorted(parts_map)}")
        p_info = parts_map[chosen_part]
        if not isinstance(p_info, dict):
            raise ValueError(f"cad_facts.parts[{chosen_part}] must be an object")

        has_bb = "bbox_mm" in p_info and p_info["bbox_mm"] is not None
        has_od = "overall_dims_mm" in p_info and p_info["overall_dims_mm"] is not None
        if not has_bb and not has_od:
            raise ValueError(f"cad_facts.parts[{chosen_part}] omits bbox_mm and overall_dims_mm")
        if has_bb:
            cad_dims_candidates.append(_parse_cad_dims_from_bbox(p_info["bbox_mm"], f"cad_facts.parts[{chosen_part}].bbox_mm"))
        if has_od:
            cad_dims_candidates.append(_parse_cad_dims_from_envelope(p_info["overall_dims_mm"], f"cad_facts.parts[{chosen_part}].overall_dims_mm"))

        # Propagate part provenance from cad_facts (NEVER overwrite agent_assumption with measured_cad!)
        facts_top_assumed = (
            (facts_obj.get("provenance") is not None and bool(tc.find_agent_assumptions(tc.validate_provenance_map(facts_obj["provenance"], "cad_facts.provenance"))))
            or (isinstance(facts_obj.get("assumed_parameters"), list) and any(str(x).strip() for x in facts_obj["assumed_parameters"]))
        )
        if "provenance" in p_info and p_info["provenance"] is not None:
            part_prov = tc.validate_provenance_map(p_info["provenance"], f"cad_facts.parts[{chosen_part}].provenance")
            for pk in ("bbox_mm", "overall_dims_mm"):
                if pk in part_prov:
                    prov_key = f"cad_facts.{pk}"
                    if prov_key in prov and prov[prov_key] != part_prov[pk]:
                        raise ValueError(f"Conflicting provenance for {prov_key}")
                    prov[prov_key] = part_prov[pk]
            dim_provs = [part_prov[k] for k in ("bbox_mm", "overall_dims_mm") if k in part_prov]
            if facts_top_assumed or "agent_assumption" in dim_provs:
                prov["cad_overall_dim_mm"] = "agent_assumption"
            elif dim_provs:
                prov.setdefault("cad_overall_dim_mm", dim_provs[0])
        elif facts_top_assumed:
            prov["cad_overall_dim_mm"] = "agent_assumption"
        else:
            prov.setdefault("cad_overall_dim_mm", "measured_cad")

    cad_dims: tuple[Fraction, Fraction, Fraction] | None = None
    if cad_dims_candidates:
        ref_d = cad_dims_candidates[0]
        for other_d in cad_dims_candidates[1:]:
            if any(abs(a - b) > Fraction(1, 1000) for a, b in zip(ref_d, other_d)):
                raise ValueError("Conflicting CAD bounding dimensions supplied across cad_bbox_mm / part_envelope_mm / cad_facts_file")
        # P0-05: always take conservative component-wise maximum across agreeing sources so smaller manual values never undercut CAD!
        cad_dims = (
            max(c[0] for c in cad_dims_candidates),
            max(c[1] for c in cad_dims_candidates),
            max(c[2] for c in cad_dims_candidates),
        )

    fin_manual: Fraction | None = None
    if finished_max_mm is not None:
        fin_manual = _to_fraction(finished_max_mm, "finished_max_mm")
        if fin_manual <= 0:
            raise ValueError("finished_max_mm must be > 0")

    if fin_manual is None and cad_dims is None:
        raise ValueError("Provide finished_max_mm and/or CAD envelope (cad_bbox_mm, part_envelope_mm, or cad_facts_file)")

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []
    if upstream_status != "PASS":
        statuses.append(upstream_status)
        reasons.extend(upstream_lims)

    cad_gov_dim: Fraction | None = None
    if cad_dims is not None:
        axis_lookup = {
            "x": cad_dims[0],
            "y": cad_dims[1],
            "z": cad_dims[2],
            "min": min(cad_dims),
            "max": max(cad_dims),
        }
        cad_gov_dim = axis_lookup[stock_axis]

    if stock_3d is not None:
        if cad_dims is None:
            raise ValueError("3D billet raw_stock_mm=[sx,sy,sz] requires cad_bbox_mm, part_envelope_mm, or cad_facts_file")
        if stock_axis in ("x", "y", "z"):
            ax_i = {"x": 0, "y": 1, "z": 2}[stock_axis]
            other_i = [i for i in (0, 1, 2) if i != ax_i]
            p_ax = cad_dims[ax_i] if fin_manual is None else max(cad_dims[ax_i], fin_manual)
            if fin_manual is not None and cad_dims[ax_i] > fin_manual:
                reasons.append(
                    f"Manual finished_max_mm ({float(fin_manual):.4g} mm) understates CAD extent along {stock_axis} "
                    f"({float(cad_dims[ax_i]):.4g} mm); governing dimension set to {float(p_ax):.4g} mm."
                )
            other_s = sorted([stock_3d[other_i[0]], stock_3d[other_i[1]]])
            other_p = sorted([cad_dims[other_i[0]], cad_dims[other_i[1]]])
            axis_pairs: list[tuple[str, Fraction, Fraction]] = [
                (stock_axis, stock_3d[ax_i], p_ax),
                ("in_plane_0", other_s[0], other_p[0]),
                ("in_plane_1", other_s[1], other_p[1]),
            ]
        else:
            s_sorted = sorted(stock_3d)
            p_sorted = list(sorted(cad_dims))
            if fin_manual is not None:
                idx_t = 0 if stock_axis == "min" else 2
                if p_sorted[idx_t] > fin_manual:
                    reasons.append(
                        f"Manual finished_max_mm ({float(fin_manual):.4g} mm) understates CAD overall {stock_axis} extent "
                        f"({float(p_sorted[idx_t]):.4g} mm including protruding features); governing dimension set to {float(p_sorted[idx_t]):.4g} mm."
                    )
                p_sorted[idx_t] = max(p_sorted[idx_t], fin_manual)
                p_sorted = sorted(p_sorted)
            axis_pairs = [(f"sorted_axis_{i}", s_sorted[i], p_sorted[i]) for i in range(3)]

        # Evaluate EVERY axis and derive reported governing metrics from the single worst-margin axis!
        worst_tuple: tuple[Fraction, str, Fraction, Fraction, Fraction, Fraction] | None = None
        for lbl, s_dim, p_dim in axis_pairs:
            s_min = s_dim - minus_tol - warp
            req_d = p_dim + machined_sides * skim
            m_i = s_min - req_d
            if worst_tuple is None or m_i < worst_tuple[0]:
                worst_tuple = (m_i, lbl, s_dim, s_min, p_dim, req_d)
            if s_min < p_dim:
                statuses.append("FAIL")
                reasons.append(
                    f"Negative 3D stock allowance on {lbl}: raw_min {float(s_min):.4g} mm "
                    f"< governing finished extent {float(p_dim):.4g} mm."
                )
            elif m_i < 0:
                statuses.append("FAIL")
                reasons.append(
                    f"Insufficient 3D cleanup allowance on {lbl}: raw_min {float(s_min):.4g} mm "
                    f"< required {float(req_d):.4g} mm."
                )
        assert worst_tuple is not None
        margin, _, raw_nom, raw_min, fin_max, req_raw = worst_tuple
    else:
        raw_nom = scalar_stock_candidates[0]
        if fin_manual is not None and cad_gov_dim is not None:
            if cad_gov_dim > fin_manual:
                reasons.append(
                    f"Manual finished_max_mm ({float(fin_manual):.4g} mm) understates CAD overall dimension "
                    f"({float(cad_gov_dim):.4g} mm along stock_axis='{stock_axis}', including protruding features); "
                    f"governing dimension set to {float(cad_gov_dim):.4g} mm."
                )
            fin_max = max(fin_manual, cad_gov_dim)
        elif cad_gov_dim is not None:
            fin_max = cad_gov_dim
        else:
            assert fin_manual is not None
            fin_max = fin_manual

        raw_min = raw_nom - minus_tol - warp
        req_raw = fin_max + machined_sides * skim
        margin = raw_min - req_raw

        if raw_min < fin_max:
            statuses.append("FAIL")
            reasons.append(
                f"Negative stock allowance: worst-case raw stock {float(raw_min):.4g} mm "
                f"(nom {float(raw_nom):g} - tol {float(minus_tol):g} - warp {float(warp):g}) "
                f"< governing finished_max_mm {float(fin_max):.4g} mm — select next larger stock gauge."
            )
        elif margin < 0:
            statuses.append("FAIL")
            reasons.append(
                f"Insufficient cleanup allowance: raw_min {float(raw_min):.4g} mm < required "
                f"{float(req_raw):.4g} mm (finished_max {float(fin_max):g} + {machined_sides}*{float(skim):g} mm)."
            )

    req_prov_keys: list[str] = []
    if require_provenance:
        if raw_stock_nom_mm is not None:
            req_prov_keys.append("raw_stock_nom_mm")
        if stock_thickness_mm is not None:
            req_prov_keys.append("stock_thickness_mm")
        if raw_stock_mm is not None:
            req_prov_keys.append("raw_stock_mm")
        if finished_max_mm is not None:
            req_prov_keys.append("finished_max_mm")
        if part_envelope_mm is not None:
            req_prov_keys.append("part_envelope_mm")
        if cad_bbox_mm is not None:
            req_prov_keys.append("cad_bbox_mm")
        if cad_facts_file is not None:
            req_prov_keys.append("cad_overall_dim_mm")

    st_final, assumed, open_lims = tc.apply_provenance_gate(
        _worst_status(statuses), prov, prefix="stock_allowance",
        open_limitations=upstream_lims, require_provenance=require_provenance,
        required_keys=req_prov_keys if require_provenance else None,
    )
    if assumed:
        reasons.extend(tc.assumption_limitations(assumed))

    out_sa: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": "stock_allowance",
        "status": st_final,
        "raw_stock_nom_mm": float(raw_nom),
        "raw_stock_min_mm": float(raw_min),
        "finished_max_mm": float(fin_max),
        "machined_sides": machined_sides,
        "required_raw_min_mm": float(req_raw),
        "allowance_margin_mm": float(margin),
        "reasons": tc.dedupe_strings(reasons),
        "open_limitations": open_lims,
    }
    if cad_dims is not None:
        out_sa["cad_overall_dims_mm"] = [float(d) for d in cad_dims]
        out_sa["cad_governing_dim_mm"] = float(cad_gov_dim) if cad_gov_dim is not None else None
        out_sa["stock_axis"] = stock_axis
    if resolved_sha is not None:
        out_sa["cad_sha256"] = resolved_sha
    if prov:
        out_sa["provenance"] = prov
    if assumed:
        out_sa["assumed_parameters"] = assumed
    return out_sa


def evaluate_batch(
    spec: dict[str, Any],
    *,
    base_dir: Path | None = None,
    input_sha256: str | None = None,
    require_provenance: bool = False,
) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("Batch input must be a JSON object")
    _validate_allowed_keys(spec, {"checks", "revision", "cad_sha256", "provenance"}, "dfm_inspection")
    top_prov = tc.validate_provenance_map(spec.get("provenance"), "dfm_inspection.provenance")
    for tpk, tpv in top_prov.items():
        if tpv == "measured_cad":
            raise ValueError(
                f"dfm_inspection.provenance[{tpk!r}]='measured_cad' is forbidden on batch-level manual provenance; "
                "use a verified 'cad_facts_file' inside stock_allowance or declare an honest source."
            )
    top_cad_sha = tc.normalize_sha256(spec.get("cad_sha256"), "dfm_inspection.cad_sha256")
    revision = spec.get("revision")
    if revision is not None and (not isinstance(revision, str) or not revision.strip()):
        raise ValueError("dfm_inspection.revision must be a non-empty string or null")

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
    open_lims: list[str] = []
    assumed_all: list[str] = []
    checked_items: list[str] = []
    resolved_cad_sha = top_cad_sha

    for idx, item in enumerate(checks):
        if not isinstance(item, dict):
            raise ValueError(f"checks[{idx}] must be an object")
        kind = item.get("type")
        if kind not in dispatch:
            raise ValueError(f"checks[{idx}].type must be one of {sorted(dispatch)}")
        fn = dispatch[kind]
        allowed_params = (set(inspect.signature(fn).parameters.keys()) - {"base_dir", "require_provenance"}) | {"type", "id"}
        _validate_allowed_keys(item, allowed_params, f"checks[{idx}] ({kind})")
        params = {k: v for k, v in item.items() if k not in ("type", "id")}
        if kind == "stock_allowance":
            if base_dir is not None:
                params["base_dir"] = base_dir
            if require_provenance:
                params["require_provenance"] = True
        res = fn(**params)
        if require_provenance and kind != "stock_allowance" and not item.get("provenance") and not top_prov:
            res_st, _, res_lims = tc.apply_provenance_gate(
                res["status"], None, prefix=str(item.get("id") or kind),
                open_limitations=res.get("open_limitations", []), require_provenance=True,
            )
            res["status"] = res_st
            res["open_limitations"] = res_lims
        if "id" in item:
            res["id"] = item["id"]
        # P1-01: checked_items MUST reflect executed dispatch type, never untrusted user item IDs!
        checked_items.append(kind)
        open_lims.extend(res.get("open_limitations", []))
        assumed_all.extend(res.get("assumed_parameters", []))
        item_sha = res.get("cad_sha256")
        if item_sha is not None:
            if resolved_cad_sha is not None and resolved_cad_sha != item_sha:
                raise ValueError(
                    f"Conflicting cad_sha256 in dfm_inspection batch: checks[{idx}] has {item_sha} "
                    f"vs batch/prior {resolved_cad_sha} (mixed CAD revisions prohibited)."
                )
            resolved_cad_sha = item_sha
        results.append(res)

    overall = _worst_status([r["status"] for r in results])
    overall, top_assumed, open_lims = tc.apply_provenance_gate(
        overall, top_prov, prefix="dfm_inspection", open_limitations=open_lims,
    )
    assumed_all = tc.dedupe_strings(assumed_all + top_assumed)
    in_sha = input_sha256 or tc.hash_canonical_json(spec)
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": overall,
        "count": len(results),
        "results": results,
        "open_limitations": open_lims,
    }
    if assumed_all:
        out["assumed_parameters"] = assumed_all
    return tc.attach_triad_envelope(
        out,
        check_type="dfm_inspection",
        input_sha256=in_sha,
        cad_sha256=resolved_cad_sha,
        revision=revision.strip() if isinstance(revision, str) else None,
        modes_checked=[],
        checked_items=checked_items,
        skipped_checks=[],
        open_limitations=open_lims,
    )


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
    p.add_argument("--base-dir", default=None, help="Base directory for resolving relative cad_facts_file paths")
    p.add_argument("--provenance-json", action="append", default=None, help="Optional inline JSON or file mapping parameter -> provenance enum")
    p.add_argument("--require-provenance", action="store_true", help="Fail closed (INCONCLUSIVE) if physical provenance is omitted")
    p.add_argument("--print-schema", action="store_true", help="Print the Draft 2020-12 JSON Schema and exit 0")
    p.add_argument("--json", action="store_true", dest="as_json", default=False, help="Emit strict JSON output")
    sub = p.add_subparsers(dest="cmd")

    def add_json(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", dest="as_json", default=argparse.SUPPRESS)
        sp.add_argument("--provenance-json", action="append", default=argparse.SUPPRESS)
        sp.add_argument("--require-provenance", action="store_true", default=argparse.SUPPRESS)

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

    sa = sub.add_parser("stock-allowance", help="Raw stock minus-tolerance & warp vs finished max and/or 3D CAD envelope")
    sa.add_argument("--raw-stock-nom", default=None)
    sa.add_argument("--stock-thickness", default=None)
    sa.add_argument("--raw-stock", nargs="+", default=None, help="Scalar thickness or 3 values: sx sy sz billet (mm)")
    sa.add_argument("--finished-max", default=None)
    sa.add_argument("--cad-bbox", nargs=6, default=None, help="6 values: xmin ymin zmin xmax ymax zmax (mm)")
    sa.add_argument("--part-envelope", nargs=3, default=None, help="3 values: dx dy dz overall part dimensions (mm)")
    sa.add_argument("--cad-facts", default=None, help="Path to cad_dfa_audit --export-cad-facts / --export-mass-props JSON")
    sa.add_argument("--part", default=None, help="Part name inside --cad-facts JSON")
    sa.add_argument("--cad-sha256", default=None, help="Expected 64-hex CAD STEP SHA-256")
    sa.add_argument("--stock-axis", default="min", choices=("min", "max", "x", "y", "z"))
    sa.add_argument("--stock-minus-tol", default="0")
    sa.add_argument("--warp-allowance", default="0")
    sa.add_argument("--machined-sides", type=int, default=2)
    sa.add_argument("--min-skim-per-side", default="0.5")
    add_json(sa)
    return p


def _emit_error(as_json: bool, error_code: str, msg: str, status: str = "USAGE_ERROR") -> int:
    if as_json:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "check": CHECK_NAME,
            "status": status,
            "error_code": error_code,
            "error": msg,
        }
        tc.attach_triad_envelope(
            payload,
            check_type="dfm_inspection",
            input_sha256=tc.hash_canonical_json({"error_code": error_code, "error": msg}),
            open_limitations=[msg],
        )
        print(json.dumps(payload, indent=2, allow_nan=False))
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
        cli_prov = tc.parse_provenance_cli(getattr(ns, "provenance_json", None))
        req_prov = bool(getattr(ns, "require_provenance", False))
        if ns.input is not None:
            if cli_prov is not None:
                return _emit_error(as_json, "INVALID_ARGS", "Cannot combine --input with --provenance-json; place provenance inside the batch JSON")
            if ns.input == "-":
                text = sys.stdin.read()
                base_dir = Path(ns.base_dir) if ns.base_dir else Path.cwd()
            else:
                in_path = Path(ns.input)
                text = in_path.read_text(encoding="utf-8")
                base_dir = Path(ns.base_dir) if ns.base_dir else in_path.resolve().parent
            raw = _loads_exact(text)
            payload = evaluate_batch(raw, base_dir=base_dir, input_sha256=tc.hash_text(text), require_provenance=req_prov)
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
                provenance=cli_prov,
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
                provenance=cli_prov,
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
                provenance=cli_prov,
            )
        elif ns.cmd == "stock-allowance":
            cad_bbox_vals = [_parse_cli_decimal(x, "--cad-bbox") for x in ns.cad_bbox] if ns.cad_bbox else None
            part_env_vals = [_parse_cli_decimal(x, "--part-envelope") for x in ns.part_envelope] if ns.part_envelope else None
            raw_stock_val: Any = None
            if ns.raw_stock is not None:
                if len(ns.raw_stock) == 1:
                    raw_stock_val = _parse_cli_decimal(ns.raw_stock[0], "--raw-stock")
                elif len(ns.raw_stock) == 3:
                    raw_stock_val = [_parse_cli_decimal(x, "--raw-stock") for x in ns.raw_stock]
                else:
                    raise ValueError("--raw-stock expects 1 scalar value or 3 billet dimensions (sx sy sz)")
            payload = check_stock_allowance(
                raw_stock_nom_mm=_parse_cli_decimal(ns.raw_stock_nom, "--raw-stock-nom"),
                stock_thickness_mm=_parse_cli_decimal(ns.stock_thickness, "--stock-thickness"),
                raw_stock_mm=raw_stock_val,
                finished_max_mm=_parse_cli_decimal(ns.finished_max, "--finished-max"),
                cad_bbox_mm=cad_bbox_vals,
                part_envelope_mm=part_env_vals,
                cad_facts_file=ns.cad_facts,
                part_name=ns.part,
                cad_sha256=ns.cad_sha256,
                stock_axis=ns.stock_axis,
                stock_minus_tol_mm=_parse_cli_decimal(ns.stock_minus_tol, "--stock-minus-tol"),
                warp_allowance_mm=_parse_cli_decimal(ns.warp_allowance, "--warp-allowance"),
                machined_sides=ns.machined_sides,
                min_skim_per_side_mm=_parse_cli_decimal(ns.min_skim_per_side, "--min-skim-per-side"),
                provenance=cli_prov,
                base_dir=Path(ns.base_dir) if ns.base_dir else Path.cwd(),
                require_provenance=req_prov,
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
    except (ValueError, InvalidOperation, KeyError, TypeError, OverflowError) as exc:
        return _emit_error(as_json, "SCHEMA_ERROR", str(exc))

    if "triad_envelope" not in payload:
        if req_prov and not payload.get("provenance"):
            st_p, _, lims_p = tc.apply_provenance_gate(
                payload["status"], None, prefix=str(payload.get("check", CHECK_NAME)),
                open_limitations=list(payload.get("open_limitations", [])), require_provenance=True,
            )
            payload["status"] = st_p
            payload["open_limitations"] = lims_p
        tc.attach_triad_envelope(
            payload,
            check_type="dfm_inspection",
            input_sha256=tc.hash_canonical_json({"cmd": ns.cmd, "args": args_list}),
            cad_sha256=payload.get("cad_sha256"),
            checked_items=[str(payload.get("check", CHECK_NAME))],
            skipped_checks=[],
            open_limitations=list(payload.get("open_limitations", [])),
        )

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

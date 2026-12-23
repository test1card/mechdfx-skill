#!/usr/bin/env python3
"""Deterministic worst-case mechanical tolerance, bearing, blind-tap, O-ring, and bolt-torque gate.

Enforces universal mechanical design invariants with exact rational (Fraction) arithmetic
and isolated high-precision Decimal localcontext() — zero float64 rounding errors at limits:
  1. bearing-wall : worst-case flat bearing land w_eff = t_min - c_in_max - c_out_max > 0
                    and projected bearing stress sigma = F / A_proj for conforming seats
                    (never wetted area; concentrated Hertzian ball/edge contacts require
                    separate contact analysis).
  2. blind-tap    : remaining wall after worst-case drill depth + positive drill point cone
                    (included angle in (0, 180) deg), thread runout / bottom clearance,
                    minimum thread engagement, and sealed/vacuum blind-hole venting.
  3. oring-groove : worst-case min/max squeeze (%) and max groove fill (%) across cord
                    diameter, groove depth/width, extrusion gap, and bottom corner radii.
  4. bolt-torque  : T = K * F * d preload scatter under [K_min, K_max], bolt proof load
                    utilization, minimum clamp preload, and calibrated tool range (20-100%
                    conservative default floor, configurable). Fails closed (INCONCLUSIVE)
                    if proof/clamp limits are omitted unless tool_range_only=True is set.

Fail-closed exit codes:
  0 : PASS
  1 : INCONCLUSIVE (missing required engineering limits or unverified scope)
  2 : FAIL / REJECT / invalid arguments
  3 : WARN / MARGINAL

Stdlib only (Python 3.10+). Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
import json
import math
import numbers
import sys
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import Path
from typing import Any

# 50-digit rigorous lower/upper bounds for pi (strictly PI_LO < pi < PI_HI)
PI_LO = Fraction(Decimal("3.14159265358979323846264338327950288419716939937510"))
PI_HI = Fraction(Decimal("3.14159265358979323846264338327950288419716939937511"))
PI_DEC = Decimal("3.14159265358979323846264338327950288419716939937510")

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


def _frac_to_dec(val: Fraction) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 60
        return Decimal(val.numerator) / Decimal(val.denominator)


def _dec_to_float(val: Decimal | Fraction) -> float:
    fv = float(val)
    if not math.isfinite(fv):
        raise ValueError("Computed non-finite result")
    return fv


def _tan_half_angle_bounds(included_angle_deg: Fraction) -> tuple[Fraction, Fraction]:
    """Rigorous positive bounds (lo, hi) for tan(included_angle_deg / 2), included angle in (0, 180)."""
    if included_angle_deg <= 0 or included_angle_deg >= 180:
        raise ValueError(
            f"point_angle_deg (included drill angle) must be strictly in (0, 180) deg, "
            f"got {float(included_angle_deg)}"
        )
    half_deg = included_angle_deg / 2
    with localcontext() as ctx:
        ctx.prec = 60
        rad = (Decimal(half_deg.numerator) / Decimal(half_deg.denominator)) * PI_DEC / Decimal(180)
        x2 = rad * rad
        sin_s = rad
        term = rad
        for k in range(1, 45):
            term = -term * x2 / Decimal((2 * k) * (2 * k + 1))
            sin_s += term
        cos_s = Decimal(1)
        term = Decimal(1)
        for k in range(1, 45):
            term = -term * x2 / Decimal((2 * k - 1) * (2 * k))
            cos_s += term
        if cos_s <= 0 or sin_s <= 0:
            raise ValueError("Invalid drill point angle geometry")
        t_val = sin_s / cos_s
        eps = Decimal("1e-45") * (abs(t_val) + Decimal(1))
        lo = Fraction(t_val - eps)
        hi = Fraction(t_val + eps)
        if lo <= 0:
            raise ValueError("Invalid drill point angle geometry")
        return lo, hi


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


def _worst_status(statuses: list[str]) -> str:
    if not statuses:
        return "INCONCLUSIVE"
    return max(statuses, key=lambda s: SEVERITY_ORDER[s])


def check_bearing_wall(
    *,
    t_min_mm: Any = None,
    nominal_wall_mm: Any = None,
    wall_tol_minus_mm: Any = 0,
    d_inner_mm: Any = None,
    d_outer_mm: Any = None,
    chamfer_in_max_mm: Any = 0,
    chamfer_out_max_mm: Any = 0,
    min_required_wall_mm: Any = 0,
    force_n: Any = None,
    bearing_mode: str = "annular",
    d_proj_mm: Any = None,
    d_seat_outer_mm: Any = None,
    d_seat_inner_mm: Any = 0,
    width_mm: Any = None,
    length_mm: Any = None,
    allowable_bearing_mpa: Any = None,
) -> dict[str, Any]:
    """Verify worst-case bearing land after chamfers and projected bearing stress F / A_proj."""
    c_in = _to_fraction(chamfer_in_max_mm, "chamfer_in_max_mm")
    c_out = _to_fraction(chamfer_out_max_mm, "chamfer_out_max_mm")
    min_req = _to_fraction(min_required_wall_mm, "min_required_wall_mm")
    w_tol_minus = _to_fraction(wall_tol_minus_mm, "wall_tol_minus_mm")
    if c_in < 0 or c_out < 0 or min_req < 0 or w_tol_minus < 0:
        raise ValueError("Chamfers, wall_tol_minus_mm, and min_required_wall_mm must be >= 0")

    sources = sum(
        1 for present in (
            t_min_mm is not None,
            nominal_wall_mm is not None,
            (d_inner_mm is not None and d_outer_mm is not None),
        ) if present
    )
    if sources == 0:
        raise ValueError("Provide t_min_mm, nominal_wall_mm, or both d_inner_mm and d_outer_mm")
    if w_tol_minus != 0 and nominal_wall_mm is None:
        raise ValueError("wall_tol_minus_mm applies only with nominal_wall_mm")
    if allowable_bearing_mpa is not None and force_n is None:
        raise ValueError("allowable_bearing_mpa requires force_n")

    t_min_candidates: list[Fraction] = []
    if t_min_mm is not None:
        t_val = _to_fraction(t_min_mm, "t_min_mm")
        if t_val <= 0:
            raise ValueError("t_min_mm must be > 0")
        t_min_candidates.append(t_val)
    if nominal_wall_mm is not None:
        t_nom = _to_fraction(nominal_wall_mm, "nominal_wall_mm")
        if t_nom <= 0:
            raise ValueError("nominal_wall_mm must be > 0")
        t_val = t_nom - w_tol_minus
        if t_val <= 0:
            raise ValueError("nominal_wall_mm - wall_tol_minus_mm must be > 0")
        t_min_candidates.append(t_val)
    d_in_f = _to_fraction(d_inner_mm, "d_inner_mm") if d_inner_mm is not None else None
    d_out_f = _to_fraction(d_outer_mm, "d_outer_mm") if d_outer_mm is not None else None
    if d_in_f is not None and d_in_f < 0:
        raise ValueError("d_inner_mm must be >= 0")
    if d_out_f is not None and d_out_f <= 0:
        raise ValueError("d_outer_mm must be > 0")
    if d_in_f is not None and d_out_f is not None:
        if d_out_f <= d_in_f:
            raise ValueError("d_outer_mm must exceed d_inner_mm")
        t_min_candidates.append((d_out_f - d_in_f) / 2)

    if len(set(t_min_candidates)) > 1:
        raise ValueError("Conflicting wall thickness specifications provided")
    t_min = t_min_candidates[0]

    w_eff = t_min - c_in - c_out
    reasons: list[str] = []
    notes: list[str] = []
    status = "PASS"

    if min_req == 0:
        if w_eff <= 0:
            status = "FAIL"
            reasons.append(
                f"Worst-case bearing land consumed by chamfers: "
                f"w_eff = {float(w_eff):.6g} mm <= 0 (t_min={float(t_min):.6g}, "
                f"c_in={float(c_in):.6g}, c_out={float(c_out):.6g})."
            )
    else:
        if w_eff < min_req:
            status = "FAIL"
            reasons.append(
                f"Worst-case bearing land {float(w_eff):.6g} mm < min_required_wall_mm "
                f"{float(min_req):.6g} mm."
            )

    result: dict[str, Any] = {
        "check": "bearing_wall",
        "status": status,
        "t_min_mm": _dec_to_float(t_min),
        "chamfer_in_max_mm": _dec_to_float(c_in),
        "chamfer_out_max_mm": _dec_to_float(c_out),
        "effective_bearing_land_mm": _dec_to_float(w_eff),
        "min_required_wall_mm": _dec_to_float(min_req),
        "reasons": reasons,
        "notes": notes,
    }

    if force_n is not None:
        f_val = _to_fraction(force_n, "force_n")
        if f_val < 0:
            raise ValueError("force_n must be >= 0")

        # Keep exact Fraction interval [a_lo, a_hi] (identical for rational modes!)
        if bearing_mode == "annular":
            if d_in_f is None and d_out_f is None:
                raise ValueError("annular mode requires d_inner_mm (and optionally d_outer_mm)")
            if d_in_f is not None:
                d_in_eff = d_in_f + 2 * c_in
                d_out_eff = d_in_eff + 2 * w_eff
            else:
                assert d_out_f is not None
                d_out_eff = d_out_f - 2 * c_out
                d_in_eff = d_out_eff - 2 * w_eff
            if w_eff > 0 and d_in_eff >= 0 and d_out_eff > d_in_eff:
                q = (d_out_eff * d_out_eff - d_in_eff * d_in_eff) / 4
                a_lo, a_hi = PI_LO * q, PI_HI * q
            else:
                a_lo = a_hi = Fraction(0)
        elif bearing_mode == "projected_cylinder":
            if d_proj_mm is None or length_mm is None:
                raise ValueError("projected_cylinder mode requires d_proj_mm and length_mm")
            dp = _to_fraction(d_proj_mm, "d_proj_mm")
            ln = _to_fraction(length_mm, "length_mm")
            if dp <= 0 or ln <= 0:
                raise ValueError("d_proj_mm and length_mm must be > 0")
            a_lo = a_hi = dp * ln
        elif bearing_mode == "projected_sphere":
            if d_seat_outer_mm is None:
                raise ValueError("projected_sphere mode requires d_seat_outer_mm")
            dso = _to_fraction(d_seat_outer_mm, "d_seat_outer_mm")
            dsi = _to_fraction(d_seat_inner_mm, "d_seat_inner_mm")
            if dso <= 0 or dsi < 0 or dso <= dsi:
                raise ValueError("projected_sphere requires d_seat_outer_mm > d_seat_inner_mm >= 0")
            q = (dso * dso - dsi * dsi) / 4
            a_lo, a_hi = PI_LO * q, PI_HI * q
            notes.append(
                "projected_sphere computes nominal average bearing stress for a conforming spherical "
                "seat; non-conforming ball-on-edge contact requires separate Hertzian/FEA contact analysis."
            )
        elif bearing_mode == "projected_rect":
            if length_mm is None:
                raise ValueError("projected_rect mode requires length_mm")
            ln = _to_fraction(length_mm, "length_mm")
            if ln <= 0:
                raise ValueError("length_mm must be > 0")
            wd = _to_fraction(width_mm, "width_mm") if width_mm is not None else w_eff
            a_lo = a_hi = (wd * ln) if wd > 0 else Fraction(0)
        else:
            raise ValueError(
                f"Unknown bearing_mode {bearing_mode!r}; choose annular, "
                "projected_cylinder, projected_sphere, or projected_rect"
            )

        result["bearing_mode"] = bearing_mode
        result["force_n"] = _dec_to_float(f_val)
        result["projected_area_mm2"] = _dec_to_float(a_lo)

        if a_hi <= 0:
            result["bearing_stress_mpa"] = None
            if f_val > 0:
                status = "FAIL"
                reasons.append("Projected bearing area is <= 0 under nonzero load.")
        else:
            sigma_hi = f_val / a_lo  # conservative upper bound on stress
            sigma_lo = f_val / a_hi
            result["bearing_stress_mpa"] = _dec_to_float(sigma_hi)
            if allowable_bearing_mpa is not None:
                allow = _to_fraction(allowable_bearing_mpa, "allowable_bearing_mpa")
                if allow <= 0:
                    raise ValueError("allowable_bearing_mpa must be > 0")
                result["allowable_bearing_mpa"] = _dec_to_float(allow)
                result["bearing_safety_factor"] = _dec_to_float(allow / sigma_hi) if sigma_hi > 0 else None
                # Exact rational cross-multiplication: F <= allow * A_proj
                if f_val > allow * a_hi:
                    status = "FAIL"
                    reasons.append(
                        f"Projected bearing stress {float(sigma_lo):.4g} MPa exceeds "
                        f"allowable {float(allow):.4g} MPa."
                    )
                elif f_val > allow * a_lo:
                    status = _worst_status([status, "INCONCLUSIVE"])
                    reasons.append("Bearing stress sits within transcendental pi bracket; add explicit margin.")

    result["status"] = status
    return result


def check_blind_tap(
    *,
    part_thickness_min_mm: Any,
    drill_depth_max_mm: Any,
    nominal_dia_mm: Any,
    tap_drill_dia_mm: Any = None,
    include_drill_point: bool = True,
    point_angle_deg: Any = 118,
    min_remaining_wall_mm: Any = None,
    thread_engagement_min_mm: Any = None,
    min_engagement_factor: Any = 1,
    pitch_mm: Any = None,
    thread_runout_mm: Any = None,
    min_runout_pitches: Any = 3,
    sealed_or_vacuum: bool = False,
    vented: bool = False,
    wall_only: bool = False,
) -> dict[str, Any]:
    """Check blind tapped hole remaining wall (positive drill cone), thread runout, engagement, and venting."""
    inc_pt = _require_bool(include_drill_point, "include_drill_point")
    sealed = _require_bool(sealed_or_vacuum, "sealed_or_vacuum")
    is_vented = _require_bool(vented, "vented")
    w_only = _require_bool(wall_only, "wall_only")

    thick = _to_fraction(part_thickness_min_mm, "part_thickness_min_mm")
    depth = _to_fraction(drill_depth_max_mm, "drill_depth_max_mm")
    dia = _to_fraction(nominal_dia_mm, "nominal_dia_mm")
    if thick <= 0 or depth <= 0 or dia <= 0:
        raise ValueError("part_thickness_min_mm, drill_depth_max_mm, nominal_dia_mm must be > 0")

    cone_lo = cone_hi = Fraction(0)
    drill_point_basis = "omitted"
    if inc_pt:
        ang = _to_fraction(point_angle_deg, "point_angle_deg")
        tan_lo, tan_hi = _tan_half_angle_bounds(ang)
        if tap_drill_dia_mm is not None:
            td = _to_fraction(tap_drill_dia_mm, "tap_drill_dia_mm")
            if td <= 0 or td >= dia:
                raise ValueError("tap_drill_dia_mm must satisfy 0 < tap_drill_dia_mm < nominal_dia_mm")
            drill_point_basis = "tap_drill_dia"
        else:
            td = dia
            drill_point_basis = "conservative_nominal_dia"
        # Larger cone (using tan_lo) is conservative upper bound on effective drill depth
        cone_lo = td / (2 * tan_hi)
        cone_hi = td / (2 * tan_lo)
        if cone_lo <= 0:
            raise ValueError("Computed non-positive drill point cone height")

    eff_depth_hi = depth + cone_hi
    eff_depth_lo = depth + cone_lo
    rem_wall_lo = thick - eff_depth_hi
    rem_wall_hi = thick - eff_depth_lo

    if min_remaining_wall_mm is not None:
        min_wall = _to_fraction(min_remaining_wall_mm, "min_remaining_wall_mm")
        if min_wall < 0:
            raise ValueError("min_remaining_wall_mm must be >= 0")
    else:
        min_wall = max(Fraction(3, 2), dia / 2)

    status = "PASS"
    reasons: list[str] = []

    if rem_wall_hi <= 0:
        status = "FAIL"
        reasons.append(
            f"Blind hole breaks through wall: remaining_wall = {float(rem_wall_lo):.6g} mm <= 0."
        )
    elif rem_wall_lo <= 0:
        status = _worst_status([status, "INCONCLUSIVE"])
        reasons.append("Remaining wall straddles zero within drill-cone precision bracket.")
    elif rem_wall_hi < min_wall:
        status = "FAIL"
        reasons.append(
            f"Remaining wall {float(rem_wall_lo):.6g} mm < minimum {float(min_wall):.6g} mm."
        )
    elif rem_wall_lo < min_wall:
        status = _worst_status([status, "INCONCLUSIVE"])
        reasons.append("Remaining wall straddles min_remaining_wall_mm within trig precision bracket.")

    # Always validate explicit runout/pitch inputs even if thread_engagement_min_mm is omitted!
    if thread_runout_mm is not None:
        runout = _to_fraction(thread_runout_mm, "thread_runout_mm")
        if runout <= 0:
            raise ValueError("thread_runout_mm must be > 0 (blind taps require chamfer/chip runout)")
        runout_basis = "explicit_thread_runout_mm"
    elif pitch_mm is not None:
        pitch = _to_fraction(pitch_mm, "pitch_mm")
        n_pitches = _to_fraction(min_runout_pitches, "min_runout_pitches")
        if pitch <= 0 or n_pitches <= 0:
            raise ValueError("pitch_mm and min_runout_pitches must be > 0")
        runout = pitch * n_pitches
        runout_basis = f"{float(n_pitches):g}_pitches"
    else:
        runout = max(Fraction(3, 2), dia / 2)
        runout_basis = "conservative_default_runout"

    usable_thread_depth = depth - runout
    if usable_thread_depth <= 0:
        status = "FAIL"
        reasons.append(
            f"Thread runout {float(runout):.6g} mm leaves no usable full-thread depth inside "
            f"drill_depth_max_mm {float(depth):.6g} mm."
        )

    engagement_out = None
    if thread_engagement_min_mm is not None:
        eng = _to_fraction(thread_engagement_min_mm, "thread_engagement_min_mm")
        fac = _to_fraction(min_engagement_factor, "min_engagement_factor")
        if eng <= 0 or fac <= 0:
            raise ValueError("thread_engagement_min_mm and min_engagement_factor must be > 0")
        req_eng = fac * dia
        engagement_out = {
            "thread_engagement_min_mm": _dec_to_float(eng),
            "required_engagement_mm": _dec_to_float(req_eng),
            "thread_runout_mm": _dec_to_float(runout),
            "runout_basis": runout_basis,
            "max_usable_full_thread_mm": _dec_to_float(usable_thread_depth),
        }
        if eng > usable_thread_depth:
            status = "FAIL"
            reasons.append(
                f"Thread engagement {float(eng):.6g} mm exceeds usable full-thread depth "
                f"{float(usable_thread_depth):.6g} mm (drill_depth {float(depth):.6g} - "
                f"runout {float(runout):.6g} mm)."
            )
        if eng < req_eng:
            status = "FAIL"
            reasons.append(
                f"Thread engagement {float(eng):.6g} mm < {float(fac):.4g}*D "
                f"({float(req_eng):.6g} mm)."
            )
    elif not w_only:
        status = _worst_status([status, "INCONCLUSIVE"])
        reasons.append(
            "thread_engagement_min_mm omitted; provide engagement depth or set wall_only=true."
        )

    if sealed and not is_vented:
        status = "FAIL"
        reasons.append("Blind tapped hole in sealed/vacuum cavity lacks a venting path.")

    return {
        "check": "blind_tap",
        "status": status,
        "part_thickness_min_mm": _dec_to_float(thick),
        "drill_depth_max_mm": _dec_to_float(depth),
        "drill_point_cone_mm": _dec_to_float(cone_hi),
        "drill_point_basis": drill_point_basis,
        "effective_drill_depth_mm": _dec_to_float(eff_depth_hi),
        "remaining_wall_mm": _dec_to_float(rem_wall_lo),
        "min_remaining_wall_mm": _dec_to_float(min_wall),
        "sealed_or_vacuum": sealed,
        "vented": is_vented,
        "engagement": engagement_out,
        "reasons": reasons,
    }


def check_oring_groove(
    *,
    cs_nom_mm: Any,
    cs_tol_mm: Any,
    groove_depth_min_mm: Any,
    groove_depth_max_mm: Any,
    groove_width_min_mm: Any,
    groove_width_max_mm: Any,
    extrusion_gap_max_mm: Any = 0,
    groove_corner_radius_max_mm: Any = 0,
    corner_count: int = 2,
    min_compression_pct: Any = 15,
    max_compression_pct: Any = 30,
    max_fill_pct: Any = 85,
) -> dict[str, Any]:
    """Worst-case static O-ring squeeze (%) and groove fill (%) across all tolerance corners."""
    cs_nom = _to_fraction(cs_nom_mm, "cs_nom_mm")
    cs_tol = _to_fraction(cs_tol_mm, "cs_tol_mm")
    d_min = _to_fraction(groove_depth_min_mm, "groove_depth_min_mm")
    d_max = _to_fraction(groove_depth_max_mm, "groove_depth_max_mm")
    w_min = _to_fraction(groove_width_min_mm, "groove_width_min_mm")
    w_max = _to_fraction(groove_width_max_mm, "groove_width_max_mm")
    gap = _to_fraction(extrusion_gap_max_mm, "extrusion_gap_max_mm")
    r_c = _to_fraction(groove_corner_radius_max_mm, "groove_corner_radius_max_mm")
    sq_lo = _to_fraction(min_compression_pct, "min_compression_pct")
    sq_hi = _to_fraction(max_compression_pct, "max_compression_pct")
    fill_hi = _to_fraction(max_fill_pct, "max_fill_pct")

    if cs_nom <= 0 or cs_tol < 0 or cs_tol >= cs_nom:
        raise ValueError("Require cs_nom_mm > cs_tol_mm >= 0")
    if d_min <= 0 or d_max < d_min or w_min <= 0 or w_max < w_min:
        raise ValueError("Groove dimensions must be positive with max >= min")
    if gap < 0 or r_c < 0 or _is_bool_like(corner_count) or corner_count not in (0, 2, 4):
        raise ValueError("gap >= 0, corner radius >= 0, corner_count in {0, 2, 4}")
    if r_c > 0:
        if 2 * r_c > w_min:
            raise ValueError("2 * groove_corner_radius_max_mm exceeds groove_width_min_mm")
        depth_mult = 2 if corner_count == 4 else 1
        if depth_mult * r_c > d_min:
            raise ValueError(f"{depth_mult} * groove_corner_radius_max_mm exceeds groove_depth_min_mm")
    if not (0 < sq_lo < sq_hi < 100) or not (0 < fill_hi <= 100):
        raise ValueError("Compression and fill percentage bounds must lie in (0, 100)")

    cs_min = cs_nom - cs_tol
    cs_max = cs_nom + cs_tol
    # extrusion_gap_max_mm is radial/axial mating clearance added to max groove depth in worst-case loose state
    eff_d_max = d_max + gap

    squeeze_min_pct = (cs_min - eff_d_max) / cs_min * 100
    squeeze_max_pct = (cs_max - d_min) / cs_max * 100

    # Rigorous rational interval bounds for fill_max_pct
    a_ring_max_lo = (PI_LO / 4) * cs_max * cs_max
    a_ring_max_hi = (PI_HI / 4) * cs_max * cs_max
    a_ring_min_lo = (PI_LO / 4) * cs_min * cs_min

    # Corner fillet loss = corner_count * (1 - pi/4) * r^2 (larger when pi is PI_LO)
    loss_hi = corner_count * (1 - PI_LO / 4) * r_c * r_c
    loss_lo = corner_count * (1 - PI_HI / 4) * r_c * r_c
    a_groove_min_lo = d_min * w_min - loss_hi
    a_groove_min_hi = d_min * w_min - loss_lo
    if a_groove_min_lo <= 0:
        raise ValueError("Effective minimum groove area is <= 0")

    fill_max_pct_lo = (a_ring_max_lo / a_groove_min_hi) * 100
    fill_max_pct_hi = (a_ring_max_hi / a_groove_min_lo) * 100
    # Min fill uses worst-case largest effective cavity (d_max + gap) * w_max
    fill_min_pct = (a_ring_min_lo / (eff_d_max * w_max)) * 100

    status = "PASS"
    reasons: list[str] = []

    if squeeze_min_pct < sq_lo:
        status = "FAIL"
        reasons.append(
            f"Worst-case minimum squeeze {float(squeeze_min_pct):.2f}% < "
            f"{float(sq_lo):.2f}% (leak risk)."
        )
    if squeeze_max_pct > sq_hi:
        status = "FAIL"
        reasons.append(
            f"Worst-case maximum squeeze {float(squeeze_max_pct):.2f}% > "
            f"{float(sq_hi):.2f}% (elastomer over-compression)."
        )
    if fill_max_pct_lo > fill_hi:
        status = "FAIL"
        reasons.append(
            f"Worst-case groove fill {float(fill_max_pct_hi):.2f}% > "
            f"{float(fill_hi):.2f}% (overfill / flange jacking risk)."
        )
    elif fill_max_pct_hi > fill_hi:
        status = _worst_status([status, "INCONCLUSIVE"])
        reasons.append("Groove fill straddles max_fill_pct within transcendental pi bracket.")
    if w_min <= cs_max:
        status = "FAIL"
        reasons.append(
            f"Minimum groove width {float(w_min):.4g} mm <= max cord diameter "
            f"{float(cs_max):.4g} mm (no lateral expansion space)."
        )

    return {
        "check": "oring_groove",
        "status": status,
        "cs_min_mm": _dec_to_float(cs_min),
        "cs_max_mm": _dec_to_float(cs_max),
        "squeeze_min_pct": _dec_to_float(squeeze_min_pct),
        "squeeze_max_pct": _dec_to_float(squeeze_max_pct),
        "fill_min_pct": _dec_to_float(fill_min_pct),
        "fill_max_pct": _dec_to_float(fill_max_pct_hi),
        "bounds": {
            "min_compression_pct": _dec_to_float(sq_lo),
            "max_compression_pct": _dec_to_float(sq_hi),
            "max_fill_pct": _dec_to_float(fill_hi),
        },
        "reasons": reasons,
    }


def check_bolt_torque(
    *,
    nominal_dia_mm: Any,
    tool_min_nm: Any,
    tool_max_nm: Any,
    torque_nm: Any = None,
    target_preload_n: Any = None,
    nut_factor_k: Any = Fraction(1, 5),
    k_min: Any = None,
    k_max: Any = None,
    tool_usable_min_pct: Any = 20,
    stress_area_mm2: Any = None,
    proof_strength_mpa: Any = None,
    max_proof_utilization: Any = Fraction(9, 10),
    min_required_preload_n: Any = None,
    tool_range_only: bool = False,
) -> dict[str, Any]:
    """Check bolt torque T=K*F*d, preload scatter, proof load, min clamp, and calibrated tool range.

    Fail-closed: unless tool_range_only=True is explicitly requested, missing [k_min, k_max],
    proof-load parameters, or min_required_preload_n caps the verdict at INCONCLUSIVE (exit 1).
    """
    tr_only = _require_bool(tool_range_only, "tool_range_only")
    dia = _to_fraction(nominal_dia_mm, "nominal_dia_mm")
    t_tool_min = _to_fraction(tool_min_nm, "tool_min_nm")
    t_tool_max = _to_fraction(tool_max_nm, "tool_max_nm")
    k_nom = _to_fraction(nut_factor_k, "nut_factor_k")
    usable_pct = _to_fraction(tool_usable_min_pct, "tool_usable_min_pct")

    if dia <= 0 or k_nom <= 0:
        raise ValueError("nominal_dia_mm and nut_factor_k must be > 0")
    if t_tool_min < 0 or t_tool_max <= 0 or t_tool_min >= t_tool_max:
        raise ValueError("Require 0 <= tool_min_nm < tool_max_nm")
    if not (0 < usable_pct < 100):
        raise ValueError("tool_usable_min_pct must be in (0, 100)")
    if (torque_nm is None) == (target_preload_n is None):
        raise ValueError("Specify exactly one of torque_nm or target_preload_n")

    k_lo = _to_fraction(k_min, "k_min") if k_min is not None else k_nom
    k_hi = _to_fraction(k_max, "k_max") if k_max is not None else k_nom
    if not (0 < k_lo <= k_nom <= k_hi):
        raise ValueError("Require 0 < k_min <= nut_factor_k <= k_max")

    d_m = dia / 1000
    if torque_nm is not None:
        torque = _to_fraction(torque_nm, "torque_nm")
        if torque <= 0:
            raise ValueError("torque_nm must be > 0")
        preload_nom = torque / (k_nom * d_m)
    else:
        preload_nom = _to_fraction(target_preload_n, "target_preload_n")
        if preload_nom <= 0:
            raise ValueError("target_preload_n must be > 0")
        torque = k_nom * preload_nom * d_m

    preload_max = torque / (k_lo * d_m)
    preload_min = torque / (k_hi * d_m)

    calibrated_floor = (usable_pct / 100) * t_tool_max
    eff_tool_min = max(t_tool_min, calibrated_floor)
    tool_pct = (torque / t_tool_max) * 100

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []
    unverified_checks: list[str] = []

    if torque < eff_tool_min:
        statuses.append("FAIL")
        reasons.append(
            f"Torque {float(torque):.6g} N*m is below calibrated tool minimum "
            f"{float(eff_tool_min):.6g} N*m ({float(tool_pct):.2f}% of {float(t_tool_max):.6g} N*m FS; "
            f"require >= {float(usable_pct):.4g}% and >= tool_min)."
        )
    elif torque > t_tool_max:
        statuses.append("FAIL")
        reasons.append(
            f"Torque {float(torque):.6g} N*m exceeds tool maximum {float(t_tool_max):.6g} N*m."
        )

    proof_util_max = None
    if stress_area_mm2 is not None or proof_strength_mpa is not None:
        if stress_area_mm2 is None or proof_strength_mpa is None:
            raise ValueError("Provide both stress_area_mm2 and proof_strength_mpa together")
        area = _to_fraction(stress_area_mm2, "stress_area_mm2")
        proof_s = _to_fraction(proof_strength_mpa, "proof_strength_mpa")
        max_util = _to_fraction(max_proof_utilization, "max_proof_utilization")
        if area <= 0 or proof_s <= 0 or not (0 < max_util <= 1):
            raise ValueError("Invalid proof-load parameters")
        proof_load = area * proof_s
        proof_util_max = preload_max / proof_load
        if preload_max > max_util * proof_load:
            statuses.append("FAIL")
            reasons.append(
                f"Max preload {float(preload_max):.1f} N (at K_min={float(k_lo):.3g}) is "
                f"{float(proof_util_max * 100):.1f}% of proof load {float(proof_load):.1f} N "
                f"(limit {float(max_util * 100):.1f}%)."
            )
    else:
        unverified_checks.append("proof_load_utilization")

    if min_required_preload_n is not None:
        min_req = _to_fraction(min_required_preload_n, "min_required_preload_n")
        if min_req <= 0:
            raise ValueError("min_required_preload_n must be > 0")
        if preload_min < min_req:
            statuses.append("FAIL")
            reasons.append(
                f"Min preload {float(preload_min):.1f} N (at K_max={float(k_hi):.3g}) < "
                f"required {float(min_req):.1f} N."
            )
    else:
        unverified_checks.append("min_required_preload")

    if k_min is None or k_max is None:
        unverified_checks.append("k_scatter_bounds")

    if unverified_checks and not tr_only:
        statuses.append("INCONCLUSIVE")
        reasons.append(
            f"Incomplete bolted-joint verification (missing {', '.join(unverified_checks)}); "
            "provide all joint limits or explicitly request tool_range_only=true."
        )

    return {
        "check": "bolt_torque",
        "verification_scope": "tool_range_only" if tr_only else "full_joint",
        "status": _worst_status(statuses),
        "nominal_dia_mm": _dec_to_float(dia),
        "torque_nm": _dec_to_float(torque),
        "nut_factor_k": _dec_to_float(k_nom),
        "k_range": [_dec_to_float(k_lo), _dec_to_float(k_hi)],
        "preload_nom_n": _dec_to_float(preload_nom),
        "preload_min_n": _dec_to_float(preload_min),
        "preload_max_n": _dec_to_float(preload_max),
        "tool_range_nm": [_dec_to_float(t_tool_min), _dec_to_float(t_tool_max)],
        "effective_calibrated_min_nm": _dec_to_float(eff_tool_min),
        "tool_full_scale_pct": _dec_to_float(tool_pct),
        "proof_utilization_max": _dec_to_float(proof_util_max) if proof_util_max is not None else None,
        "unverified_checks": unverified_checks,
        "reasons": reasons,
    }


def evaluate_batch(spec: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("Batch input must be a JSON object")
    allowed_top = {"checks"}
    extra = set(spec.keys()) - allowed_top
    if extra:
        raise ValueError(f"Unknown top-level key(s) in batch JSON: {sorted(extra)}")
    dispatch = {
        "bearing_wall": check_bearing_wall,
        "blind_tap": check_blind_tap,
        "oring_groove": check_oring_groove,
        "bolt_torque": check_bolt_torque,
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
        params = {k: v for k, v in item.items() if k not in ("type", "id")}
        res = dispatch[kind](**params)
        if "id" in item:
            res["id"] = item["id"]
        results.append(res)
    overall = _worst_status([r["status"] for r in results])
    return {"status": overall, "count": len(results), "results": results}


def _self_test() -> int:
    # 1. Exact rational boundaries: 0.3 - 0.1 - 0.2 == 0 and exact 1/3 * 3 == 1
    r_eat = check_bearing_wall(t_min_mm=Decimal("0.3"), chamfer_in_max_mm=Decimal("0.1"), chamfer_out_max_mm=Decimal("0.2"))
    assert r_eat["status"] == "FAIL" and r_eat["effective_bearing_land_mm"] == 0.0
    r_exact = check_bearing_wall(
        t_min_mm=1, force_n=1, bearing_mode="projected_rect",
        width_mm=Fraction(1, 3), length_mm=1, allowable_bearing_mpa=3,
    )
    assert r_exact["status"] == "PASS"
    # 2. Blind tap with runout and venting
    r_bt_ok = check_blind_tap(
        part_thickness_min_mm=20, drill_depth_max_mm=12, nominal_dia_mm=6,
        tap_drill_dia_mm=5, pitch_mm=1, thread_engagement_min_mm=9,
        min_engagement_factor=Decimal("1.5"), sealed_or_vacuum=True, vented=True,
    )
    assert r_bt_ok["status"] == "PASS"
    # 3. O-ring groove
    r_or = check_oring_groove(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("4.70"), groove_width_max_mm=Decimal("4.95"),
        groove_corner_radius_max_mm=Decimal("0.4"),
    )
    assert r_or["status"] == "PASS"
    # 4. Bolt torque full joint vs missing limits (INCONCLUSIVE)
    r_tq_ok = check_bolt_torque(
        nominal_dia_mm=6, torque_nm=10, nut_factor_k=Decimal("0.20"),
        k_min=Decimal("0.16"), k_max=Decimal("0.24"),
        tool_min_nm=5, tool_max_nm=50, stress_area_mm2=Decimal("20.1"),
        proof_strength_mpa=600, min_required_preload_n=6000,
    )
    assert r_tq_ok["status"] == "PASS"
    r_tq_inc = check_bolt_torque(nominal_dia_mm=6, torque_nm=10, tool_min_nm=5, tool_max_nm=50)
    assert r_tq_inc["status"] == "INCONCLUSIVE"
    print("OK: tolerance_bearing_check self-test passed (bearing-wall, blind-tap, oring-groove, bolt-torque).")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Deterministic mechanical tolerance, bearing, blind-tap, O-ring & torque checker.")
    p.add_argument("--input", type=Path, help="Batch JSON input file (mutually exclusive with subcommands)")
    p.add_argument("--json", action="store_true", dest="as_json", default=False, help="Emit strict JSON output")
    sub = p.add_subparsers(dest="cmd")

    def add_json(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", dest="as_json", default=argparse.SUPPRESS)

    bw = sub.add_parser("bearing-wall", help="Worst-case bearing land and projected stress check")
    bw.add_argument("--t-min", default=None)
    bw.add_argument("--nominal-wall", default=None)
    bw.add_argument("--wall-tol-minus", default="0")
    bw.add_argument("--d-inner", default=None)
    bw.add_argument("--d-outer", default=None)
    bw.add_argument("--c-in", default="0")
    bw.add_argument("--c-out", default="0")
    bw.add_argument("--min-wall", default="0")
    bw.add_argument("--force", default=None)
    bw.add_argument("--mode", default="annular")
    bw.add_argument("--d-proj", default=None)
    bw.add_argument("--d-seat-outer", default=None)
    bw.add_argument("--d-seat-inner", default="0")
    bw.add_argument("--width", default=None)
    bw.add_argument("--length", default=None)
    bw.add_argument("--allowable-mpa", default=None)
    add_json(bw)

    bt = sub.add_parser("blind-tap", help="Blind tapped hole remaining wall, runout & venting check")
    bt.add_argument("--thickness-min", required=True)
    bt.add_argument("--drill-depth-max", required=True)
    bt.add_argument("--nominal-dia", required=True)
    bt.add_argument("--tap-drill-dia", default=None)
    bt.add_argument("--no-drill-point", action="store_true")
    bt.add_argument("--point-angle", default="118")
    bt.add_argument("--min-remaining-wall", default=None)
    bt.add_argument("--engagement-min", default=None)
    bt.add_argument("--min-engagement-factor", default="1")
    bt.add_argument("--pitch", default=None)
    bt.add_argument("--thread-runout", default=None)
    bt.add_argument("--sealed-or-vacuum", action="store_true")
    bt.add_argument("--vented", action="store_true")
    bt.add_argument("--wall-only", action="store_true")
    add_json(bt)

    og = sub.add_parser("oring-groove", help="Worst-case O-ring squeeze and groove fill check")
    og.add_argument("--cs-nom", required=True)
    og.add_argument("--cs-tol", required=True)
    og.add_argument("--depth-min", required=True)
    og.add_argument("--depth-max", required=True)
    og.add_argument("--width-min", required=True)
    og.add_argument("--width-max", required=True)
    og.add_argument("--extrusion-gap", default="0")
    og.add_argument("--corner-radius", default="0")
    og.add_argument("--corner-count", type=int, default=2)
    og.add_argument("--min-squeeze", default="15")
    og.add_argument("--max-squeeze", default="30")
    og.add_argument("--max-fill", default="85")
    add_json(og)

    tq = sub.add_parser("bolt-torque", help="Bolt torque T=K*F*d, proof/clamp limits & 20-100%% tool check")
    tq.add_argument("--dia", required=True)
    tq.add_argument("--torque", default=None)
    tq.add_argument("--preload", default=None)
    tq.add_argument("--k", default="0.20")
    tq.add_argument("--k-min", default=None)
    tq.add_argument("--k-max", default=None)
    tq.add_argument("--tool-min", required=True)
    tq.add_argument("--tool-max", required=True)
    tq.add_argument("--usable-min-pct", default="20")
    tq.add_argument("--stress-area", default=None)
    tq.add_argument("--proof-mpa", default=None)
    tq.add_argument("--max-proof-util", default="0.90")
    tq.add_argument("--min-preload", default=None)
    tq.add_argument("--tool-range-only", action="store_true")
    add_json(tq)
    return p


def _emit(payload: dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(f"STATUS: {payload['status']}")
        if "results" in payload:
            for item in payload["results"]:
                tag = item.get("id") or item["check"]
                print(f"  - [{item['status']}] {tag}")
                for r in item.get("reasons", []):
                    print(f"      * {r}")
        else:
            for k, v in payload.items():
                if k not in ("status", "reasons", "notes"):
                    print(f"  {k}: {v}")
            for r in payload.get("reasons", []):
                print(f"  REASON: {r}")
    return EXIT_CODES[payload["status"]]


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        return _self_test()
    want_json = "--json" in args_list
    parser = _build_parser()
    try:
        ns = parser.parse_args(args_list)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        if want_json:
            print(json.dumps({"status": "FAIL", "error": "Invalid CLI arguments"}, indent=2, allow_nan=False))
        return 2

    as_json = bool(getattr(ns, "as_json", False) or want_json)
    try:
        if ns.input is not None and ns.cmd is not None:
            raise ValueError("Cannot combine --input batch file with a subcommand")
        if ns.input is not None:
            raw = _loads_exact(ns.input.read_text(encoding="utf-8"))
            payload = evaluate_batch(raw)
        elif ns.cmd == "bearing-wall":
            payload = check_bearing_wall(
                t_min_mm=_parse_cli_decimal(ns.t_min, "--t-min"),
                nominal_wall_mm=_parse_cli_decimal(ns.nominal_wall, "--nominal-wall"),
                wall_tol_minus_mm=_parse_cli_decimal(ns.wall_tol_minus, "--wall-tol-minus"),
                d_inner_mm=_parse_cli_decimal(ns.d_inner, "--d-inner"),
                d_outer_mm=_parse_cli_decimal(ns.d_outer, "--d-outer"),
                chamfer_in_max_mm=_parse_cli_decimal(ns.c_in, "--c-in"),
                chamfer_out_max_mm=_parse_cli_decimal(ns.c_out, "--c-out"),
                min_required_wall_mm=_parse_cli_decimal(ns.min_wall, "--min-wall"),
                force_n=_parse_cli_decimal(ns.force, "--force"),
                bearing_mode=ns.mode,
                d_proj_mm=_parse_cli_decimal(ns.d_proj, "--d-proj"),
                d_seat_outer_mm=_parse_cli_decimal(ns.d_seat_outer, "--d-seat-outer"),
                d_seat_inner_mm=_parse_cli_decimal(ns.d_seat_inner, "--d-seat-inner"),
                width_mm=_parse_cli_decimal(ns.width, "--width"),
                length_mm=_parse_cli_decimal(ns.length, "--length"),
                allowable_bearing_mpa=_parse_cli_decimal(ns.allowable_mpa, "--allowable-mpa"),
            )
        elif ns.cmd == "blind-tap":
            payload = check_blind_tap(
                part_thickness_min_mm=_parse_cli_decimal(ns.thickness_min, "--thickness-min"),
                drill_depth_max_mm=_parse_cli_decimal(ns.drill_depth_max, "--drill-depth-max"),
                nominal_dia_mm=_parse_cli_decimal(ns.nominal_dia, "--nominal-dia"),
                tap_drill_dia_mm=_parse_cli_decimal(ns.tap_drill_dia, "--tap-drill-dia"),
                include_drill_point=not ns.no_drill_point,
                point_angle_deg=_parse_cli_decimal(ns.point_angle, "--point-angle"),
                min_remaining_wall_mm=_parse_cli_decimal(ns.min_remaining_wall, "--min-remaining-wall"),
                thread_engagement_min_mm=_parse_cli_decimal(ns.engagement_min, "--engagement-min"),
                min_engagement_factor=_parse_cli_decimal(ns.min_engagement_factor, "--min-engagement-factor"),
                pitch_mm=_parse_cli_decimal(ns.pitch, "--pitch"),
                thread_runout_mm=_parse_cli_decimal(ns.thread_runout, "--thread-runout"),
                sealed_or_vacuum=ns.sealed_or_vacuum,
                vented=ns.vented,
                wall_only=ns.wall_only,
            )
        elif ns.cmd == "oring-groove":
            payload = check_oring_groove(
                cs_nom_mm=_parse_cli_decimal(ns.cs_nom, "--cs-nom"),
                cs_tol_mm=_parse_cli_decimal(ns.cs_tol, "--cs-tol"),
                groove_depth_min_mm=_parse_cli_decimal(ns.depth_min, "--depth-min"),
                groove_depth_max_mm=_parse_cli_decimal(ns.depth_max, "--depth-max"),
                groove_width_min_mm=_parse_cli_decimal(ns.width_min, "--width-min"),
                groove_width_max_mm=_parse_cli_decimal(ns.width_max, "--width-max"),
                extrusion_gap_max_mm=_parse_cli_decimal(ns.extrusion_gap, "--extrusion-gap"),
                groove_corner_radius_max_mm=_parse_cli_decimal(ns.corner_radius, "--corner-radius"),
                corner_count=ns.corner_count,
                min_compression_pct=_parse_cli_decimal(ns.min_squeeze, "--min-squeeze"),
                max_compression_pct=_parse_cli_decimal(ns.max_squeeze, "--max-squeeze"),
                max_fill_pct=_parse_cli_decimal(ns.max_fill, "--max-fill"),
            )
        elif ns.cmd == "bolt-torque":
            payload = check_bolt_torque(
                nominal_dia_mm=_parse_cli_decimal(ns.dia, "--dia"),
                torque_nm=_parse_cli_decimal(ns.torque, "--torque"),
                target_preload_n=_parse_cli_decimal(ns.preload, "--preload"),
                nut_factor_k=_parse_cli_decimal(ns.k, "--k"),
                k_min=_parse_cli_decimal(ns.k_min, "--k-min"),
                k_max=_parse_cli_decimal(ns.k_max, "--k-max"),
                tool_min_nm=_parse_cli_decimal(ns.tool_min, "--tool-min"),
                tool_max_nm=_parse_cli_decimal(ns.tool_max, "--tool-max"),
                tool_usable_min_pct=_parse_cli_decimal(ns.usable_min_pct, "--usable-min-pct"),
                stress_area_mm2=_parse_cli_decimal(ns.stress_area, "--stress-area"),
                proof_strength_mpa=_parse_cli_decimal(ns.proof_mpa, "--proof-mpa"),
                max_proof_utilization=_parse_cli_decimal(ns.max_proof_util, "--max-proof-util"),
                min_required_preload_n=_parse_cli_decimal(ns.min_preload, "--min-preload"),
                tool_range_only=ns.tool_range_only,
            )
        else:
            raise ValueError("Provide --input <batch.json> or one of: bearing-wall, blind-tap, oring-groove, bolt-torque")
    except (OSError, ValueError, InvalidOperation, KeyError, TypeError) as exc:
        if as_json:
            print(json.dumps({"status": "FAIL", "error": str(exc)}, indent=2, allow_nan=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    return _emit(payload, as_json)


if __name__ == "__main__":
    raise SystemExit(main())

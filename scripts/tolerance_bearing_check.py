#!/usr/bin/env python3
"""Deterministic worst-case mechanical tolerance, bearing, blind-tap, O-ring, and bolt-torque gate.

Enforces universal mechanical design invariants with exact rational (Fraction) arithmetic
and isolated high-precision Decimal localcontext() — zero float64 rounding errors at limits:
  1. bearing-wall : worst-case flat bearing land w_eff = t_min - c_in_max - c_out_max > 0
                    (supply d_inner_max / d_outer_min), projected bearing stress F / A_proj
                    for conforming seats, and projected_cylinder lug shear tear-out (e/D and
                    AISC 360-22 Sec. J3.11 R_n = min(1.2*L_c*t*F_u, 2.4*d*t*F_u)).
  2. blind-tap    : remaining wall after worst-case drill depth + positive drill point cone,
                    DIN 2197-1:2015 tap chamfer forms (A-F) + chip_clearance_mm + runout,
                    minimum thread engagement, and sealed/vacuum blind-hole venting.
  3. oring-groove : worst-case min/max squeeze (%) and groove fill (%) across cord tolerances,
                    ID stretch cord thinning, thermal volume change, fluid swell, concave bottom
                    fillets vs top mouth edge breaks, draft, and fail-closed pressure extrusion.
  4. bolt-torque  : lumped-K OR VDI 2230-1:2015 separated-friction (mu_G, mu_K) combined axial +
                    torsional von Mises yield (checking both (mu_G_min, mu_K_min) and
                    (mu_G_max, mu_K_min)), ISO 6789-1 Sec. 5.1.5 tool error (+/-6% <=10 N*m,
                    +/-4% >10 N*m), prevailing/running torque T_prev, embedding preload_loss_n,
                    tightening factor alpha_A, and calibrated tool range (20-100% default floor).

Fail-closed exit codes:
  0  : PASS
  1  : INCONCLUSIVE (missing required engineering limits or unverified pressure extrusion)
  2  : FAIL / REJECT (genuine engineering gate failure)
  3  : WARN / MARGINAL
  64 : USAGE_ERROR (invalid CLI arguments, missing file, invalid JSON, or schema error)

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

SCHEMA_VERSION = "1.0"
CHECK_NAME = "tolerance_bearing"

# 50-digit rigorous lower/upper bounds for pi and sqrt(3)
PI_LO = Fraction(Decimal("3.14159265358979323846264338327950288419716939937510"))
PI_HI = Fraction(Decimal("3.14159265358979323846264338327950288419716939937511"))
PI_DEC = Decimal("3.14159265358979323846264338327950288419716939937510")
SQRT3_LO = Fraction(Decimal("1.73205080756887729352744634150587236694280525381038"))
SQRT3_HI = Fraction(Decimal("1.73205080756887729352744634150587236694280525381039"))

# DIN 2197-1:2015-03 worst-case upper tap chamfer lengths in pitches
DIN_2197_CHAMFER_PITCHES: dict[str, Fraction] = {
    "A": Fraction(8),
    "B": Fraction(11, 2),
    "C": Fraction(3),
    "D": Fraction(5),
    "E": Fraction(2),
    "F": Fraction(3, 2),
}

EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}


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


def _dec_to_float(val: Decimal | Fraction) -> float:
    fv = float(val)
    if not math.isfinite(fv):
        raise ValueError("Computed non-finite result")
    return fv


def _sqrt_bounds(val: Fraction) -> tuple[Fraction, Fraction]:
    """Rigorous rational bracket (lo, hi) satisfying lo <= sqrt(val) <= hi for val > 0."""
    if val <= 0:
        raise ValueError("sqrt argument must be > 0")
    with localcontext() as ctx:
        ctx.prec = 60
        d = Decimal(val.numerator) / Decimal(val.denominator)
        r = d.sqrt()
        eps = Decimal("1e-45") * (r + Decimal(1))
        lo = Fraction(r - eps)
        hi = Fraction(r + eps)
    if lo <= 0:
        lo = Fraction(1, 10**45)
    assert lo * lo <= val <= hi * hi
    return lo, hi


def _cbrt_bounds(val: Fraction) -> tuple[Fraction, Fraction]:
    """Rigorous rational bracket (lo, hi) satisfying lo <= val^(1/3) <= hi for val > 0."""
    if val <= 0:
        raise ValueError("cbrt argument must be > 0")
    with localcontext() as ctx:
        ctx.prec = 60
        d = Decimal(val.numerator) / Decimal(val.denominator)
        x = Decimal(str(float(val) ** (1.0 / 3.0)))
        if x <= 0:
            x = Decimal(1)
        for _ in range(12):
            x = (Decimal(2) * x + d / (x * x)) / Decimal(3)
        eps = Decimal("1e-45") * (x + Decimal(1))
        lo = Fraction(x - eps)
        hi = Fraction(x + eps)
    if lo <= 0:
        lo = Fraction(1, 10**45)
    assert lo * lo * lo <= val <= hi * hi * hi
    return lo, hi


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
    edge_dist_mm: Any = None,
    clear_dist_lc_mm: Any = None,
    f_u_mpa: Any = None,
    tearout_safety_factor: Any = 2,
) -> dict[str, Any]:
    """Verify worst-case bearing land, projected bearing stress, and lug shear tear-out.

    Note: Supply d_inner_mm and d_outer_mm at worst-case tolerance extremes (d_inner_max,
    d_outer_min), which simultaneously minimize both flat land w_eff and annular area A_proj.
    """
    c_in = _to_fraction(chamfer_in_max_mm, "chamfer_in_max_mm")
    c_out = _to_fraction(chamfer_out_max_mm, "chamfer_out_max_mm")
    min_req = _to_fraction(min_required_wall_mm, "min_required_wall_mm")
    w_tol_minus = _to_fraction(wall_tol_minus_mm, "wall_tol_minus_mm")
    tear_sf = _to_fraction(tearout_safety_factor, "tearout_safety_factor")
    if c_in < 0 or c_out < 0 or min_req < 0 or w_tol_minus < 0:
        raise ValueError("Chamfers, wall_tol_minus_mm, and min_required_wall_mm must be >= 0")
    if tear_sf < 1:
        raise ValueError("tearout_safety_factor must be >= 1")

    has_tearout_inputs = any(x is not None for x in (edge_dist_mm, clear_dist_lc_mm, f_u_mpa))
    if has_tearout_inputs and bearing_mode != "projected_cylinder":
        raise ValueError("edge_dist_mm, clear_dist_lc_mm, and f_u_mpa apply only when bearing_mode='projected_cylinder'")
    if f_u_mpa is not None and force_n is None:
        raise ValueError("f_u_mpa requires force_n")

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
    statuses: list[str] = ["PASS"]

    if min_req == 0:
        if w_eff <= 0:
            statuses.append("FAIL")
            reasons.append(
                f"Worst-case bearing land consumed by chamfers: "
                f"w_eff = {float(w_eff):.6g} mm <= 0 (t_min={float(t_min):.6g}, "
                f"c_in={float(c_in):.6g}, c_out={float(c_out):.6g})."
            )
    else:
        if w_eff < min_req:
            statuses.append("FAIL")
            reasons.append(
                f"Worst-case bearing land {float(w_eff):.6g} mm < min_required_wall_mm "
                f"{float(min_req):.6g} mm."
            )

    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": "bearing_wall",
        "status": "PASS",
        "t_min_mm": _dec_to_float(t_min),
        "chamfer_in_max_mm": _dec_to_float(c_in),
        "chamfer_out_max_mm": _dec_to_float(c_out),
        "effective_bearing_land_mm": _dec_to_float(w_eff),
        "min_required_wall_mm": _dec_to_float(min_req),
        "reasons": reasons,
        "notes": notes,
    }

    if force_n is not None or has_tearout_inputs:
        f_val = _to_fraction(force_n, "force_n") if force_n is not None else None
        if f_val is not None and f_val < 0:
            raise ValueError("force_n must be >= 0")

        dp: Fraction | None = None
        ln: Fraction | None = None
        a_lo = a_hi = Fraction(0)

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
        result["projected_area_mm2"] = _dec_to_float(a_lo)

        if f_val is not None:
            result["force_n"] = _dec_to_float(f_val)
            if a_hi <= 0:
                result["bearing_stress_mpa"] = None
                if f_val > 0:
                    statuses.append("FAIL")
                    reasons.append("Projected bearing area is <= 0 under nonzero load.")
            else:
                sigma_hi = f_val / a_lo
                sigma_lo = f_val / a_hi
                result["bearing_stress_mpa"] = _dec_to_float(sigma_hi)
                if allowable_bearing_mpa is not None:
                    allow = _to_fraction(allowable_bearing_mpa, "allowable_bearing_mpa")
                    if allow <= 0:
                        raise ValueError("allowable_bearing_mpa must be > 0")
                    result["allowable_bearing_mpa"] = _dec_to_float(allow)
                    result["bearing_safety_factor"] = _dec_to_float(allow / sigma_hi) if sigma_hi > 0 else None
                    if f_val > allow * a_hi:
                        statuses.append("FAIL")
                        reasons.append(
                            f"Projected bearing stress {float(sigma_lo):.4g} MPa exceeds "
                            f"allowable {float(allow):.4g} MPa."
                        )
                    elif f_val > allow * a_lo:
                        statuses.append("INCONCLUSIVE")
                        reasons.append("Bearing stress sits within transcendental pi bracket; add explicit margin.")

        # Lug / clevis shear tear-out screening (AISC 360-22 Sec. J3.11 & EN 1993-1-8)
        if bearing_mode == "projected_cylinder" and has_tearout_inputs:
            assert dp is not None and ln is not None
            e_f = _to_fraction(edge_dist_mm, "edge_dist_mm") if edge_dist_mm is not None else None
            lc_f = _to_fraction(clear_dist_lc_mm, "clear_dist_lc_mm") if clear_dist_lc_mm is not None else None
            fu_f = _to_fraction(f_u_mpa, "f_u_mpa") if f_u_mpa is not None else None
            if e_f is not None and e_f <= 0:
                raise ValueError("edge_dist_mm must be > 0")
            if lc_f is not None and lc_f <= 0:
                raise ValueError("clear_dist_lc_mm must be > 0")
            if fu_f is not None and fu_f <= 0:
                raise ValueError("f_u_mpa must be > 0")

            tearout_info: dict[str, Any] = {}
            if e_f is not None:
                e_over_d = e_f / dp
                tearout_info["edge_dist_mm"] = _dec_to_float(e_f)
                tearout_info["edge_to_dia_ratio"] = _dec_to_float(e_over_d)
                if e_over_d < Fraction(6, 5):
                    statuses.append("FAIL")
                    reasons.append(
                        f"Lug edge-distance ratio e/D = {float(e_over_d):.3g} < 1.2 minimum (EN 1993-1-8 tear-out failure risk)."
                    )
                elif e_over_d < Fraction(3, 2):
                    statuses.append("WARN")
                    reasons.append(
                        f"Lug edge-distance ratio e/D = {float(e_over_d):.3g} is in tear-out risk band (< 1.5)."
                    )

            if fu_f is not None:
                assert f_val is not None
                if lc_f is None:
                    if e_f is None:
                        raise ValueError("f_u_mpa requires clear_dist_lc_mm or edge_dist_mm")
                    lc_f = e_f - dp / 2
                    notes.append(
                        "clear_dist_lc_mm derived as edge_dist_mm - d_proj_mm/2 (hole clearance further reduces L_c)."
                    )
                if lc_f <= 0:
                    raise ValueError("clear_dist_lc_mm must be > 0")
                rn_tear = Fraction(6, 5) * lc_f * ln * fu_f
                rn_bear = Fraction(12, 5) * dp * ln * fu_f
                rn = min(rn_tear, rn_bear)
                allow_rn = rn / tear_sf
                tearout_info["clear_dist_lc_mm"] = _dec_to_float(lc_f)
                tearout_info["nominal_capacity_rn_n"] = _dec_to_float(rn)
                tearout_info["allowable_capacity_n"] = _dec_to_float(allow_rn)
                tearout_info["tearout_safety_factor"] = _dec_to_float(tear_sf)
                if f_val * tear_sf > rn:
                    statuses.append("FAIL")
                    reasons.append(
                        f"Lug load {float(f_val):.1f} N exceeds AISC 360-22 Sec. J3.11 allowable "
                        f"R_n/SF = {float(allow_rn):.1f} N (R_n={float(rn):.1f} N, SF={float(tear_sf):.2g})."
                    )
            if tearout_info:
                result["tearout"] = tearout_info

    result["status"] = _worst_status(statuses)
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
    min_runout_pitches: Any = None,
    tap_chamfer_form: str | None = None,
    chip_clearance_mm: Any = 0,
    sealed_or_vacuum: bool = False,
    vented: bool = False,
    wall_only: bool = False,
) -> dict[str, Any]:
    """Check blind tapped hole remaining wall, DIN 2197-1 tap chamfer + chip room, engagement, and venting."""
    inc_pt = _require_bool(include_drill_point, "include_drill_point")
    sealed = _require_bool(sealed_or_vacuum, "sealed_or_vacuum")
    is_vented = _require_bool(vented, "vented")
    w_only = _require_bool(wall_only, "wall_only")

    thick = _to_fraction(part_thickness_min_mm, "part_thickness_min_mm")
    depth = _to_fraction(drill_depth_max_mm, "drill_depth_max_mm")
    dia = _to_fraction(nominal_dia_mm, "nominal_dia_mm")
    chip_clr = _to_fraction(chip_clearance_mm, "chip_clearance_mm")
    if thick <= 0 or depth <= 0 or dia <= 0:
        raise ValueError("part_thickness_min_mm, drill_depth_max_mm, nominal_dia_mm must be > 0")
    if chip_clr < 0:
        raise ValueError("chip_clearance_mm must be >= 0")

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
        rem_wall_basis = "explicit"
    else:
        min_wall = max(Fraction(3, 2), dia / 2)
        rem_wall_basis = "baseline_heuristic_max_1.5mm_0.5D"

    status = "PASS"
    reasons: list[str] = []
    notes: list[str] = []

    if rem_wall_hi <= 0:
        status = "FAIL"
        reasons.append(f"Blind hole breaks through wall: remaining_wall = {float(rem_wall_lo):.6g} mm <= 0.")
    elif rem_wall_lo <= 0:
        status = _worst_status([status, "INCONCLUSIVE"])
        reasons.append("Remaining wall straddles zero within drill-cone precision bracket.")
    elif rem_wall_hi < min_wall:
        status = "FAIL"
        reasons.append(f"Remaining wall {float(rem_wall_lo):.6g} mm < minimum {float(min_wall):.6g} mm.")
    elif rem_wall_lo < min_wall:
        status = _worst_status([status, "INCONCLUSIVE"])
        reasons.append("Remaining wall straddles min_remaining_wall_mm within trig precision bracket.")

    if tap_chamfer_form is not None:
        if not isinstance(tap_chamfer_form, str) or tap_chamfer_form.strip().upper() not in DIN_2197_CHAMFER_PITCHES:
            raise ValueError(f"tap_chamfer_form must be one of {sorted(DIN_2197_CHAMFER_PITCHES)}")
        form_key = tap_chamfer_form.strip().upper()
        if pitch_mm is None:
            raise ValueError("tap_chamfer_form requires pitch_mm")
        if thread_runout_mm is not None:
            raise ValueError("Cannot combine tap_chamfer_form with explicit thread_runout_mm")
        if min_runout_pitches is not None:
            raise ValueError("Cannot combine tap_chamfer_form with explicit min_runout_pitches")
        pitch = _to_fraction(pitch_mm, "pitch_mm")
        if pitch <= 0:
            raise ValueError("pitch_mm must be > 0")
        n_pitches = DIN_2197_CHAMFER_PITCHES[form_key]
        chamfer_runout = pitch * n_pitches
        runout_basis = f"DIN_2197_1_form_{form_key}_{float(n_pitches):g}P"
        if chip_clr == 0:
            notes.append("chip_clearance_mm=0 on pitch-based tap chamfer; add chip room for blind cutting taps.")
    elif thread_runout_mm is not None:
        chamfer_runout = _to_fraction(thread_runout_mm, "thread_runout_mm")
        if chamfer_runout <= 0:
            raise ValueError("thread_runout_mm must be > 0 (blind taps require chamfer/chip runout)")
        runout_basis = "explicit_thread_runout_mm"
    elif pitch_mm is not None:
        pitch = _to_fraction(pitch_mm, "pitch_mm")
        n_pitches = _to_fraction(3 if min_runout_pitches is None else min_runout_pitches, "min_runout_pitches")
        if pitch <= 0 or n_pitches <= 0:
            raise ValueError("pitch_mm and min_runout_pitches must be > 0")
        chamfer_runout = pitch * n_pitches
        runout_basis = f"{float(n_pitches):g}_pitches"
        if chip_clr == 0:
            notes.append("chip_clearance_mm=0 on pitch-based runout; add chip room for blind cutting taps.")
    else:
        if min_runout_pitches is not None:
            n_pitches = _to_fraction(min_runout_pitches, "min_runout_pitches")
            if n_pitches <= 0:
                raise ValueError("min_runout_pitches must be > 0")
            raise ValueError("min_runout_pitches requires pitch_mm")
        chamfer_runout = max(Fraction(3, 2), dia / 2)
        runout_basis = "conservative_default_runout"

    runout_total = chamfer_runout + chip_clr
    usable_thread_depth = depth - runout_total
    if usable_thread_depth <= 0:
        status = "FAIL"
        reasons.append(
            f"Total thread runout + chip clearance {float(runout_total):.6g} mm leaves no usable full-thread "
            f"depth inside drill_depth_max_mm {float(depth):.6g} mm."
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
            "thread_runout_mm": _dec_to_float(runout_total),
            "chamfer_runout_mm": _dec_to_float(chamfer_runout),
            "chip_clearance_mm": _dec_to_float(chip_clr),
            "runout_basis": runout_basis,
            "max_usable_full_thread_mm": _dec_to_float(usable_thread_depth),
        }
        if eng > usable_thread_depth:
            status = "FAIL"
            reasons.append(
                f"Thread engagement {float(eng):.6g} mm exceeds usable full-thread depth "
                f"{float(usable_thread_depth):.6g} mm (drill_depth {float(depth):.6g} - "
                f"runout_total {float(runout_total):.6g} mm)."
            )
        if eng < req_eng:
            status = "FAIL"
            reasons.append(
                f"Thread engagement {float(eng):.6g} mm < {float(fac):.4g}*D ({float(req_eng):.6g} mm)."
            )
    elif not w_only:
        status = _worst_status([status, "INCONCLUSIVE"])
        reasons.append("thread_engagement_min_mm omitted; provide engagement depth or set wall_only=true.")

    if sealed and not is_vented:
        status = "FAIL"
        reasons.append("Blind tapped hole in sealed/vacuum cavity lacks a venting path.")

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "blind_tap",
        "status": status,
        "part_thickness_min_mm": _dec_to_float(thick),
        "drill_depth_max_mm": _dec_to_float(depth),
        "drill_point_cone_mm": _dec_to_float(cone_hi),
        "drill_point_basis": drill_point_basis,
        "effective_drill_depth_mm": _dec_to_float(eff_depth_hi),
        "remaining_wall_mm": _dec_to_float(rem_wall_lo),
        "min_remaining_wall_mm": _dec_to_float(min_wall),
        "remaining_wall_basis": rem_wall_basis,
        "chip_clearance_mm": _dec_to_float(chip_clr),
        "sealed_or_vacuum": sealed,
        "vented": is_vented,
        "engagement": engagement_out,
        "reasons": reasons,
        "notes": notes,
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
    top_edge_radius_max_mm: Any = 0,
    draft_deg: Any = 0,
    gland_type: str = "face",
    id_stretch_pct: Any = 0,
    thermal_vol_change_pct: Any = 0,
    fluid_swell_pct: Any = 0,
    pressure_mpa: Any = None,
    has_backup_ring: bool = False,
    max_allowable_extrusion_gap_mm: Any = None,
    min_compression_pct: Any = 15,
    max_compression_pct: Any = 30,
    max_fill_pct: Any = 85,
) -> dict[str, Any]:
    """Worst-case static O-ring squeeze, fill (stretch/thermal/swell), corner geometry, and extrusion gate.

    Note: groove_corner_radius_max_mm (default corner_count=2) models CONCAVE internal bottom fillets
    that subtract groove area (corner_count=4 is strictly for two-piece split grooves with 4 concave
    fillets). Top mouth edge breaks (top_edge_radius_max_mm) are convex and never subtracted from groove area.
    """
    if gland_type not in ("face", "radial"):
        raise ValueError("gland_type must be 'face' or 'radial'")
    backup = _require_bool(has_backup_ring, "has_backup_ring")

    cs_nom = _to_fraction(cs_nom_mm, "cs_nom_mm")
    cs_tol = _to_fraction(cs_tol_mm, "cs_tol_mm")
    d_min = _to_fraction(groove_depth_min_mm, "groove_depth_min_mm")
    d_max = _to_fraction(groove_depth_max_mm, "groove_depth_max_mm")
    w_min = _to_fraction(groove_width_min_mm, "groove_width_min_mm")
    w_max = _to_fraction(groove_width_max_mm, "groove_width_max_mm")
    gap = _to_fraction(extrusion_gap_max_mm, "extrusion_gap_max_mm")
    r_c = _to_fraction(groove_corner_radius_max_mm, "groove_corner_radius_max_mm")
    r_top = _to_fraction(top_edge_radius_max_mm, "top_edge_radius_max_mm")
    draft = _to_fraction(draft_deg, "draft_deg")
    stretch_pct = _to_fraction(id_stretch_pct, "id_stretch_pct")
    dv_th_pct = _to_fraction(thermal_vol_change_pct, "thermal_vol_change_pct")
    dv_sw_pct = _to_fraction(fluid_swell_pct, "fluid_swell_pct")
    p_mpa = _to_fraction(pressure_mpa, "pressure_mpa") if pressure_mpa is not None else None
    gap_allow = (
        _to_fraction(max_allowable_extrusion_gap_mm, "max_allowable_extrusion_gap_mm")
        if max_allowable_extrusion_gap_mm is not None
        else None
    )
    sq_lo = _to_fraction(min_compression_pct, "min_compression_pct")
    sq_hi = _to_fraction(max_compression_pct, "max_compression_pct")
    fill_hi = _to_fraction(max_fill_pct, "max_fill_pct")

    if cs_nom <= 0 or cs_tol < 0 or cs_tol >= cs_nom:
        raise ValueError("Require cs_nom_mm > cs_tol_mm >= 0")
    if d_min <= 0 or d_max < d_min or w_min <= 0 or w_max < w_min:
        raise ValueError("Groove dimensions must be positive with max >= min")
    if gap < 0 or r_c < 0 or r_top < 0 or _is_bool_like(corner_count) or corner_count not in (0, 2, 4):
        raise ValueError("gap >= 0, corner/top radii >= 0, corner_count in {0, 2, 4}")
    if draft < 0 or draft >= 45:
        raise ValueError("draft_deg must satisfy 0 <= draft_deg < 45")
    if stretch_pct <= -100:
        raise ValueError("id_stretch_pct must be > -100")
    if dv_th_pct <= -100:
        raise ValueError("thermal_vol_change_pct must be > -100")
    if dv_sw_pct < 0:
        raise ValueError("fluid_swell_pct must be >= 0")
    if p_mpa is not None and p_mpa < 0:
        raise ValueError("pressure_mpa must be >= 0")
    if gap_allow is not None and gap_allow <= 0:
        raise ValueError("max_allowable_extrusion_gap_mm must be > 0")
    if r_c > 0:
        if 2 * r_c > w_min:
            raise ValueError("2 * groove_corner_radius_max_mm exceeds groove_width_min_mm")
        depth_mult = 2 if corner_count == 4 else 1
        if depth_mult * r_c > d_min:
            raise ValueError(f"{depth_mult} * groove_corner_radius_max_mm exceeds groove_depth_min_mm")
    if not (0 < sq_lo < sq_hi < 100) or not (0 < fill_hi <= 100):
        raise ValueError("Compression and fill percentage bounds must lie in (0, 100)")

    cs_min_raw = cs_nom - cs_tol
    cs_max_raw = cs_nom + cs_tol

    # Installed ID stretch: CS' = CS / sqrt(1 + eps), A' = A / (1 + eps)
    one_plus_eps = Fraction(1) + stretch_pct / 100
    sq_eps_lo, sq_eps_hi = _sqrt_bounds(one_plus_eps)
    # Conservative lower bound on stretched CS_min uses sq_eps_hi; upper bound on CS_max uses sq_eps_lo
    cs_min_lo = cs_min_raw / sq_eps_hi
    cs_min_hi = cs_min_raw / sq_eps_lo
    cs_max_lo = cs_max_raw / sq_eps_hi
    cs_max_hi = cs_max_raw / sq_eps_lo

    # Cold thermal shrinkage scales CS_min by (1 + dv_th)^(1/3)
    if dv_th_pct < 0:
        cb_lo, cb_hi = _cbrt_bounds(Fraction(1) + dv_th_pct / 100)
        cs_min_lo *= cb_lo
        cs_min_hi *= cb_hi

    eff_d_max = d_max + gap
    squeeze_min_lo = (cs_min_lo - eff_d_max) / cs_min_lo * 100
    squeeze_min_hi = (cs_min_hi - eff_d_max) / cs_min_hi * 100
    squeeze_max_lo = (cs_max_lo - d_min) / cs_max_lo * 100
    squeeze_max_hi = (cs_max_hi - d_min) / cs_max_hi * 100

    # Hot thermal expansion + fluid swell expand ring cross-section area
    vol_exp_max = (Fraction(1) + max(Fraction(0), dv_th_pct / 100)) * (Fraction(1) + dv_sw_pct / 100)
    a_ring_max_lo = (PI_LO / 4) * cs_max_raw * cs_max_raw * vol_exp_max / one_plus_eps
    a_ring_max_hi = (PI_HI / 4) * cs_max_raw * cs_max_raw * vol_exp_max / one_plus_eps
    a_ring_min_lo = (PI_LO / 4) * cs_min_raw * cs_min_raw / one_plus_eps

    # Only concave bottom fillets subtract groove area (top_edge_radius_max_mm is convex, never subtracted)
    loss_hi = corner_count * (1 - PI_LO / 4) * r_c * r_c
    loss_lo = corner_count * (1 - PI_HI / 4) * r_c * r_c
    a_groove_min_lo = d_min * w_min - loss_hi
    a_groove_min_hi = d_min * w_min - loss_lo
    if a_groove_min_lo <= 0:
        raise ValueError("Effective minimum groove area is <= 0")

    fill_max_pct_lo = (a_ring_max_lo / a_groove_min_hi) * 100
    fill_max_pct_hi = (a_ring_max_hi / a_groove_min_lo) * 100
    fill_min_pct = (a_ring_min_lo / (eff_d_max * w_max)) * 100

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []
    notes: list[str] = []

    if squeeze_min_hi < sq_lo:
        statuses.append("FAIL")
        reasons.append(f"Worst-case minimum squeeze {float(squeeze_min_lo):.2f}% < {float(sq_lo):.2f}% (leak risk).")
    elif squeeze_min_lo < sq_lo:
        statuses.append("INCONCLUSIVE")
        reasons.append("Minimum squeeze straddles bound within radical precision bracket.")

    if squeeze_max_lo > sq_hi:
        statuses.append("FAIL")
        reasons.append(
            f"Worst-case maximum squeeze {float(squeeze_max_hi):.2f}% > {float(sq_hi):.2f}% (over-compression)."
        )
    elif squeeze_max_hi > sq_hi:
        statuses.append("INCONCLUSIVE")
        reasons.append("Maximum squeeze straddles bound within radical precision bracket.")

    if fill_max_pct_lo > fill_hi:
        statuses.append("FAIL")
        reasons.append(
            f"Worst-case groove fill {float(fill_max_pct_hi):.2f}% > {float(fill_hi):.2f}% (overfill / flange jacking)."
        )
    elif fill_max_pct_hi > fill_hi:
        statuses.append("INCONCLUSIVE")
        reasons.append("Groove fill straddles max_fill_pct within transcendental pi bracket.")

    if w_min <= cs_max_raw:
        statuses.append("FAIL")
        reasons.append(
            f"Minimum groove width {float(w_min):.4g} mm <= max cord diameter {float(cs_max_raw):.4g} mm."
        )

    if stretch_pct > 5 or stretch_pct < -3:
        statuses.append("WARN")
        reasons.append(
            f"Installed id_stretch_pct={float(stretch_pct):.2f}% outside typical [-3%, +5%] O-ring screening range."
        )
    if r_top > Fraction(1, 4):
        statuses.append("WARN")
        reasons.append(
            f"top_edge_radius_max_mm={float(r_top):.3g} mm > 0.25 mm (ISO 3601-2 / ORD 5700 extrusion risk)."
        )
    if draft > 5:
        statuses.append("WARN")
        reasons.append(f"Groove side-wall draft_deg={float(draft):.2g} deg > 5 deg screening ceiling.")

    if p_mpa is not None and p_mpa > 0 and gap > 0 and not backup:
        if gap_allow is not None:
            if gap > gap_allow:
                statuses.append("FAIL")
                reasons.append(
                    f"Extrusion gap {float(gap):.4g} mm exceeds max_allowable_extrusion_gap_mm "
                    f"{float(gap_allow):.4g} mm at {float(p_mpa):.4g} MPa; tighten fit, raise Shore A, or add ISO 3601-4 backup ring."
                )
        else:
            statuses.append("INCONCLUSIVE")
            reasons.append(
                f"Pressure extrusion gap ({float(gap):.4g} mm at {float(p_mpa):.4g} MPa without backup ring) "
                "is unverified: provide max_allowable_extrusion_gap_mm from ISO 3601-2 / elastomer datasheet "
                "(use worst-case eccentric diametral gap and apply 60% reduction for silicone/fluorosilicone)."
            )

    if stretch_pct > 0:
        notes.append(
            "Cord thinning uses constant-volume CS/sqrt(1+eps); Parker ORD 5700 Fig. 3-3 empirical thinning is slightly greater at 1-5% stretch."
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "oring_groove",
        "status": _worst_status(statuses),
        "gland_type": gland_type,
        "cs_min_mm": _dec_to_float(cs_min_lo),
        "cs_max_mm": _dec_to_float(cs_max_hi),
        "squeeze_min_pct": _dec_to_float(squeeze_min_lo),
        "squeeze_max_pct": _dec_to_float(squeeze_max_hi),
        "fill_min_pct": _dec_to_float(fill_min_pct),
        "fill_max_pct": _dec_to_float(fill_max_pct_hi),
        "bounds": {
            "min_compression_pct": _dec_to_float(sq_lo),
            "max_compression_pct": _dec_to_float(sq_hi),
            "max_fill_pct": _dec_to_float(fill_hi),
        },
        "reasons": reasons,
        "notes": notes,
    }


def _vdi_torque_coeff_bounds(
    pitch_mm: Fraction, d2_mm: Fraction, d_km_mm: Fraction, mu_g: Fraction, mu_k: Fraction
) -> tuple[Fraction, Fraction]:
    """Exact rational bounds [c_lo, c_hi] (N*m / N) for ISO 60 deg M_A / F_M."""
    # c = (P/(2*pi) + d2*mu_g/sqrt(3) + d_km*mu_k/2) / 1000
    c_lo = (pitch_mm / (2 * PI_HI) + d2_mm * mu_g / SQRT3_HI + d_km_mm * mu_k / 2) / 1000
    c_hi = (pitch_mm / (2 * PI_LO) + d2_mm * mu_g / SQRT3_LO + d_km_mm * mu_k / 2) / 1000
    return c_lo, c_hi


def _vdi_combined_stress_sq_bounds(
    t_eff_max: Fraction,
    pitch_mm: Fraction,
    d2_mm: Fraction,
    d0_mm: Fraction,
    d_km_mm: Fraction,
    mu_g: Fraction,
    mu_k: Fraction,
) -> tuple[Fraction, Fraction]:
    """Exact rational bounds [sig2_lo, sig2_hi] (MPa^2) for VDI 2230-1:2015 Sec. 5.4.1 sigma_red^2."""
    c_lo, c_hi = _vdi_torque_coeff_bounds(pitch_mm, d2_mm, d_km_mm, mu_g, mu_k)
    f_lo = t_eff_max / c_hi
    f_hi = t_eff_max / c_lo
    a0_lo = (PI_LO / 4) * d0_mm * d0_mm
    a0_hi = (PI_HI / 4) * d0_mm * d0_mm
    sig_ax_lo = f_lo / a0_hi
    sig_ax_hi = f_hi / a0_lo

    # k_tor = (3/2) * (d2/d0) * (P/(pi*d2) + 2*mu_g/sqrt(3))
    inner_lo = pitch_mm / (PI_HI * d2_mm) + (2 * mu_g) / SQRT3_HI
    inner_hi = pitch_mm / (PI_LO * d2_mm) + (2 * mu_g) / SQRT3_LO
    factor_lo = Fraction(1) + 3 * (Fraction(3, 2) * (d2_mm / d0_mm) * inner_lo) ** 2
    factor_hi = Fraction(1) + 3 * (Fraction(3, 2) * (d2_mm / d0_mm) * inner_hi) ** 2
    return sig_ax_lo * sig_ax_lo * factor_lo, sig_ax_hi * sig_ax_hi * factor_hi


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
    tool_error_pct: Any = None,
    prevailing_torque_min_nm: Any = 0,
    prevailing_torque_max_nm: Any = 0,
    preload_loss_n: Any = 0,
    stress_area_mm2: Any = None,
    proof_strength_mpa: Any = None,
    yield_strength_mpa: Any = None,
    max_proof_utilization: Any = Fraction(9, 10),
    min_required_preload_n: Any = None,
    tool_range_only: bool = False,
    mu_thread_min: Any = None,
    mu_thread_max: Any = None,
    mu_head_min: Any = None,
    mu_head_max: Any = None,
    pitch_mm: Any = None,
    d2_mm: Any = None,
    d_km_mm: Any = None,
    d0_mm: Any = None,
) -> dict[str, Any]:
    """Check bolt torque, ISO 6789-1 tool tolerance, T_prev, F_loss, and optional VDI 2230 combined stress."""
    tr_only = _require_bool(tool_range_only, "tool_range_only")
    dia = _to_fraction(nominal_dia_mm, "nominal_dia_mm")
    t_tool_min = _to_fraction(tool_min_nm, "tool_min_nm")
    t_tool_max = _to_fraction(tool_max_nm, "tool_max_nm")
    k_nom = _to_fraction(nut_factor_k, "nut_factor_k")
    usable_pct = _to_fraction(tool_usable_min_pct, "tool_usable_min_pct")
    prev_min = _to_fraction(prevailing_torque_min_nm, "prevailing_torque_min_nm")
    prev_max = _to_fraction(prevailing_torque_max_nm, "prevailing_torque_max_nm")
    f_loss = _to_fraction(preload_loss_n, "preload_loss_n")

    if dia <= 0 or k_nom <= 0:
        raise ValueError("nominal_dia_mm and nut_factor_k must be > 0")
    if t_tool_min < 0 or t_tool_max <= 0 or t_tool_min >= t_tool_max:
        raise ValueError("Require 0 <= tool_min_nm < tool_max_nm")
    if not (0 < usable_pct < 100):
        raise ValueError("tool_usable_min_pct must be in (0, 100)")
    if prev_min < 0 or prev_max < prev_min:
        raise ValueError("Require 0 <= prevailing_torque_min_nm <= prevailing_torque_max_nm")
    if f_loss < 0:
        raise ValueError("preload_loss_n must be >= 0")
    if (torque_nm is None) == (target_preload_n is None):
        raise ValueError("Specify exactly one of torque_nm or target_preload_n")
    if proof_strength_mpa is not None and yield_strength_mpa is not None:
        raise ValueError("Specify at most one of proof_strength_mpa or yield_strength_mpa")
    rp_input = proof_strength_mpa if proof_strength_mpa is not None else yield_strength_mpa

    notes: list[str] = []
    if tool_error_pct is not None:
        err_pct = _to_fraction(tool_error_pct, "tool_error_pct")
        if not (0 <= err_pct < 100):
            raise ValueError("tool_error_pct must satisfy 0 <= tool_error_pct < 100")
        err_basis = "explicit"
    else:
        if t_tool_max <= 10:
            err_pct = Fraction(6)
            err_basis = "ISO_6789_1_2017_table3_6pct_le_10Nm"
        else:
            err_pct = Fraction(4)
            err_basis = "ISO_6789_1_2017_table3_4pct_gt_10Nm"
            notes.append(
                "Default 4% tool error assumes ISO 6789-1:2017 Type I B/C/E or Type II A/B/C; "
                "Type I A/D and Type II D/E/F/G require 6% at all capacities."
            )
    err_frac = err_pct / 100

    # VDI 2230-1:2015 separated-friction parameters (all-or-nothing)
    vdi_fields = (mu_thread_min, mu_thread_max, mu_head_min, mu_head_max, pitch_mm, d2_mm, d_km_mm, d0_mm)
    vdi_present = [x is not None for x in vdi_fields]
    vdi_mode = any(vdi_present)
    if vdi_mode and not all(vdi_present):
        raise ValueError(
            "VDI 2230 separated-friction mode requires all 8 parameters together: "
            "mu_thread_min, mu_thread_max, mu_head_min, mu_head_max, pitch_mm, d2_mm, d_km_mm, d0_mm"
        )

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []
    unverified_checks: list[str] = []
    d_m = dia / 1000
    k_lo = k_hi = k_nom
    combined_util_max: float | None = None
    gov_corner: str | None = None
    proof_util_max: Fraction | None = None

    if vdi_mode:
        mg_lo = _to_fraction(mu_thread_min, "mu_thread_min")
        mg_hi = _to_fraction(mu_thread_max, "mu_thread_max")
        mk_lo = _to_fraction(mu_head_min, "mu_head_min")
        mk_hi = _to_fraction(mu_head_max, "mu_head_max")
        p_f = _to_fraction(pitch_mm, "pitch_mm")
        d2_f = _to_fraction(d2_mm, "d2_mm")
        dkm_f = _to_fraction(d_km_mm, "d_km_mm")
        d0_f = _to_fraction(d0_mm, "d0_mm")
        if not (0 < mg_lo <= mg_hi) or not (0 < mk_lo <= mk_hi):
            raise ValueError("Require 0 < mu_thread_min <= mu_thread_max and 0 < mu_head_min <= mu_head_max")
        if not (p_f > 0 and 0 < d0_f <= d2_f < dia and dkm_f > dia):
            raise ValueError("Require pitch_mm > 0, 0 < d0_mm <= d2_mm < nominal_dia_mm, and d_km_mm > nominal_dia_mm")

        mg_nom = (mg_lo + mg_hi) / 2
        mk_nom = (mk_lo + mk_hi) / 2
        c_nom_lo, c_nom_hi = _vdi_torque_coeff_bounds(p_f, d2_f, dkm_f, mg_nom, mk_nom)
        c_min_lo, _ = _vdi_torque_coeff_bounds(p_f, d2_f, dkm_f, mg_lo, mk_lo)
        _, c_max_hi = _vdi_torque_coeff_bounds(p_f, d2_f, dkm_f, mg_hi, mk_hi)

        if torque_nm is not None:
            torque = _to_fraction(torque_nm, "torque_nm")
            if torque <= 0:
                raise ValueError("torque_nm must be > 0")
            t_nom_clamp = torque - (prev_min + prev_max) / 2
            preload_nom = max(Fraction(0), t_nom_clamp / ((c_nom_lo + c_nom_hi) / 2))
        else:
            preload_nom = _to_fraction(target_preload_n, "target_preload_n")
            if preload_nom <= 0:
                raise ValueError("target_preload_n must be > 0")
            torque = preload_nom * ((c_nom_lo + c_nom_hi) / 2) + (prev_min + prev_max) / 2

        t_eff_max = torque * (1 + err_frac) - prev_min
        t_eff_min = torque * (1 - err_frac) - prev_max
        if t_eff_max <= 0:
            preload_max = Fraction(0)
            statuses.append("FAIL")
            reasons.append("Maximum applied torque does not overcome minimum prevailing torque.")
        else:
            preload_max = t_eff_max / c_min_lo

        if t_eff_min <= 0:
            preload_min_asm = Fraction(0)
            preload_min = Fraction(0)
            statuses.append("FAIL")
            reasons.append(
                f"Minimum applied torque {float(torque * (1 - err_frac)):.4g} N*m does not overcome "
                f"prevailing_torque_max_nm {float(prev_max):.4g} N*m."
            )
        else:
            preload_min_asm = t_eff_min / c_max_hi
            preload_min = max(Fraction(0), preload_min_asm - f_loss)

        # VDI 2230-1:2015 Sec. 5.4.1 combined axial + torsional von Mises check across BOTH worst-case corners!
        if rp_input is not None:
            rp = _to_fraction(rp_input, "proof_strength_mpa")
            max_util = _to_fraction(max_proof_utilization, "max_proof_utilization")
            if rp <= 0 or not (0 < max_util <= 1):
                raise ValueError("Invalid proof/yield strength or max_proof_utilization")
            if t_eff_max > 0:
                s2_c1_lo, s2_c1_hi = _vdi_combined_stress_sq_bounds(t_eff_max, p_f, d2_f, d0_f, dkm_f, mg_lo, mk_lo)
                s2_c2_lo, s2_c2_hi = _vdi_combined_stress_sq_bounds(t_eff_max, p_f, d2_f, d0_f, dkm_f, mg_hi, mk_lo)
                if s2_c2_hi >= s2_c1_hi:
                    s2_lo, s2_hi = s2_c2_lo, s2_c2_hi
                    gov_corner = "mu_g_max_mu_k_min"
                else:
                    s2_lo, s2_hi = s2_c1_lo, s2_c1_hi
                    gov_corner = "mu_g_min_mu_k_min"
                lim_sq = (max_util * rp) ** 2
                combined_util_max = math.sqrt(float(s2_hi)) / float(rp)
                if s2_lo > lim_sq:
                    statuses.append("FAIL")
                    reasons.append(
                        f"VDI 2230 combined axial+torsional utilization {combined_util_max * 100:.1f}% "
                        f"(at {gov_corner}) exceeds limit {float(max_util * 100):.1f}% of R_p={float(rp):.4g} MPa."
                    )
                elif s2_hi > lim_sq:
                    statuses.append("INCONCLUSIVE")
                    reasons.append("VDI 2230 combined utilization straddles limit within rational bracket.")
        else:
            unverified_checks.append("vdi_combined_yield_utilization")
    else:
        k_lo = _to_fraction(k_min, "k_min") if k_min is not None else k_nom
        k_hi = _to_fraction(k_max, "k_max") if k_max is not None else k_nom
        if not (0 < k_lo <= k_nom <= k_hi):
            raise ValueError("Require 0 < k_min <= nut_factor_k <= k_max")

        if torque_nm is not None:
            torque = _to_fraction(torque_nm, "torque_nm")
            if torque <= 0:
                raise ValueError("torque_nm must be > 0")
            preload_nom = max(Fraction(0), (torque - (prev_min + prev_max) / 2) / (k_nom * d_m))
        else:
            preload_nom = _to_fraction(target_preload_n, "target_preload_n")
            if preload_nom <= 0:
                raise ValueError("target_preload_n must be > 0")
            torque = k_nom * preload_nom * d_m + (prev_min + prev_max) / 2

        t_eff_max = torque * (1 + err_frac) - prev_min
        t_eff_min = torque * (1 - err_frac) - prev_max
        if t_eff_max <= 0:
            preload_max = Fraction(0)
            statuses.append("FAIL")
            reasons.append("Maximum applied torque does not overcome minimum prevailing torque.")
        else:
            preload_max = t_eff_max / (k_lo * d_m)

        if t_eff_min <= 0:
            preload_min_asm = Fraction(0)
            preload_min = Fraction(0)
            statuses.append("FAIL")
            reasons.append(
                f"Minimum applied torque {float(torque * (1 - err_frac)):.4g} N*m does not overcome "
                f"prevailing_torque_max_nm {float(prev_max):.4g} N*m."
            )
        else:
            preload_min_asm = t_eff_min / (k_hi * d_m)
            preload_min = max(Fraction(0), preload_min_asm - f_loss)

        if stress_area_mm2 is not None or rp_input is not None:
            if stress_area_mm2 is None or rp_input is None:
                raise ValueError("Provide both stress_area_mm2 and proof_strength_mpa together")
            area = _to_fraction(stress_area_mm2, "stress_area_mm2")
            proof_s = _to_fraction(rp_input, "proof_strength_mpa")
            max_util = _to_fraction(max_proof_utilization, "max_proof_utilization")
            if area <= 0 or proof_s <= 0 or not (0 < max_util <= 1):
                raise ValueError("Invalid proof-load parameters")
            proof_load = area * proof_s
            proof_util_max = preload_max / proof_load
            if preload_max > max_util * proof_load:
                statuses.append("FAIL")
                reasons.append(
                    f"Max preload {float(preload_max):.1f} N (at K_min={float(k_lo):.3g}, tool +{float(err_pct):.3g}%) "
                    f"is {float(proof_util_max * 100):.1f}% of proof load {float(proof_load):.1f} N "
                    f"(limit {float(max_util * 100):.1f}%)."
                )
        else:
            unverified_checks.append("proof_load_utilization")

        if k_min is None or k_max is None:
            unverified_checks.append("k_scatter_bounds")
        notes.append(
            "Lumped nut-factor K mode screens axial proof load only; supply VDI 2230 separated-friction "
            "parameters (mu_thread/mu_head, pitch, d2, d0, d_km) to check combined torsional+axial yielding."
        )

    calibrated_floor = (usable_pct / 100) * t_tool_max
    eff_tool_min = max(t_tool_min, calibrated_floor)
    tool_pct = (torque / t_tool_max) * 100

    if torque < eff_tool_min:
        statuses.append("FAIL")
        reasons.append(
            f"Torque {float(torque):.6g} N*m is below calibrated tool minimum "
            f"{float(eff_tool_min):.6g} N*m ({float(tool_pct):.2f}% of {float(t_tool_max):.6g} N*m FS; "
            f"require >= {float(usable_pct):.4g}% and >= tool_min)."
        )
    elif torque > t_tool_max:
        statuses.append("FAIL")
        reasons.append(f"Torque {float(torque):.6g} N*m exceeds tool maximum {float(t_tool_max):.6g} N*m.")

    if min_required_preload_n is not None:
        min_req = _to_fraction(min_required_preload_n, "min_required_preload_n")
        if min_req <= 0:
            raise ValueError("min_required_preload_n must be > 0")
        if preload_min < min_req:
            statuses.append("FAIL")
            reasons.append(
                f"Residual min preload {float(preload_min):.1f} N (assembly {float(preload_min_asm):.1f} N - "
                f"loss {float(f_loss):.1f} N) < required {float(min_req):.1f} N."
            )
    else:
        unverified_checks.append("min_required_preload")

    if unverified_checks and not tr_only:
        statuses.append("INCONCLUSIVE")
        reasons.append(
            f"Incomplete bolted-joint verification (missing {', '.join(unverified_checks)}); "
            "provide all joint limits or explicitly request tool_range_only=true."
        )

    alpha_a = _dec_to_float(preload_max / preload_min_asm) if preload_min_asm > 0 else None

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "bolt_torque",
        "verification_scope": "tool_range_only" if tr_only else ("vdi_2230_separated" if vdi_mode else "full_joint"),
        "status": _worst_status(statuses),
        "nominal_dia_mm": _dec_to_float(dia),
        "torque_nm": _dec_to_float(torque),
        "tool_error_pct": _dec_to_float(err_pct),
        "tool_error_basis": err_basis,
        "prevailing_torque_range_nm": [_dec_to_float(prev_min), _dec_to_float(prev_max)],
        "preload_loss_n": _dec_to_float(f_loss),
        "nut_factor_k": None if vdi_mode else _dec_to_float(k_nom),
        "k_range": None if vdi_mode else [_dec_to_float(k_lo), _dec_to_float(k_hi)],
        "preload_nom_n": _dec_to_float(preload_nom),
        "preload_min_assembly_n": _dec_to_float(preload_min_asm),
        "preload_min_n": _dec_to_float(preload_min),
        "preload_max_n": _dec_to_float(preload_max),
        "alpha_a": alpha_a,
        "tool_range_nm": [_dec_to_float(t_tool_min), _dec_to_float(t_tool_max)],
        "effective_calibrated_min_nm": _dec_to_float(eff_tool_min),
        "tool_full_scale_pct": _dec_to_float(tool_pct),
        "proof_utilization_max": _dec_to_float(proof_util_max) if proof_util_max is not None else None,
        "combined_utilization_max": combined_util_max,
        "governing_friction_corner": gov_corner,
        "unverified_checks": unverified_checks,
        "reasons": reasons,
        "notes": notes,
    }


def evaluate_batch(spec: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("Batch input must be a JSON object")
    extra = set(spec.keys()) - {"checks"}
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
    return {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": overall,
        "count": len(results),
        "results": results,
    }


def _self_test() -> int:
    r_eat = check_bearing_wall(t_min_mm=Decimal("0.3"), chamfer_in_max_mm=Decimal("0.1"), chamfer_out_max_mm=Decimal("0.2"))
    assert r_eat["status"] == "FAIL" and r_eat["effective_bearing_land_mm"] == 0.0
    r_tear = check_bearing_wall(
        t_min_mm=10, force_n=5000, bearing_mode="projected_cylinder",
        d_proj_mm=10, length_mm=10, allowable_bearing_mpa=200, edge_dist_mm=11,
    )
    assert r_tear["status"] == "FAIL"
    r_bt_ok = check_blind_tap(
        part_thickness_min_mm=20, drill_depth_max_mm=12, nominal_dia_mm=6,
        tap_drill_dia_mm=5, pitch_mm=1, tap_chamfer_form="C", thread_engagement_min_mm=9,
        min_engagement_factor=Decimal("1.5"), sealed_or_vacuum=True, vented=True,
    )
    assert r_bt_ok["status"] == "PASS"
    r_or = check_oring_groove(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("4.70"), groove_width_max_mm=Decimal("4.95"),
        groove_corner_radius_max_mm=Decimal("0.4"),
    )
    assert r_or["status"] == "PASS"
    r_tq_ok = check_bolt_torque(
        nominal_dia_mm=6, torque_nm=10, nut_factor_k=Decimal("0.20"),
        k_min=Decimal("0.16"), k_max=Decimal("0.24"),
        tool_min_nm=5, tool_max_nm=50, stress_area_mm2=Decimal("20.1"),
        proof_strength_mpa=600, min_required_preload_n=6000,
    )
    assert r_tq_ok["status"] == "PASS" and r_tq_ok["tool_error_pct"] == 4.0
    print("OK: tolerance_bearing_check self-test passed (bearing-wall/tearout, blind-tap/DIN2197, oring-groove, bolt-torque/VDI).")
    return 0


def _build_parser() -> _SilentArgParser:
    p = _SilentArgParser(
        description="Deterministic mechanical tolerance, bearing, blind-tap, O-ring & bolt-torque checker."
    )
    p.add_argument("--input", help="Batch JSON input file or '-' for stdin (mutually exclusive with subcommands)")
    p.add_argument("--json", action="store_true", dest="as_json", default=False, help="Emit strict JSON output")
    sub = p.add_subparsers(dest="cmd")

    def add_json(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", dest="as_json", default=argparse.SUPPRESS)

    bw = sub.add_parser("bearing-wall", help="Worst-case bearing land, projected stress & lug tear-out check")
    bw.add_argument("--t-min", default=None)
    bw.add_argument("--nominal-wall", default=None)
    bw.add_argument("--wall-tol-minus", default="0")
    bw.add_argument("--d-inner", default=None, help="Worst-case max inner diameter (mm)")
    bw.add_argument("--d-outer", default=None, help="Worst-case min outer diameter (mm)")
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
    bw.add_argument("--edge-dist", default=None)
    bw.add_argument("--clear-dist-lc", default=None)
    bw.add_argument("--fu-mpa", default=None)
    bw.add_argument("--tearout-sf", default="2")
    add_json(bw)

    bt = sub.add_parser("blind-tap", help="Blind tapped hole wall, DIN 2197-1 chamfer, chip room & venting check")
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
    bt.add_argument("--min-runout-pitches", default=None)
    bt.add_argument("--tap-chamfer-form", default=None)
    bt.add_argument("--chip-clearance", default="0")
    bt.add_argument("--sealed-or-vacuum", action="store_true")
    bt.add_argument("--vented", action="store_true")
    bt.add_argument("--wall-only", action="store_true")
    add_json(bt)

    og = sub.add_parser("oring-groove", help="Worst-case O-ring squeeze, fill (stretch/swell) & extrusion check")
    og.add_argument("--cs-nom", required=True)
    og.add_argument("--cs-tol", required=True)
    og.add_argument("--depth-min", required=True)
    og.add_argument("--depth-max", required=True)
    og.add_argument("--width-min", required=True)
    og.add_argument("--width-max", required=True)
    og.add_argument("--extrusion-gap", default="0")
    og.add_argument("--corner-radius", default="0")
    og.add_argument("--corner-count", type=int, default=2)
    og.add_argument("--top-edge-radius", default="0")
    og.add_argument("--draft-deg", default="0")
    og.add_argument("--gland-type", default="face")
    og.add_argument("--id-stretch-pct", default="0")
    og.add_argument("--thermal-vol-change-pct", default="0")
    og.add_argument("--fluid-swell-pct", default="0")
    og.add_argument("--pressure-mpa", default=None)
    og.add_argument("--has-backup-ring", action="store_true")
    og.add_argument("--max-allowable-extrusion-gap", default=None)
    og.add_argument("--min-squeeze", default="15")
    og.add_argument("--max-squeeze", default="30")
    og.add_argument("--max-fill", default="85")
    add_json(og)

    tq = sub.add_parser("bolt-torque", help="Bolt torque (lumped K or VDI 2230), ISO 6789 error & 20-100%% tool check")
    tq.add_argument("--dia", required=True)
    tq.add_argument("--torque", default=None)
    tq.add_argument("--preload", default=None)
    tq.add_argument("--k", default="0.20")
    tq.add_argument("--k-min", default=None)
    tq.add_argument("--k-max", default=None)
    tq.add_argument("--tool-min", required=True)
    tq.add_argument("--tool-max", required=True)
    tq.add_argument("--usable-min-pct", default="20")
    tq.add_argument("--tool-error-pct", default=None)
    tq.add_argument("--prevailing-torque-min", default="0")
    tq.add_argument("--prevailing-torque-max", default="0")
    tq.add_argument("--preload-loss", default="0")
    tq.add_argument("--stress-area", default=None)
    tq.add_argument("--proof-mpa", default=None)
    tq.add_argument("--yield-mpa", default=None)
    tq.add_argument("--max-proof-util", default="0.90")
    tq.add_argument("--min-preload", default=None)
    tq.add_argument("--tool-range-only", action="store_true")
    tq.add_argument("--mu-thread-min", default=None)
    tq.add_argument("--mu-thread-max", default=None)
    tq.add_argument("--mu-head-min", default=None)
    tq.add_argument("--mu-head-max", default=None)
    tq.add_argument("--pitch", default=None)
    tq.add_argument("--d2", default=None)
    tq.add_argument("--d-km", default=None)
    tq.add_argument("--d0", default=None)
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
                if k not in ("status", "reasons", "notes", "schema_version"):
                    print(f"  {k}: {v}")
            for r in payload.get("reasons", []):
                print(f"  REASON: {r}")
    return EXIT_CODES[payload["status"]]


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
        if ns.input is not None and ns.cmd is not None:
            return _emit_error(as_json, "INVALID_ARGS", "Cannot combine --input batch file with a subcommand")
        if ns.input is not None:
            text = sys.stdin.read() if ns.input == "-" else Path(ns.input).read_text(encoding="utf-8")
            raw = _loads_exact(text)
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
                edge_dist_mm=_parse_cli_decimal(ns.edge_dist, "--edge-dist"),
                clear_dist_lc_mm=_parse_cli_decimal(ns.clear_dist_lc, "--clear-dist-lc"),
                f_u_mpa=_parse_cli_decimal(ns.fu_mpa, "--fu-mpa"),
                tearout_safety_factor=_parse_cli_decimal(ns.tearout_sf, "--tearout-sf"),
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
                min_runout_pitches=_parse_cli_decimal(ns.min_runout_pitches, "--min-runout-pitches"),
                tap_chamfer_form=ns.tap_chamfer_form,
                chip_clearance_mm=_parse_cli_decimal(ns.chip_clearance, "--chip-clearance"),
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
                top_edge_radius_max_mm=_parse_cli_decimal(ns.top_edge_radius, "--top-edge-radius"),
                draft_deg=_parse_cli_decimal(ns.draft_deg, "--draft-deg"),
                gland_type=ns.gland_type,
                id_stretch_pct=_parse_cli_decimal(ns.id_stretch_pct, "--id-stretch-pct"),
                thermal_vol_change_pct=_parse_cli_decimal(ns.thermal_vol_change_pct, "--thermal-vol-change-pct"),
                fluid_swell_pct=_parse_cli_decimal(ns.fluid_swell_pct, "--fluid-swell-pct"),
                pressure_mpa=_parse_cli_decimal(ns.pressure_mpa, "--pressure-mpa"),
                has_backup_ring=ns.has_backup_ring,
                max_allowable_extrusion_gap_mm=_parse_cli_decimal(
                    ns.max_allowable_extrusion_gap, "--max-allowable-extrusion-gap"
                ),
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
                tool_error_pct=_parse_cli_decimal(ns.tool_error_pct, "--tool-error-pct"),
                prevailing_torque_min_nm=_parse_cli_decimal(ns.prevailing_torque_min, "--prevailing-torque-min"),
                prevailing_torque_max_nm=_parse_cli_decimal(ns.prevailing_torque_max, "--prevailing-torque-max"),
                preload_loss_n=_parse_cli_decimal(ns.preload_loss, "--preload-loss"),
                stress_area_mm2=_parse_cli_decimal(ns.stress_area, "--stress-area"),
                proof_strength_mpa=_parse_cli_decimal(ns.proof_mpa, "--proof-mpa"),
                yield_strength_mpa=_parse_cli_decimal(ns.yield_mpa, "--yield-mpa"),
                max_proof_utilization=_parse_cli_decimal(ns.max_proof_util, "--max-proof-util"),
                min_required_preload_n=_parse_cli_decimal(ns.min_preload, "--min-preload"),
                tool_range_only=ns.tool_range_only,
                mu_thread_min=_parse_cli_decimal(ns.mu_thread_min, "--mu-thread-min"),
                mu_thread_max=_parse_cli_decimal(ns.mu_thread_max, "--mu-thread-max"),
                mu_head_min=_parse_cli_decimal(ns.mu_head_min, "--mu-head-min"),
                mu_head_max=_parse_cli_decimal(ns.mu_head_max, "--mu-head-max"),
                pitch_mm=_parse_cli_decimal(ns.pitch, "--pitch"),
                d2_mm=_parse_cli_decimal(ns.d2, "--d2"),
                d_km_mm=_parse_cli_decimal(ns.d_km, "--d-km"),
                d0_mm=_parse_cli_decimal(ns.d0, "--d0"),
            )
        else:
            return _emit_error(
                as_json,
                "INVALID_ARGS",
                "Provide --input <batch.json|-> or one of: bearing-wall, blind-tap, oring-groove, bolt-torque",
            )
    except FileNotFoundError as exc:
        return _emit_error(as_json, "MISSING_FILE", str(exc))
    except OSError as exc:
        return _emit_error(as_json, "IO_ERROR", str(exc))
    except _JSONFormatError as exc:
        return _emit_error(as_json, "INVALID_JSON", str(exc))
    except (ValueError, InvalidOperation, KeyError, TypeError) as exc:
        return _emit_error(as_json, "SCHEMA_ERROR", str(exc))

    return _emit(payload, as_json)


if __name__ == "__main__":
    raise SystemExit(main())

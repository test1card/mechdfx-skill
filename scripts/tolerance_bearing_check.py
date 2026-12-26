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
import difflib
import inspect
import json
import math
import numbers
import sys
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import triad_contract as tc  # noqa: E402

SCHEMA_VERSION = "1.0"
CHECK_NAME = "tolerance_bearing"
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schemas" / "tolerance_batch.schema.json"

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

ORING_GLAND_TYPES = ("face", "radial", "piston", "rod", "dovetail")
ORING_CORNER_COUNTS = (0, 2, 4)
INSERT_TYPES = ("none", "wire_sti", "key_locking")
SPRING_KINDS = ("disc_din2092", "helical", "leaf_beam")
LEAF_SUPPORT_CONDITIONS = ("simply_supported", "clamped_clamped", "cantilever")
CATALOG_STANDARDS = ("ISO_4762", "DIN_2093")
PIN_B_KINDS = ("round", "diamond", "slotted")
STACK_ARRANGEMENTS = (
    "head_on_washer_on_spring",
    "head_on_spring",
    "inner_to_hole",
    "outer_to_hole",
    "<<>>",
    "<>",
    ">>",
)

# Verified ISO 261 coarse thread + ISO 4762 (DIN 912) SHCS + ISO 273 medium clearance hole geometry (mm)
# Fields: (d_nom, pitch, d_k_head, k_head_nom, d_w_min, d_h_med, standard_lengths_mm)
ISO_METRIC_PRESETS: dict[str, dict[str, Any]] = {
    "M1.6": {"d": Decimal("1.6"), "P": Decimal("0.35"), "d_k": Decimal("3.0"), "k_head": Decimal("1.6"), "d_w_min": Decimal("2.72"), "d_h_med": Decimal("1.8"), "lengths": (3, 4, 5, 6, 8, 10, 12, 16)},
    "M2":   {"d": Decimal("2.0"), "P": Decimal("0.40"), "d_k": Decimal("3.8"), "k_head": Decimal("2.0"), "d_w_min": Decimal("3.48"), "d_h_med": Decimal("2.4"), "lengths": (3, 4, 5, 6, 8, 10, 12, 16, 20)},
    "M2.5": {"d": Decimal("2.5"), "P": Decimal("0.45"), "d_k": Decimal("4.5"), "k_head": Decimal("2.5"), "d_w_min": Decimal("4.18"), "d_h_med": Decimal("2.9"), "lengths": (4, 5, 6, 8, 10, 12, 16, 20, 25)},
    "M3":   {"d": Decimal("3.0"), "P": Decimal("0.50"), "d_k": Decimal("5.5"), "k_head": Decimal("3.0"), "d_w_min": Decimal("5.07"), "d_h_med": Decimal("3.4"), "lengths": (4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40)},
    "M4":   {"d": Decimal("4.0"), "P": Decimal("0.70"), "d_k": Decimal("7.0"), "k_head": Decimal("4.0"), "d_w_min": Decimal("6.53"), "d_h_med": Decimal("4.5"), "lengths": (5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40, 45, 50)},
    "M5":   {"d": Decimal("5.0"), "P": Decimal("0.80"), "d_k": Decimal("8.5"), "k_head": Decimal("5.0"), "d_w_min": Decimal("8.03"), "d_h_med": Decimal("5.5"), "lengths": (6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40, 45, 50, 55, 60)},
    "M6":   {"d": Decimal("6.0"), "P": Decimal("1.00"), "d_k": Decimal("10.0"), "k_head": Decimal("6.0"), "d_w_min": Decimal("9.38"), "d_h_med": Decimal("6.6"), "lengths": (8, 10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80)},
    "M8":   {"d": Decimal("8.0"), "P": Decimal("1.25"), "d_k": Decimal("13.0"), "k_head": Decimal("8.0"), "d_w_min": Decimal("12.33"), "d_h_med": Decimal("9.0"), "lengths": (10, 12, 14, 16, 18, 20, 22, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100)},
    "M10":  {"d": Decimal("10.0"), "P": Decimal("1.50"), "d_k": Decimal("16.0"), "k_head": Decimal("10.0"), "d_w_min": Decimal("15.33"), "d_h_med": Decimal("11.0"), "lengths": (12, 16, 20, 22, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100, 110, 120)},
    "M12":  {"d": Decimal("12.0"), "P": Decimal("1.75"), "d_k": Decimal("18.0"), "k_head": Decimal("12.0"), "d_w_min": Decimal("17.23"), "d_h_med": Decimal("13.5"), "lengths": (16, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100, 110, 120, 130, 140, 150)},
    "M14":  {"d": Decimal("14.0"), "P": Decimal("2.00"), "d_k": Decimal("21.0"), "k_head": Decimal("14.0"), "d_w_min": Decimal("20.17"), "d_h_med": Decimal("15.5"), "lengths": (20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100, 110, 120, 130, 140, 150)},
    "M16":  {"d": Decimal("16.0"), "P": Decimal("2.00"), "d_k": Decimal("24.0"), "k_head": Decimal("16.0"), "d_w_min": Decimal("23.17"), "d_h_med": Decimal("17.5"), "lengths": (25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100, 110, 120, 130, 140, 150, 160, 180, 200)},
    "M20":  {"d": Decimal("20.0"), "P": Decimal("2.50"), "d_k": Decimal("30.0"), "k_head": Decimal("20.0"), "d_w_min": Decimal("28.87"), "d_h_med": Decimal("22.0"), "lengths": (30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100, 110, 120, 130, 140, 150, 160, 180, 200)},
    "M24":  {"d": Decimal("24.0"), "P": Decimal("3.00"), "d_k": Decimal("36.0"), "k_head": Decimal("24.0"), "d_w_min": Decimal("34.81"), "d_h_med": Decimal("26.0"), "lengths": (40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100, 110, 120, 130, 140, 150, 160, 180, 200)},
}

# Verified DIN 2093 / EN 16983 disc spring standard catalog subset (Series A/B/C, D_e = 8..100 mm)
# Standard DIN 2093 begins strictly at D_e = 8.0 mm (smaller sizes like A6.3/C6.3 are non-standard/fabricated).
# Key: (series, De_mm_str) -> (Di_mm, t_mm, l0_mm)
DIN_2093_CATALOG: dict[tuple[str, str], tuple[Decimal, Decimal, Decimal]] = {
    ("A", "8"):    (Decimal("4.2"), Decimal("0.4"), Decimal("0.60")),
    ("B", "8"):    (Decimal("4.2"), Decimal("0.3"), Decimal("0.55")),
    ("C", "8"):    (Decimal("4.2"), Decimal("0.2"), Decimal("0.45")),
    ("A", "10"):   (Decimal("5.2"), Decimal("0.5"), Decimal("0.75")),
    ("B", "10"):   (Decimal("5.2"), Decimal("0.4"), Decimal("0.70")),
    ("C", "10"):   (Decimal("5.2"), Decimal("0.25"), Decimal("0.55")),
    ("A", "12.5"): (Decimal("6.2"), Decimal("0.7"), Decimal("1.00")),
    ("B", "12.5"): (Decimal("6.2"), Decimal("0.5"), Decimal("0.85")),
    ("C", "12.5"): (Decimal("6.2"), Decimal("0.35"), Decimal("0.80")),
    ("A", "14"):   (Decimal("7.2"), Decimal("0.8"), Decimal("1.10")),
    ("B", "14"):   (Decimal("7.2"), Decimal("0.5"), Decimal("0.90")),
    ("C", "14"):   (Decimal("7.2"), Decimal("0.35"), Decimal("0.80")),
    ("A", "16"):   (Decimal("8.2"), Decimal("0.9"), Decimal("1.25")),
    ("B", "16"):   (Decimal("8.2"), Decimal("0.6"), Decimal("1.05")),
    ("C", "16"):   (Decimal("8.2"), Decimal("0.4"), Decimal("0.90")),
    ("A", "18"):   (Decimal("9.2"), Decimal("1.0"), Decimal("1.40")),
    ("B", "18"):   (Decimal("9.2"), Decimal("0.7"), Decimal("1.20")),
    ("C", "18"):   (Decimal("9.2"), Decimal("0.45"), Decimal("1.05")),
    ("A", "20"):   (Decimal("10.2"), Decimal("1.1"), Decimal("1.55")),
    ("B", "20"):   (Decimal("10.2"), Decimal("0.8"), Decimal("1.35")),
    ("C", "20"):   (Decimal("10.2"), Decimal("0.5"), Decimal("1.15")),
    ("A", "22.5"): (Decimal("11.2"), Decimal("1.25"), Decimal("1.75")),
    ("B", "22.5"): (Decimal("11.2"), Decimal("0.8"), Decimal("1.45")),
    ("C", "22.5"): (Decimal("11.2"), Decimal("0.6"), Decimal("1.40")),
    ("A", "25"):   (Decimal("12.2"), Decimal("1.5"), Decimal("2.05")),
    ("B", "25"):   (Decimal("12.2"), Decimal("0.9"), Decimal("1.60")),
    ("C", "25"):   (Decimal("12.2"), Decimal("0.7"), Decimal("1.60")),
    ("A", "28"):   (Decimal("14.2"), Decimal("1.5"), Decimal("2.15")),
    ("B", "28"):   (Decimal("14.2"), Decimal("1.0"), Decimal("1.80")),
    ("C", "28"):   (Decimal("14.2"), Decimal("0.8"), Decimal("1.80")),
    ("A", "31.5"): (Decimal("16.3"), Decimal("1.75"), Decimal("2.45")),
    ("B", "31.5"): (Decimal("16.3"), Decimal("1.25"), Decimal("2.15")),
    ("C", "31.5"): (Decimal("16.3"), Decimal("0.8"), Decimal("1.85")),
    ("A", "35.5"): (Decimal("18.3"), Decimal("2.0"), Decimal("2.80")),
    ("B", "35.5"): (Decimal("18.3"), Decimal("1.25"), Decimal("2.25")),
    ("C", "35.5"): (Decimal("18.3"), Decimal("0.9"), Decimal("2.05")),
    ("A", "40"):   (Decimal("20.4"), Decimal("2.25"), Decimal("3.15")),
    ("B", "40"):   (Decimal("20.4"), Decimal("1.5"), Decimal("2.65")),
    ("C", "40"):   (Decimal("20.4"), Decimal("1.0"), Decimal("2.30")),
    ("A", "45"):   (Decimal("22.4"), Decimal("2.5"), Decimal("3.50")),
    ("B", "45"):   (Decimal("22.4"), Decimal("1.75"), Decimal("3.05")),
    ("C", "45"):   (Decimal("22.4"), Decimal("1.25"), Decimal("2.85")),
    ("A", "50"):   (Decimal("25.4"), Decimal("3.0"), Decimal("4.10")),
    ("B", "50"):   (Decimal("25.4"), Decimal("2.0"), Decimal("3.40")),
    ("C", "50"):   (Decimal("25.4"), Decimal("1.25"), Decimal("2.85")),
    ("A", "56"):   (Decimal("28.5"), Decimal("3.0"), Decimal("4.30")),
    ("B", "56"):   (Decimal("28.5"), Decimal("2.0"), Decimal("3.60")),
    ("C", "56"):   (Decimal("28.5"), Decimal("1.5"), Decimal("3.45")),
    ("A", "63"):   (Decimal("31.5"), Decimal("3.5"), Decimal("4.90")),
    ("B", "63"):   (Decimal("31.5"), Decimal("2.5"), Decimal("4.25")),
    ("C", "63"):   (Decimal("31.5"), Decimal("1.8"), Decimal("4.15")),
    ("A", "71"):   (Decimal("36.0"), Decimal("4.0"), Decimal("5.60")),
    ("B", "71"):   (Decimal("36.0"), Decimal("2.5"), Decimal("4.50")),
    ("C", "71"):   (Decimal("36.0"), Decimal("2.0"), Decimal("4.60")),
    ("A", "80"):   (Decimal("41.0"), Decimal("4.0"), Decimal("6.20")),
    ("B", "80"):   (Decimal("41.0"), Decimal("3.0"), Decimal("5.30")),
    ("C", "80"):   (Decimal("41.0"), Decimal("2.25"), Decimal("5.20")),
    ("A", "90"):   (Decimal("46.0"), Decimal("5.0"), Decimal("7.00")),
    ("B", "90"):   (Decimal("46.0"), Decimal("3.5"), Decimal("6.00")),
    ("C", "90"):   (Decimal("46.0"), Decimal("2.5"), Decimal("5.70")),
    ("A", "100"):  (Decimal("51.0"), Decimal("6.0"), Decimal("8.20")),
    ("B", "100"):  (Decimal("51.0"), Decimal("3.5"), Decimal("6.30")),
    ("C", "100"):  (Decimal("51.0"), Decimal("2.7"), Decimal("6.20")),
}


def _validate_allowed_keys(obj: dict[str, Any], allowed: set[str], context: str) -> None:
    extra = sorted(set(obj.keys()) - allowed)
    if not extra:
        return
    hints = []
    allowed_sorted = sorted(allowed)
    for k in extra:
        close = difflib.get_close_matches(k, allowed_sorted, n=1, cutoff=0.5)
        hints.append(f"{k!r} (did you mean {close[0]!r}?)" if close else repr(k))
    raise ValueError(
        f"{context}: unknown key(s) {', '.join(hints)}; allowed keys: {allowed_sorted}"
    )


def _print_schema() -> int:
    if not SCHEMA_FILE.is_file():
        raise FileNotFoundError(f"Schema file not found: {SCHEMA_FILE}")
    print(SCHEMA_FILE.read_text(encoding="utf-8"), end="")
    return 0


def _iso724_thread_geometry(d_f: Fraction, p_f: Fraction) -> tuple[Fraction, Fraction, Fraction, Fraction]:
    """Exact rational approximations (conservative) of ISO 724 d2, d3, d_s, A_s (mm, mm^2)."""
    # d2 = d - (3*sqrt(3)/8)*P ; d3 = d - (17*sqrt(3)/24)*P
    sq3 = (SQRT3_LO + SQRT3_HI) / 2
    d2 = d_f - (Fraction(3, 8) * sq3) * p_f
    d3 = d_f - (Fraction(17, 24) * sq3) * p_f
    d_s = (d2 + d3) / 2
    a_s = ((PI_LO + PI_HI) / 8) * d_s * d_s
    return d2, d3, d_s, a_s


def _ln_bounds(val: Fraction) -> tuple[Fraction, Fraction]:
    """Rigorous rational bracket (lo, hi) for ln(val) with val > 1 via 60-digit Decimal."""
    if val <= 0:
        raise ValueError("ln argument must be > 0")
    with localcontext() as ctx:
        ctx.prec = 60
        d = Decimal(val.numerator) / Decimal(val.denominator)
        r = d.ln()
        eps = Decimal("1e-45") * (abs(r) + Decimal(1))
        lo = Fraction(r - eps)
        hi = Fraction(r + eps)
    return lo, hi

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
                elif f_val > 0 and f_u_mpa is None:
                    statuses.append("INCONCLUSIVE")
                    reasons.append(
                        f"Nonzero load ({float(f_val):.1f} N; bearing stress {float(sigma_hi):.4g} MPa) supplied "
                        "without allowable_bearing_mpa (cannot verify bearing strength)."
                    )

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
            # T2: physical consistency bound — clear edge distance L_c for a round hole >= d_proj cannot exceed e - d_proj/2!
            if e_f is not None and lc_f is not None and lc_f > e_f - dp / 2:
                raise ValueError(
                    f"Inconsistent lug geometry: clear_dist_lc_mm ({float(lc_f):.4g} mm) exceeds "
                    f"geometric upper bound edge_dist_mm - d_proj_mm/2 ({float(e_f - dp / 2):.4g} mm)."
                )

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
    nominal_dia_mm: Any,
    drill_depth_max_mm: Any = None,
    drill_depth_min_mm: Any = None,
    tap_drill_dia_mm: Any = None,
    insert_type: str = "none",
    insert_outer_major_dia_mm: Any = None,
    boss_od_mm: Any = None,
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
    bolt_length_min_mm: Any = None,
    bolt_length_max_mm: Any = None,
    clamped_stack_min_mm: Any = None,
    clamped_stack_max_mm: Any = None,
    radial_center_to_edge_min_mm: Any = None,
    min_radial_wall_mm: Any = None,
    counterbore_or_washer_od_max_mm: Any = None,
    adjacent_fillet_or_weld_leg_mm: Any = 0,
    through_tap: bool = False,
    backside_clearance_to_obstacle_mm: Any = None,
    sealed_or_vacuum: bool = False,
    vented: bool = False,
    wall_only: bool = False,
) -> dict[str, Any]:
    """Check blind/through tapped hole wall, STI inserts, bolt stack bottoming, radial wall, and venting."""
    inc_pt = _require_bool(include_drill_point, "include_drill_point")
    sealed = _require_bool(sealed_or_vacuum, "sealed_or_vacuum")
    is_vented = _require_bool(vented, "vented")
    w_only = _require_bool(wall_only, "wall_only")
    is_through = _require_bool(through_tap, "through_tap")

    if not isinstance(insert_type, str) or insert_type not in INSERT_TYPES:
        raise ValueError(f"insert_type must be one of {list(INSERT_TYPES)}")

    thick = _to_fraction(part_thickness_min_mm, "part_thickness_min_mm")
    dia = _to_fraction(nominal_dia_mm, "nominal_dia_mm")
    chip_clr = _to_fraction(chip_clearance_mm, "chip_clearance_mm")
    fillet_leg = _to_fraction(adjacent_fillet_or_weld_leg_mm, "adjacent_fillet_or_weld_leg_mm")
    if thick <= 0 or dia <= 0:
        raise ValueError("part_thickness_min_mm and nominal_dia_mm must be > 0")
    if chip_clr < 0 or fillet_leg < 0:
        raise ValueError("chip_clearance_mm and adjacent_fillet_or_weld_leg_mm must be >= 0")

    if insert_type != "none":
        if insert_outer_major_dia_mm is None:
            raise ValueError(f"insert_type={insert_type!r} requires insert_outer_major_dia_mm > nominal_dia_mm")
        eff_major_dia = _to_fraction(insert_outer_major_dia_mm, "insert_outer_major_dia_mm")
        if eff_major_dia <= dia:
            raise ValueError("insert_outer_major_dia_mm must be > nominal_dia_mm for threaded inserts")
    else:
        if insert_outer_major_dia_mm is not None:
            raise ValueError("insert_outer_major_dia_mm requires insert_type != 'none'")
        eff_major_dia = dia

    if not is_through and drill_depth_max_mm is None:
        raise ValueError("drill_depth_max_mm is required when through_tap=false")
    depth = _to_fraction(drill_depth_max_mm, "drill_depth_max_mm") if drill_depth_max_mm is not None else thick
    if depth <= 0:
        raise ValueError("drill_depth_max_mm must be > 0")
    if drill_depth_min_mm is not None:
        depth_min = _to_fraction(drill_depth_min_mm, "drill_depth_min_mm")
        if depth_min <= 0 or depth_min > depth:
            raise ValueError("Require 0 < drill_depth_min_mm <= drill_depth_max_mm")
    else:
        depth_min = depth

    cone_lo = cone_hi = Fraction(0)
    drill_point_basis = "omitted"
    if not is_through and inc_pt:
        ang = _to_fraction(point_angle_deg, "point_angle_deg")
        tan_lo, tan_hi = _tan_half_angle_bounds(ang)
        if tap_drill_dia_mm is not None:
            td = _to_fraction(tap_drill_dia_mm, "tap_drill_dia_mm")
            if td <= 0 or td >= eff_major_dia:
                raise ValueError(
                    f"tap_drill_dia_mm ({float(td):.4g}) must satisfy 0 < tap_drill_dia_mm < "
                    f"{'insert_outer_major_dia_mm' if insert_type != 'none' else 'nominal_dia_mm'} ({float(eff_major_dia):.4g})"
                )
            drill_point_basis = "sti_tap_drill_dia" if insert_type != "none" else "tap_drill_dia"
        else:
            td = eff_major_dia
            drill_point_basis = "conservative_insert_major_dia" if insert_type != "none" else "conservative_nominal_dia"
        cone_lo = td / (2 * tan_hi)
        cone_hi = td / (2 * tan_lo)
        if cone_lo <= 0:
            raise ValueError("Computed non-positive drill point cone height")
    elif tap_drill_dia_mm is not None:
        td = _to_fraction(tap_drill_dia_mm, "tap_drill_dia_mm")
        if td <= 0 or td >= eff_major_dia:
            raise ValueError(
                f"tap_drill_dia_mm ({float(td):.4g}) must satisfy 0 < tap_drill_dia_mm < "
                f"{'insert_outer_major_dia_mm' if insert_type != 'none' else 'nominal_dia_mm'} ({float(eff_major_dia):.4g})"
            )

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
        min_wall = max(Fraction(3, 2), eff_major_dia / 2)
        rem_wall_basis = (
            "baseline_heuristic_max_1.5mm_0.5D_insert"
            if insert_type != "none"
            else "baseline_heuristic_max_1.5mm_0.5D"
        )

    status = "PASS"
    reasons: list[str] = []
    notes: list[str] = []

    if not is_through:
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
    else:
        notes.append("through_tap=true: blind bottom remaining-wall and drill-cone checks skipped.")

    # Boss OD check for threaded inserts (wire_sti >= 2*D_nom; key_locking >= 1.5*D_ext)
    if boss_od_mm is not None:
        b_od = _to_fraction(boss_od_mm, "boss_od_mm")
        if b_od <= 0:
            raise ValueError("boss_od_mm must be > 0")
        if insert_type == "wire_sti":
            req_boss = 2 * dia
        elif insert_type == "key_locking":
            req_boss = Fraction(3, 2) * eff_major_dia
        else:
            req_boss = max(eff_major_dia + 3, 2 * eff_major_dia)
        if b_od < req_boss:
            status = "FAIL"
            reasons.append(
                f"Boss OD {float(b_od):.4g} mm < minimum {float(req_boss):.4g} mm for insert_type={insert_type!r}."
            )

    # Radial wall / counterbore / fillet / weld leg clearance check (U3)
    radial_out: dict[str, Any] | None = None
    if radial_center_to_edge_min_mm is not None:
        r_edge = _to_fraction(radial_center_to_edge_min_mm, "radial_center_to_edge_min_mm")
        if r_edge <= 0:
            raise ValueError("radial_center_to_edge_min_mm must be > 0")
        if min_radial_wall_mm is not None:
            req_rad_wall = _to_fraction(min_radial_wall_mm, "min_radial_wall_mm")
            if req_rad_wall < 0:
                raise ValueError("min_radial_wall_mm must be >= 0")
        elif insert_type == "wire_sti":
            req_rad_wall = max(Fraction(3, 2), dia / 2)
        elif insert_type == "key_locking":
            req_rad_wall = max(Fraction(3, 2), eff_major_dia / 2)
        else:
            req_rad_wall = max(Fraction(3, 2), eff_major_dia / 2)
        thread_rad_wall = r_edge - eff_major_dia / 2
        radial_out = {
            "radial_center_to_edge_min_mm": _dec_to_float(r_edge),
            "thread_radial_wall_mm": _dec_to_float(thread_rad_wall),
            "min_radial_wall_mm": _dec_to_float(req_rad_wall),
            "adjacent_fillet_or_weld_leg_mm": _dec_to_float(fillet_leg),
        }
        if thread_rad_wall < req_rad_wall:
            status = "FAIL"
            reasons.append(
                f"Radial wall outside thread {float(thread_rad_wall):.4g} mm < required {float(req_rad_wall):.4g} mm."
            )
        if counterbore_or_washer_od_max_mm is not None:
            cb_od = _to_fraction(counterbore_or_washer_od_max_mm, "counterbore_or_washer_od_max_mm")
            if cb_od <= 0:
                raise ValueError("counterbore_or_washer_od_max_mm must be > 0")
            cb_edge_clr = r_edge - cb_od / 2 - fillet_leg
            radial_out["counterbore_or_washer_od_max_mm"] = _dec_to_float(cb_od)
            radial_out["washer_or_counterbore_edge_clearance_mm"] = _dec_to_float(cb_edge_clr)
            if cb_edge_clr < 0:
                status = "FAIL"
                reasons.append(
                    f"Counterbore/washer OD {float(cb_od):.4g} mm encroaches on part edge or fillet/weld leg "
                    f"(clearance {float(cb_edge_clr):.4g} mm < 0)."
                )
    elif counterbore_or_washer_od_max_mm is not None:
        raise ValueError("counterbore_or_washer_od_max_mm requires radial_center_to_edge_min_mm")

    if not is_through:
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
        usable_thread_depth = depth_min - runout_total
        if usable_thread_depth <= 0:
            status = "FAIL"
            reasons.append(
                f"Total thread runout + chip clearance {float(runout_total):.6g} mm leaves no usable full-thread "
                f"depth inside drill_depth_min_mm {float(depth_min):.6g} mm."
            )
    else:
        chamfer_runout = Fraction(0)
        runout_total = Fraction(0)
        runout_basis = "through_tap_no_blind_runout"
        usable_thread_depth = thick

    # Full bolted-stack worst-case engagement & bottoming / backside protrusion (U3)
    stack_vals = (bolt_length_min_mm, bolt_length_max_mm, clamped_stack_min_mm, clamped_stack_max_mm)
    stack_out: dict[str, Any] | None = None
    eng_from_stack_min: Fraction | None = None
    if any(v is not None for v in stack_vals):
        if not all(v is not None for v in stack_vals):
            raise ValueError(
                "Full bolted-stack check requires all 4 parameters together: "
                "bolt_length_min_mm, bolt_length_max_mm, clamped_stack_min_mm, clamped_stack_max_mm"
            )
        bl_min = _to_fraction(bolt_length_min_mm, "bolt_length_min_mm")
        bl_max = _to_fraction(bolt_length_max_mm, "bolt_length_max_mm")
        cs_min = _to_fraction(clamped_stack_min_mm, "clamped_stack_min_mm")
        cs_max = _to_fraction(clamped_stack_max_mm, "clamped_stack_max_mm")
        if bl_min <= 0 or bl_max < bl_min or cs_min < 0 or cs_max < cs_min:
            raise ValueError("Require 0 < bolt_length_min <= bolt_length_max and 0 <= clamped_stack_min <= clamped_stack_max")
        eng_from_stack_min = bl_min - cs_max
        eng_from_stack_max = bl_max - cs_min
        protrusion_max = max(Fraction(0), eng_from_stack_max - thick)
        stack_out = {
            "bolt_length_range_mm": [_dec_to_float(bl_min), _dec_to_float(bl_max)],
            "clamped_stack_range_mm": [_dec_to_float(cs_min), _dec_to_float(cs_max)],
            "worst_case_min_engagement_mm": _dec_to_float(eng_from_stack_min),
            "worst_case_max_penetration_mm": _dec_to_float(eng_from_stack_max),
            "backside_protrusion_max_mm": _dec_to_float(protrusion_max) if is_through else 0.0,
        }
        if eng_from_stack_min <= 0:
            status = "FAIL"
            reasons.append(
                f"Shortest bolt ({float(bl_min):.4g} mm) does not reach thread through thickest stack "
                f"({float(cs_max):.4g} mm): min engagement = {float(eng_from_stack_min):.4g} mm <= 0."
            )
        if not is_through and eng_from_stack_max > usable_thread_depth:
            status = "FAIL"
            reasons.append(
                f"Longest bolt on thinnest stack penetrates {float(eng_from_stack_max):.4g} mm > usable full-thread "
                f"depth {float(usable_thread_depth):.4g} mm — bolt bottoms in thread runout before clamping."
            )
        if is_through and backside_clearance_to_obstacle_mm is not None:
            bs_clr = _to_fraction(backside_clearance_to_obstacle_mm, "backside_clearance_to_obstacle_mm")
            if bs_clr < 0:
                raise ValueError("backside_clearance_to_obstacle_mm must be >= 0")
            stack_out["backside_clearance_to_obstacle_mm"] = _dec_to_float(bs_clr)
            if protrusion_max >= bs_clr:
                status = "FAIL"
                reasons.append(
                    f"Through-bolt tail protrudes {float(protrusion_max):.4g} mm >= backside clearance "
                    f"{float(bs_clr):.4g} mm — strikes adjacent component."
                )
    elif backside_clearance_to_obstacle_mm is not None:
        raise ValueError(
            "backside_clearance_to_obstacle_mm requires full bolted-stack lengths "
            "(bolt_length_min/max_mm and clamped_stack_min/max_mm)"
        )

    engagement_out = None
    # T1: NEVER let optimistic manual thread_engagement_min_mm override a smaller worst-case bolted-stack minimum!
    manual_eng_f = (
        _to_fraction(thread_engagement_min_mm, "thread_engagement_min_mm")
        if thread_engagement_min_mm is not None
        else None
    )
    if manual_eng_f is not None and manual_eng_f <= 0:
        raise ValueError("thread_engagement_min_mm must be > 0")
    if manual_eng_f is not None and eng_from_stack_min is not None:
        if manual_eng_f > eng_from_stack_min:
            status = "FAIL"
            reasons.append(
                f"Contradictory manual thread_engagement_min_mm ({float(manual_eng_f):.4g} mm) exceeds "
                f"worst-case bolted-stack minimum engagement ({float(eng_from_stack_min):.4g} mm)."
            )
        eng_resolved: Fraction | None = min(manual_eng_f, eng_from_stack_min)
    elif manual_eng_f is not None:
        eng_resolved = manual_eng_f
    else:
        eng_resolved = eng_from_stack_min

    if eng_resolved is not None:
        eng = eng_resolved
        fac = _to_fraction(min_engagement_factor, "min_engagement_factor")
        if fac <= 0:
            raise ValueError("min_engagement_factor must be > 0")
        if is_through:
            eng_effective = min(eng, thick)
        else:
            eng_effective = eng
        req_eng = fac * dia
        engagement_out = {
            "thread_engagement_min_mm": _dec_to_float(eng_effective),
            "required_engagement_mm": _dec_to_float(req_eng),
            "thread_runout_mm": _dec_to_float(runout_total),
            "chamfer_runout_mm": _dec_to_float(chamfer_runout),
            "chip_clearance_mm": _dec_to_float(chip_clr),
            "runout_basis": runout_basis,
            "max_usable_full_thread_mm": _dec_to_float(usable_thread_depth),
        }
        if not is_through and eng_effective > usable_thread_depth:
            status = "FAIL"
            reasons.append(
                f"Thread engagement {float(eng_effective):.6g} mm exceeds usable full-thread depth "
                f"{float(usable_thread_depth):.6g} mm (drill_depth_min {float(depth_min):.6g} - "
                f"runout_total {float(runout_total):.6g} mm)."
            )
        if eng_effective < req_eng:
            status = "FAIL"
            reasons.append(
                f"Thread engagement {float(eng_effective):.6g} mm < {float(fac):.4g}*D ({float(req_eng):.6g} mm)."
            )
    elif not w_only:
        status = _worst_status([status, "INCONCLUSIVE"])
        reasons.append("thread_engagement_min_mm omitted; provide engagement depth, bolt stack lengths, or set wall_only=true.")

    if sealed and not is_vented and not is_through:
        status = "FAIL"
        reasons.append("Blind tapped hole in sealed/vacuum cavity lacks a venting path.")

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "blind_tap",
        "status": status,
        "through_tap": is_through,
        "insert_type": insert_type,
        "effective_major_dia_mm": _dec_to_float(eff_major_dia),
        "part_thickness_min_mm": _dec_to_float(thick),
        "drill_depth_max_mm": None if is_through else _dec_to_float(depth),
        "drill_point_cone_mm": _dec_to_float(cone_hi),
        "drill_point_basis": drill_point_basis,
        "effective_drill_depth_mm": None if is_through else _dec_to_float(eff_depth_hi),
        "remaining_wall_mm": None if is_through else _dec_to_float(rem_wall_lo),
        "min_remaining_wall_mm": None if is_through else _dec_to_float(min_wall),
        "remaining_wall_basis": rem_wall_basis,
        "chip_clearance_mm": _dec_to_float(chip_clr),
        "sealed_or_vacuum": sealed,
        "vented": is_vented,
        "engagement": engagement_out,
        "bolt_stack": stack_out,
        "radial_clearance": radial_out,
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
    if gland_type not in ORING_GLAND_TYPES:
        raise ValueError(f"gland_type must be one of {list(ORING_GLAND_TYPES)}")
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
    if gap < 0 or r_c < 0 or r_top < 0 or _is_bool_like(corner_count) or corner_count not in ORING_CORNER_COUNTS:
        raise ValueError(f"gap >= 0, corner/top radii >= 0, corner_count in {list(ORING_CORNER_COUNTS)}")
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
    # T3: if draft_deg > 0, conservatively taper both side walls inward from w_min (average width = w_min - d_min*tan(draft))
    if draft > 0:
        tan_d_hi = Fraction(math.nextafter(math.tan(math.radians(float(draft))), math.inf))
        tan_d_lo = Fraction(math.nextafter(math.tan(math.radians(float(draft))), -math.inf))
        w_eff_min_lo = w_min - d_min * tan_d_hi
        w_eff_min_hi = w_min - d_min * tan_d_lo
    else:
        w_eff_min_lo = w_eff_min_hi = w_min
    loss_hi = corner_count * (1 - PI_LO / 4) * r_c * r_c
    loss_lo = corner_count * (1 - PI_HI / 4) * r_c * r_c
    a_groove_min_lo = d_min * w_eff_min_lo - loss_hi
    a_groove_min_hi = d_min * w_eff_min_hi - loss_lo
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
    if gland_type == "dovetail":
        statuses.append("INCONCLUSIVE")
        reasons.append(
            "gland_type='dovetail': rectangular groove fill/squeeze screening does not model dovetail throat width, "
            "undercut angle, or retention-lip geometry; verify against Parker ORD 5700 / ISO 3601-2 dovetail table."
        )

    # T3: explicit max_allowable_extrusion_gap_mm is ALWAYS enforced (has_backup_ring never erases an explicit limit breach!)
    if p_mpa is not None and p_mpa > 0 and gap > 0:
        if gap_allow is not None:
            if gap > gap_allow:
                statuses.append("FAIL")
                reasons.append(
                    f"Extrusion gap {float(gap):.4g} mm exceeds max_allowable_extrusion_gap_mm "
                    f"{float(gap_allow):.4g} mm at {float(p_mpa):.4g} MPa; tighten fit, raise Shore A, or upgrade ISO 3601-4 backup ring."
                )
        elif not backup:
            statuses.append("INCONCLUSIVE")
            reasons.append(
                f"Pressure extrusion gap ({float(gap):.4g} mm at {float(p_mpa):.4g} MPa without backup ring) "
                "is unverified: provide max_allowable_extrusion_gap_mm from ISO 3601-2 / elastomer datasheet "
                "(use worst-case eccentric diametral gap and apply 60% reduction for silicone/fluorosilicone)."
            )
        else:
            statuses.append("WARN")
            reasons.append(
                f"has_backup_ring=true at {float(p_mpa):.4g} MPa (gap={float(gap):.4g} mm) without explicit "
                "max_allowable_extrusion_gap_mm for the backup-ring assembly; verify against ISO 3601-4 / vendor chart."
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
    nominal_dia_mm: Any = None,
    iso_metric_preset: str | None = None,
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
    max_allowed_preload_n: Any = None,
    head_bearing_od_mm: Any = None,
    hole_or_spring_id_mm: Any = None,
    allowable_surface_pressure_mpa: Any = None,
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
    """Check bolt torque, ISO 6789-1 error, T_prev, F_loss, ISO 261 presets, max preload, under-head bearing & VDI 2230."""
    tr_only = _require_bool(tool_range_only, "tool_range_only")
    notes: list[str] = []
    preset_info: dict[str, Any] | None = None
    if iso_metric_preset is not None:
        if not isinstance(iso_metric_preset, str) or iso_metric_preset.strip().upper() not in ISO_METRIC_PRESETS:
            raise ValueError(f"iso_metric_preset must be one of {sorted(ISO_METRIC_PRESETS)}")
        pk = iso_metric_preset.strip().upper()
        pdat = ISO_METRIC_PRESETS[pk]
        if nominal_dia_mm is None:
            nominal_dia_mm = pdat["d"]
        else:
            if _to_fraction(nominal_dia_mm, "nominal_dia_mm") != Fraction(pdat["d"]):
                raise ValueError(
                    f"nominal_dia_mm ({nominal_dia_mm}) conflicts with iso_metric_preset {pk!r} (d={pdat['d']} mm)"
                )
        d_p = Fraction(pdat["d"])
        p_p = Fraction(pdat["P"])
        d2_p, d3_p, ds_p, as_p = _iso724_thread_geometry(d_p, p_p)
        dkm_p = (Fraction(pdat["d_w_min"]) + Fraction(pdat["d_h_med"])) / 2
        if pitch_mm is None:
            pitch_mm = p_p
        if d2_mm is None:
            d2_mm = d2_p
        if d0_mm is None:
            d0_mm = ds_p
        if d_km_mm is None:
            d_km_mm = dkm_p
        if stress_area_mm2 is None:
            stress_area_mm2 = as_p
        preset_info = {
            "preset": pk,
            "pitch_mm": round(float(_to_fraction(pitch_mm, "pitch_mm")), 4),
            "d2_mm": round(float(_to_fraction(d2_mm, "d2_mm")), 4),
            "d0_mm": round(float(_to_fraction(d0_mm, "d0_mm")), 4),
            "stress_area_mm2": round(float(_to_fraction(stress_area_mm2, "stress_area_mm2")), 3),
            "d_km_mm": round(float(_to_fraction(d_km_mm, "d_km_mm")), 4),
            "basis": "ISO 261 coarse + ISO 724 + ISO 4762 d_w_min + ISO 273 medium clearance hole (with explicit overrides applied)",
        }
        notes.append(
            f"iso_metric_preset={pk} populated missing geometry using ISO 4762 head + ISO 273 medium hole; "
            "override d_km_mm if using a washer, flange head, or oversized hole."
        )

    if nominal_dia_mm is None:
        raise ValueError("Provide nominal_dia_mm (or iso_metric_preset)")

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

    # VDI 2230-1:2015 separated-friction parameters
    # Note: if iso_metric_preset filled geometry, enter VDI mode only when friction bounds are also supplied.
    mu_fields = (mu_thread_min, mu_thread_max, mu_head_min, mu_head_max)
    geom_fields = (pitch_mm, d2_mm, d_km_mm, d0_mm)
    vdi_mode = any(x is not None for x in mu_fields) or (preset_info is None and any(x is not None for x in geom_fields))
    if vdi_mode and not all(x is not None for x in (*mu_fields, *geom_fields)):
        raise ValueError(
            "VDI 2230 separated-friction mode requires mu_thread_min, mu_thread_max, mu_head_min, mu_head_max "
            "plus pitch_mm, d2_mm, d_km_mm, d0_mm (or iso_metric_preset for the 4 thread/head dimensions)"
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
                raise ValueError(
                    "Lumped-K proof check requires both stress_area_mm2 and one of proof_strength_mpa or yield_strength_mpa"
                )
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

    # Upper preload cap for fragile/soft clamped components or disc springs (U3)
    max_allow_f: Fraction | None = None
    if max_allowed_preload_n is not None:
        max_allow_f = _to_fraction(max_allowed_preload_n, "max_allowed_preload_n")
        if max_allow_f <= 0:
            raise ValueError("max_allowed_preload_n must be > 0")
        if preload_max > max_allow_f:
            statuses.append("FAIL")
            reasons.append(
                f"Max preload {float(preload_max):.1f} N exceeds max_allowed_preload_n {float(max_allow_f):.1f} N "
                "(risk of crushing fragile/soft clamped part or flattening spring stack)."
            )

    # Optional under-head bearing overlap & surface pressure check (VDI 2230 R9)
    under_head_out: dict[str, Any] | None = None
    uh_vals = (head_bearing_od_mm, hole_or_spring_id_mm, allowable_surface_pressure_mpa)
    if any(v is not None for v in uh_vals):
        if head_bearing_od_mm is None or hole_or_spring_id_mm is None:
            raise ValueError("Under-head bearing check requires both head_bearing_od_mm and hole_or_spring_id_mm")
        dw_f = _to_fraction(head_bearing_od_mm, "head_bearing_od_mm")
        dh_f = _to_fraction(hole_or_spring_id_mm, "hole_or_spring_id_mm")
        if dw_f <= 0 or dh_f <= 0:
            raise ValueError("head_bearing_od_mm and hole_or_spring_id_mm must be > 0")
        rad_ov = (dw_f - dh_f) / 2
        under_head_out = {
            "head_bearing_od_mm": _dec_to_float(dw_f),
            "hole_or_spring_id_mm": _dec_to_float(dh_f),
            "radial_overlap_mm": _dec_to_float(rad_ov),
        }
        if rad_ov <= 0:
            statuses.append("FAIL")
            reasons.append(
                f"Under-head bearing failure: head_bearing_od_mm ({float(dw_f):.3g}) <= "
                f"hole_or_spring_id_mm ({float(dh_f):.3g}) — bolt head pulls through or loses bearing seat."
            )
        else:
            area_lo = (PI_LO / 4) * (dw_f * dw_f - dh_f * dh_f)
            area_hi = (PI_HI / 4) * (dw_f * dw_f - dh_f * dh_f)
            p_max_hi = preload_max / area_lo
            p_max_lo = preload_max / area_hi
            under_head_out["bearing_area_mm2"] = _dec_to_float(area_lo)
            under_head_out["surface_pressure_max_mpa"] = _dec_to_float(p_max_hi)
            if allowable_surface_pressure_mpa is not None:
                p_allow = _to_fraction(allowable_surface_pressure_mpa, "allowable_surface_pressure_mpa")
                if p_allow <= 0:
                    raise ValueError("allowable_surface_pressure_mpa must be > 0")
                under_head_out["allowable_surface_pressure_mpa"] = _dec_to_float(p_allow)
                if p_max_lo > p_allow:
                    statuses.append("FAIL")
                    reasons.append(
                        f"Under-head surface pressure {float(p_max_hi):.1f} MPa exceeds allowable "
                        f"{float(p_allow):.1f} MPa (VDI 2230 R9 crushing risk; add hardened washer)."
                    )
                elif p_max_hi > p_allow:
                    statuses.append("INCONCLUSIVE")
                    reasons.append("Under-head surface pressure straddles allowable limit within pi bracket.")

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
        "iso_metric_preset": preset_info,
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
        "max_allowed_preload_n": _dec_to_float(max_allow_f) if max_allow_f is not None else None,
        "under_head_bearing": under_head_out,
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


def _fmt_catalog_num(val: Fraction) -> str:
    d = Decimal(val.numerator) / Decimal(val.denominator)
    s = format(d.normalize(), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def check_fastener_and_spring_stack(
    *,
    catalog_standard: str | None = None,
    iso_metric_size: str | None = None,
    bolt_length_mm: Any = None,
    cad_head_height_mm: Any = None,
    cad_head_dia_mm: Any = None,
    din_2093_series: str | None = None,
    spring_kind: str | None = None,
    spring_od_mm: Any = None,
    spring_id_mm: Any = None,
    spring_thickness_mm: Any = None,
    spring_free_height_mm: Any = None,
    youngs_modulus_mpa: Any = 206000,
    poisson_ratio: Any = Fraction(3, 10),
    n_parallel: int = 1,
    n_series: int = 1,
    max_flat_force_fraction: Any = Fraction(4, 5),
    max_deflection_fraction: Any = Fraction(3, 4),
    work_deflection_mm: Any = None,
    applied_force_max_n: Any = None,
    has_guide_element: bool | None = None,
    solid_length_mm: Any = None,
    compressed_length_min_mm: Any = None,
    clash_allowance_mm: Any = 0,
    support_condition: str | None = None,
    clear_span_mm: Any = None,
    beam_width_mm: Any = None,
    beam_thickness_mm: Any = None,
    allowable_bending_stress_mpa: Any = None,
    head_od_mm: Any = None,
    washer_od_mm: Any = None,
    washer_id_mm: Any = None,
    hole_dia_mm: Any = None,
    bolt_dia_mm: Any = None,
    radial_eccentricity_mm: Any = None,
    chamfer_allowance_mm: Any = 0,
    stack_arrangement: str | None = None,
    allowable_surface_pressure_mpa: Any = None,
) -> dict[str, Any]:
    """Verify catalog fastener/spring sizing, radial bearing overlap across stack, and DIN 2092/helical/leaf springs."""
    statuses: list[str] = ["PASS"]
    reasons: list[str] = []
    notes: list[str] = []
    catalog_out: dict[str, Any] | None = None
    spring_out: dict[str, Any] | None = None
    stack_out: list[dict[str, Any]] = []

    if catalog_standard is not None and catalog_standard not in CATALOG_STANDARDS:
        raise ValueError(f"catalog_standard must be one of {list(CATALOG_STANDARDS)}")
    if spring_kind is not None and spring_kind not in SPRING_KINDS:
        raise ValueError(f"spring_kind must be one of {list(SPRING_KINDS)}")
    if _is_bool_like(n_parallel) or not isinstance(n_parallel, int) or n_parallel < 1:
        raise ValueError("n_parallel must be an integer >= 1")
    if _is_bool_like(n_series) or not isinstance(n_series, int) or n_series < 1:
        raise ValueError("n_series must be an integer >= 1")
    if has_guide_element is not None:
        has_guide_element = _require_bool(has_guide_element, "has_guide_element")

    # 1. Standard catalog verification (ISO 4762 SHCS / DIN 2093 disc springs)
    if catalog_standard == "ISO_4762":
        if not iso_metric_size or iso_metric_size.strip().upper() not in ISO_METRIC_PRESETS:
            raise ValueError(f"ISO_4762 catalog check requires iso_metric_size in {sorted(ISO_METRIC_PRESETS)}")
        sz = iso_metric_size.strip().upper()
        pdat = ISO_METRIC_PRESETS[sz]
        catalog_out = {"standard": "ISO_4762", "size": sz, "status": "matched"}
        if bolt_length_mm is not None:
            bl = _to_fraction(bolt_length_mm, "bolt_length_mm")
            if bl <= 0:
                raise ValueError("bolt_length_mm must be > 0")
            catalog_out["bolt_length_mm"] = _dec_to_float(bl)
            if bl not in {Fraction(x) for x in pdat["lengths"]}:
                statuses.append("FAIL")
                catalog_out["status"] = "non_standard"
                reasons.append(
                    f"ISO 4762 {sz}x{float(bl):g} is not a standard catalog length "
                    f"(standard lengths: {list(pdat['lengths'])} mm)."
                )
        if cad_head_height_mm is not None:
            ch = _to_fraction(cad_head_height_mm, "cad_head_height_mm")
            k_nom = Fraction(pdat["k_head"])
            catalog_out["cad_head_height_mm"] = _dec_to_float(ch)
            catalog_out["standard_head_height_mm"] = _dec_to_float(k_nom)
            if ch < k_nom - Fraction(1, 10) or ch > k_nom + Fraction(1, 10):
                statuses.append("FAIL")
                catalog_out["status"] = "cad_head_mismatch"
                reasons.append(
                    f"CAD head height {float(ch):.3g} mm mismatches ISO 4762 {sz} nominal {float(k_nom):.3g} mm "
                    "(possible CAD head-height override masking clearance failure)."
                )
        if cad_head_dia_mm is not None:
            cd = _to_fraction(cad_head_dia_mm, "cad_head_dia_mm")
            dk_nom = Fraction(pdat["d_k"])
            catalog_out["cad_head_dia_mm"] = _dec_to_float(cd)
            catalog_out["standard_head_dia_mm"] = _dec_to_float(dk_nom)
            if cd < dk_nom - Fraction(3, 10) or cd > dk_nom + Fraction(3, 10):
                statuses.append("FAIL")
                catalog_out["status"] = "cad_head_mismatch"
                reasons.append(
                    f"CAD head diameter {float(cd):.3g} mm mismatches ISO 4762 {sz} nominal {float(dk_nom):.3g} mm."
                )
    elif catalog_standard == "DIN_2093":
        if spring_od_mm is None:
            raise ValueError("DIN_2093 catalog check requires spring_od_mm")
        de_f = _to_fraction(spring_od_mm, "spring_od_mm")
        ser = (din_2093_series or "").strip().upper()
        if ser not in ("A", "B", "C"):
            raise ValueError("DIN_2093 catalog check requires din_2093_series in {'A', 'B', 'C'}")
        catalog_out = {"standard": "DIN_2093", "series": ser, "spring_od_mm": _dec_to_float(de_f)}
        if de_f < 8:
            statuses.append("FAIL")
            catalog_out["status"] = "non_standard"
            reasons.append(
                f"DIN 2093 / EN 16983 begins strictly at D_e = 8.0 mm; "
                f"series {ser} D_e = {float(de_f):g} mm is non-standard / fabricated."
            )
        else:
            key = (ser, _fmt_catalog_num(de_f))
            if key in DIN_2093_CATALOG:
                cat_di, cat_t, cat_l0 = DIN_2093_CATALOG[key]
                catalog_out["status"] = "matched"
                catalog_out["catalog_dims_mm"] = {
                    "spring_id_mm": float(cat_di),
                    "spring_thickness_mm": float(cat_t),
                    "spring_free_height_mm": float(cat_l0),
                }
                for fname, given, exp in (
                    ("spring_id_mm", spring_id_mm, cat_di),
                    ("spring_thickness_mm", spring_thickness_mm, cat_t),
                    ("spring_free_height_mm", spring_free_height_mm, cat_l0),
                ):
                    if given is not None and abs(_to_fraction(given, fname) - Fraction(exp)) > Fraction(1, 50):
                        statuses.append("FAIL")
                        catalog_out["status"] = "dimension_mismatch"
                        reasons.append(
                            f"DIN 2093 {ser}{key[1]} {fname}={float(_to_fraction(given, fname)):g} mm "
                            f"mismatches standard {float(exp):g} mm."
                        )
            elif de_f <= 100:
                statuses.append("FAIL")
                catalog_out["status"] = "non_standard"
                reasons.append(f"DIN 2093 series {ser} D_e = {float(de_f):g} mm is not a standard size in D_e <= 100 mm.")
            else:
                statuses.append("INCONCLUSIVE")
                catalog_out["status"] = "not_in_builtin_subset"
                reasons.append(
                    f"DIN 2093 series {ser} D_e = {float(de_f):g} mm (> 100 mm) is outside built-in catalog subset; "
                    "cannot confirm catalog existence without primary EN 16983 table."
                )

    # 2. Spring mechanics screening (DIN 2092 / helical / leaf beam)
    f_max_f = _to_fraction(applied_force_max_n, "applied_force_max_n") if applied_force_max_n is not None else None
    if f_max_f is not None and f_max_f < 0:
        raise ValueError("applied_force_max_n must be >= 0")

    if spring_kind == "disc_din2092":
        if any(v is None for v in (spring_od_mm, spring_id_mm, spring_thickness_mm, spring_free_height_mm)):
            raise ValueError(
                "disc_din2092 requires spring_od_mm, spring_id_mm, spring_thickness_mm, and spring_free_height_mm"
            )
        de = _to_fraction(spring_od_mm, "spring_od_mm")
        di = _to_fraction(spring_id_mm, "spring_id_mm")
        t_s = _to_fraction(spring_thickness_mm, "spring_thickness_mm")
        l0 = _to_fraction(spring_free_height_mm, "spring_free_height_mm")
        e_mod = _to_fraction(youngs_modulus_mpa, "youngs_modulus_mpa")
        nu = _to_fraction(poisson_ratio, "poisson_ratio")
        f_frac = _to_fraction(max_flat_force_fraction, "max_flat_force_fraction")
        s_frac = _to_fraction(max_deflection_fraction, "max_deflection_fraction")
        if not (0 < di < de) or t_s <= 0 or l0 <= t_s or e_mod <= 0 or not (0 < nu < Fraction(1, 2)):
            raise ValueError("Invalid DIN 2092 disc spring dimensions or elastic constants (require 0 < Di < De, l0 > t)")
        if not (0 < f_frac <= 1) or not (0 < s_frac <= 1):
            raise ValueError("max_flat_force_fraction and max_deflection_fraction must be in (0, 1]")

        h0 = l0 - t_s
        delta = de / di
        ln_lo, ln_hi = _ln_bounds(delta)
        num_k1 = ((delta - 1) / delta) ** 2
        den_lo = (delta + 1) / (delta - 1) - 2 / ln_lo
        den_hi = (delta + 1) / (delta - 1) - 2 / ln_hi
        if den_lo <= 0:
            raise ValueError("Degenerate DIN 2092 K1 denominator")
        k1_lo = num_k1 / (PI_HI * den_hi)
        k1_hi = num_k1 / (PI_LO * den_lo)
        # F_flat_1 = (4*E/(1-nu^2)) * t^3 * h0 / (K1 * De^2)
        pref = (4 * e_mod) / (1 - nu * nu)
        f_flat_lo = pref * (t_s ** 3) * h0 / (k1_hi * de * de)
        f_flat_hi = pref * (t_s ** 3) * h0 / (k1_lo * de * de)
        # F_1(0.75 * h0)
        s75 = Fraction(3, 4) * h0
        poly75 = (h0 / t_s - s75 / t_s) * (h0 / t_s - s75 / (2 * t_s)) + 1
        f75_lo = pref * (t_s ** 4) / (k1_hi * de * de) * (s75 / t_s) * poly75
        f75_hi = pref * (t_s ** 4) / (k1_lo * de * de) * (s75 / t_s) * poly75

        stack_f_flat_lo = f_flat_lo * n_parallel
        stack_f_flat_hi = f_flat_hi * n_parallel
        stack_h0 = h0 * n_series
        f_limit_lo = f_frac * stack_f_flat_lo
        f_limit_hi = f_frac * stack_f_flat_hi
        s_limit = s_frac * stack_h0

        spring_out = {
            "spring_kind": "disc_din2092",
            "h0_single_mm": _dec_to_float(h0),
            "stack_h0_mm": _dec_to_float(stack_h0),
            "k1": _dec_to_float((k1_lo + k1_hi) / 2),
            "f_flat_single_n": _dec_to_float(f_flat_lo),
            "f_flat_stack_n": _dec_to_float(stack_f_flat_lo),
            "f_at_75pct_stack_n": _dec_to_float(f75_lo * n_parallel),
            "max_allowed_force_n": _dec_to_float(f_limit_lo),
            "max_allowed_deflection_mm": _dec_to_float(s_limit),
            "n_parallel": n_parallel,
            "n_series": n_series,
        }
        if work_deflection_mm is not None:
            sw = _to_fraction(work_deflection_mm, "work_deflection_mm")
            if sw < 0:
                raise ValueError("work_deflection_mm must be >= 0")
            spring_out["work_deflection_mm"] = _dec_to_float(sw)
            # Compute exact DIN 2092 Almen-Laszlo F(work_deflection_mm) for single-disc deflection sw / n_series
            sw_1 = sw / n_series
            poly_w = (h0 / t_s - sw_1 / t_s) * (h0 / t_s - sw_1 / (2 * t_s)) + 1
            f_work_lo = pref * (t_s ** 4) / (k1_hi * de * de) * (sw_1 / t_s) * poly_w * n_parallel
            f_work_hi = pref * (t_s ** 4) / (k1_lo * de * de) * (sw_1 / t_s) * poly_w * n_parallel
            f_work_mid = (f_work_lo + f_work_hi) / 2
            spring_out["computed_force_at_work_n"] = _dec_to_float(f_work_mid)
            if sw > s_limit:
                statuses.append("FAIL")
                reasons.append(
                    f"Disc spring deflection {float(sw):.4g} mm exceeds DIN 2092 limit "
                    f"{float(s_frac * 100):.0f}%*n_series*h0 = {float(s_limit):.4g} mm."
                )
            if f_work_lo > f_limit_hi:
                statuses.append("FAIL")
                reasons.append(
                    f"DIN 2092 computed force at work_deflection_mm ({float(f_work_lo):.1f} N) exceeds "
                    f"{float(f_frac * 100):.0f}%*F_flat ({float(f_limit_lo):.1f} N)."
                )
            if f_max_f is not None and f_work_mid > 0:
                rel_mismatch = abs(f_max_f - f_work_mid) / f_work_mid
                if rel_mismatch > Fraction(1, 5):
                    statuses.append("FAIL")
                    reasons.append(
                        f"Inconsistent DIN 2092 operating point: applied_force_max_n ({float(f_max_f):.1f} N) "
                        f"contradicts computed F(work_deflection_mm={float(sw):.4g} mm) = {float(f_work_mid):.1f} N "
                        f"(mismatch {float(rel_mismatch * 100):.1f}% > 20%)."
                    )
            elif f_max_f is not None and f_work_mid == 0 and f_max_f > 0:
                statuses.append("FAIL")
                reasons.append(
                    f"Inconsistent DIN 2092 operating point: applied_force_max_n ({float(f_max_f):.1f} N) > 0 "
                    "contradicts work_deflection_mm = 0 mm (computed F(0) = 0 N)."
                )
        if f_max_f is not None:
            spring_out["applied_force_max_n"] = _dec_to_float(f_max_f)
            spring_out["flat_utilization_pct"] = _dec_to_float((f_max_f / stack_f_flat_lo) * 100)
            if f_max_f > f_limit_hi:
                statuses.append("FAIL")
                reasons.append(
                    f"Applied force {float(f_max_f):.1f} N exceeds {float(f_frac * 100):.0f}% of DIN 2092 "
                    f"F_flat ({float(f_limit_lo):.1f} N; stack F_flat={float(stack_f_flat_lo):.1f} N) — spring flattened/overloaded."
                )
            elif f_max_f > f_limit_lo:
                statuses.append("INCONCLUSIVE")
                reasons.append("Applied force straddles DIN 2092 F_flat limit within precision bracket.")
        if n_parallel * n_series > 1:
            if has_guide_element is False:
                statuses.append("FAIL")
                reasons.append(
                    "Multi-disc spring stack requires an inner guide rod or outer guide sleeve (DIN 2092) to prevent buckling."
                )
            elif has_guide_element is None:
                statuses.append("INCONCLUSIVE")
                reasons.append("Multi-disc spring stack missing has_guide_element declaration (DIN 2092).")

    elif spring_kind == "helical":
        if solid_length_mm is None or compressed_length_min_mm is None:
            raise ValueError("helical spring check requires solid_length_mm and compressed_length_min_mm")
        l_sol = _to_fraction(solid_length_mm, "solid_length_mm")
        l_min = _to_fraction(compressed_length_min_mm, "compressed_length_min_mm")
        clash = _to_fraction(clash_allowance_mm, "clash_allowance_mm")
        if l_sol <= 0 or l_min <= 0 or clash < 0:
            raise ValueError("solid_length_mm > 0, compressed_length_min_mm > 0, clash_allowance_mm >= 0")
        margin_l = l_min - (l_sol + clash)
        spring_out = {
            "spring_kind": "helical",
            "solid_length_mm": _dec_to_float(l_sol),
            "compressed_length_min_mm": _dec_to_float(l_min),
            "clash_allowance_mm": _dec_to_float(clash),
            "clash_margin_mm": _dec_to_float(margin_l),
        }
        if margin_l <= 0:
            statuses.append("FAIL")
            reasons.append(
                f"Helical spring coils bind/clash: compressed_length_min ({float(l_min):.4g} mm) "
                f"<= solid_length + clash ({float(l_sol + clash):.4g} mm)."
            )

    elif spring_kind == "leaf_beam":
        if support_condition not in LEAF_SUPPORT_CONDITIONS:
            raise ValueError(f"leaf_beam requires explicit support_condition in {list(LEAF_SUPPORT_CONDITIONS)}")
        if any(v is None for v in (clear_span_mm, beam_width_mm, beam_thickness_mm)):
            raise ValueError("leaf_beam requires clear_span_mm, beam_width_mm, and beam_thickness_mm")
        L = _to_fraction(clear_span_mm, "clear_span_mm")
        b = _to_fraction(beam_width_mm, "beam_width_mm")
        h = _to_fraction(beam_thickness_mm, "beam_thickness_mm")
        e_mod = _to_fraction(youngs_modulus_mpa, "youngs_modulus_mpa")
        if L <= 0 or b <= 0 or h <= 0 or e_mod <= 0:
            raise ValueError("Leaf beam geometry and Young's modulus must be > 0")
        I_mom = b * (h ** 3) / 12
        if support_condition == "simply_supported":
            k_beam = (48 * e_mod * I_mom) / (L ** 3)
            # sigma = 3*F*L / (2*b*h^2)
            sig_per_f = (3 * L) / (2 * b * h * h)
        elif support_condition == "clamped_clamped":
            k_beam = (192 * e_mod * I_mom) / (L ** 3)
            # sigma = 3*F*L / (4*b*h^2) at clamped ends & center
            sig_per_f = (3 * L) / (4 * b * h * h)
        else:  # cantilever
            k_beam = (3 * e_mod * I_mom) / (L ** 3)
            # sigma = 6*F*L / (b*h^2)
            sig_per_f = (6 * L) / (b * h * h)

        if work_deflection_mm is not None and f_max_f is None:
            yw = _to_fraction(work_deflection_mm, "work_deflection_mm")
            if yw < 0:
                raise ValueError("work_deflection_mm must be >= 0")
            f_calc = k_beam * yw
            y_calc = yw
        elif f_max_f is not None:
            f_calc = f_max_f
            y_calc = f_calc / k_beam
            if work_deflection_mm is not None:
                yw = _to_fraction(work_deflection_mm, "work_deflection_mm")
                if yw > y_calc:
                    y_calc = yw
                    f_calc = k_beam * yw
        else:
            raise ValueError("leaf_beam requires work_deflection_mm and/or applied_force_max_n")

        sig_bend = sig_per_f * f_calc
        spring_out = {
            "spring_kind": "leaf_beam",
            "support_condition": support_condition,
            "stiffness_n_per_mm": _dec_to_float(k_beam),
            "deflection_mm": _dec_to_float(y_calc),
            "force_n": _dec_to_float(f_calc),
            "max_bending_stress_mpa": _dec_to_float(sig_bend),
        }
        if allowable_bending_stress_mpa is not None:
            s_allow = _to_fraction(allowable_bending_stress_mpa, "allowable_bending_stress_mpa")
            if s_allow <= 0:
                raise ValueError("allowable_bending_stress_mpa must be > 0")
            spring_out["allowable_bending_stress_mpa"] = _dec_to_float(s_allow)
            if sig_bend > s_allow:
                statuses.append("FAIL")
                reasons.append(
                    f"Leaf spring ({support_condition}, L={float(L):g} mm) bending stress "
                    f"{float(sig_bend):.1f} MPa > allowable {float(s_allow):.1f} MPa (F={float(f_calc):.1f} N)."
                )
        else:
            statuses.append("INCONCLUSIVE")
            reasons.append("leaf_beam missing allowable_bending_stress_mpa.")

    # 3. Radial bearing overlap across fastener <-> washer <-> spring <-> hole stack (P8 / U3)
    chamf = _to_fraction(chamfer_allowance_mm, "chamfer_allowance_mm")
    if chamf < 0:
        raise ValueError("chamfer_allowance_mm must be >= 0")
    ecc_explicit = _to_fraction(radial_eccentricity_mm, "radial_eccentricity_mm") if radial_eccentricity_mm is not None else None
    if ecc_explicit is not None and ecc_explicit < 0:
        raise ValueError("radial_eccentricity_mm must be >= 0")
    b_dia = _to_fraction(bolt_dia_mm, "bolt_dia_mm") if bolt_dia_mm is not None else None
    p_allow_stack = (
        _to_fraction(allowable_surface_pressure_mpa, "allowable_surface_pressure_mpa")
        if allowable_surface_pressure_mpa is not None
        else None
    )
    if p_allow_stack is not None and p_allow_stack <= 0:
        raise ValueError("allowable_surface_pressure_mpa must be > 0")

    def _eval_interface(label: str, od_val: Any, id_val: Any) -> None:
        od_f = _to_fraction(od_val, f"{label}.od")
        id_f = _to_fraction(id_val, f"{label}.id")
        if od_f <= 0 or id_f <= 0:
            raise ValueError(f"{label}: OD and ID must be > 0")
        ecc = ecc_explicit if ecc_explicit is not None else (max(Fraction(0), (id_f - b_dia) / 2) if b_dia is not None else Fraction(0))
        w_eff = (od_f - id_f) / 2 - ecc - chamf
        entry: dict[str, Any] = {
            "interface": label,
            "outer_dia_mm": _dec_to_float(od_f),
            "inner_dia_mm": _dec_to_float(id_f),
            "radial_eccentricity_mm": _dec_to_float(ecc),
            "effective_radial_overlap_mm": _dec_to_float(w_eff),
            "status": "PASS",
        }
        if w_eff <= 0:
            entry["status"] = "FAIL"
            statuses.append("FAIL")
            reasons.append(
                f"Stack interface '{label}': effective radial overlap {float(w_eff):.3g} mm <= 0 "
                f"(OD={float(od_f):g}, ID={float(id_f):g}, ecc={float(ecc):.3g}, chamfer={float(chamf):g}) — pull-through/edge shear."
            )
        elif f_max_f is not None:
            r_in_eff = id_f / 2 + ecc
            r_out_eff = r_in_eff + w_eff
            area_lo = PI_LO * (r_out_eff * r_out_eff - r_in_eff * r_in_eff)
            area_hi = PI_HI * (r_out_eff * r_out_eff - r_in_eff * r_in_eff)
            p_hi = f_max_f / area_lo
            p_lo = f_max_f / area_hi
            entry["bearing_area_mm2"] = _dec_to_float(area_lo)
            entry["surface_pressure_mpa"] = _dec_to_float(p_hi)
            if p_allow_stack is not None:
                if p_lo > p_allow_stack:
                    entry["status"] = "FAIL"
                    statuses.append("FAIL")
                    reasons.append(
                        f"Stack interface '{label}': bearing pressure {float(p_hi):.1f} MPa > allowable {float(p_allow_stack):.1f} MPa."
                    )
                elif p_hi > p_allow_stack:
                    entry["status"] = "INCONCLUSIVE"
                    statuses.append("INCONCLUSIVE")
        stack_out.append(entry)

    if head_od_mm is not None:
        if washer_id_mm is not None:
            _eval_interface("head_to_washer", head_od_mm, washer_id_mm)
        elif spring_id_mm is not None:
            _eval_interface("head_to_spring", head_od_mm, spring_id_mm)
        elif hole_dia_mm is not None:
            _eval_interface("head_to_hole", head_od_mm, hole_dia_mm)

    if washer_od_mm is not None:
        if spring_id_mm is not None:
            _eval_interface("washer_to_spring_id", washer_od_mm, spring_id_mm)
            if spring_od_mm is not None and _to_fraction(washer_od_mm, "washer_od_mm") < _to_fraction(spring_od_mm, "spring_od_mm"):
                statuses.append("WARN")
                notes.append(
                    f"washer_od_mm ({washer_od_mm}) < spring_od_mm ({spring_od_mm}): ensure outer rim of disc spring "
                    "does not overhang washer under stacked series/parallel cones."
                )
        elif hole_dia_mm is not None:
            _eval_interface("washer_to_hole", washer_od_mm, hole_dia_mm)

    if stack_arrangement is not None:
        if not isinstance(stack_arrangement, str) or stack_arrangement not in STACK_ARRANGEMENTS:
            raise ValueError(
                f"Invalid stack_arrangement {stack_arrangement!r}; must be exact enum member from {list(STACK_ARRANGEMENTS)}"
            )

    if spring_od_mm is not None and hole_dia_mm is not None:
        # Outer rim of disc spring bearing on housing hole (or inner rim if inverted cone arrangement)
        if stack_arrangement in ("<<>>", "<>", "inner_to_hole"):
            if spring_id_mm is None:
                raise ValueError("stack_arrangement referencing inner rim requires spring_id_mm")
            _eval_interface("spring_inner_rim_to_hole", spring_id_mm, hole_dia_mm)
        else:
            _eval_interface("spring_outer_rim_to_hole", spring_od_mm, hole_dia_mm)

    if catalog_out is None and spring_out is None and not stack_out:
        raise ValueError(
            "fastener_and_spring_stack requires at least one of: catalog_standard, spring_kind, or stack diameters"
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "check": "fastener_and_spring_stack",
        "status": _worst_status(statuses),
        "catalog": catalog_out,
        "spring": spring_out,
        "stack_interfaces": stack_out,
        "reasons": reasons,
        "notes": notes,
    }


def check_pin_locating(
    *,
    pin_a_dia_max_mm: Any,
    pin_a_dia_min_mm: Any,
    hole_a_dia_min_mm: Any,
    hole_a_dia_max_mm: Any,
    pin_b_dia_max_mm: Any,
    pin_b_dia_min_mm: Any,
    hole_b_dia_min_mm: Any,
    hole_b_dia_max_mm: Any,
    center_distance_mm: Any,
    combined_pos_mismatch_mm: Any = None,
    center_distance_tol_each_mm: Any = None,
    removable_side: bool = True,
    pin_b_kind: str = "diamond",
    diamond_land_width_mm: Any = None,
    slot_length_min_mm: Any = None,
    delta_alpha_per_k: Any = 0,
    delta_t_k: Any = 0,
) -> dict[str, Any]:
    """Check 2-pin 3-2-1 locating fit, thermal+positional overconstraint, diamond/slot float, and angular play (U5)."""
    rem_side = _require_bool(removable_side, "removable_side")
    if pin_b_kind not in PIN_B_KINDS:
        raise ValueError(f"pin_b_kind must be one of {list(PIN_B_KINDS)}")

    da_max = _to_fraction(pin_a_dia_max_mm, "pin_a_dia_max_mm")
    da_min = _to_fraction(pin_a_dia_min_mm, "pin_a_dia_min_mm")
    ha_min = _to_fraction(hole_a_dia_min_mm, "hole_a_dia_min_mm")
    ha_max = _to_fraction(hole_a_dia_max_mm, "hole_a_dia_max_mm")
    db_max = _to_fraction(pin_b_dia_max_mm, "pin_b_dia_max_mm")
    db_min = _to_fraction(pin_b_dia_min_mm, "pin_b_dia_min_mm")
    hb_min = _to_fraction(hole_b_dia_min_mm, "hole_b_dia_min_mm")
    hb_max = _to_fraction(hole_b_dia_max_mm, "hole_b_dia_max_mm")
    L_bc = _to_fraction(center_distance_mm, "center_distance_mm")
    d_alpha = abs(_to_fraction(delta_alpha_per_k, "delta_alpha_per_k"))
    d_temp = abs(_to_fraction(delta_t_k, "delta_t_k"))

    if not (0 < da_min <= da_max) or not (0 < ha_min <= ha_max):
        raise ValueError("Require 0 < pin_a_dia_min <= pin_a_dia_max and 0 < hole_a_dia_min <= hole_a_dia_max")
    if not (0 < db_min <= db_max) or not (0 < hb_min <= hb_max) or L_bc <= 0:
        raise ValueError("Require positive pin_b/hole_b bounds and center_distance_mm > 0")
    if (combined_pos_mismatch_mm is None) == (center_distance_tol_each_mm is None):
        raise ValueError("Specify exactly one of combined_pos_mismatch_mm or center_distance_tol_each_mm")
    if combined_pos_mismatch_mm is not None:
        pos_req = _to_fraction(combined_pos_mismatch_mm, "combined_pos_mismatch_mm")
    else:
        pos_req = 2 * _to_fraction(center_distance_tol_each_mm, "center_distance_tol_each_mm")
    if pos_req < 0:
        raise ValueError("Positional mismatch must be >= 0")

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []

    clr_a_min = ha_min - da_max
    clr_b_min = hb_min - db_max
    if rem_side:
        if clr_a_min <= 0:
            statuses.append("FAIL")
            reasons.append(
                f"Removable-side Pin A has interference/transition fit (hole_min - pin_max = {float(clr_a_min):.4g} mm <= 0); "
                "use clearance slip fit (e.g. H7/g6 or E7/m6)."
            )
        if clr_b_min <= 0:
            statuses.append("FAIL")
            reasons.append(
                f"Removable-side Pin B has interference/transition fit (hole_min - pin_max = {float(clr_b_min):.4g} mm <= 0)."
            )

    rad_a_min = max(Fraction(0), clr_a_min / 2)
    thermal_req = d_alpha * d_temp * L_bc
    total_req_float = pos_req + thermal_req

    if pin_b_kind == "round":
        rad_b_lo = rad_b_hi = max(Fraction(0), clr_b_min / 2)
    elif pin_b_kind == "diamond":
        if diamond_land_width_mm is None:
            raise ValueError("pin_b_kind='diamond' requires diamond_land_width_mm")
        b_land = _to_fraction(diamond_land_width_mm, "diamond_land_width_mm")
        if b_land <= 0 or b_land >= db_max:
            raise ValueError("Require 0 < diamond_land_width_mm < pin_b_dia_max_mm")
        R_min = hb_min / 2
        r_max = db_max / 2
        radicand = R_min * R_min - r_max * r_max + (b_land / 2) ** 2
        if radicand <= 0:
            rad_b_lo = rad_b_hi = Fraction(0)
        else:
            sq_lo, sq_hi = _sqrt_bounds(radicand)
            rad_b_lo = max(Fraction(0), sq_lo - b_land / 2)
            rad_b_hi = max(Fraction(0), sq_hi - b_land / 2)
    else:  # slotted
        if slot_length_min_mm is None:
            raise ValueError("pin_b_kind='slotted' requires slot_length_min_mm")
        slot_l = _to_fraction(slot_length_min_mm, "slot_length_min_mm")
        if slot_l <= hb_min:
            raise ValueError("slot_length_min_mm must be > hole_b_dia_min_mm for a slotted hole")
        rad_b_lo = rad_b_hi = max(Fraction(0), (slot_l - db_max) / 2)

    avail_lo = rad_a_min + rad_b_lo
    avail_hi = rad_a_min + rad_b_hi
    if avail_hi < total_req_float:
        statuses.append("FAIL")
        reasons.append(
            f"Overconstrained 2-pin locating ({pin_b_kind}): guaranteed float along B->C is {float(avail_lo):.4g} mm "
            f"< required mismatch {float(total_req_float):.4g} mm (pos={float(pos_req):.4g} + thermal={float(thermal_req):.4g} mm)."
        )
    elif avail_lo < total_req_float:
        statuses.append("INCONCLUSIVE")
        reasons.append("Pin float straddles required center-distance mismatch within sqrt precision bracket.")

    # T6: clamp negative press-fit interference to 0 so angular free play is NEVER negative!
    play_a = max(Fraction(0), ha_max - da_min)
    play_b = max(Fraction(0), hb_max - db_min)
    dtheta_rad = float((play_a + play_b) / (2 * L_bc))
    return {
        "schema_version": SCHEMA_VERSION,
        "check": "pin_locating",
        "status": _worst_status(statuses),
        "pin_b_kind": pin_b_kind,
        "removable_side": rem_side,
        "pin_a_min_clearance_mm": _dec_to_float(clr_a_min),
        "pin_b_min_clearance_mm": _dec_to_float(clr_b_min),
        "available_float_mm": _dec_to_float(avail_lo),
        "required_mismatch_mm": _dec_to_float(total_req_float),
        "positional_mismatch_mm": _dec_to_float(pos_req),
        "thermal_mismatch_mm": _dec_to_float(thermal_req),
        "angular_repeatability_mrad": round(dtheta_rad * 1000.0, 4),
        "angular_repeatability_deg": round(math.degrees(dtheta_rad), 5),
        "reasons": reasons,
    }


def evaluate_batch(
    spec: dict[str, Any],
    *,
    input_sha256: str | None = None,
    require_provenance: bool = False,
) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("Batch input must be a JSON object")
    _validate_allowed_keys(spec, {"checks", "revision", "cad_sha256", "provenance"}, "tolerance_batch")
    top_prov = tc.validate_provenance_map(spec.get("provenance"), "tolerance_batch.provenance")
    cad_sha = tc.normalize_sha256(spec.get("cad_sha256"), "tolerance_batch.cad_sha256")
    revision = spec.get("revision")
    if revision is not None and (not isinstance(revision, str) or not revision.strip()):
        raise ValueError("tolerance_batch.revision must be a non-empty string or null")

    dispatch = {
        "bearing_wall": check_bearing_wall,
        "blind_tap": check_blind_tap,
        "oring_groove": check_oring_groove,
        "bolt_torque": check_bolt_torque,
        "fastener_and_spring_stack": check_fastener_and_spring_stack,
        "pin_locating": check_pin_locating,
    }
    checks = spec.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError("Batch JSON must contain a non-empty 'checks' list")
    results = []
    open_lims: list[str] = []
    assumed_all: list[str] = []
    checked_items: list[str] = []
    skipped_checks: list[str] = []
    for idx, item in enumerate(checks):
        if not isinstance(item, dict):
            raise ValueError(f"checks[{idx}] must be an object")
        kind = item.get("type")
        if kind not in dispatch:
            raise ValueError(f"checks[{idx}].type must be one of {sorted(dispatch)}")
        fn = dispatch[kind]
        allowed_params = set(inspect.signature(fn).parameters.keys()) | {"type", "id", "provenance"}
        _validate_allowed_keys(item, allowed_params, f"checks[{idx}] ({kind})")
        item_prov = tc.validate_provenance_map(item.get("provenance"), f"checks[{idx}].provenance")
        params = {k: v for k, v in item.items() if k not in ("type", "id", "provenance")}
        res = fn(**params)
        tag = str(item.get("id") or kind)
        if "id" in item:
            res["id"] = item["id"]
        # P1-01: checked_items MUST reflect executed dispatch type, never untrusted user item IDs!
        checked_items.append(kind)
        if res.get("unverified_checks"):
            skipped_checks.extend(f"{kind}.{u}" for u in res["unverified_checks"])
        st_res, assumed_item, item_lims = tc.apply_provenance_gate(
            res["status"], item_prov, prefix=tag, require_provenance=(require_provenance and not top_prov)
        )
        res["status"] = st_res
        if item_prov:
            res["provenance"] = item_prov
        if assumed_item:
            res["assumed_parameters"] = assumed_item
        if item_lims:
            res["open_limitations"] = item_lims
            res.setdefault("reasons", []).extend(item_lims)
            assumed_all.extend(assumed_item)
            open_lims.extend(item_lims)
        results.append(res)
    overall = _worst_status([r["status"] for r in results])
    overall, top_assumed, open_lims = tc.apply_provenance_gate(
        overall, top_prov, prefix="tolerance_batch", open_limitations=open_lims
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
        check_type="tolerance_bearing",
        input_sha256=in_sha,
        cad_sha256=cad_sha,
        revision=revision.strip() if isinstance(revision, str) else None,
        modes_checked=[],
        checked_items=checked_items,
        skipped_checks=skipped_checks,
        open_limitations=open_lims,
    )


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
    r_sti = check_blind_tap(
        part_thickness_min_mm=16, drill_depth_max_mm=10, nominal_dia_mm=4,
        insert_type="wire_sti", insert_outer_major_dia_mm=Decimal("4.91"),
        tap_drill_dia_mm=Decimal("4.2"), pitch_mm=Decimal("0.7"), tap_chamfer_form="C",
        thread_engagement_min_mm=6,
    )
    assert r_sti["status"] == "PASS"
    r_or = check_oring_groove(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("4.70"), groove_width_max_mm=Decimal("4.95"),
        groove_corner_radius_max_mm=Decimal("0.4"), gland_type="piston", corner_count=0,
    )
    assert r_or["status"] == "PASS"
    r_tq_ok = check_bolt_torque(
        iso_metric_preset="M6", torque_nm=10, nut_factor_k=Decimal("0.20"),
        k_min=Decimal("0.16"), k_max=Decimal("0.24"),
        tool_min_nm=5, tool_max_nm=50, proof_strength_mpa=600, min_required_preload_n=6000,
    )
    assert r_tq_ok["status"] == "PASS" and r_tq_ok["tool_error_pct"] == 4.0
    r_spr = check_fastener_and_spring_stack(
        catalog_standard="DIN_2093", din_2093_series="A", spring_kind="disc_din2092",
        spring_od_mm=8, spring_id_mm=Decimal("4.2"), spring_thickness_mm=Decimal("0.4"),
        spring_free_height_mm=Decimal("0.6"), applied_force_max_n=180,
    )
    assert r_spr["status"] == "PASS"
    r_pin = check_pin_locating(
        pin_a_dia_max_mm=Decimal("9.995"), pin_a_dia_min_mm=Decimal("9.986"),
        hole_a_dia_min_mm=Decimal("10.000"), hole_a_dia_max_mm=Decimal("10.015"),
        pin_b_dia_max_mm=Decimal("9.995"), pin_b_dia_min_mm=Decimal("9.986"),
        hole_b_dia_min_mm=Decimal("10.000"), hole_b_dia_max_mm=Decimal("10.015"),
        center_distance_mm=100, center_distance_tol_each_mm=Decimal("0.01"),
        pin_b_kind="diamond", diamond_land_width_mm=Decimal("2.5"),
    )
    assert r_pin["status"] == "FAIL"
    print("OK: tolerance_bearing_check self-test passed (bearing-wall, blind-tap/STI, oring, bolt-torque/ISO261, spring-stack, pin-locating).")
    return 0


def _build_parser() -> _SilentArgParser:
    p = _SilentArgParser(
        description="Deterministic mechanical tolerance, bearing, blind-tap, O-ring, bolt-torque, spring & pin checker."
    )
    p.add_argument("--input", help="Batch JSON input file or '-' for stdin (mutually exclusive with subcommands)")
    p.add_argument("--provenance-json", action="append", default=None, help="Optional inline JSON or file mapping parameter -> provenance enum")
    p.add_argument("--require-provenance", action="store_true", help="Fail closed (INCONCLUSIVE) if physical provenance is omitted")
    p.add_argument("--print-schema", action="store_true", help="Print the Draft 2020-12 JSON Schema and exit 0")
    p.add_argument("--json", action="store_true", dest="as_json", default=False, help="Emit strict JSON output")
    sub = p.add_subparsers(dest="cmd")

    def add_json(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", dest="as_json", default=argparse.SUPPRESS)
        sp.add_argument("--provenance-json", action="append", default=argparse.SUPPRESS)
        sp.add_argument("--require-provenance", action="store_true", default=argparse.SUPPRESS)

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

    bt = sub.add_parser("blind-tap", help="Blind/through tapped hole wall, STI inserts, stack bottoming & venting")
    bt.add_argument("--thickness-min", required=True)
    bt.add_argument("--drill-depth-max", "--drill-depth", dest="drill_depth_max", default=None)
    bt.add_argument("--drill-depth-min", default=None)
    bt.add_argument("--nominal-dia", required=True)
    bt.add_argument("--tap-drill-dia", default=None)
    bt.add_argument("--insert-type", default="none")
    bt.add_argument("--insert-outer-dia", default=None)
    bt.add_argument("--boss-od", default=None)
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
    bt.add_argument("--bolt-length-min", default=None)
    bt.add_argument("--bolt-length-max", default=None)
    bt.add_argument("--stack-min", default=None)
    bt.add_argument("--stack-max", default=None)
    bt.add_argument("--radial-edge-min", default=None)
    bt.add_argument("--min-radial-wall", default=None)
    bt.add_argument("--counterbore-od-max", default=None)
    bt.add_argument("--fillet-or-weld-leg", default="0")
    bt.add_argument("--through-tap", action="store_true")
    bt.add_argument("--backside-clearance", default=None)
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

    tq = sub.add_parser("bolt-torque", help="Bolt torque (lumped K or VDI 2230), ISO 261 presets, ISO 6789 error & bearing")
    tq.add_argument("--dia", default=None)
    tq.add_argument("--preset", default=None, help="ISO 261/4762 metric preset (e.g. M3, M4, M6)")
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
    tq.add_argument("--max-preload", default=None)
    tq.add_argument("--head-bearing-od", default=None)
    tq.add_argument("--hole-or-spring-id", default=None)
    tq.add_argument("--allowable-pressure", default=None)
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

    fs = sub.add_parser("fastener-spring-stack", help="Catalog ISO 4762/DIN 2093, DIN 2092/helical/leaf spring & stack overlap")
    fs.add_argument("--catalog-standard", default=None)
    fs.add_argument("--iso-metric-size", default=None)
    fs.add_argument("--bolt-length", default=None)
    fs.add_argument("--cad-head-height", default=None)
    fs.add_argument("--cad-head-dia", default=None)
    fs.add_argument("--din-2093-series", default=None)
    fs.add_argument("--spring-kind", default=None)
    fs.add_argument("--spring-od", default=None)
    fs.add_argument("--spring-id", default=None)
    fs.add_argument("--spring-thickness", default=None)
    fs.add_argument("--spring-free-height", default=None)
    fs.add_argument("--n-parallel", type=int, default=1)
    fs.add_argument("--n-series", type=int, default=1)
    fs.add_argument("--work-deflection", default=None)
    fs.add_argument("--applied-force-max", default=None)
    fs.add_argument("--has-guide-element", choices=["true", "false"], default=None)
    fs.add_argument("--head-od", default=None)
    fs.add_argument("--washer-od", default=None)
    fs.add_argument("--washer-id", default=None)
    fs.add_argument("--hole-dia", default=None)
    fs.add_argument("--bolt-dia", default=None)
    fs.add_argument("--stack-arrangement", default=None)
    add_json(fs)

    pl = sub.add_parser("pin-locating", help="2-pin 3-2-1 locating fit, thermal+positional float & angular play")
    pl.add_argument("--pin-a-min", required=True)
    pl.add_argument("--pin-a-max", required=True)
    pl.add_argument("--hole-a-min", required=True)
    pl.add_argument("--hole-a-max", required=True)
    pl.add_argument("--pin-b-min", required=True)
    pl.add_argument("--pin-b-max", required=True)
    pl.add_argument("--hole-b-min", required=True)
    pl.add_argument("--hole-b-max", required=True)
    pl.add_argument("--center-distance", required=True)
    pl.add_argument("--combined-pos-mismatch", default=None)
    pl.add_argument("--center-distance-tol-each", default=None)
    pl.add_argument("--fixed-side", action="store_true", help="Set removable_side=False")
    pl.add_argument("--pin-b-kind", default="diamond")
    pl.add_argument("--diamond-land-width", default=None)
    pl.add_argument("--slot-length-min", default=None)
    pl.add_argument("--delta-alpha", default="0")
    pl.add_argument("--delta-t", default="0")
    add_json(pl)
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
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "check": CHECK_NAME,
            "status": status,
            "error_code": error_code,
            "error": msg,
        }
        tc.attach_triad_envelope(
            payload,
            check_type="tolerance_bearing",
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
            text = sys.stdin.read() if ns.input == "-" else Path(ns.input).read_text(encoding="utf-8")
            raw = _loads_exact(text)
            payload = evaluate_batch(raw, input_sha256=tc.hash_text(text), require_provenance=req_prov)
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
                drill_depth_min_mm=_parse_cli_decimal(ns.drill_depth_min, "--drill-depth-min"),
                nominal_dia_mm=_parse_cli_decimal(ns.nominal_dia, "--nominal-dia"),
                tap_drill_dia_mm=_parse_cli_decimal(ns.tap_drill_dia, "--tap-drill-dia"),
                insert_type=ns.insert_type,
                insert_outer_major_dia_mm=_parse_cli_decimal(ns.insert_outer_dia, "--insert-outer-dia"),
                boss_od_mm=_parse_cli_decimal(ns.boss_od, "--boss-od"),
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
                bolt_length_min_mm=_parse_cli_decimal(ns.bolt_length_min, "--bolt-length-min"),
                bolt_length_max_mm=_parse_cli_decimal(ns.bolt_length_max, "--bolt-length-max"),
                clamped_stack_min_mm=_parse_cli_decimal(ns.stack_min, "--stack-min"),
                clamped_stack_max_mm=_parse_cli_decimal(ns.stack_max, "--stack-max"),
                radial_center_to_edge_min_mm=_parse_cli_decimal(ns.radial_edge_min, "--radial-edge-min"),
                min_radial_wall_mm=_parse_cli_decimal(ns.min_radial_wall, "--min-radial-wall"),
                counterbore_or_washer_od_max_mm=_parse_cli_decimal(ns.counterbore_od_max, "--counterbore-od-max"),
                adjacent_fillet_or_weld_leg_mm=_parse_cli_decimal(ns.fillet_or_weld_leg, "--fillet-or-weld-leg"),
                through_tap=ns.through_tap,
                backside_clearance_to_obstacle_mm=_parse_cli_decimal(ns.backside_clearance, "--backside-clearance"),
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
                iso_metric_preset=ns.preset,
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
                max_allowed_preload_n=_parse_cli_decimal(ns.max_preload, "--max-preload"),
                head_bearing_od_mm=_parse_cli_decimal(ns.head_bearing_od, "--head-bearing-od"),
                hole_or_spring_id_mm=_parse_cli_decimal(ns.hole_or_spring_id, "--hole-or-spring-id"),
                allowable_surface_pressure_mpa=_parse_cli_decimal(ns.allowable_pressure, "--allowable-pressure"),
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
        elif ns.cmd == "fastener-spring-stack":
            guide_flag = None if ns.has_guide_element is None else (ns.has_guide_element == "true")
            payload = check_fastener_and_spring_stack(
                catalog_standard=ns.catalog_standard,
                iso_metric_size=ns.iso_metric_size,
                bolt_length_mm=_parse_cli_decimal(ns.bolt_length, "--bolt-length"),
                cad_head_height_mm=_parse_cli_decimal(ns.cad_head_height, "--cad-head-height"),
                cad_head_dia_mm=_parse_cli_decimal(ns.cad_head_dia, "--cad-head-dia"),
                din_2093_series=ns.din_2093_series,
                spring_kind=ns.spring_kind,
                spring_od_mm=_parse_cli_decimal(ns.spring_od, "--spring-od"),
                spring_id_mm=_parse_cli_decimal(ns.spring_id, "--spring-id"),
                spring_thickness_mm=_parse_cli_decimal(ns.spring_thickness, "--spring-thickness"),
                spring_free_height_mm=_parse_cli_decimal(ns.spring_free_height, "--spring-free-height"),
                n_parallel=ns.n_parallel,
                n_series=ns.n_series,
                work_deflection_mm=_parse_cli_decimal(ns.work_deflection, "--work-deflection"),
                applied_force_max_n=_parse_cli_decimal(ns.applied_force_max, "--applied-force-max"),
                has_guide_element=guide_flag,
                head_od_mm=_parse_cli_decimal(ns.head_od, "--head-od"),
                washer_od_mm=_parse_cli_decimal(ns.washer_od, "--washer-od"),
                washer_id_mm=_parse_cli_decimal(ns.washer_id, "--washer-id"),
                hole_dia_mm=_parse_cli_decimal(ns.hole_dia, "--hole-dia"),
                bolt_dia_mm=_parse_cli_decimal(ns.bolt_dia, "--bolt-dia"),
                stack_arrangement=ns.stack_arrangement,
            )
        elif ns.cmd == "pin-locating":
            payload = check_pin_locating(
                pin_a_dia_min_mm=_parse_cli_decimal(ns.pin_a_min, "--pin-a-min"),
                pin_a_dia_max_mm=_parse_cli_decimal(ns.pin_a_max, "--pin-a-max"),
                hole_a_dia_min_mm=_parse_cli_decimal(ns.hole_a_min, "--hole-a-min"),
                hole_a_dia_max_mm=_parse_cli_decimal(ns.hole_a_max, "--hole-a-max"),
                pin_b_dia_min_mm=_parse_cli_decimal(ns.pin_b_min, "--pin-b-min"),
                pin_b_dia_max_mm=_parse_cli_decimal(ns.pin_b_max, "--pin-b-max"),
                hole_b_dia_min_mm=_parse_cli_decimal(ns.hole_b_min, "--hole-b-min"),
                hole_b_dia_max_mm=_parse_cli_decimal(ns.hole_b_max, "--hole-b-max"),
                center_distance_mm=_parse_cli_decimal(ns.center_distance, "--center-distance"),
                combined_pos_mismatch_mm=_parse_cli_decimal(ns.combined_pos_mismatch, "--combined-pos-mismatch"),
                center_distance_tol_each_mm=_parse_cli_decimal(ns.center_distance_tol_each, "--center-distance-tol-each"),
                removable_side=not ns.fixed_side,
                pin_b_kind=ns.pin_b_kind,
                diamond_land_width_mm=_parse_cli_decimal(ns.diamond_land_width, "--diamond-land-width"),
                slot_length_min_mm=_parse_cli_decimal(ns.slot_length_min, "--slot-length-min"),
                delta_alpha_per_k=_parse_cli_decimal(ns.delta_alpha, "--delta-alpha"),
                delta_t_k=_parse_cli_decimal(ns.delta_t, "--delta-t"),
            )
        else:
            return _emit_error(
                as_json,
                "INVALID_ARGS",
                "Provide --input <batch.json|-> or one of: bearing-wall, blind-tap, oring-groove, bolt-torque, fastener-spring-stack, pin-locating",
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
        st_sub, assumed_sub, lims_sub = tc.apply_provenance_gate(
            payload["status"], cli_prov, prefix=str(payload.get("check", CHECK_NAME)),
            open_limitations=list(payload.get("open_limitations", [])), require_provenance=req_prov,
        )
        payload["status"] = st_sub
        payload["open_limitations"] = lims_sub
        if cli_prov:
            payload["provenance"] = cli_prov
        if assumed_sub:
            payload["assumed_parameters"] = assumed_sub
            payload.setdefault("reasons", []).extend(tc.assumption_limitations(assumed_sub))
        tc.attach_triad_envelope(
            payload,
            check_type="tolerance_bearing",
            input_sha256=tc.hash_canonical_json({"cmd": ns.cmd, "args": args_list}),
            checked_items=[str(payload.get("check", CHECK_NAME))],
            skipped_checks=list(payload.get("unverified_checks", [])),
            open_limitations=lims_sub,
        )
    return _emit(payload, as_json)


if __name__ == "__main__":
    raise SystemExit(main())

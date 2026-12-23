#!/usr/bin/env python3
"""Deterministic ergonomics screening, third-hand handling, bench CoG tilt/stability, and disassembly gate.

Enforces universal assembly/service screening invariants with exact rational (Fraction) math
and exact Decimal JSON ingestion (zero float64 boundary rounding):
  1. handling    : configurable conservative screening thresholds (10 kg delicate positioning,
                   15 kg routine carry, 20 kg upper single-person limit — not a substitute for
                   full task-specific NIOSH RNLE / ISO 11228-1 assessment), WLL & sling-angle
                   verification for lifting hardware (ASME B30.26 swivel hoist rings vs ISO 3266
                   eyebolts; catalog WLL already embeds hardware design factor), one-handed /
                   awkward-posture scope escalation, and overhead/inverted/horizontal "third-hand"
                   retention gate.
  2. tip-over    : exact 2D convex-hull support polygon (global or per-state override), strict
                   static tilt-angle gate (default 10 deg per IEC 61010-1 / IEC 62368-1 benchmarks),
                   mandatory explicit load_height_mm whenever horizontal_load_n > 0, and strict
                   state/component schema validation.
  3. disassembly : stuck-joint / seal-breakaway force vs configurable manual pull default (150 N),
                   symmetric >= 2 jack-screw anti-binding check, mandatory capacity & sealing-land
                   protection verification for jack screws, pry slots, and puller threads.

Fail-closed exit codes:
  0  : PASS
  1  : INCONCLUSIVE (unverified lifting WLL, out-of-RNLE-scope posture, or unverified separation aid)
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
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
CHECK_NAME = "ergonomics"
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}
ORIENTATIONS = {"top_down", "horizontal", "overhead", "inverted"}
LIFTING_TYPES = {"swivel_hoist_ring", "eyebolt_fixed", "two_person_handle", "fixture_or_stand"}
G_STD = Fraction(980665, 100000)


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


def check_part_handling(
    *,
    part_id: str = "part",
    mass_kg: Any,
    install_orientation: str = "top_down",
    precision_positioning: bool = False,
    simultaneous_items: int = 1,
    has_guide_feature: bool = False,
    has_lifting_provision: bool = False,
    lifting_provision_type: str | None = None,
    lifting_wll_kg: Any = None,
    lifting_point_count: int | None = None,
    sling_angle_deg: Any = 0,
    min_wll_factor: Any = 1,
    two_person_max_kg: Any = None,
    one_handed: bool = False,
    awkward_posture: bool = False,
    delicate_limit_kg: Any = 10,
    routine_carry_limit_kg: Any = 15,
    max_single_lift_kg: Any = 20,
    third_hand_mass_limit_kg: Any = 2,
) -> dict[str, Any]:
    """Screen part handling mass/lift, verify lifting hardware WLL, and enforce third-hand gate."""
    if not isinstance(part_id, str) or not part_id.strip():
        raise ValueError("part_id must be a non-empty string")
    if install_orientation not in ORIENTATIONS:
        raise ValueError(f"install_orientation must be one of {sorted(ORIENTATIONS)}")
    if _is_bool_like(simultaneous_items) or not isinstance(simultaneous_items, int) or simultaneous_items < 1:
        raise ValueError("simultaneous_items must be an integer >= 1")
    if lifting_provision_type is not None and lifting_provision_type not in LIFTING_TYPES:
        raise ValueError(f"lifting_provision_type must be one of {sorted(LIFTING_TYPES)}")
    if lifting_point_count is not None:
        if _is_bool_like(lifting_point_count) or not isinstance(lifting_point_count, int) or lifting_point_count < 1:
            raise ValueError("lifting_point_count must be an integer >= 1")

    prec = _require_bool(precision_positioning, "precision_positioning")
    guide = _require_bool(has_guide_feature, "has_guide_feature")
    lift = _require_bool(has_lifting_provision, "has_lifting_provision")
    one_h = _require_bool(one_handed, "one_handed")
    awk = _require_bool(awkward_posture, "awkward_posture")

    mass = _to_fraction(mass_kg, "mass_kg")
    lim_del = _to_fraction(delicate_limit_kg, "delicate_limit_kg")
    lim_carry = _to_fraction(routine_carry_limit_kg, "routine_carry_limit_kg")
    lim_max = _to_fraction(max_single_lift_kg, "max_single_lift_kg")
    lim_3h = _to_fraction(third_hand_mass_limit_kg, "third_hand_mass_limit_kg")
    angle = _to_fraction(sling_angle_deg, "sling_angle_deg")
    wll_fac = _to_fraction(min_wll_factor, "min_wll_factor")
    two_cap = (
        _to_fraction(two_person_max_kg, "two_person_max_kg")
        if two_person_max_kg is not None
        else Fraction(17, 10) * lim_max
    )
    wll_val = _to_fraction(lifting_wll_kg, "lifting_wll_kg") if lifting_wll_kg is not None else None

    if mass < 0:
        raise ValueError("mass_kg must be >= 0")
    if not (0 < lim_3h <= lim_del <= lim_carry <= lim_max):
        raise ValueError("Require 0 < third_hand_mass_limit <= delicate <= routine_carry <= max_single_lift")
    if not (0 <= angle < 90):
        raise ValueError("sling_angle_deg must satisfy 0 <= angle < 90")
    if wll_fac < 1:
        raise ValueError("min_wll_factor must be >= 1")
    if two_cap <= 0:
        raise ValueError("two_person_max_kg must be > 0")
    if wll_val is not None and wll_val <= 0:
        raise ValueError("lifting_wll_kg must be > 0")

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []

    if mass <= lim_del:
        lift_class = "single_person_delicate_screening_ok"
    elif mass <= lim_carry:
        lift_class = "single_person_routine_carry"
    elif mass <= lim_max:
        lift_class = "single_person_upper_screening_limit"
    else:
        lift_class = "mechanical_or_two_person_required"

    lift_relied_on = (mass > lim_max) or (prec and mass > lim_del)
    if mass > lim_max and not lift:
        statuses.append("FAIL")
        reasons.append(
            f"Mass {float(mass):.3g} kg exceeds single-person screening limit ({float(lim_max):.3g} kg) "
            "without lifting eyes, hoist threads, two-person handles, or stand."
        )
    elif prec and mass > lim_del and not lift:
        statuses.append("FAIL")
        reasons.append(
            f"Delicate-positioning mass {float(mass):.3g} kg exceeds {float(lim_del):.3g} kg "
            "without fixture, stand, or lifting provision."
        )
    elif mass > lim_carry and not lift:
        statuses.append("WARN")
        reasons.append(
            f"Mass {float(mass):.3g} kg is in borderline single-person band "
            f"({float(lim_carry):.3g}..{float(lim_max):.3g} kg) without handles/stand."
        )

    effective_wll_out: float | None = None
    if lift and (lift_relied_on or wll_val is not None or lifting_provision_type is not None):
        pt_count = lifting_point_count if lifting_point_count is not None else 1
        req_cap = wll_fac * mass
        if lifting_provision_type == "two_person_handle":
            if mass > two_cap:
                statuses.append("FAIL")
                reasons.append(
                    f"Mass {float(mass):.3g} kg exceeds two-person handle cap ({float(two_cap):.3g} kg); "
                    "mechanical hoist/fixture required."
                )
            elif prec and mass > lim_del:
                statuses.append("INCONCLUSIVE")
                reasons.append(
                    f"Delicate positioning at {float(mass):.3g} kg using two-person handles requires "
                    "dedicated fixture/stand or task-specific ergonomic sign-off."
                )
        elif wll_val is None:
            if lift_relied_on:
                statuses.append("INCONCLUSIVE")
                reasons.append(
                    f"has_lifting_provision=true for {float(mass):.3g} kg without catalog lifting_wll_kg "
                    "(or lifting_provision_type='two_person_handle'); cannot verify lift capacity."
                )
        elif lifting_provision_type == "fixture_or_stand":
            effective_wll_out = float(wll_val)
            if wll_val < req_cap:
                statuses.append("FAIL")
                reasons.append(
                    f"Fixture/stand rated capacity {float(wll_val):.3g} kg < required {float(req_cap):.3g} kg."
                )
        elif lifting_provision_type == "eyebolt_fixed":
            if pt_count == 1 and angle > 0:
                statuses.append("FAIL")
                reasons.append(
                    f"Single fixed collar eyebolt (ISO 3266) is axial-only (0 deg); sling_angle_deg={float(angle):.3g} prohibited."
                )
            elif angle > 45:
                statuses.append("FAIL")
                reasons.append(
                    f"Fixed collar eyebolt (ISO 3266) sling_angle_deg={float(angle):.3g} > 45 deg prohibited."
                )
            else:
                if pt_count >= 2 and angle > 0:
                    eff_wll = Fraction(14, 10) * wll_val
                else:
                    eff_wll = min(pt_count, 2) * wll_val
                effective_wll_out = float(eff_wll)
                if eff_wll < req_cap:
                    statuses.append("FAIL")
                    reasons.append(
                        f"Fixed eyebolt effective system WLL {float(eff_wll):.3g} kg < required {float(req_cap):.3g} kg."
                    )
        else:
            # swivel_hoist_ring (ASME B30.26) or generic rated hoist point
            n_eff = min(pt_count, 2)
            if angle == 0:
                cos_lb = Fraction(1)
            else:
                cos_lb = Fraction(math.nextafter(math.cos(math.radians(float(angle))), -math.inf))
                if cos_lb <= 0:
                    raise ValueError("sling_angle_deg yields non-positive cos(angle)")
            eff_wll = wll_val * n_eff * cos_lb
            effective_wll_out = float(eff_wll)
            if eff_wll < req_cap:
                statuses.append("FAIL")
                reasons.append(
                    f"Hoist effective capacity {float(eff_wll):.3g} kg (n_eff={n_eff}, angle={float(angle):.3g} deg) "
                    f"< required {float(req_cap):.3g} kg."
                )

    # One-handed / awkward-posture lifts > third-hand threshold fall outside RNLE scope
    has_mech_lift = lift and lifting_provision_type != "two_person_handle" and wll_val is not None
    if (one_h or awk) and mass > lim_3h and not has_mech_lift:
        statuses.append("INCONCLUSIVE")
        flags = [lbl for lbl, fl in (("one_handed", one_h), ("awkward_posture", awk)) if fl]
        reasons.append(
            f"Manual handling ({', '.join(flags)}, {float(mass):.3g} kg > {float(lim_3h):.3g} kg) "
            "falls outside two-handed RNLE screening scope; escalate to task-specific ergonomic assessment or mechanical aid."
        )

    third_hand_triggered = False
    if install_orientation in ("overhead", "inverted", "horizontal"):
        if (mass > lim_3h or simultaneous_items >= 2) and not guide:
            third_hand_triggered = True
            statuses.append("FAIL")
            reasons.append(
                f"Third-hand hazard: {install_orientation} install ({float(mass):.3g} kg, "
                f"{simultaneous_items} simultaneous item(s)) lacks guide pins, temporary studs, "
                "bayonet lip, or assembly fixture."
            )

    return {
        "check": "part_handling",
        "part_id": part_id,
        "status": _worst_status(statuses),
        "mass_kg": float(mass),
        "install_orientation": install_orientation,
        "lift_class": lift_class,
        "third_hand_hazard": third_hand_triggered,
        "has_guide_feature": guide,
        "has_lifting_provision": lift,
        "lifting_provision_type": lifting_provision_type,
        "effective_lifting_wll_kg": effective_wll_out,
        "one_handed": one_h,
        "awkward_posture": awk,
        "reasons": reasons,
    }


def _cross(o: tuple[Fraction, Fraction], a: tuple[Fraction, Fraction], b: tuple[Fraction, Fraction]) -> Fraction:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _convex_hull_ccw(points: list[tuple[Fraction, Fraction]]) -> list[tuple[Fraction, Fraction]]:
    pts = sorted(set(points))
    if len(pts) < 3:
        raise ValueError("support_polygon must have at least 3 non-collinear 2D points")
    lower: list[tuple[Fraction, Fraction]] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[Fraction, Fraction]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    if len(hull) < 3:
        raise ValueError("support_polygon points are collinear (zero support area)")
    return hull


def _parse_hull(raw_poly: Any, label: str) -> tuple[list[tuple[Fraction, Fraction]], Fraction]:
    if not isinstance(raw_poly, list) or len(raw_poly) < 3:
        raise ValueError(f"{label} must be a list of >= 3 [x, y] points")
    pts: list[tuple[Fraction, Fraction]] = []
    for i, p in enumerate(raw_poly):
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError(f"{label}[{i}] must be [x, y]")
        pts.append((_to_fraction(p[0], f"{label}[{i}][0]"), _to_fraction(p[1], f"{label}[{i}][1]")))
    hull = _convex_hull_ccw(pts)
    xs = [p[0] for p in hull]
    ys = [p[1] for p in hull]
    return hull, min(max(xs) - min(xs), max(ys) - min(ys))


def _signed_distance_to_ccw_hull(
    pt: tuple[Fraction, Fraction], hull: list[tuple[Fraction, Fraction]]
) -> tuple[bool, bool, float]:
    n = len(hull)
    all_inside_strict = True
    all_inside_or_on = True
    min_signed_dist = float("inf")
    for i in range(n):
        a = hull[i]
        b = hull[(i + 1) % n]
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        c = dx * (pt[1] - a[1]) - dy * (pt[0] - a[0])
        if c <= 0:
            all_inside_strict = False
        if c < 0:
            all_inside_or_on = False
        edge_len = math.hypot(float(dx), float(dy))
        signed_d = float(c) / edge_len
        if signed_d < min_signed_dist:
            min_signed_dist = signed_d
    return all_inside_strict, all_inside_or_on, min_signed_dist


def check_cog_stability(
    *,
    support_polygon_mm: list[list[Any]],
    states: list[dict[str, Any]],
    min_margin_mm: Any = 0,
    min_tip_sf: Any = 2,
    min_tilt_angle_deg: Any = 10,
    support_plane_z_mm: Any = 0,
    warn_margin_fraction: Any = Fraction(1, 10),
) -> dict[str, Any]:
    """Verify bench CoG stability, static tilt angle, and horizontal disturbance SF across service states."""
    default_hull, default_min_span = _parse_hull(support_polygon_mm, "support_polygon_mm")
    if not isinstance(states, list) or not states:
        raise ValueError("states must be a non-empty list")

    min_margin = _to_fraction(min_margin_mm, "min_margin_mm")
    tip_sf_req = _to_fraction(min_tip_sf, "min_tip_sf")
    tilt_deg = _to_fraction(min_tilt_angle_deg, "min_tilt_angle_deg")
    default_z_sup = _to_fraction(support_plane_z_mm, "support_plane_z_mm")
    warn_frac = _to_fraction(warn_margin_fraction, "warn_margin_fraction")
    if min_margin < 0 or tip_sf_req <= 0 or warn_frac < 0:
        raise ValueError("min_margin_mm >= 0, min_tip_sf > 0, warn_margin_fraction >= 0")
    if not (0 <= tilt_deg < 90):
        raise ValueError("min_tilt_angle_deg must satisfy 0 <= angle < 90")

    tan_ub = (
        Fraction(math.nextafter(math.tan(math.radians(float(tilt_deg))), math.inf))
        if tilt_deg > 0
        else Fraction(0)
    )

    allowed_state_keys = {
        "name", "components", "support_polygon_mm", "support_plane_z_mm",
        "horizontal_load_n", "load_height_mm",
    }
    allowed_comp_keys = {"name", "mass_kg", "cog_mm"}

    state_results = []
    overall_statuses: list[str] = []

    for idx, st in enumerate(states):
        if not isinstance(st, dict):
            raise ValueError(f"states[{idx}] must be an object")
        extra_st = set(st.keys()) - allowed_state_keys
        if extra_st:
            raise ValueError(f"states[{idx}]: unknown key(s) {sorted(extra_st)}")
        name = st.get("name") or f"state_{idx}"
        comps = st.get("components")
        if not isinstance(comps, list) or not comps:
            raise ValueError(f"states[{idx}] ({name}) requires non-empty 'components'")

        if "support_polygon_mm" in st and st["support_polygon_mm"] is not None:
            hull, min_span = _parse_hull(st["support_polygon_mm"], f"{name}.support_polygon_mm")
        else:
            hull, min_span = default_hull, default_min_span

        z_sup = (
            _to_fraction(st["support_plane_z_mm"], f"{name}.support_plane_z_mm")
            if st.get("support_plane_z_mm") is not None
            else default_z_sup
        )

        tot_m = Fraction(0)
        mx = Fraction(0)
        my = Fraction(0)
        mz = Fraction(0)
        for ci, c in enumerate(comps):
            if not isinstance(c, dict):
                raise ValueError(f"{name}.components[{ci}] must be an object")
            extra_c = set(c.keys()) - allowed_comp_keys
            if extra_c:
                raise ValueError(f"{name}.components[{ci}]: unknown key(s) {sorted(extra_c)}")
            m = _to_fraction(c["mass_kg"], f"{name}.components[{ci}].mass_kg")
            if m < 0:
                raise ValueError(f"Negative mass in {name}.components[{ci}]")
            cog = c["cog_mm"]
            if not isinstance(cog, (list, tuple)) or len(cog) != 3:
                raise ValueError(f"{name}.components[{ci}].cog_mm must be [x, y, z]")
            cx = _to_fraction(cog[0], "cog_x")
            cy = _to_fraction(cog[1], "cog_y")
            cz = _to_fraction(cog[2], "cog_z")
            tot_m += m
            mx += m * cx
            my += m * cy
            mz += m * cz
        if tot_m <= 0:
            raise ValueError(f"Total mass in state {name!r} must be > 0")

        cog_x, cog_y, cog_z = mx / tot_m, my / tot_m, mz / tot_m
        h_cog = cog_z - z_sup
        strict_in, on_or_in, signed_d = _signed_distance_to_ccw_hull((cog_x, cog_y), hull)

        st_status = "PASS"
        reasons: list[str] = []

        if min_margin == 0:
            if not strict_in:
                st_status = "FAIL"
                reasons.append(
                    f"State '{name}': CoG ({float(cog_x):.2f}, {float(cog_y):.2f}) mm is "
                    f"outside or on tipping edge (signed edge distance {signed_d:.3f} mm)."
                )
        else:
            min_margin_sq = min_margin * min_margin
            below_margin = not on_or_in
            if on_or_in:
                for i in range(len(hull)):
                    a, b = hull[i], hull[(i + 1) % len(hull)]
                    dx, dy = b[0] - a[0], b[1] - a[1]
                    c = dx * (cog_y - a[1]) - dy * (cog_x - a[0])
                    if c * c < min_margin_sq * (dx * dx + dy * dy):
                        below_margin = True
                        break
            if below_margin:
                st_status = "FAIL"
                reasons.append(
                    f"State '{name}': CoG margin {signed_d:.3f} mm < required "
                    f"{float(min_margin):.3f} mm."
                )

        max_tilt_deg_val: float | None = None
        if h_cog > 0:
            max_tilt_deg_val = math.degrees(math.atan2(signed_d, float(h_cog)))
        if tilt_deg > 0:
            if h_cog <= 0:
                raise ValueError(
                    f"State '{name}': cog_z ({float(cog_z):.3g} mm) must exceed support_plane_z_mm "
                    f"({float(z_sup):.3g} mm) for static tilt-angle check."
                )
            req_d_sq = (h_cog * tan_ub) ** 2
            for i in range(len(hull)):
                a, b = hull[i], hull[(i + 1) % len(hull)]
                dx, dy = b[0] - a[0], b[1] - a[1]
                c = dx * (cog_y - a[1]) - dy * (cog_x - a[0])
                if c <= 0 or c * c < req_d_sq * (dx * dx + dy * dy):
                    st_status = "FAIL"
                    reasons.append(
                        f"State '{name}': static tilt angle {max_tilt_deg_val:.2f} deg < "
                        f"required {float(tilt_deg):.2f} deg (h_cog={float(h_cog):.2f} mm, d_edge={signed_d:.2f} mm)."
                    )
                    break

        tip_sf_val = None
        f_horiz = _to_fraction(st.get("horizontal_load_n", 0), f"{name}.horizontal_load_n")
        if f_horiz < 0:
            raise ValueError("horizontal_load_n must be >= 0")
        if f_horiz > 0:
            if "load_height_mm" not in st or st["load_height_mm"] is None:
                raise ValueError(
                    f"State '{name}': load_height_mm is required whenever horizontal_load_n > 0 "
                    "(never silently defaulted to cog_z)."
                )
            z_load = _to_fraction(st["load_height_mm"], f"{name}.load_height_mm")
            h_load = z_load - z_sup
            if h_load <= 0:
                raise ValueError(
                    f"State '{name}': load_height_mm - support_plane_z_mm must be > 0 for horizontal disturbance"
                )
            if signed_d <= 0:
                tip_sf_val = 0.0
                st_status = "FAIL"
            else:
                weight = tot_m * G_STD
                tip_moment = f_horiz * h_load
                tip_sf_val = (float(weight) * signed_d) / float(tip_moment)
                req_moment = tip_sf_req * tip_moment
                for i in range(len(hull)):
                    a, b = hull[i], hull[(i + 1) % len(hull)]
                    dx, dy = b[0] - a[0], b[1] - a[1]
                    c = dx * (cog_y - a[1]) - dy * (cog_x - a[0])
                    if c <= 0 or (weight * c) ** 2 < (req_moment ** 2) * (dx * dx + dy * dy):
                        st_status = "FAIL"
                        reasons.append(
                            f"State '{name}': horizontal-load tipping SF {tip_sf_val:.2f} < "
                            f"required {float(tip_sf_req):.2f}."
                        )
                        break

        if st_status == "PASS" and warn_frac > 0:
            warn_thresh = warn_frac * min_span
            warn_sq = warn_thresh * warn_thresh
            for i in range(len(hull)):
                a, b = hull[i], hull[(i + 1) % len(hull)]
                dx, dy = b[0] - a[0], b[1] - a[1]
                c = dx * (cog_y - a[1]) - dy * (cog_x - a[0])
                if c * c < warn_sq * (dx * dx + dy * dy):
                    st_status = "WARN"
                    reasons.append(
                        f"State '{name}': CoG edge margin {signed_d:.2f} mm is narrow "
                        f"(< {float(warn_frac * 100):.0f}% of min footprint span {float(min_span):.1f} mm)."
                    )
                    break

        overall_statuses.append(st_status)
        state_results.append({
            "name": name,
            "status": st_status,
            "total_mass_kg": float(tot_m),
            "cog_mm": [float(cog_x), float(cog_y), float(cog_z)],
            "hull_vertices_mm": [[float(x), float(y)] for x, y in hull],
            "signed_edge_margin_mm": signed_d,
            "max_tilt_angle_deg": max_tilt_deg_val,
            "tipping_safety_factor": tip_sf_val,
            "reasons": reasons,
        })

    return {
        "check": "cog_stability",
        "status": _worst_status(overall_statuses),
        "min_tilt_angle_deg": float(tilt_deg),
        "hull_vertices_mm": [[float(x), float(y)] for x, y in default_hull],
        "states": state_results,
    }


def check_disassembly_force(
    *,
    joint_id: str = "joint",
    estimated_breakaway_force_n: Any,
    manual_pull_limit_n: Any = 150,
    has_jack_screws: bool = False,
    has_pry_slots: bool = False,
    has_puller_threads: bool = False,
    jack_screw_count: int | None = None,
    jack_screw_capacity_n_each: Any = None,
    allow_single_jack: bool = False,
    aid_capacity_n: Any = None,
    sealing_land_protected: bool | None = None,
    required_jack_sf: Any = Fraction(3, 2),
) -> dict[str, Any]:
    """Check stuck-joint breakaway force against manual pull default and verified mechanical aids."""
    if not isinstance(joint_id, str) or not joint_id.strip():
        raise ValueError("joint_id must be a non-empty string")
    j_screws = _require_bool(has_jack_screws, "has_jack_screws")
    pry = _require_bool(has_pry_slots, "has_pry_slots")
    puller = _require_bool(has_puller_threads, "has_puller_threads")
    allow_one = _require_bool(allow_single_jack, "allow_single_jack")
    seal_prot: bool | None = None
    if sealing_land_protected is not None:
        seal_prot = _require_bool(sealing_land_protected, "sealing_land_protected")

    f_break = _to_fraction(estimated_breakaway_force_n, "estimated_breakaway_force_n")
    f_man = _to_fraction(manual_pull_limit_n, "manual_pull_limit_n")
    sf_req = _to_fraction(required_jack_sf, "required_jack_sf")
    aid_cap = _to_fraction(aid_capacity_n, "aid_capacity_n") if aid_capacity_n is not None else None
    if f_break < 0 or f_man <= 0 or sf_req <= 0:
        raise ValueError("estimated_breakaway_force_n >= 0, manual_pull_limit_n > 0, required_jack_sf > 0")
    if aid_cap is not None and aid_cap <= 0:
        raise ValueError("aid_capacity_n must be > 0")

    has_aid = bool(j_screws or pry or puller)
    statuses: list[str] = ["PASS"]
    reasons: list[str] = []
    jack_sf_val: float | None = None
    jack_verified_ok = False

    if f_break > f_man and not has_aid:
        statuses.append("FAIL")
        reasons.append(
            f"Joint '{joint_id}': breakaway force {float(f_break):.1f} N exceeds controlled manual "
            f"pull screening limit {float(f_man):.1f} N with no jack screws, pry slots, or puller threads."
        )

    if seal_prot is False and has_aid and f_break > f_man:
        statuses.append("FAIL")
        reasons.append(
            f"Joint '{joint_id}': sealing_land_protected=false — separation aid bears on sealing/precision face."
        )

    if j_screws:
        if jack_screw_count is None and jack_screw_capacity_n_each is None:
            if f_break > f_man:
                statuses.append("INCONCLUSIVE")
                reasons.append(
                    f"Joint '{joint_id}': has_jack_screws=true for {float(f_break):.1f} N breakaway "
                    "without jack_screw_count and jack_screw_capacity_n_each to verify capacity."
                )
        elif jack_screw_count is None or jack_screw_capacity_n_each is None:
            raise ValueError("Provide both jack_screw_count and jack_screw_capacity_n_each")
        else:
            if _is_bool_like(jack_screw_count) or not isinstance(jack_screw_count, int) or jack_screw_count < 1:
                raise ValueError("jack_screw_count must be an integer >= 1")
            cap = _to_fraction(jack_screw_capacity_n_each, "jack_screw_capacity_n_each")
            if cap <= 0:
                raise ValueError("jack_screw_capacity_n_each must be > 0")
            if jack_screw_count == 1 and not allow_one:
                statuses.append("FAIL")
                reasons.append(
                    f"Joint '{joint_id}': single jack screw (jack_screw_count=1) risks cocking/binding; "
                    "use >= 2 symmetric jack screws (180/120 deg) or set allow_single_jack=true."
                )
            total_cap = Fraction(jack_screw_count) * cap
            if f_break > 0:
                jack_sf_val = float(total_cap / f_break)
                if total_cap < sf_req * f_break:
                    statuses.append("FAIL")
                    reasons.append(
                        f"Joint '{joint_id}': jack-screw total capacity {float(total_cap):.1f} N gives "
                        f"SF {jack_sf_val:.2f} < required {float(sf_req):.2f} for breakaway {float(f_break):.1f} N."
                    )
                else:
                    jack_verified_ok = True
            else:
                jack_verified_ok = True

    # Verify pry slots / puller threads when relied upon for f_break > f_man
    if f_break > f_man and (pry or puller) and not jack_verified_ok:
        if aid_cap is None:
            statuses.append("INCONCLUSIVE")
            reasons.append(
                f"Joint '{joint_id}': relying on pry slots / puller threads for {float(f_break):.1f} N "
                "requires explicit aid_capacity_n to verify >= SF * breakaway."
            )
        elif aid_cap < sf_req * f_break:
            statuses.append("FAIL")
            reasons.append(
                f"Joint '{joint_id}': aid_capacity_n {float(aid_cap):.1f} N < required "
                f"{float(sf_req * f_break):.1f} N (SF={float(sf_req):.2f})."
            )
        if pry and seal_prot is None:
            statuses.append("INCONCLUSIVE")
            reasons.append(
                f"Joint '{joint_id}': relying on pry slots requires explicit sealing_land_protected=true."
            )

    return {
        "check": "disassembly_force",
        "joint_id": joint_id,
        "status": _worst_status(statuses),
        "estimated_breakaway_force_n": float(f_break),
        "manual_pull_limit_n": float(f_man),
        "has_mechanical_aid": has_aid,
        "jack_screw_safety_factor": jack_sf_val,
        "aid_capacity_n": float(aid_cap) if aid_cap is not None else None,
        "sealing_land_protected": seal_prot,
        "reasons": reasons,
    }


def evaluate_batch(spec: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("Batch input must be a JSON object")
    extra = set(spec.keys()) - {"handling", "cog_stability", "disassembly"}
    if extra:
        raise ValueError(f"Unknown top-level key(s) in ergonomics JSON: {sorted(extra)}")
    results = []
    for item in spec.get("handling", []):
        results.append(check_part_handling(**item))
    if "cog_stability" in spec:
        results.append(check_cog_stability(**spec["cog_stability"]))
    for item in spec.get("disassembly", []):
        results.append(check_disassembly_force(**item))
    if not results:
        raise ValueError("Input JSON must include at least one of 'handling', 'cog_stability', or 'disassembly'")
    return {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": _worst_status([r["status"] for r in results]),
        "count": len(results),
        "results": results,
    }


def _self_test() -> int:
    assert check_part_handling(
        part_id="bottom_cover", mass_kg=Decimal("6.5"), install_orientation="overhead",
        simultaneous_items=2, has_guide_feature=False,
    )["status"] == "FAIL"
    assert check_part_handling(
        part_id="heavy_unrated", mass_kg=500, has_lifting_provision=True
    )["status"] == "INCONCLUSIVE"
    assert check_part_handling(
        part_id="swivel_ok", mass_kg=140, has_lifting_provision=True,
        lifting_provision_type="swivel_hoist_ring", lifting_wll_kg=100,
        lifting_point_count=2, sling_angle_deg=45,
    )["status"] == "PASS"
    assert check_part_handling(
        part_id="one_hand", mass_kg=5, one_handed=True
    )["status"] == "INCONCLUSIVE"
    # Tall rack fails 10 deg tilt
    assert check_cog_stability(
        support_polygon_mm=[[0, 0], [200, 0], [200, 200], [0, 200]],
        states=[{"name": "tall", "components": [{"name": "r", "mass_kg": 50, "cog_mm": [100, 100, 1000]}]}],
    )["status"] == "FAIL"
    # Single jack screw fails
    assert check_disassembly_force(
        joint_id="flange", estimated_breakaway_force_n=400, has_jack_screws=True,
        jack_screw_count=1, jack_screw_capacity_n_each=800,
    )["status"] == "FAIL"
    assert check_disassembly_force(
        joint_id="flange", estimated_breakaway_force_n=400, has_jack_screws=True,
        jack_screw_count=2, jack_screw_capacity_n_each=400,
    )["status"] == "PASS"
    print("OK: ergonomics_check self-test passed (handling/WLL, cog_stability/tilt, disassembly_force).")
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
        description="Ergonomics screening, third-hand handling, bench CoG tilt/stability, and disassembly audit."
    )
    p.add_argument("--input", required=True, help="JSON specification file (or '-' for stdin)")
    p.add_argument("--json", action="store_true", help="Emit strict JSON output")
    try:
        ns = p.parse_args(args_list)
    except SystemExit as exc:
        return 0 if exc.code == 0 else _emit_error(want_json, "INVALID_ARGS", "Invalid CLI arguments")
    except _CLIUsageError as exc:
        return _emit_error(want_json, "INVALID_ARGS", str(exc))

    try:
        text = sys.stdin.read() if ns.input == "-" else Path(ns.input).read_text(encoding="utf-8")
        raw = _loads_exact(text)
        payload = evaluate_batch(raw)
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
        print(f"STATUS: {payload['status']} ({payload['count']} checks)")
        for item in payload["results"]:
            print(f"  - [{item['status']}] {item['check']}")
            for r in item.get("reasons", []):
                print(f"      * {r}")
            for st in item.get("states", []):
                for r in st.get("reasons", []):
                    print(f"      * {r}")
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

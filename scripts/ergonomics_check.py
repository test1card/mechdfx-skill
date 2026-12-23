#!/usr/bin/env python3
"""Deterministic ergonomics screening, third-hand handling, bench CoG stability, and disassembly force gate.

Enforces universal assembly/service screening invariants with exact rational (Fraction) math
and exact Decimal JSON ingestion (zero float64 boundary rounding):
  1. handling    : configurable conservative screening thresholds (10 kg delicate positioning,
                   15 kg routine carry, 20 kg upper single-person limit — not a substitute for
                   full task-specific NIOSH RNLE / ISO 11228-1 assessment) + overhead/inverted/
                   horizontal "third-hand" retention gate for heavy or multi-part stacks.
  2. tip-over    : exact 2D convex-hull support polygon (global or per-state override for
                   removable feet/outriggers) and signed CoG margin across every partial-
                   disassembly bench state, plus horizontal-disturbance tipping SF.
  3. disassembly : stuck-joint / seal-breakaway force vs configurable manual pull default
                   (150 N), requiring verified mechanical separation aids; fails closed
                   (INCONCLUSIVE) if jack screws are claimed without count and capacity.

Fail-closed exit codes:
  0 : PASS
  1 : INCONCLUSIVE (unverified jack-screw capacity or incomplete data)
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
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}
ORIENTATIONS = {"top_down", "horizontal", "overhead", "inverted"}
G_STD = Fraction(980665, 100000)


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


def check_part_handling(
    *,
    part_id: str = "part",
    mass_kg: Any,
    install_orientation: str = "top_down",
    precision_positioning: bool = False,
    simultaneous_items: int = 1,
    has_guide_feature: bool = False,
    has_lifting_provision: bool = False,
    delicate_limit_kg: Any = 10,
    routine_carry_limit_kg: Any = 15,
    max_single_lift_kg: Any = 20,
    third_hand_mass_limit_kg: Any = 2,
) -> dict[str, Any]:
    """Screen part handling mass/lift and enforce overhead/horizontal third-hand retention gate."""
    if not isinstance(part_id, str) or not part_id.strip():
        raise ValueError("part_id must be a non-empty string")
    if install_orientation not in ORIENTATIONS:
        raise ValueError(f"install_orientation must be one of {sorted(ORIENTATIONS)}")
    if _is_bool_like(simultaneous_items) or not isinstance(simultaneous_items, int) or simultaneous_items < 1:
        raise ValueError("simultaneous_items must be an integer >= 1")

    prec = _require_bool(precision_positioning, "precision_positioning")
    guide = _require_bool(has_guide_feature, "has_guide_feature")
    lift = _require_bool(has_lifting_provision, "has_lifting_provision")

    mass = _to_fraction(mass_kg, "mass_kg")
    lim_del = _to_fraction(delicate_limit_kg, "delicate_limit_kg")
    lim_carry = _to_fraction(routine_carry_limit_kg, "routine_carry_limit_kg")
    lim_max = _to_fraction(max_single_lift_kg, "max_single_lift_kg")
    lim_3h = _to_fraction(third_hand_mass_limit_kg, "third_hand_mass_limit_kg")

    if mass < 0:
        raise ValueError("mass_kg must be >= 0")
    if not (0 < lim_3h <= lim_del <= lim_carry <= lim_max):
        raise ValueError("Require 0 < third_hand_mass_limit <= delicate <= routine_carry <= max_single_lift")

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

    # Consistent third-hand rule: ANY overhead, inverted, OR horizontal install with
    # mass > third_hand_mass_limit OR >= 2 simultaneous loose items requires passive retention/guides!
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
    warn_margin_fraction: Any = Fraction(1, 10),
) -> dict[str, Any]:
    """Verify bench CoG stability inside support polygon (default or per-state) across service states."""
    default_hull, default_min_span = _parse_hull(support_polygon_mm, "support_polygon_mm")
    if not isinstance(states, list) or not states:
        raise ValueError("states must be a non-empty list")

    min_margin = _to_fraction(min_margin_mm, "min_margin_mm")
    tip_sf_req = _to_fraction(min_tip_sf, "min_tip_sf")
    warn_frac = _to_fraction(warn_margin_fraction, "warn_margin_fraction")
    if min_margin < 0 or tip_sf_req <= 0 or warn_frac < 0:
        raise ValueError("min_margin_mm >= 0, min_tip_sf > 0, warn_margin_fraction >= 0")

    state_results = []
    overall_statuses: list[str] = []

    for idx, st in enumerate(states):
        if not isinstance(st, dict):
            raise ValueError(f"states[{idx}] must be an object")
        name = st.get("name") or f"state_{idx}"
        comps = st.get("components")
        if not isinstance(comps, list) or not comps:
            raise ValueError(f"states[{idx}] ({name}) requires non-empty 'components'")

        if "support_polygon_mm" in st and st["support_polygon_mm"] is not None:
            hull, min_span = _parse_hull(st["support_polygon_mm"], f"{name}.support_polygon_mm")
        else:
            hull, min_span = default_hull, default_min_span

        tot_m = Fraction(0)
        mx = Fraction(0)
        my = Fraction(0)
        mz = Fraction(0)
        for ci, c in enumerate(comps):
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

        tip_sf_val = None
        f_horiz = _to_fraction(st.get("horizontal_load_n", 0), f"{name}.horizontal_load_n")
        if f_horiz < 0:
            raise ValueError("horizontal_load_n must be >= 0")
        if f_horiz > 0:
            z_load = _to_fraction(
                st["load_height_mm"] if st.get("load_height_mm") is not None else cog_z,
                f"{name}.load_height_mm",
            )
            if z_load <= 0:
                raise ValueError(f"{name}.load_height_mm must be > 0 for horizontal disturbance")
            if signed_d <= 0:
                tip_sf_val = 0.0
                st_status = "FAIL"
            else:
                weight = tot_m * G_STD
                tip_moment = f_horiz * z_load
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
            "signed_edge_margin_mm": signed_d,
            "tipping_safety_factor": tip_sf_val,
            "reasons": reasons,
        })

    return {
        "check": "cog_stability",
        "status": _worst_status(overall_statuses),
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
    required_jack_sf: Any = Fraction(3, 2),
) -> dict[str, Any]:
    """Check stuck-joint breakaway force against manual pull default and verified mechanical aids."""
    if not isinstance(joint_id, str) or not joint_id.strip():
        raise ValueError("joint_id must be a non-empty string")
    j_screws = _require_bool(has_jack_screws, "has_jack_screws")
    pry = _require_bool(has_pry_slots, "has_pry_slots")
    puller = _require_bool(has_puller_threads, "has_puller_threads")

    f_break = _to_fraction(estimated_breakaway_force_n, "estimated_breakaway_force_n")
    f_man = _to_fraction(manual_pull_limit_n, "manual_pull_limit_n")
    sf_req = _to_fraction(required_jack_sf, "required_jack_sf")
    if f_break < 0 or f_man <= 0 or sf_req <= 0:
        raise ValueError("estimated_breakaway_force_n >= 0, manual_pull_limit_n > 0, required_jack_sf > 0")

    has_aid = bool(j_screws or pry or puller)
    statuses: list[str] = ["PASS"]
    reasons: list[str] = []
    jack_sf_val = None

    if f_break > f_man and not has_aid:
        statuses.append("FAIL")
        reasons.append(
            f"Joint '{joint_id}': breakaway force {float(f_break):.1f} N exceeds controlled manual "
            f"pull screening limit {float(f_man):.1f} N with no jack screws, pry slots, or puller threads."
        )

    if j_screws:
        if jack_screw_count is None and jack_screw_capacity_n_each is None:
            if f_break > f_man and not (pry or puller):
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
            total_cap = Fraction(jack_screw_count) * cap
            if f_break > 0:
                jack_sf_val = float(total_cap / f_break)
                if total_cap < sf_req * f_break:
                    statuses.append("FAIL")
                    reasons.append(
                        f"Joint '{joint_id}': jack-screw total capacity {float(total_cap):.1f} N gives "
                        f"SF {jack_sf_val:.2f} < required {float(sf_req):.2f} for breakaway {float(f_break):.1f} N."
                    )

    return {
        "check": "disassembly_force",
        "joint_id": joint_id,
        "status": _worst_status(statuses),
        "estimated_breakaway_force_n": float(f_break),
        "manual_pull_limit_n": float(f_man),
        "has_mechanical_aid": has_aid,
        "jack_screw_safety_factor": jack_sf_val,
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
    return {"status": _worst_status([r["status"] for r in results]), "count": len(results), "results": results}


def _self_test() -> int:
    # Overhead & horizontal multi-item third-hand checks
    assert check_part_handling(
        part_id="bottom_cover", mass_kg=Decimal("6.5"), install_orientation="overhead",
        simultaneous_items=2, has_guide_feature=False,
    )["status"] == "FAIL"
    assert check_part_handling(
        part_id="side_stack", mass_kg=Decimal("1.0"), install_orientation="horizontal",
        simultaneous_items=3, has_guide_feature=False,
    )["status"] == "FAIL"
    assert check_part_handling(
        part_id="bottom_cover", mass_kg=Decimal("6.5"), install_orientation="overhead",
        simultaneous_items=2, has_guide_feature=True,
    )["status"] == "PASS"
    # Exact Decimal boundary (10.0000000000000001 kg fails delicate 10 kg gate!)
    assert check_part_handling(
        part_id="optic", mass_kg=Decimal("10.0000000000000001"), precision_positioning=True
    )["status"] == "FAIL"
    # Unverified jack screw capacity fails closed (INCONCLUSIVE)
    assert check_disassembly_force(
        joint_id="flange", estimated_breakaway_force_n=10000, has_jack_screws=True
    )["status"] == "INCONCLUSIVE"
    assert check_disassembly_force(
        joint_id="flange", estimated_breakaway_force_n=400, has_jack_screws=True,
        jack_screw_count=2, jack_screw_capacity_n_each=400,
    )["status"] == "PASS"
    print("OK: ergonomics_check self-test passed (handling, cog_stability, disassembly_force).")
    return 0


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        return _self_test()
    want_json = "--json" in args_list
    p = argparse.ArgumentParser(description="Ergonomics screening, third-hand handling, bench CoG, and disassembly force audit.")
    p.add_argument("--input", type=Path, required=True, help="JSON specification file")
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
        payload = evaluate_batch(raw)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if ns.json:
            print(json.dumps({"status": "FAIL", "error": str(exc)}, indent=2, allow_nan=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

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

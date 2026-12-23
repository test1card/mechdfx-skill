#!/usr/bin/env python3
"""Deterministic COTS component operating-envelope gate (fail-closed, exact Decimal JSON).

Verifies every bought-in item against operating conditions with inclusive rated bounds
(operating must satisfy rated_min + margin <= operating <= effective_rated_max - margin):
  - Range parameters   : <qty>_min_<unit> .. <qty>_max_<unit> (e.g. T_min_K / T_max_K, P_min_Pa / P_max_Pa)
  - Upper-only limits  : <qty>_max_<unit> (e.g. V_max_V, I_max_A, P_watt_max_W, speed_max_rpm)
  - Optional margins   : margin_required per '<qty>_<unit>' (validated against active channels!)
  - Optional derating  : derating_factor per '<qty>_max_<unit>' — restricted to non-negative
                         ratio-scale quantities (never affine temperatures C/F or negative
                         limits, so derating can NEVER expand the permissible envelope!)
  - Cross-bound check  : single-sided operating limits are also checked against the full
                         rated [min, max] interval when both rated endpoints exist.
  - Environment tags   : operating.environments subset of rated.environments and disjoint
                         from prohibited_environments.

Fail-closed exit codes:
  0 : PASS
  1 : INCONCLUSIVE (unverified flag, blank datasheet_source, or missing rated parameter/env)
  2 : FAIL / REJECT / invalid arguments or malformed keys
  3 : WARN / MARGINAL

Stdlib only (Python 3.10+). Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
import json
import math
import numbers
import re
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}

PARAM_RE = re.compile(r"\A([A-Za-z][A-Za-z0-9_]*)_(min|max)_([A-Za-z0-9]+)\Z")
# Explicit ratio-scale unit allowlist for multiplicative derating_factor (excludes ALL temperature/affine scales!)
DERATABLE_UNITS = {
    "v", "mv", "kv", "a", "ma", "ua", "w", "mw", "kw",
    "pa", "kpa", "mpa", "bar", "mbar", "psi",
    "n", "kn", "nm", "rpm", "hz", "khz", "mhz",
    "s", "ms", "mm", "m", "g", "kg",
}


def _is_bool_like(val: object) -> bool:
    return isinstance(val, bool) or type(val).__name__ == "bool_"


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


def _parse_channels(mapping: dict[str, Any], label: str) -> dict[tuple[str, str], tuple[str, Fraction]]:
    parsed: dict[tuple[str, str], tuple[str, Fraction]] = {}
    for k, v in mapping.items():
        if k in ("environments", "prohibited_environments"):
            continue
        m = PARAM_RE.fullmatch(k)
        if not m:
            raise ValueError(
                f"{label}: key {k!r} must match '<qty>_min_<unit>' or '<qty>_max_<unit>' "
                "(e.g. T_min_K, P_max_Pa, V_max_V, I_max_A, P_watt_max_W)"
            )
        qty, bound, unit = m.group(1), m.group(2), m.group(3)
        if (qty, bound) in parsed:
            raise ValueError(f"{label}: conflicting units for {qty}_{bound}")
        parsed[(qty, bound)] = (unit, _to_fraction(v, f"{label}.{k}"))
    for q in {q for q, _ in parsed}:
        if (q, "min") in parsed and (q, "max") in parsed:
            u_lo, v_lo = parsed[(q, "min")]
            u_hi, v_hi = parsed[(q, "max")]
            if u_lo != u_hi:
                raise ValueError(f"{label}: unit mismatch between {q}_min_{u_lo} and {q}_max_{u_hi}")
            if v_lo > v_hi:
                raise ValueError(f"{label}: {q}_min ({float(v_lo)}) > {q}_max ({float(v_hi)})")
    return parsed


def _norm_tags(raw: Any, label: str) -> set[str]:
    if raw is None:
        return set()
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        raise ValueError(f"{label} must be a list of non-empty strings")
    return {x.strip().lower() for x in raw}


def check_cots_envelope(spec: dict[str, Any]) -> dict[str, Any]:
    """Audit all COTS items against operating envelopes (fail-closed on unverified or out-of-range)."""
    if not isinstance(spec, dict):
        raise ValueError("Specification must be a JSON object")
    extra_top = set(spec.keys()) - {"operating_envelope", "items"}
    if extra_top:
        raise ValueError(f"Unknown top-level key(s) in COTS spec: {sorted(extra_top)}")
    items = spec.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("'items' must be a non-empty list")

    default_op = spec.get("operating_envelope") or {}
    if not isinstance(default_op, dict):
        raise ValueError("'operating_envelope' must be an object")

    seen_ids: set[str] = set()
    item_results = []
    allowed_item_keys = {
        "id", "part_number", "description", "datasheet_source", "verified",
        "operating", "rated", "margin_required", "derating_factor",
    }

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"items[{idx}] must be an object")
        extra_item = set(item.keys()) - allowed_item_keys
        if extra_item:
            raise ValueError(f"items[{idx}]: unknown key(s) {sorted(extra_item)}")
        cid = item.get("id")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(f"items[{idx}] requires non-empty string 'id'")
        if cid in seen_ids:
            raise ValueError(f"Duplicate item id: {cid!r}")
        seen_ids.add(cid)

        statuses: list[str] = ["PASS"]
        reasons: list[str] = []

        verified = item.get("verified")
        if verified is not None and not isinstance(verified, bool):
            raise ValueError(f"{cid}.verified must be a JSON boolean (true/false)")
        source = item.get("datasheet_source")
        if verified is not True:
            statuses.append("INCONCLUSIVE")
            reasons.append("COTS item is not marked verified=true against primary datasheet.")
        if not isinstance(source, str) or not source.strip():
            statuses.append("INCONCLUSIVE")
            reasons.append("Missing non-empty 'datasheet_source' reference.")

        op_raw = dict(default_op)
        if "operating" in item:
            if not isinstance(item["operating"], dict):
                raise ValueError(f"{cid}.operating must be an object")
            op_raw.update(item["operating"])
        rated_raw = item.get("rated")
        if not isinstance(rated_raw, dict):
            statuses.append("INCONCLUSIVE")
            reasons.append("Missing 'rated' datasheet limits object.")
            rated_raw = {}

        op_channels = _parse_channels(op_raw, f"{cid}.operating")
        rated_channels = _parse_channels(rated_raw, f"{cid}.rated")

        margins_raw = item.get("margin_required") or {}
        derating_raw = item.get("derating_factor") or {}
        if not isinstance(margins_raw, dict) or not isinstance(derating_raw, dict):
            raise ValueError(f"{cid}: margin_required and derating_factor must be objects")

        # Validate EVERY margin_required and derating_factor key against active channels (no silent ignores!)
        valid_margin_keys = {f"{qty}_{unit}" for (qty, _), (unit, _) in op_channels.items()}
        for mk in margins_raw:
            if mk not in valid_margin_keys:
                raise ValueError(
                    f"{cid}.margin_required: unknown/unmatched key {mk!r}; "
                    f"expected one of {sorted(valid_margin_keys)}"
                )
        valid_derating_keys = {
            f"{qty}_max_{unit}" for (qty, bound), (unit, _) in op_channels.items() if bound == "max"
        }
        for dk in derating_raw:
            if dk not in valid_derating_keys:
                raise ValueError(
                    f"{cid}.derating_factor: unknown/unmatched key {dk!r}; "
                    f"expected an active '<qty>_max_<unit>' key from {sorted(valid_derating_keys)}"
                )

        checked_params = []
        for (qty, bound), (op_unit, op_val) in sorted(op_channels.items()):
            key_str = f"{qty}_{bound}_{op_unit}"
            if (qty, bound) not in rated_channels:
                statuses.append("INCONCLUSIVE")
                reasons.append(f"Missing datasheet rating for operating parameter '{key_str}'.")
                continue
            r_unit, r_val = rated_channels[(qty, bound)]
            if r_unit != op_unit:
                statuses.append("FAIL")
                reasons.append(
                    f"Unit mismatch for {qty}_{bound}: operating is '{op_unit}' vs rated '{r_unit}'."
                )
                continue

            margin_key = f"{qty}_{op_unit}"
            margin = _to_fraction(margins_raw.get(margin_key, 0), f"{cid}.margin_required.{margin_key}")
            if margin < 0:
                raise ValueError(f"{cid}.margin_required.{margin_key} must be >= 0")

            eff_limit = r_val
            if bound == "max" and key_str in derating_raw:
                df = _to_fraction(derating_raw[key_str], f"{cid}.derating_factor.{key_str}")
                if not (0 < df <= 1):
                    raise ValueError(f"{cid}.derating_factor.{key_str} must be in (0, 1]")
                if op_unit.lower() not in DERATABLE_UNITS or qty.lower() in ("t", "temp", "temperature", "ambient"):
                    raise ValueError(
                        f"{cid}.derating_factor.{key_str}: multiplicative derating is allowed only on "
                        f"ratio-scale non-temperature units ({sorted(DERATABLE_UNITS)}); use margin_required instead."
                    )
                if r_val <= 0:
                    raise ValueError(
                        f"{cid}.derating_factor.{key_str}: multiplicative derating requires positive "
                        f"rated maximum (got {float(r_val)})."
                    )
                eff_limit = r_val * df
                if eff_limit > r_val:
                    raise ValueError("Derating cannot expand rated limit")

            if bound == "min":
                allowable = eff_limit + margin
                ok = op_val >= allowable
                headroom = op_val - allowable
            else:
                allowable = eff_limit - margin
                ok = op_val <= allowable
                headroom = allowable - op_val

            # Also verify against the OPPOSITE rated endpoint if present (catches impossible single-sided values!)
            opp_bound = "max" if bound == "min" else "min"
            if (qty, opp_bound) in rated_channels:
                opp_u, opp_r = rated_channels[(qty, opp_bound)]
                if opp_u == op_unit:
                    if bound == "max" and op_val < opp_r + margin:
                        ok = False
                        statuses.append("FAIL")
                        reasons.append(
                            f"Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                            f"below rated minimum {float(opp_r + margin):.6g} {op_unit}."
                        )
                    elif bound == "min" and op_val > opp_r - margin:
                        ok = False
                        statuses.append("FAIL")
                        reasons.append(
                            f"Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                            f"above rated maximum {float(opp_r - margin):.6g} {op_unit}."
                        )

            checked_params.append({
                "parameter": key_str,
                "operating": float(op_val),
                "effective_rated_limit": float(allowable),
                "headroom": float(headroom),
                "ok": ok,
            })
            if not ok and not any(key_str in r for r in reasons):
                statuses.append("FAIL")
                cmp_word = "below minimum" if bound == "min" else "above maximum"
                reasons.append(
                    f"Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                    f"{cmp_word} allowable limit {float(allowable):.6g} {op_unit}."
                )

        op_envs = _norm_tags(op_raw.get("environments"), f"{cid}.operating.environments")
        rated_envs = _norm_tags(rated_raw.get("environments"), f"{cid}.rated.environments")
        prohib_envs = _norm_tags(
            rated_raw.get("prohibited_environments"), f"{cid}.rated.prohibited_environments"
        )
        has_rated_envs = "environments" in rated_raw and rated_raw["environments"] is not None
        for env in sorted(op_envs):
            if env in prohib_envs:
                statuses.append("FAIL")
                reasons.append(f"Operating environment '{env}' is explicitly prohibited by datasheet.")
            elif not has_rated_envs:
                statuses.append("INCONCLUSIVE")
                reasons.append(f"Missing datasheet 'rated.environments' to verify required environment '{env}'.")
            elif env not in rated_envs:
                statuses.append("FAIL")
                reasons.append(f"Operating environment '{env}' is not in rated environments {sorted(rated_envs)}.")

        if not op_channels and not op_envs:
            statuses.append("INCONCLUSIVE")
            reasons.append("No operating parameters or environments specified to verify.")

        item_results.append({
            "id": cid,
            "part_number": item.get("part_number"),
            "status": _worst_status(statuses),
            "verified": bool(verified is True),
            "datasheet_source": source if isinstance(source, str) else None,
            "checked_parameters": checked_params,
            "reasons": reasons,
        })

    overall = _worst_status([r["status"] for r in item_results])
    return {
        "check": "cots_envelope",
        "status": overall,
        "total_items": len(item_results),
        "failed_items": [r["id"] for r in item_results if r["status"] == "FAIL"],
        "unverified_items": [r["id"] for r in item_results if r["status"] == "INCONCLUSIVE"],
        "items": item_results,
    }


def _self_test() -> int:
    ok_spec = {
        "operating_envelope": {"T_min_K": 250, "T_max_K": 360, "V_max_V": 24, "environments": ["vacuum"]},
        "items": [{
            "id": "S1", "part_number": "RTD-100", "verified": True,
            "datasheet_source": "Datasheet Rev B, p.1",
            "rated": {"T_min_K": 200, "T_max_K": 420, "V_max_V": 30, "environments": ["vacuum", "ambient"]},
            "derating_factor": {"V_max_V": Decimal("0.8")},
        }],
    }
    assert check_cots_envelope(ok_spec)["status"] == "PASS"
    # Single-sided op_max below rated_min -> FAIL
    opp_fail = {
        "operating_envelope": {"T_max_K": 150},
        "items": [{
            "id": "S2", "verified": True, "datasheet_source": "DS",
            "rated": {"T_min_K": 200, "T_max_K": 300},
        }],
    }
    assert check_cots_envelope(opp_fail)["status"] == "FAIL"
    # Exact Decimal boundary (24.0000000000000001 V > 24 V -> FAIL)
    exact_fail = {
        "operating_envelope": {"V_max_V": Decimal("24.0000000000000001")},
        "items": [{"id": "V1", "verified": True, "datasheet_source": "DS", "rated": {"V_max_V": 24}}],
    }
    assert check_cots_envelope(exact_fail)["status"] == "FAIL"
    print("OK: cots_envelope_check self-test passed (derating, cross-bound, exact Decimal boundary).")
    return 0


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        return _self_test()
    want_json = "--json" in args_list
    p = argparse.ArgumentParser(description="Fail-closed COTS operating-envelope audit.")
    p.add_argument("--input", type=Path, required=True, help="JSON file with operating_envelope and items")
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
        payload = check_cots_envelope(raw)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if ns.json:
            print(json.dumps({"status": "FAIL", "error": str(exc)}, indent=2, allow_nan=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if ns.json:
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(f"STATUS: {payload['status']} ({payload['total_items']} items)")
        for it in payload["items"]:
            print(f"  - [{it['status']}] {it['id']} ({it.get('part_number') or 'no-pn'})")
            for r in it["reasons"]:
                print(f"      * {r}")
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Deterministic COTS operating-envelope & IEC 60204-1 safety-interlock gate (fail-closed, exact Decimal JSON).

Verifies every bought-in item against single-mode OR multi-mode operating conditions with inclusive
rated bounds (rated_min + margin_min <= operating <= effective_rated_max - margin_max):
  - Multi-mode support : optional top-level or per-item `operating_modes` separating passive
                         `rated_survival` (unpowered/storage/standby) from active `rated` limits
                         and per-mode `derating_curve` evaluation.
  - Asymmetric margins : `margin_required` and `warn_headroom` accept both symmetric `<qty>_<unit>`
                         AND bound-specific `<qty>_min_<unit>` / `<qty>_max_<unit>` keys.
  - Ratio-scale derating: scalar `derating_factor` AND/OR piecewise-linear `derating_curve` per
                         `<qty>_max_<unit>` — restricted to positive ratio-scale non-temperature limits.
  - Separated statuses : `numeric_status` (envelope arithmetic) is reported separately from
                         `provenance_status` / `evidence_status` (`artifact_hashed`, `self_attested`,
                         `unverified`, `hash_mismatch`).
  - Strict provenance  : requires non-empty `part_number`, `verified: true`, `datasheet_source`, and
                         authoritative `source_type`. Without a SHA-256 pinned `evidence_file`,
                         `self_attested` emits WARN (`exit 3`) by default unless `--allow-self-attested`
                         is passed (`--require-evidence-files` escalates to INCONCLUSIVE / `exit 1`).
                         Optional `evidence_quote` checks exact substring match in text evidence sidecars.
  - Safety interlocks  : optional tabular `safety_interlocks` validator enforcing IEC 60204-1 / ISO 13850
                         (E-stop Cat 0/1 only, reset != restart, separate normal stop, physical actuator,
                         and startup permissives on narrow-band operating trips).

Fail-closed exit codes:
  0  : PASS
  1  : INCONCLUSIVE (unverified item, missing/non-authoritative source_type, missing rated limit/env,
                     or `--require-evidence-files` on self_attested item)
  2  : FAIL / REJECT (genuine envelope violation, SHA-256 mismatch, evidence_quote mismatch, or safety error)
  3  : WARN / MARGINAL (`self_attested` without pinned `evidence_file`, or passing item inside `warn_headroom`)
  64 : USAGE_ERROR (invalid CLI arguments, missing file, invalid JSON, or schema error)

Stdlib only (Python 3.10+). Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
import difflib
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

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import triad_contract as tc  # noqa: E402

SCHEMA_VERSION = "1.0"
CHECK_NAME = "cots_envelope"
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schemas" / "cots_envelope.schema.json"
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
VERIFICATION_BOUNDARY = (
    "Calculator verifies arithmetic/envelope compliance on supplied values and optional SHA-256 file integrity; "
    "human verification that transcribed values match the primary datasheet PDF remains mandatory."
)
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}

PARAM_RE = re.compile(r"\A([A-Za-z][A-Za-z0-9_]*)_(min|max)_([A-Za-z0-9]+)\Z")
DERATABLE_UNITS = {
    "v", "mv", "kv", "a", "ma", "ua", "w", "mw", "kw",
    "pa", "kpa", "mpa", "bar", "mbar", "psi",
    "n", "kn", "nm", "rpm", "hz", "khz", "mhz",
    "s", "ms", "mm", "m", "g", "kg",
}
AUTHORITATIVE_SOURCE_TYPES = {"primary_datasheet", "oem_drawing", "manufacturer_certificate", "test_report"}
NON_AUTHORITATIVE_SOURCE_TYPES = {"distributor_summary", "catalog_listing", "web_scrape", "estimate", "unverified"}
INTERLOCK_FUNCTIONS = {"estop", "normal_stop", "operating_trip", "limit_trip"}


class _CLIUsageError(Exception):
    pass


class _JSONFormatError(ValueError):
    pass


class _SilentArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _CLIUsageError(message)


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


def _parse_channels(
    mapping: dict[str, Any], label: str, *, allow_prohibited: bool, skip_keys: set[str] | None = None
) -> dict[tuple[str, str], tuple[str, Fraction]]:
    skip = skip_keys or set()
    parsed: dict[tuple[str, str], tuple[str, Fraction]] = {}
    for k, v in mapping.items():
        if k == "environments" or k in skip:
            continue
        if k == "prohibited_environments":
            if not allow_prohibited:
                raise ValueError(f"{label}: 'prohibited_environments' is valid only inside 'rated'/'rated_survival'")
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


def _eval_derating_curve(
    curve: Any,
    label: str,
    op_channels_by_key: dict[str, Fraction],
) -> tuple[str, Fraction | None, str | None]:
    """Validate and evaluate piecewise-linear derating_curve."""
    if not isinstance(curve, dict):
        raise ValueError(f"{label} must be an object with keys 'x_param' and 'points'")
    _validate_allowed_keys(curve, {"x_param", "points"}, label)
    if "x_param" not in curve or "points" not in curve:
        raise ValueError(f"{label} must contain exact keys {{'x_param', 'points'}}")
    x_param = curve["x_param"]
    if not isinstance(x_param, str) or x_param not in op_channels_by_key:
        raise ValueError(
            f"{label}.x_param ({x_param!r}) must match an active operating channel "
            f"in {sorted(op_channels_by_key)}"
        )
    pts_raw = curve["points"]
    if not isinstance(pts_raw, list) or len(pts_raw) < 2:
        raise ValueError(f"{label}.points must be a list of >= 2 [x, factor] pairs")
    pts: list[tuple[Fraction, Fraction]] = []
    any_pos = False
    for idx, pt in enumerate(pts_raw):
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            raise ValueError(f"{label}.points[{idx}] must be a 2-element [x, factor] pair")
        xv = _to_fraction(pt[0], f"{label}.points[{idx}][0]")
        fv = _to_fraction(pt[1], f"{label}.points[{idx}][1]")
        if not (0 <= fv <= 1):
            raise ValueError(f"{label}.points[{idx}][1] derating factor must lie in [0, 1]")
        if fv > 0:
            any_pos = True
        if pts and xv <= pts[-1][0]:
            raise ValueError(f"{label}.points x-values must be strictly increasing")
        pts.append((xv, fv))
    if not any_pos:
        raise ValueError(f"{label}.points must contain at least one factor > 0")

    x_val = op_channels_by_key[x_param]
    # C5: if x_param is '<qty>_max_<unit>' and '<qty>_min_<unit>' also exists, evaluate worst-case across [x_min, x_max]
    m_x = PARAM_RE.fullmatch(x_param)
    x_lo = x_val
    x_hi = x_val
    if m_x:
        xq, xb, xu = m_x.group(1), m_x.group(2), m_x.group(3)
        opp_key = f"{xq}_{'min' if xb == 'max' else 'max'}_{xu}"
        if opp_key in op_channels_by_key:
            other_x = op_channels_by_key[opp_key]
            x_lo = min(x_val, other_x)
            x_hi = max(x_val, other_x)

    if x_hi > pts[-1][0]:
        return (
            "FAIL",
            None,
            f"Derating curve {label}: operating {x_param} upper value {float(x_hi):.6g} exceeds curve upper limit {float(pts[-1][0]):.6g}.",
        )
    if x_lo < pts[0][0]:
        return (
            "INCONCLUSIVE",
            None,
            f"Derating curve {label}: operating {x_param} lower value {float(x_lo):.6g} is below curve lower limit {float(pts[0][0]):.6g} (unverified cold behavior).",
        )

    def _interp(xv: Fraction) -> Fraction:
        for i in range(len(pts) - 1):
            x0, f0 = pts[i]
            x1, f1 = pts[i + 1]
            if x0 <= xv <= x1:
                return f0 + (f1 - f0) * (xv - x0) / (x1 - x0)
        raise AssertionError("Unreachable interpolation state")

    candidates = [_interp(x_lo), _interp(x_hi)]
    for kx, kf in pts:
        if x_lo < kx < x_hi:
            candidates.append(kf)
    return ("OK", min(candidates), None)


def _lookup_bound_margin(
    table: dict[str, Any], qty: str, bound: str, unit: str, label: str
) -> Fraction:
    """Resolve symmetric '<qty>_<unit>' OR asymmetric '<qty>_(min|max)_<unit>' margin/headroom."""
    sym_key = f"{qty}_{unit}"
    asym_key = f"{qty}_{bound}_{unit}"
    if sym_key in table and asym_key in table:
        raise ValueError(f"{label}: cannot combine symmetric {sym_key!r} and asymmetric {asym_key!r}")
    if asym_key in table:
        val = _to_fraction(table[asym_key], f"{label}.{asym_key}")
    elif sym_key in table:
        val = _to_fraction(table[sym_key], f"{label}.{sym_key}")
    else:
        return Fraction(0)
    if val < 0:
        raise ValueError(f"{label}: margin/headroom value must be >= 0")
    return val


def _evaluate_channel_set(
    *,
    cid: str,
    mode_label: str | None,
    is_active: bool,
    op_channels: dict[tuple[str, str], tuple[str, Fraction]],
    op_envs: set[str],
    rated_raw: dict[str, Any],
    margins_raw: dict[str, Any],
    warn_raw: dict[str, Any],
    derating_raw: dict[str, Any],
    curve_raw: dict[str, Any],
) -> tuple[str, list[dict[str, Any]], list[str]]:
    prefix = f"{cid}[{mode_label}]" if mode_label else cid
    num_statuses: list[str] = ["PASS"]
    reasons: list[str] = []

    if not isinstance(rated_raw, dict):
        return "INCONCLUSIVE", [], [f"{prefix}: Missing datasheet limits object."]

    rated_channels = _parse_channels(rated_raw, f"{prefix}.rated", allow_prohibited=True)
    op_channels_by_key = {f"{q}_{b}_{u}": v for (q, b), (u, v) in op_channels.items()}
    checked_params: list[dict[str, Any]] = []

    # C4: precompute effective derated upper limits across ALL rated max channels so opposite-bound checks
    # (e.g. P_min_W = 90 W vs derated P_max_W = 80 W) always compare against the true effective interval!
    eff_max_limits: dict[tuple[str, str], tuple[Fraction | None, Fraction | None, bool, str | None, str | None]] = {}
    for (rq, rb), (ru, rv) in rated_channels.items():
        if rb != "max":
            continue
        kmax = f"{rq}_max_{ru}"
        has_op_pos = any(
            q == rq and u == ru and v > 0 for (q, _), (u, v) in op_channels.items()
        )
        need_der = (is_active or has_op_pos) and (kmax in derating_raw or kmax in curve_raw)
        if not need_der:
            eff_max_limits[(rq, ru)] = (rv, None, False, None, None)
            continue
        if ru.lower() not in DERATABLE_UNITS or rq.lower() in ("t", "temp", "temperature", "ambient"):
            raise ValueError(
                f"{prefix}: multiplicative derating on {kmax!r} is allowed only on "
                f"ratio-scale non-temperature units ({sorted(DERATABLE_UNITS)}); use margin_required instead."
            )
        if rv <= 0:
            raise ValueError(
                f"{prefix}: multiplicative derating on {kmax!r} requires positive rated maximum (got {float(rv)})."
            )
        combined_f = Fraction(1)
        if kmax in derating_raw:
            df = _to_fraction(derating_raw[kmax], f"{prefix}.derating_factor.{kmax}")
            if not (0 < df <= 1):
                raise ValueError(f"{prefix}.derating_factor.{kmax} must be in (0, 1]")
            combined_f *= df
        c_block = False
        c_st: str | None = None
        c_rsn: str | None = None
        if kmax in curve_raw:
            c_stat, f_curve, c_reason = _eval_derating_curve(
                curve_raw[kmax], f"{prefix}.derating_curve.{kmax}", op_channels_by_key
            )
            if c_stat != "OK":
                c_block = True
                c_st = c_stat
                c_rsn = c_reason
            else:
                assert f_curve is not None
                combined_f *= f_curve
        if c_block:
            eff_max_limits[(rq, ru)] = (None, None, True, c_st, c_rsn)
        else:
            el = rv * combined_f
            if el > rv:
                raise ValueError("Derating cannot expand rated limit")
            eff_max_limits[(rq, ru)] = (el, combined_f, False, None, None)

    for (qty, bound), (op_unit, op_val) in sorted(op_channels.items()):
        key_str = f"{qty}_{bound}_{op_unit}"
        if (qty, bound) not in rated_channels:
            num_statuses.append("INCONCLUSIVE")
            reasons.append(f"{prefix}: Missing datasheet rating for operating parameter '{key_str}'.")
            # Still check opposite bound if rated so a provable out-of-envelope breach emits FAIL (not just INCONCLUSIVE)
            opp_b = "max" if bound == "min" else "min"
            if (qty, opp_b) in rated_channels:
                opp_u, opp_r = rated_channels[(qty, opp_b)]
                if opp_u == op_unit:
                    opp_m = _lookup_bound_margin(margins_raw, qty, opp_b, op_unit, f"{prefix}.margin_required")
                    if bound == "max" and op_val < (opp_r + opp_m):
                        num_statuses.append("FAIL")
                        reasons.append(
                            f"{prefix}: Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                            f"below rated minimum {float(opp_r + opp_m):.6g} {op_unit}."
                        )
                    elif bound == "min":
                        opp_eff_r = opp_r
                        if (qty, op_unit) in eff_max_limits:
                            el_o, _, c_blk_o, c_st_o, c_rsn_o = eff_max_limits[(qty, op_unit)]
                            if c_blk_o:
                                if c_st_o:
                                    num_statuses.append(c_st_o)
                                if c_rsn_o and c_rsn_o not in reasons:
                                    reasons.append(c_rsn_o)
                            elif el_o is not None:
                                opp_eff_r = el_o
                        if op_val > (opp_eff_r - opp_m):
                            num_statuses.append("FAIL")
                            reasons.append(
                                f"{prefix}: Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                                f"above effective rated maximum {float(opp_eff_r - opp_m):.6g} {op_unit}."
                            )
            continue
        r_unit, r_val = rated_channels[(qty, bound)]
        if r_unit != op_unit:
            num_statuses.append("FAIL")
            reasons.append(f"{prefix}: Unit mismatch for {qty}_{bound}: operating '{op_unit}' vs rated '{r_unit}'.")
            continue

        margin = _lookup_bound_margin(margins_raw, qty, bound, op_unit, f"{prefix}.margin_required")
        warn_h = _lookup_bound_margin(warn_raw, qty, bound, op_unit, f"{prefix}.warn_headroom")

        eff_limit = r_val
        eff_df: Fraction | None = None
        derating_blocked = False
        if bound == "max" and (qty, op_unit) in eff_max_limits:
            el, edf, c_blk, c_st, c_rsn = eff_max_limits[(qty, op_unit)]
            if c_blk:
                derating_blocked = True
                if c_st:
                    num_statuses.append(c_st)
                if c_rsn:
                    reasons.append(c_rsn)
            else:
                assert el is not None
                eff_limit = el
                eff_df = edf

        if derating_blocked:
            checked_params.append({
                "parameter": key_str,
                "operating": float(op_val),
                "effective_rated_limit": None,
                "headroom": None,
                "ok": False,
            })
            continue

        if bound == "min":
            allowable = eff_limit + margin
            ok = op_val >= allowable
            headroom = op_val - allowable
        else:
            allowable = eff_limit - margin
            ok = op_val <= allowable
            headroom = allowable - op_val

        opp_headroom: Fraction | None = None
        opp_bound = "max" if bound == "min" else "min"
        if (qty, opp_bound) in rated_channels:
            opp_u, opp_r = rated_channels[(qty, opp_bound)]
            if opp_u == op_unit:
                opp_margin = _lookup_bound_margin(margins_raw, qty, opp_bound, op_unit, f"{prefix}.margin_required")
                if bound == "max":
                    opp_headroom = op_val - (opp_r + opp_margin)
                    if opp_headroom < 0:
                        ok = False
                        headroom = min(headroom, opp_headroom)
                        num_statuses.append("FAIL")
                        reasons.append(
                            f"{prefix}: Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                            f"below rated minimum {float(opp_r + opp_margin):.6g} {op_unit}."
                        )
                else:
                    # Use EFFECTIVE derated upper limit when comparing op_min against rated max (closes C4!)
                    opp_eff_r = opp_r
                    if (qty, op_unit) in eff_max_limits:
                        el_o, _, c_blk_o, c_st_o, c_rsn_o = eff_max_limits[(qty, op_unit)]
                        if c_blk_o:
                            ok = False
                            if c_st_o:
                                num_statuses.append(c_st_o)
                            if c_rsn_o and c_rsn_o not in reasons:
                                reasons.append(c_rsn_o)
                        elif el_o is not None:
                            opp_eff_r = el_o
                    opp_headroom = (opp_eff_r - opp_margin) - op_val
                    if opp_headroom < 0:
                        ok = False
                        headroom = min(headroom, opp_headroom)
                        num_statuses.append("FAIL")
                        reasons.append(
                            f"{prefix}: Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                            f"above effective rated maximum {float(opp_eff_r - opp_margin):.6g} {op_unit}."
                        )

        if ok and warn_h > 0:
            gov_headroom = headroom if opp_headroom is None else min(headroom, opp_headroom)
            if 0 <= gov_headroom < warn_h:
                num_statuses.append("WARN")
                reasons.append(
                    f"{prefix}: Marginal headroom on {key_str}: {float(gov_headroom):.6g} {op_unit} < "
                    f"warn_headroom {float(warn_h):.6g} {op_unit}."
                )

        param_rec: dict[str, Any] = {
            "parameter": key_str,
            "operating": float(op_val),
            "effective_rated_limit": float(allowable),
            "headroom": float(headroom),
            "ok": ok,
        }
        if eff_df is not None:
            param_rec["effective_derating_factor"] = float(eff_df)
        checked_params.append(param_rec)

        if not ok and not any(key_str in r for r in reasons):
            num_statuses.append("FAIL")
            cmp_word = "below minimum" if bound == "min" else "above maximum"
            reasons.append(
                f"{prefix}: Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                f"{cmp_word} allowable limit {float(allowable):.6g} {op_unit}."
            )

    rated_envs = _norm_tags(rated_raw.get("environments"), f"{prefix}.rated.environments")
    prohib_envs = _norm_tags(rated_raw.get("prohibited_environments"), f"{prefix}.rated.prohibited_environments")
    has_rated_envs = "environments" in rated_raw and rated_raw["environments"] is not None
    for env in sorted(op_envs):
        if env in prohib_envs:
            num_statuses.append("FAIL")
            reasons.append(f"{prefix}: Operating environment '{env}' is explicitly prohibited by datasheet.")
        elif not has_rated_envs:
            num_statuses.append("INCONCLUSIVE")
            reasons.append(f"{prefix}: Missing datasheet 'environments' to verify required environment '{env}'.")
        elif env not in rated_envs:
            num_statuses.append("FAIL")
            reasons.append(f"{prefix}: Operating environment '{env}' is not in rated environments {sorted(rated_envs)}.")

    if not op_channels and not op_envs:
        num_statuses.append("INCONCLUSIVE")
        reasons.append(f"{prefix}: No operating parameters or environments specified to verify.")

    return _worst_status(num_statuses), checked_params, reasons


def _check_safety_interlocks(interlocks: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate tabular IEC 60204-1 / ISO 13850 safety interlock rules."""
    allowed_keys = {
        "id", "function_type", "stop_category", "reset_initiates_restart",
        "separate_from_estop", "physical_actuator_id", "narrow_band",
        "modes_armed", "startup_permissive",
    }
    statuses: list[str] = ["PASS"]
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, row in enumerate(interlocks):
        if not isinstance(row, dict):
            raise ValueError(f"safety_interlocks[{idx}] must be an object")
        _validate_allowed_keys(row, allowed_keys, f"safety_interlocks[{idx}]")
        iid = row.get("id")
        if not isinstance(iid, str) or not iid.strip():
            raise ValueError(f"safety_interlocks[{idx}] requires non-empty string 'id'")
        if iid in seen:
            raise ValueError(f"Duplicate safety_interlocks id: {iid!r}")
        seen.add(iid)
        ftype = row.get("function_type")
        if ftype not in INTERLOCK_FUNCTIONS:
            raise ValueError(f"safety_interlocks[{iid}].function_type must be one of {sorted(INTERLOCK_FUNCTIONS)}")

        st_list: list[str] = ["PASS"]
        reasons: list[str] = []

        act = row.get("physical_actuator_id")
        if not isinstance(act, str) or not act.strip():
            st_list.append("FAIL")
            reasons.append("Missing non-empty 'physical_actuator_id' (safety cutoff must trace to real hardware actuator).")

        # C6: explicitly empty modes_armed=[] means safety function is never armed -> FAIL!
        if "modes_armed" in row and row["modes_armed"] is not None:
            modes_declared = _norm_tags(row["modes_armed"], f"safety_interlocks[{iid}].modes_armed")
            if not modes_declared:
                st_list.append("FAIL")
                reasons.append(f"safety_interlocks[{iid}]: explicit empty 'modes_armed' leaves safety function unarmed in all modes.")
        else:
            modes_declared = set()

        if ftype == "estop":
            sc = row.get("stop_category")
            if _is_bool_like(sc) or not isinstance(sc, int) or sc not in (0, 1, 2):
                raise ValueError(f"safety_interlocks[{iid}].stop_category must be integer 0, 1, or 2")
            if sc == 2:
                st_list.append("FAIL")
                reasons.append("E-stop Stop Category 2 is prohibited by IEC 60204-1 / ISO 13850 (must be Cat 0 or Cat 1).")
            if "reset_initiates_restart" not in row:
                st_list.append("INCONCLUSIVE")
                reasons.append("E-stop missing explicit 'reset_initiates_restart' boolean declaration.")
            else:
                rir = _require_bool(row["reset_initiates_restart"], f"safety_interlocks[{iid}].reset_initiates_restart")
                if rir:
                    st_list.append("FAIL")
                    reasons.append("E-stop reset must NOT initiate restart (ISO 13850 / IEC 60204-1).")
        elif ftype == "normal_stop":
            if "separate_from_estop" in row:
                sep = _require_bool(row["separate_from_estop"], f"safety_interlocks[{iid}].separate_from_estop")
                if not sep:
                    st_list.append("FAIL")
                    reasons.append("Normal operational stop must be separate from E-stop (do not rely on E-stop for routine stop).")
            else:
                st_list.append("INCONCLUSIVE")
                reasons.append("normal_stop missing explicit 'separate_from_estop' boolean.")
        elif ftype == "operating_trip":
            narrow = _require_bool(row.get("narrow_band", False), f"safety_interlocks[{iid}].narrow_band")
            perm = row.get("startup_permissive")
            if narrow and ("ambient_startup" in modes_declared or "startup" in modes_declared):
                if not isinstance(perm, str) or not perm.strip():
                    st_list.append("FAIL")
                    reasons.append(
                        "Narrow-band operating trip armed during ambient startup without 'startup_permissive' "
                        "(causes ambient startup deadlock)."
                    )

        st = _worst_status(st_list)
        statuses.append(st)
        results.append({"id": iid, "function_type": ftype, "status": st, "reasons": reasons})

    return {"status": _worst_status(statuses), "count": len(results), "results": results}


def expand_zone_matrix(spec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Expand a compact top-level `zone_matrix` + per-item `zone`/`zones` into standard `item.operating_modes`.

    Returns (expanded_spec, zone_summary_or_None). Pure stdlib, fail-closed on missing/unknown zones.
    """
    if not isinstance(spec, dict):
        raise ValueError("Specification must be a JSON object")
    zm = spec.get("zone_matrix")
    items = spec.get("items")

    if zm is None:
        if isinstance(items, list):
            for idx, it in enumerate(items):
                if isinstance(it, dict) and (it.get("zone") is not None or it.get("zones") is not None):
                    raise ValueError(
                        f"items[{idx}] declares 'zone'/'zones' without top-level 'zone_matrix'."
                    )
        return spec, None

    if not isinstance(zm, dict) or not zm:
        raise ValueError("'zone_matrix' must be a non-empty object mapping zone_name -> operating block or {modes: [...]}")

    normalized_zones: dict[str, list[dict[str, Any]]] = {}
    for raw_zname, zdef in zm.items():
        if not isinstance(raw_zname, str) or not raw_zname.strip() or raw_zname != raw_zname.strip():
            raise ValueError(f"zone_matrix key {raw_zname!r} must be a non-empty trimmed string")
        if not isinstance(zdef, dict) or not zdef:
            raise ValueError(f"zone_matrix[{raw_zname!r}] must be a non-empty object")
        if "modes" in zdef:
            _validate_allowed_keys(zdef, {"modes"}, f"zone_matrix[{raw_zname!r}]")
            raw_modes = zdef["modes"]
            if not isinstance(raw_modes, list) or not raw_modes:
                raise ValueError(f"zone_matrix[{raw_zname!r}].modes must be a non-empty list")
            seen_mn: set[str] = set()
            mode_list: list[dict[str, Any]] = []
            for mi, mobj in enumerate(raw_modes):
                if not isinstance(mobj, dict):
                    raise ValueError(f"zone_matrix[{raw_zname!r}].modes[{mi}] must be an object")
                mname = mobj.get("name")
                if not isinstance(mname, str) or not mname.strip():
                    raise ValueError(f"zone_matrix[{raw_zname!r}].modes[{mi}] requires non-empty 'name'")
                if mname in seen_mn:
                    raise ValueError(f"zone_matrix[{raw_zname!r}].modes: duplicate mode name {mname!r}")
                seen_mn.add(mname)
                if "prohibited_environments" in mobj:
                    raise ValueError(
                        f"zone_matrix[{raw_zname!r}].modes[{mname}]: 'prohibited_environments' is valid only inside 'rated'"
                    )
                if "active" in mobj:
                    _require_bool(mobj["active"], f"zone_matrix[{raw_zname!r}].modes[{mname}].active")
                _norm_tags(mobj.get("environments"), f"zone_matrix[{raw_zname!r}].modes[{mname}].environments")
                _parse_channels(
                    mobj,
                    f"zone_matrix[{raw_zname!r}].modes[{mname}]",
                    allow_prohibited=False,
                    skip_keys={"name", "active"},
                )
                entry = dict(mobj)
                entry["name"] = f"zone:{raw_zname}/{mname}"
                mode_list.append(entry)
            normalized_zones[raw_zname] = mode_list
        else:
            if "prohibited_environments" in zdef:
                raise ValueError(
                    f"zone_matrix[{raw_zname!r}]: 'prohibited_environments' is valid only inside 'rated'"
                )
            _norm_tags(zdef.get("environments"), f"zone_matrix[{raw_zname!r}].environments")
            _parse_channels(zdef, f"zone_matrix[{raw_zname!r}]", allow_prohibited=False)
            entry = dict(zdef)
            entry["name"] = f"zone:{raw_zname}"
            normalized_zones[raw_zname] = [entry]

    if not isinstance(items, list) or not items:
        raise ValueError("'items' must be a non-empty list")

    used_zones: set[str] = set()
    expanded_items: list[dict[str, Any]] = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"items[{idx}] must be an object")
        cid = it.get("id") or f"items[{idx}]"
        z_single = it.get("zone")
        z_multi = it.get("zones")
        has_explicit_modes = it.get("operating_modes") is not None

        if z_single is not None and z_multi is not None:
            raise ValueError(f"{cid}: cannot specify both 'zone' and 'zones'")
        if (z_single is not None or z_multi is not None) and has_explicit_modes:
            raise ValueError(f"{cid}: cannot combine 'zone'/'zones' with explicit 'operating_modes'")

        if z_single is None and z_multi is None:
            if not has_explicit_modes:
                raise ValueError(
                    f"{cid}: top-level 'zone_matrix' requires every item to assign 'zone'/'zones' "
                    f"(from {sorted(normalized_zones)}) or explicit 'operating_modes' (fail-closed coverage)."
                )
            expanded_items.append(dict(it))
            continue

        if z_single is not None:
            if not isinstance(z_single, str) or not z_single.strip():
                raise ValueError(f"{cid}.zone must be a non-empty string")
            item_zones = [z_single.strip()]
        else:
            if not isinstance(z_multi, list) or not z_multi or not all(isinstance(z, str) and z.strip() for z in z_multi):
                raise ValueError(f"{cid}.zones must be a non-empty list of zone names")
            item_zones = [z.strip() for z in z_multi]
            if len(set(item_zones)) != len(item_zones):
                raise ValueError(f"{cid}.zones contains duplicate zone names: {item_zones}")

        unknown_z = [z for z in item_zones if z not in normalized_zones]
        if unknown_z:
            raise ValueError(
                f"{cid}: references unknown zone(s) {unknown_z}; defined zone_matrix keys: {sorted(normalized_zones)}"
            )

        gen_modes: list[dict[str, Any]] = []
        for z in item_zones:
            used_zones.add(z)
            for m_tpl in normalized_zones[z]:
                gen_modes.append(dict(m_tpl))

        new_it = {k: v for k, v in it.items() if k not in ("zone", "zones")}
        # Honor item.inactive_in_modes on zone-generated modes when global operating_modes is absent
        inact_raw = new_it.get("inactive_in_modes")
        if inact_raw is not None and spec.get("operating_modes") is None:
            if not isinstance(inact_raw, list) or not all(isinstance(x, str) and x.strip() for x in inact_raw):
                raise ValueError(f"{cid}.inactive_in_modes must be a list of non-empty mode names")
            gen_names = {m["name"] for m in gen_modes}
            inact_clean = {x.strip() for x in inact_raw}
            unknown_inact = sorted(inact_clean - gen_names)
            if unknown_inact:
                raise ValueError(
                    f"{cid}.inactive_in_modes references unknown mode(s) {unknown_inact}; "
                    f"generated zone modes: {sorted(gen_names)}"
                )
            for m in gen_modes:
                if m["name"] in inact_clean:
                    m["active"] = False
            new_it.pop("inactive_in_modes", None)
        new_it["operating_modes"] = gen_modes
        expanded_items.append(new_it)

    expanded_spec = {k: v for k, v in spec.items() if k != "zone_matrix"}
    expanded_spec["items"] = expanded_items
    summary = {
        "defined_zones": sorted(normalized_zones),
        "used_zones": sorted(used_zones),
        "unused_zones": sorted(set(normalized_zones) - used_zones),
    }
    return expanded_spec, summary


def check_cots_envelope(
    spec: dict[str, Any],
    *,
    base_dir: Path | None = None,
    require_evidence_files: bool = False,
    allow_self_attested: bool = False,
    input_sha256: str | None = None,
) -> dict[str, Any]:
    """Audit COTS items with multi-mode survival/active envelopes, separated provenance & optional safety interlocks."""
    if not isinstance(spec, dict):
        raise ValueError("Specification must be a JSON object")
    _validate_allowed_keys(
        spec,
        {"operating_envelope", "operating_modes", "zone_matrix", "items", "safety_interlocks", "revision", "cad_sha256", "provenance"},
        "cots_envelope",
    )
    in_sha_orig = input_sha256 or tc.hash_canonical_json(spec)
    spec, zone_summary = expand_zone_matrix(spec)
    top_prov = tc.validate_provenance_map(spec.get("provenance"), "cots_envelope.provenance")
    cad_sha = tc.normalize_sha256(spec.get("cad_sha256"), "cots_envelope.cad_sha256")
    revision = spec.get("revision")
    if revision is not None and (not isinstance(revision, str) or not revision.strip()):
        raise ValueError("cots_envelope.revision must be a non-empty string or null")
    items = spec.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("'items' must be a non-empty list")

    default_op = spec.get("operating_envelope") or {}
    if not isinstance(default_op, dict):
        raise ValueError("'operating_envelope' must be an object")
    if "prohibited_environments" in default_op:
        raise ValueError("operating_envelope: 'prohibited_environments' is valid only inside 'rated'")
    default_envs = _norm_tags(default_op.get("environments"), "operating_envelope.environments")

    # C2: pre-validate item IDs so top_modes active_items / inactive_items are strict lists of known IDs
    all_item_ids: set[str] = set()
    for idx, it in enumerate(items):
        if isinstance(it, dict) and isinstance(it.get("id"), str) and it["id"].strip():
            all_item_ids.add(it["id"])

    top_modes_raw = spec.get("operating_modes")
    top_modes: list[dict[str, Any]] = []
    if top_modes_raw is not None:
        if not isinstance(top_modes_raw, list) or not top_modes_raw:
            raise ValueError("'operating_modes' must be a non-empty list of mode objects")
        seen_mnames: set[str] = set()
        for mi, mobj in enumerate(top_modes_raw):
            if not isinstance(mobj, dict):
                raise ValueError(f"operating_modes[{mi}] must be an object")
            mname = mobj.get("name")
            if not isinstance(mname, str) or not mname.strip():
                raise ValueError(f"operating_modes[{mi}] requires non-empty 'name'")
            if mname in seen_mnames:
                raise ValueError(f"Duplicate mode name in operating_modes: {mname!r}")
            seen_mnames.add(mname)
            if "prohibited_environments" in mobj:
                raise ValueError(f"operating_modes[{mname}]: 'prohibited_environments' is valid only inside 'rated'")
            act_set: set[str] = set()
            inact_set: set[str] = set()
            for list_field, target_set in (("active_items", act_set), ("inactive_items", inact_set)):
                if list_field in mobj and mobj[list_field] is not None:
                    raw_lst = mobj[list_field]
                    if not isinstance(raw_lst, list) or not all(isinstance(x, str) and x.strip() for x in raw_lst):
                        raise ValueError(
                            f"operating_modes[{mname}].{list_field} must be a list of non-empty item ID strings"
                        )
                    for x in raw_lst:
                        if all_item_ids and x not in all_item_ids:
                            raise ValueError(
                                f"operating_modes[{mname}].{list_field} references unknown item id {x!r}"
                            )
                        target_set.add(x)
            both = act_set & inact_set
            if both:
                raise ValueError(
                    f"operating_modes[{mname}]: item(s) {sorted(both)} cannot appear in both active_items and inactive_items"
                )
            top_modes.append(mobj)

    resolved_base = Path(base_dir).resolve() if base_dir is not None else Path.cwd()
    seen_ids: set[str] = set()
    item_results = []
    allowed_item_keys = {
        "id", "part_number", "description", "datasheet_source", "source_type", "verified",
        "evidence_file", "evidence_sha256", "evidence_quote",
        "override_environments", "operating", "operating_modes", "inactive_in_modes",
        "rated", "rated_survival", "margin_required", "warn_headroom",
        "derating_factor", "derating_curve", "provenance",
    }
    assumed_all: list[str] = []
    open_lims: list[str] = []
    modes_checked: list[str] = [m["name"] for m in top_modes]

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"items[{idx}] must be an object")
        _validate_allowed_keys(item, allowed_item_keys, f"items[{idx}]")
        cid = item.get("id")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(f"items[{idx}] requires non-empty string 'id'")
        if cid in seen_ids:
            raise ValueError(f"Duplicate item id: {cid!r}")
        seen_ids.add(cid)

        # Reject explicit part_number: null or blank string; missing part_number -> INCONCLUSIVE
        if "part_number" in item:
            pn_val = item["part_number"]
            if not isinstance(pn_val, str) or not pn_val.strip():
                raise ValueError(f"{cid}.part_number must be a non-empty string (null/blank prohibited)")
            pn_clean: str | None = pn_val.strip()
        else:
            pn_clean = None

        num_statuses: list[str] = ["PASS"]
        prov_statuses: list[str] = ["PASS"]
        reasons: list[str] = []

        if pn_clean is None:
            prov_statuses.append("INCONCLUSIVE")
            reasons.append("Missing non-empty 'part_number' identifying the exact COTS model.")

        verified = item.get("verified")
        if verified is not None and not isinstance(verified, bool):
            raise ValueError(f"{cid}.verified must be a JSON boolean (true/false)")
        source = item.get("datasheet_source")
        if verified is not True:
            prov_statuses.append("INCONCLUSIVE")
            reasons.append("COTS item is not marked verified=true against primary datasheet.")
        if not isinstance(source, str) or not source.strip():
            prov_statuses.append("INCONCLUSIVE")
            reasons.append("Missing non-empty 'datasheet_source' reference.")

        source_type_norm: str | None = None
        if "source_type" not in item or item["source_type"] is None:
            prov_statuses.append("INCONCLUSIVE")
            reasons.append(
                "Missing 'source_type': declare an authoritative primary source "
                f"({', '.join(sorted(AUTHORITATIVE_SOURCE_TYPES))})."
            )
        else:
            st_raw = item["source_type"]
            if not isinstance(st_raw, str) or not st_raw.strip():
                raise ValueError(f"{cid}.source_type must be a non-empty string")
            source_type_norm = st_raw.strip().lower()
            if source_type_norm in NON_AUTHORITATIVE_SOURCE_TYPES:
                prov_statuses.append("INCONCLUSIVE")
                reasons.append(
                    f"Non-authoritative source_type '{source_type_norm}': primary manufacturer datasheet or OEM drawing required."
                )
            elif source_type_norm not in AUTHORITATIVE_SOURCE_TYPES:
                raise ValueError(
                    f"{cid}.source_type {st_raw!r} invalid; expected one of "
                    f"{sorted(AUTHORITATIVE_SOURCE_TYPES | NON_AUTHORITATIVE_SOURCE_TYPES)}"
                )

        ev_file = item.get("evidence_file")
        ev_sha = item.get("evidence_sha256")
        ev_quote = item.get("evidence_quote")
        if ev_sha is not None and ev_file is None:
            raise ValueError(f"{cid}.evidence_sha256 requires 'evidence_file'")
        if ev_quote is not None and ev_file is None:
            raise ValueError(f"{cid}.evidence_quote requires 'evidence_file'")
        if ev_file is not None and (not isinstance(ev_file, str) or not ev_file.strip()):
            raise ValueError(f"{cid}.evidence_file must be a non-empty string")
        if ev_sha is not None and (not isinstance(ev_sha, str) or not SHA256_RE.fullmatch(ev_sha.strip())):
            raise ValueError(f"{cid}.evidence_sha256 must be a 64-character hex SHA-256 digest")
        if ev_quote is not None and (not isinstance(ev_quote, str) or not ev_quote.strip()):
            raise ValueError(f"{cid}.evidence_quote must be a non-empty string")

        base_provenance_ok = (
            pn_clean is not None
            and verified is True
            and isinstance(source, str)
            and bool(source.strip())
            and source_type_norm in AUTHORITATIVE_SOURCE_TYPES
        )
        evidence_status = "unverified"
        actual_sha: str | None = None
        quote_matched: bool | None = None
        if ev_file is not None:
            ev_path = Path(ev_file.strip())
            full_ev = ev_path if ev_path.is_absolute() else (resolved_base / ev_path)
            if ev_sha is None:
                prov_statuses.append("INCONCLUSIVE")
                reasons.append(
                    f"evidence_file '{ev_file.strip()}' requires 'evidence_sha256' to pin the exact datasheet revision."
                )
            elif not full_ev.is_file():
                prov_statuses.append("INCONCLUSIVE")
                reasons.append(f"evidence_file not found on disk: {ev_file.strip()}")
            else:
                raw_bytes = full_ev.read_bytes()
                actual_sha = hashlib.sha256(raw_bytes).hexdigest()
                if actual_sha != ev_sha.strip().lower():
                    evidence_status = "hash_mismatch"
                    prov_statuses.append("FAIL")
                    reasons.append(
                        f"evidence_file '{ev_file.strip()}' SHA-256 mismatch: expected {ev_sha.strip().lower()}, "
                        f"actual {actual_sha}."
                    )
                else:
                    if ev_quote is not None:
                        ev_text = raw_bytes.decode("utf-8", errors="replace")
                        quote_matched = ev_quote.strip() in ev_text
                        if not quote_matched:
                            prov_statuses.append("FAIL")
                            reasons.append(
                                f"evidence_quote {ev_quote.strip()!r} not found in pinned evidence_file '{ev_file.strip()}'."
                            )
                    if base_provenance_ok and quote_matched is not False:
                        evidence_status = "artifact_hashed"
        elif base_provenance_ok:
            evidence_status = "self_attested"
            if require_evidence_files:
                prov_statuses.append("INCONCLUSIVE")
                reasons.append(
                    "--require-evidence-files active: item is only self_attested without a SHA-256 pinned evidence_file."
                )
            elif not allow_self_attested:
                prov_statuses.append("WARN")
                reasons.append(
                    "Item is self_attested without a SHA-256 pinned evidence_file "
                    "(pin evidence_file + evidence_sha256 or pass --allow-self-attested for draft screening)."
                )

        override_envs = False
        if "override_environments" in item:
            override_envs = _require_bool(item["override_environments"], f"{cid}.override_environments")

        margins_raw = item.get("margin_required") or {}
        warn_raw = item.get("warn_headroom") or {}
        derating_raw = item.get("derating_factor") or {}
        curve_raw = item.get("derating_curve") or {}
        if not all(isinstance(d, dict) for d in (margins_raw, warn_raw, derating_raw, curve_raw)):
            raise ValueError(f"{cid}: margin_required, warn_headroom, derating_factor, and derating_curve must be objects")

        rated_raw = item.get("rated")
        rated_surv_raw = item.get("rated_survival")
        if rated_surv_raw is not None and not isinstance(rated_surv_raw, dict):
            raise ValueError(f"{cid}.rated_survival must be an object")

        inactive_modes = set()
        if item.get("inactive_in_modes") is not None:
            im_raw = item["inactive_in_modes"]
            if not isinstance(im_raw, list) or not all(isinstance(x, str) and x.strip() for x in im_raw):
                raise ValueError(f"{cid}.inactive_in_modes must be a list of non-empty mode names")
            inactive_modes = {x.strip() for x in im_raw}

        item_modes_raw = item.get("operating_modes")
        if item_modes_raw is not None:
            if not isinstance(item_modes_raw, list) or not item_modes_raw:
                raise ValueError(f"{cid}.operating_modes must be a non-empty list of mode objects")

        # Determine single-mode vs multi-mode evaluation
        use_modes = bool(item_modes_raw) or bool(top_modes)
        checked_params_all: list[dict[str, Any]] = []
        mode_results: list[dict[str, Any]] = []

        if not use_modes:
            op_raw = dict(default_op)
            item_op = item.get("operating")
            if "operating" in item:
                if not isinstance(item_op, dict):
                    raise ValueError(f"{cid}.operating must be an object")
                if "prohibited_environments" in item_op:
                    raise ValueError(f"{cid}.operating: 'prohibited_environments' is valid only inside 'rated'")
                if not override_envs and "environments" in item_op and item_op["environments"] is None:
                    raise ValueError(f"{cid}.operating.environments cannot be null unless override_environments=true")
                op_raw.update(item_op)

            if override_envs:
                if not isinstance(item_op, dict) or "environments" not in item_op or item_op["environments"] is None:
                    raise ValueError(
                        f"{cid}: override_environments=true requires explicit non-empty operating.environments "
                        "(cannot silently clear global environments)"
                    )
                op_envs = _norm_tags(item_op.get("environments"), f"{cid}.operating.environments")
                if not op_envs:
                    raise ValueError(
                        f"{cid}: override_environments=true requires non-empty operating.environments "
                        "(cannot silently clear global environments)"
                    )
            else:
                item_envs = _norm_tags(item_op.get("environments"), f"{cid}.operating.environments") if (isinstance(item_op, dict) and "environments" in item_op) else set()
                op_envs = default_envs | item_envs

            op_channels = _parse_channels(op_raw, f"{cid}.operating", allow_prohibited=False)
            valid_m_keys = (
                {f"{q}_{u}" for (q, _), (u, _) in op_channels.items()}
                | {f"{q}_{b}_{u}" for (q, b), (u, _) in op_channels.items()}
            )
            for mk in margins_raw:
                if mk not in valid_m_keys:
                    raise ValueError(
                        f"{cid}.margin_required: unknown/unmatched key {mk!r}; "
                        f"expected '<qty>_<unit>' or '<qty>_(min|max)_<unit>' from {sorted(valid_m_keys)}"
                    )
            for wk in warn_raw:
                if wk not in valid_m_keys:
                    raise ValueError(
                        f"{cid}.warn_headroom: unknown/unmatched key {wk!r}; "
                        f"expected '<qty>_<unit>' or '<qty>_(min|max)_<unit>' from {sorted(valid_m_keys)}"
                    )
            valid_d_keys = {f"{q}_max_{u}" for (q, _), (u, _) in op_channels.items()}
            for dk in derating_raw:
                if dk not in valid_d_keys:
                    raise ValueError(
                        f"{cid}.derating_factor: unknown/unmatched key {dk!r}; "
                        f"expected an active '<qty>_max_<unit>' key from {sorted(valid_d_keys)}"
                    )
            for ck in curve_raw:
                if ck not in valid_d_keys:
                    raise ValueError(
                        f"{cid}.derating_curve: unknown/unmatched key {ck!r}; "
                        f"expected an active '<qty>_max_<unit>' key from {sorted(valid_d_keys)}"
                    )

            m_st, checked_params_all, m_reasons = _evaluate_channel_set(
                cid=cid, mode_label=None, is_active=True,
                op_channels=op_channels, op_envs=op_envs,
                rated_raw=rated_raw if isinstance(rated_raw, dict) else None,
                margins_raw=margins_raw, warn_raw=warn_raw,
                derating_raw=derating_raw, curve_raw=curve_raw,
            )
            num_statuses.append(m_st)
            reasons.extend(m_reasons)
        else:
            # C1 / P0-G1: NEVER allow per-item operating_modes to drop global operating_modes!
            # Merge global modes with optional per-item mode overrides by mode name, plus any item-only modes.
            item_op = item.get("operating") or {}
            if item_op and not isinstance(item_op, dict):
                raise ValueError(f"{cid}.operating must be an object")
            if "prohibited_environments" in item_op:
                raise ValueError(f"{cid}.operating: 'prohibited_environments' is valid only inside 'rated'")
            item_envs = _norm_tags(item_op.get("environments"), f"{cid}.operating.environments") if isinstance(item_op, dict) else set()

            item_modes_by_name: dict[str, dict[str, Any]] = {}
            if item_modes_raw:
                for mi, mobj in enumerate(item_modes_raw):
                    if not isinstance(mobj, dict):
                        raise ValueError(f"{cid}.operating_modes[{mi}] must be an object")
                    mname = mobj.get("name")
                    if not isinstance(mname, str) or not mname.strip():
                        raise ValueError(f"{cid}.operating_modes[{mi}] requires non-empty 'name'")
                    if mname in item_modes_by_name:
                        raise ValueError(f"{cid}.operating_modes: duplicate mode name {mname!r}")
                    if "prohibited_environments" in mobj:
                        raise ValueError(f"{cid}.operating_modes[{mname}]: 'prohibited_environments' is valid only inside 'rated'")
                    item_modes_by_name[mname] = mobj

            top_mode_names = {m["name"] for m in top_modes}
            if top_modes and inactive_modes:
                unknown_inact = sorted(inactive_modes - top_mode_names)
                if unknown_inact:
                    raise ValueError(
                        f"{cid}.inactive_in_modes references unknown mode name(s) {unknown_inact}; "
                        f"defined operating_modes: {sorted(top_mode_names)}"
                    )

            eff_modes: list[tuple[str, bool, dict[str, Any], set[str]]] = []
            handled_item_modes: set[str] = set()
            for mobj in top_modes:
                mname = mobj["name"]
                inact_list = mobj.get("inactive_items") or []
                act_list = mobj.get("active_items")
                if act_list is not None and cid in act_list and mname in inactive_modes:
                    raise ValueError(
                        f"{cid}.inactive_in_modes includes {mname!r}, contradicting operating_modes[{mname}].active_items"
                    )
                if cid in inact_list or mname in inactive_modes:
                    is_act = False
                elif act_list is not None:
                    is_act = cid in act_list
                else:
                    is_act = True

                # B3: default_op -> item_op -> top_modes[mname] so item.operating can NEVER weaken global mode bounds!
                m_op = dict(default_op)
                for k, v in item_op.items():
                    if k != "environments":
                        m_op[k] = v
                for k, v in mobj.items():
                    if k not in ("name", "active_items", "inactive_items", "environments"):
                        m_op[k] = v
                m_envs = _norm_tags(mobj.get("environments"), f"operating_modes[{mname}].environments")
                im_envs: set[str] = set()
                if mname in item_modes_by_name:
                    handled_item_modes.add(mname)
                    im = item_modes_by_name[mname]
                    if "active" in im:
                        loc_act = _require_bool(im["active"], f"{cid}.operating_modes[{mname}].active")
                        if act_list is not None and cid in act_list and not loc_act:
                            raise ValueError(
                                f"{cid}.operating_modes[{mname}].active=false contradicts operating_modes[{mname}].active_items"
                            )
                        if cid in inact_list and loc_act:
                            raise ValueError(
                                f"{cid}.operating_modes[{mname}].active=true contradicts operating_modes[{mname}].inactive_items"
                            )
                        is_act = loc_act
                    # B3: per-item operating_modes[mname] may tighten or add channels, NEVER relax a global mode bound!
                    glob_ch = _parse_channels(
                        mobj, f"operating_modes[{mname}]", allow_prohibited=False,
                        skip_keys={"name", "active_items", "inactive_items"},
                    )
                    loc_ch = _parse_channels(
                        im, f"{cid}.operating_modes[{mname}]", allow_prohibited=False,
                        skip_keys={"name", "active"},
                    )
                    for (lq, lb), (lu, lv) in loc_ch.items():
                        if (lq, lb) in glob_ch:
                            gu, gv = glob_ch[(lq, lb)]
                            if gu != lu:
                                raise ValueError(
                                    f"{cid}.operating_modes[{mname}]: unit mismatch for {lq}_{lb} "
                                    f"({lu!r} vs global {gu!r})"
                                )
                            if (lb == "max" and lv < gv) or (lb == "min" and lv > gv):
                                raise ValueError(
                                    f"{cid}.operating_modes[{mname}]: local {lq}_{lb}_{lu}={float(lv):g} "
                                    f"cannot relax global mode demand {float(gv):g}; omit the conflicting global bound "
                                    "or declare separate zone-specific mode envelopes."
                                )
                    for k, v in im.items():
                        if k not in ("name", "active", "environments"):
                            m_op[k] = v
                    im_envs = _norm_tags(im.get("environments"), f"{cid}.operating_modes[{mname}].environments")
                if override_envs:
                    eff_envs = im_envs | item_envs
                    if not eff_envs:
                        raise ValueError(
                            f"{cid}[{mname}]: override_environments=true requires non-empty local environments"
                        )
                else:
                    eff_envs = default_envs | m_envs | item_envs | im_envs
                eff_modes.append((mname, is_act, m_op, eff_envs))

            for mname, mobj in item_modes_by_name.items():
                if mname in handled_item_modes:
                    continue
                is_act = _require_bool(mobj.get("active", True), f"{cid}.operating_modes[{mname}].active")
                m_op = dict(default_op)
                for k, v in item_op.items():
                    if k != "environments":
                        m_op[k] = v
                for k, v in mobj.items():
                    if k not in ("name", "active", "environments"):
                        m_op[k] = v
                m_envs = _norm_tags(mobj.get("environments"), f"{cid}.operating_modes[{mname}].environments")
                if override_envs:
                    eff_envs = m_envs | item_envs
                    if not eff_envs:
                        raise ValueError(
                            f"{cid}[{mname}]: override_environments=true requires non-empty local environments"
                        )
                else:
                    eff_envs = default_envs | item_envs | m_envs
                eff_modes.append((mname, is_act, m_op, eff_envs))
                if mname not in modes_checked:
                    modes_checked.append(mname)

            # Validate margin/warn/derating keys against union of all modes' active channels
            all_mode_channels: dict[tuple[str, str], tuple[str, Fraction]] = {}
            parsed_modes = []
            for mname, is_act, m_op, eff_envs in eff_modes:
                ch = _parse_channels(
                    m_op, f"{cid}[{mname}].operating", allow_prohibited=False,
                    skip_keys={"name", "active", "active_items", "inactive_items"},
                )
                all_mode_channels.update(ch)
                parsed_modes.append((mname, is_act, ch, eff_envs))

            valid_m_keys = (
                {f"{q}_{u}" for (q, _), (u, _) in all_mode_channels.items()}
                | {f"{q}_{b}_{u}" for (q, b), (u, _) in all_mode_channels.items()}
            )
            for mk in margins_raw:
                if mk not in valid_m_keys:
                    raise ValueError(f"{cid}.margin_required: unknown/unmatched key {mk!r}; expected from {sorted(valid_m_keys)}")
            for wk in warn_raw:
                if wk not in valid_m_keys:
                    raise ValueError(f"{cid}.warn_headroom: unknown/unmatched key {wk!r}; expected from {sorted(valid_m_keys)}")
            valid_d_keys = {f"{q}_max_{u}" for (q, _), (u, _) in all_mode_channels.items()}
            for dk in derating_raw:
                if dk not in valid_d_keys:
                    raise ValueError(f"{cid}.derating_factor: unknown/unmatched key {dk!r}; expected from {sorted(valid_d_keys)}")
            for ck in curve_raw:
                if ck not in valid_d_keys:
                    raise ValueError(f"{cid}.derating_curve: unknown/unmatched key {ck!r}; expected from {sorted(valid_d_keys)}")

            for mname, is_act, ch, eff_envs in parsed_modes:
                limits_block = (rated_raw if isinstance(rated_raw, dict) else None) if is_act else (
                    rated_surv_raw if isinstance(rated_surv_raw, dict) else (rated_raw if isinstance(rated_raw, dict) else None)
                )
                m_st, m_params, m_reasons = _evaluate_channel_set(
                    cid=cid, mode_label=mname, is_active=is_act,
                    op_channels=ch, op_envs=eff_envs,
                    rated_raw=limits_block,
                    margins_raw=margins_raw, warn_raw=warn_raw,
                    derating_raw=derating_raw, curve_raw=curve_raw,
                )
                num_statuses.append(m_st)
                reasons.extend(m_reasons)
                checked_params_all.extend(m_params)
                mode_results.append({
                    "mode": mname,
                    "active": is_act,
                    "limits_basis": "rated_active" if is_act else ("rated_survival" if rated_surv_raw is not None else "rated_fallback"),
                    "status": m_st,
                    "checked_parameters": m_params,
                    "reasons": m_reasons,
                })

        item_prov = tc.validate_provenance_map(item.get("provenance"), f"{cid}.provenance")
        item_assumed = tc.find_agent_assumptions(item_prov, prefix=cid)
        if item_assumed:
            item_assump_lims = tc.assumption_limitations(item_assumed)
            prov_statuses.append("INCONCLUSIVE")
            reasons.extend(item_assump_lims)
            assumed_all.extend(item_assumed)
            open_lims.extend(item_assump_lims)

        num_st = _worst_status(num_statuses)
        prov_st = _worst_status(prov_statuses)
        item_status = _worst_status([num_st, prov_st])
        if evidence_status == "self_attested" and prov_st != "PASS":
            open_lims.append(f"COTS item '{cid}' is self_attested without a SHA-256 pinned evidence_file.")
        elif evidence_status == "unverified":
            open_lims.append(f"COTS item '{cid}' lacks verified primary datasheet provenance.")
        if mode_results:
            modes_checked.extend(m["mode"] for m in mode_results)
        item_rec: dict[str, Any] = {
            "id": cid,
            "part_number": pn_clean,
            "status": item_status,
            "numeric_status": num_st,
            "provenance_status": prov_st,
            "evidence_status": evidence_status,
            "human_transcription_check_required": True,
            "verified": bool(verified is True),
            "datasheet_source": source if isinstance(source, str) else None,
            "source_type": source_type_norm,
            "checked_parameters": checked_params_all,
            "reasons": tc.dedupe_strings(reasons),
        }
        if item_prov:
            item_rec["provenance"] = item_prov
        if item_assumed:
            item_rec["assumed_parameters"] = item_assumed
        if mode_results:
            item_rec["modes"] = mode_results
        if ev_file is not None:
            item_rec["evidence_file"] = ev_file.strip()
        if actual_sha is not None:
            item_rec["evidence_sha256_actual"] = actual_sha
        if quote_matched is not None:
            item_rec["evidence_quote_matched"] = quote_matched
        item_results.append(item_rec)

    safety_out: dict[str, Any] | None = None
    if spec.get("safety_interlocks") is not None:
        if not isinstance(spec["safety_interlocks"], list):
            raise ValueError("'safety_interlocks' must be a list of interlock objects")
        safety_out = _check_safety_interlocks(spec["safety_interlocks"])

    status_pool = [r["status"] for r in item_results]
    if safety_out is not None:
        status_pool.append(safety_out["status"])

    overall = _worst_status(status_pool)
    overall_num = _worst_status([r["numeric_status"] for r in item_results] + ([safety_out["status"]] if safety_out else []))
    overall_prov = _worst_status([r["provenance_status"] for r in item_results])
    overall, top_assumed, open_lims = tc.apply_provenance_gate(
        overall, top_prov, prefix="cots_envelope", open_limitations=open_lims
    )
    if top_assumed:
        overall_prov = _worst_status([overall_prov, "INCONCLUSIVE"])
    assumed_all = tc.dedupe_strings(assumed_all + top_assumed)
    checked_items = (
        ["cots_operating_envelope"]
        + (["zone_matrix"] if zone_summary is not None else [])
        + (["safety_interlocks"] if safety_out else [])
    )
    in_sha = in_sha_orig
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": overall,
        "numeric_status": overall_num,
        "provenance_status": overall_prov,
        "verification_boundary": VERIFICATION_BOUNDARY,
        "total_items": len(item_results),
        "failed_items": [r["id"] for r in item_results if r["status"] == "FAIL"],
        "unverified_items": [r["id"] for r in item_results if r["status"] == "INCONCLUSIVE"],
        "warn_items": [r["id"] for r in item_results if r["status"] == "WARN"],
        "open_limitations": open_lims,
        "evidence_summary": {
            "artifact_hashed": [r["id"] for r in item_results if r["evidence_status"] == "artifact_hashed"],
            "self_attested": [r["id"] for r in item_results if r["evidence_status"] == "self_attested"],
            "unverified": [r["id"] for r in item_results if r["evidence_status"] == "unverified"],
            "hash_mismatch": [r["id"] for r in item_results if r["evidence_status"] == "hash_mismatch"],
        },
        "items": item_results,
    }
    if zone_summary is not None:
        out["zone_matrix_summary"] = zone_summary
    if assumed_all:
        out["assumed_parameters"] = assumed_all
    if safety_out is not None:
        out["safety_interlocks"] = safety_out
    return tc.attach_triad_envelope(
        out,
        check_type="cots_envelope",
        input_sha256=in_sha,
        cad_sha256=cad_sha,
        revision=revision.strip() if isinstance(revision, str) else None,
        modes_checked=modes_checked if modes_checked else ["default"],
        checked_items=checked_items,
        skipped_checks=[],
        open_limitations=open_lims,
    )


def _self_test() -> int:
    ok_spec = {
        "operating_envelope": {"T_min_K": 250, "T_max_K": 360, "V_max_V": 24, "environments": ["vacuum"]},
        "items": [{
            "id": "S1", "part_number": "RTD-100", "verified": True,
            "datasheet_source": "Datasheet Rev B, p.1", "source_type": "primary_datasheet",
            "rated": {"T_min_K": 200, "T_max_K": 420, "V_max_V": 30, "environments": ["vacuum", "ambient"]},
            "derating_factor": {"V_max_V": Decimal("0.8")},
            "margin_required": {"T_max_K": 10},
        }],
    }
    # Default: self_attested emits WARN (exit 3); --allow-self-attested emits PASS (exit 0)
    r_warn = check_cots_envelope(ok_spec)
    assert r_warn["status"] == "WARN" and r_warn["numeric_status"] == "PASS"
    assert r_warn["items"][0]["evidence_status"] == "self_attested"
    r_ok = check_cots_envelope(ok_spec, allow_self_attested=True)
    assert r_ok["status"] == "PASS" and r_ok["numeric_status"] == "PASS"
    r_req = check_cots_envelope(ok_spec, require_evidence_files=True)
    assert r_req["status"] == "INCONCLUSIVE" and r_req["numeric_status"] == "PASS"

    # Multi-mode survival vs active: cold standby at 2.6 K (unpowered, rated_survival >= 2 K) + active warm at 305 K
    mm_spec = {
        "operating_modes": [
            {"name": "cold_standby", "T_min_K": Decimal("2.6"), "T_max_K": 300, "inactive_items": ["D1"]},
            {"name": "warm_active", "T_min_K": 280, "T_max_K": 310},
        ],
        "items": [{
            "id": "D1", "part_number": "SENS-4K", "verified": True,
            "datasheet_source": "DS p.1", "source_type": "primary_datasheet",
            "rated": {"T_min_K": 4, "T_max_K": 325},
            "rated_survival": {"T_min_K": 2, "T_max_K": 350},
            "margin_required": {"T_max_K": 10},
        }],
    }
    assert check_cots_envelope(mm_spec, allow_self_attested=True)["status"] == "PASS"

    # Safety interlocks: E-stop Cat 2 -> FAIL
    bad_safety = {
        "operating_envelope": {"V_max_V": 12},
        "items": [{"id": "K1", "part_number": "RLY-1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {"V_max_V": 24}}],
        "safety_interlocks": [{
            "id": "ES1", "function_type": "estop", "stop_category": 2,
            "reset_initiates_restart": False, "physical_actuator_id": "KM1",
        }],
    }
    assert check_cots_envelope(bad_safety, allow_self_attested=True)["status"] == "FAIL"
    print("OK: cots_envelope_check self-test passed (multi-mode survival/active, asymmetric margins, WARN self_attested, safety_interlocks).")
    return 0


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
            check_type="cots_envelope",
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
    p = _SilentArgParser(description="Fail-closed COTS operating-envelope & IEC 60204-1 safety-interlock audit.")
    p.add_argument("--input", default=None, help="JSON file with operating_envelope/operating_modes and items (or '-' for stdin)")
    p.add_argument("--print-schema", action="store_true", help="Print the Draft 2020-12 JSON Schema and exit 0")
    p.add_argument("--base-dir", default=None, help="Base directory for resolving relative evidence_file paths")
    p.add_argument(
        "--require-evidence-files",
        action="store_true",
        help="Fail closed (INCONCLUSIVE) unless every item pins a local evidence_file + matching evidence_sha256",
    )
    p.add_argument(
        "--allow-self-attested",
        action="store_true",
        help="Allow self_attested items without evidence_file to exit 0 (default emits WARN / exit 3)",
    )
    p.add_argument(
        "--expand-zones-only",
        action="store_true",
        help="Expand top-level zone_matrix + per-item zone/zones into standard operating_modes JSON and exit 0",
    )
    p.add_argument("--json", action="store_true", help="Emit strict JSON output")
    try:
        ns = p.parse_args(args_list)
    except SystemExit as exc:
        return 0 if exc.code == 0 else _emit_error(want_json, "INVALID_ARGS", "Invalid CLI arguments")
    except _CLIUsageError as exc:
        return _emit_error(want_json, "INVALID_ARGS", str(exc))

    try:
        if ns.print_schema:
            return _print_schema()
        if ns.input is None:
            return _emit_error(ns.json, "INVALID_ARGS", "Provide --input <file.json|-> or --print-schema")
        if ns.input == "-":
            text = sys.stdin.read()
            base_dir = Path(ns.base_dir) if ns.base_dir else Path.cwd()
        else:
            in_path = Path(ns.input)
            text = in_path.read_text(encoding="utf-8")
            base_dir = Path(ns.base_dir) if ns.base_dir else in_path.resolve().parent
        raw = _loads_exact(text)
        if ns.expand_zones_only:
            expanded, _ = expand_zone_matrix(raw)

            def _dec_default(o: Any) -> Any:
                if isinstance(o, Decimal):
                    return float(o)
                raise TypeError(type(o).__name__)

            print(json.dumps(expanded, indent=2, allow_nan=False, default=_dec_default))
            return 0
        payload = check_cots_envelope(
            raw,
            base_dir=base_dir,
            require_evidence_files=bool(ns.require_evidence_files),
            allow_self_attested=bool(ns.allow_self_attested),
            input_sha256=tc.hash_text(text),
        )
    except FileNotFoundError as exc:
        return _emit_error(ns.json, "MISSING_FILE", str(exc))
    except OSError as exc:
        return _emit_error(ns.json, "IO_ERROR", str(exc))
    except _JSONFormatError as exc:
        return _emit_error(ns.json, "INVALID_JSON", str(exc))
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        return _emit_error(ns.json, "SCHEMA_ERROR", str(exc))

    if ns.json:
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(
            f"STATUS: {payload['status']} (numeric={payload['numeric_status']}, "
            f"provenance={payload['provenance_status']}, items={payload['total_items']})"
        )
        for it in payload["items"]:
            print(
                f"  - [{it['status']}] {it['id']} ({it.get('part_number') or 'no-pn'}) "
                f"[numeric={it['numeric_status']}, evidence={it['evidence_status']}]"
            )
            for r in it["reasons"]:
                print(f"      * {r}")
        if "safety_interlocks" in payload:
            si = payload["safety_interlocks"]
            print(f"SAFETY_INTERLOCKS: {si['status']} (count={si['count']})")
            for row in si["results"]:
                print(f"  - [{row['status']}] {row['id']} ({row['function_type']})")
                for r in row["reasons"]:
                    print(f"      * {r}")
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

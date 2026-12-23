#!/usr/bin/env python3
"""Deterministic COTS component operating-envelope gate (fail-closed, exact Decimal JSON).

Verifies every bought-in item against operating conditions with inclusive rated bounds
(operating must satisfy rated_min + margin <= operating <= effective_rated_max - margin):
  - Range parameters   : <qty>_min_<unit> .. <qty>_max_<unit> (e.g. T_min_K / T_max_K, P_min_Pa / P_max_Pa)
  - Upper-only limits  : <qty>_max_<unit> (e.g. V_max_V, I_max_A, P_watt_max_W, speed_max_rpm)
  - Optional margins   : margin_required per '<qty>_<unit>' (validated against active channels)
  - Optional warnings  : warn_headroom per '<qty>_<unit>' (emits WARN / exit 3 when 0 <= headroom < warn_headroom)
  - Optional derating  : scalar derating_factor AND/OR piecewise-linear derating_curve per '<qty>_max_<unit>'
                         — restricted to positive ratio-scale non-temperature limits; zero extrapolation!
  - Provenance         : optional source_type distinguishing authoritative primary datasheets from
                         secondary distributor summaries (distributor_summary -> INCONCLUSIVE)
  - Environment tags   : default set-union of global + item operating environments (explicit
                         override_environments=true required to replace global tags); rejects misplaced
                         prohibited_environments inside operating blocks.

Fail-closed exit codes:
  0  : PASS
  1  : INCONCLUSIVE (unverified flag, non-authoritative source_type, blank datasheet_source,
                     cold below derating curve lower x0, or missing rated parameter/env)
  2  : FAIL / REJECT (genuine engineering envelope violation)
  3  : WARN / MARGINAL (passing item within warn_headroom band)
  64 : USAGE_ERROR (invalid CLI arguments, missing file, invalid JSON, or schema error)

Stdlib only (Python 3.10+). Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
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
CHECK_NAME = "cots_envelope"
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
VERIFICATION_BOUNDARY = (
    "Calculator verifies arithmetic/envelope compliance on supplied values and optional SHA-256 file integrity; "
    "human verification that transcribed values match the primary datasheet PDF remains mandatory."
)
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}

PARAM_RE = re.compile(r"\A([A-Za-z][A-Za-z0-9_]*)_(min|max)_([A-Za-z0-9]+)\Z")
# Explicit ratio-scale unit allowlist for multiplicative derating (excludes ALL temperature/affine scales!)
DERATABLE_UNITS = {
    "v", "mv", "kv", "a", "ma", "ua", "w", "mw", "kw",
    "pa", "kpa", "mpa", "bar", "mbar", "psi",
    "n", "kn", "nm", "rpm", "hz", "khz", "mhz",
    "s", "ms", "mm", "m", "g", "kg",
}
AUTHORITATIVE_SOURCE_TYPES = {"primary_datasheet", "oem_drawing", "manufacturer_certificate", "test_report"}
NON_AUTHORITATIVE_SOURCE_TYPES = {"distributor_summary", "catalog_listing", "web_scrape", "estimate", "unverified"}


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


def _parse_channels(
    mapping: dict[str, Any], label: str, *, allow_prohibited: bool
) -> dict[tuple[str, str], tuple[str, Fraction]]:
    parsed: dict[tuple[str, str], tuple[str, Fraction]] = {}
    for k, v in mapping.items():
        if k == "environments":
            continue
        if k == "prohibited_environments":
            if not allow_prohibited:
                raise ValueError(f"{label}: 'prohibited_environments' is valid only inside 'rated', not operating")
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
    """Validate and evaluate piecewise-linear derating_curve.

    Returns (status_tag, factor_or_none, reason_or_none) where status_tag in {"OK", "FAIL", "INCONCLUSIVE"}.
    """
    if not isinstance(curve, dict):
        raise ValueError(f"{label} must be an object with keys 'x_param' and 'points'")
    if set(curve.keys()) != {"x_param", "points"}:
        raise ValueError(f"{label} must contain exact keys {{'x_param', 'points'}}, got {sorted(curve.keys())}")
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
    if x_val > pts[-1][0]:
        return (
            "FAIL",
            None,
            f"Derating curve {label}: operating {x_param}={float(x_val):.6g} exceeds curve upper limit {float(pts[-1][0]):.6g}.",
        )
    if x_val < pts[0][0]:
        return (
            "INCONCLUSIVE",
            None,
            f"Derating curve {label}: operating {x_param}={float(x_val):.6g} is below curve lower limit {float(pts[0][0]):.6g} (unverified cold behavior).",
        )
    for i in range(len(pts) - 1):
        x0, f0 = pts[i]
        x1, f1 = pts[i + 1]
        if x0 <= x_val <= x1:
            f_interp = f0 + (f1 - f0) * (x_val - x0) / (x1 - x0)
            return ("OK", f_interp, None)
    raise AssertionError("Unreachable interpolation state")


def check_cots_envelope(
    spec: dict[str, Any],
    *,
    base_dir: Path | None = None,
    require_evidence_files: bool = False,
) -> dict[str, Any]:
    """Audit COTS items with separated numeric envelope compliance and evidence provenance."""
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
    if "prohibited_environments" in default_op:
        raise ValueError("operating_envelope: 'prohibited_environments' is valid only inside 'rated'")
    default_envs = _norm_tags(default_op.get("environments"), "operating_envelope.environments")

    resolved_base = Path(base_dir).resolve() if base_dir is not None else Path.cwd()
    seen_ids: set[str] = set()
    item_results = []
    allowed_item_keys = {
        "id", "part_number", "description", "datasheet_source", "source_type", "verified",
        "evidence_file", "evidence_sha256",
        "override_environments", "operating", "rated", "margin_required", "warn_headroom",
        "derating_factor", "derating_curve",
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

        num_statuses: list[str] = ["PASS"]
        prov_statuses: list[str] = ["PASS"]
        reasons: list[str] = []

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
        if ev_sha is not None and ev_file is None:
            raise ValueError(f"{cid}.evidence_sha256 requires 'evidence_file'")
        if ev_file is not None and (not isinstance(ev_file, str) or not ev_file.strip()):
            raise ValueError(f"{cid}.evidence_file must be a non-empty string")
        if ev_sha is not None and (not isinstance(ev_sha, str) or not SHA256_RE.fullmatch(ev_sha.strip())):
            raise ValueError(f"{cid}.evidence_sha256 must be a 64-character hex SHA-256 digest")

        base_provenance_ok = (
            verified is True
            and isinstance(source, str)
            and bool(source.strip())
            and source_type_norm in AUTHORITATIVE_SOURCE_TYPES
        )
        evidence_status = "unverified"
        actual_sha: str | None = None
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
                actual_sha = hashlib.sha256(full_ev.read_bytes()).hexdigest()
                if actual_sha != ev_sha.strip().lower():
                    evidence_status = "hash_mismatch"
                    prov_statuses.append("FAIL")
                    reasons.append(
                        f"evidence_file '{ev_file.strip()}' SHA-256 mismatch: expected {ev_sha.strip().lower()}, "
                        f"actual {actual_sha}."
                    )
                elif base_provenance_ok:
                    evidence_status = "artifact_hashed"
        elif base_provenance_ok:
            evidence_status = "self_attested"
            if require_evidence_files:
                prov_statuses.append("INCONCLUSIVE")
                reasons.append(
                    "--require-evidence-files active: item is only self_attested without a SHA-256 pinned evidence_file."
                )

        override_envs = False
        if "override_environments" in item:
            override_envs = _require_bool(item["override_environments"], f"{cid}.override_environments")

        op_raw = dict(default_op)
        item_op = item.get("operating")
        if "operating" in item:
            if not isinstance(item_op, dict):
                raise ValueError(f"{cid}.operating must be an object")
            if "prohibited_environments" in item_op:
                raise ValueError(f"{cid}.operating: 'prohibited_environments' is valid only inside 'rated'")
            if not override_envs and "environments" in item_op and item_op["environments"] is None:
                raise ValueError(
                    f"{cid}.operating.environments cannot be null unless override_environments=true"
                )
            op_raw.update(item_op)

        if override_envs:
            if item_op is not None and "environments" in item_op:
                op_envs = _norm_tags(item_op.get("environments"), f"{cid}.operating.environments")
            else:
                op_envs = set()
        else:
            item_envs = (
                _norm_tags(item_op.get("environments"), f"{cid}.operating.environments")
                if isinstance(item_op, dict) and "environments" in item_op
                else set()
            )
            op_envs = default_envs | item_envs

        rated_raw = item.get("rated")
        if not isinstance(rated_raw, dict):
            num_statuses.append("INCONCLUSIVE")
            reasons.append("Missing 'rated' datasheet limits object.")
            rated_raw = {}

        op_channels = _parse_channels(op_raw, f"{cid}.operating", allow_prohibited=False)
        rated_channels = _parse_channels(rated_raw, f"{cid}.rated", allow_prohibited=True)
        op_channels_by_key = {f"{q}_{b}_{u}": v for (q, b), (u, v) in op_channels.items()}

        margins_raw = item.get("margin_required") or {}
        warn_raw = item.get("warn_headroom") or {}
        derating_raw = item.get("derating_factor") or {}
        curve_raw = item.get("derating_curve") or {}
        if not all(isinstance(d, dict) for d in (margins_raw, warn_raw, derating_raw, curve_raw)):
            raise ValueError(f"{cid}: margin_required, warn_headroom, derating_factor, and derating_curve must be objects")

        valid_margin_keys = {f"{qty}_{unit}" for (qty, _), (unit, _) in op_channels.items()}
        for mk in margins_raw:
            if mk not in valid_margin_keys:
                raise ValueError(
                    f"{cid}.margin_required: unknown/unmatched key {mk!r}; expected one of {sorted(valid_margin_keys)}"
                )
        for wk in warn_raw:
            if wk not in valid_margin_keys:
                raise ValueError(
                    f"{cid}.warn_headroom: unknown/unmatched key {wk!r}; expected one of {sorted(valid_margin_keys)}"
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
        for ck in curve_raw:
            if ck not in valid_derating_keys:
                raise ValueError(
                    f"{cid}.derating_curve: unknown/unmatched key {ck!r}; "
                    f"expected an active '<qty>_max_<unit>' key from {sorted(valid_derating_keys)}"
                )

        checked_params = []
        for (qty, bound), (op_unit, op_val) in sorted(op_channels.items()):
            key_str = f"{qty}_{bound}_{op_unit}"
            if (qty, bound) not in rated_channels:
                num_statuses.append("INCONCLUSIVE")
                reasons.append(f"Missing datasheet rating for operating parameter '{key_str}'.")
                continue
            r_unit, r_val = rated_channels[(qty, bound)]
            if r_unit != op_unit:
                num_statuses.append("FAIL")
                reasons.append(
                    f"Unit mismatch for {qty}_{bound}: operating is '{op_unit}' vs rated '{r_unit}'."
                )
                continue

            margin_key = f"{qty}_{op_unit}"
            margin = _to_fraction(margins_raw.get(margin_key, 0), f"{cid}.margin_required.{margin_key}")
            if margin < 0:
                raise ValueError(f"{cid}.margin_required.{margin_key} must be >= 0")
            warn_h = _to_fraction(warn_raw.get(margin_key, 0), f"{cid}.warn_headroom.{margin_key}")
            if warn_h < 0:
                raise ValueError(f"{cid}.warn_headroom.{margin_key} must be >= 0")

            eff_limit = r_val
            eff_df: Fraction | None = None
            derating_blocked = False
            if bound == "max" and (key_str in derating_raw or key_str in curve_raw):
                if op_unit.lower() not in DERATABLE_UNITS or qty.lower() in ("t", "temp", "temperature", "ambient"):
                    raise ValueError(
                        f"{cid}: multiplicative derating on {key_str!r} is allowed only on "
                        f"ratio-scale non-temperature units ({sorted(DERATABLE_UNITS)}); use margin_required instead."
                    )
                if r_val <= 0:
                    raise ValueError(
                        f"{cid}: multiplicative derating on {key_str!r} requires positive rated maximum (got {float(r_val)})."
                    )
                combined_f = Fraction(1)
                if key_str in derating_raw:
                    df = _to_fraction(derating_raw[key_str], f"{cid}.derating_factor.{key_str}")
                    if not (0 < df <= 1):
                        raise ValueError(f"{cid}.derating_factor.{key_str} must be in (0, 1]")
                    combined_f *= df
                if key_str in curve_raw:
                    c_stat, f_curve, c_reason = _eval_derating_curve(
                        curve_raw[key_str], f"{cid}.derating_curve.{key_str}", op_channels_by_key
                    )
                    if c_stat != "OK":
                        derating_blocked = True
                        num_statuses.append(c_stat)
                        if c_reason:
                            reasons.append(c_reason)
                    else:
                        assert f_curve is not None
                        combined_f *= f_curve
                if not derating_blocked:
                    eff_df = combined_f
                    eff_limit = r_val * combined_f
                    if eff_limit > r_val:
                        raise ValueError("Derating cannot expand rated limit")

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
                    if bound == "max":
                        opp_headroom = op_val - (opp_r + margin)
                        if opp_headroom < 0:
                            ok = False
                            headroom = min(headroom, opp_headroom)
                            num_statuses.append("FAIL")
                            reasons.append(
                                f"Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                                f"below rated minimum {float(opp_r + margin):.6g} {op_unit}."
                            )
                    else:
                        opp_headroom = (opp_r - margin) - op_val
                        if opp_headroom < 0:
                            ok = False
                            headroom = min(headroom, opp_headroom)
                            num_statuses.append("FAIL")
                            reasons.append(
                                f"Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                                f"above rated maximum {float(opp_r - margin):.6g} {op_unit}."
                            )

            if ok and warn_h > 0:
                gov_headroom = headroom if opp_headroom is None else min(headroom, opp_headroom)
                if 0 <= gov_headroom < warn_h:
                    num_statuses.append("WARN")
                    reasons.append(
                        f"Marginal headroom on {key_str}: {float(gov_headroom):.6g} {op_unit} < "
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
                    f"Out of envelope: {key_str} operating {float(op_val):.6g} {op_unit} is "
                    f"{cmp_word} allowable limit {float(allowable):.6g} {op_unit}."
                )

        rated_envs = _norm_tags(rated_raw.get("environments"), f"{cid}.rated.environments")
        prohib_envs = _norm_tags(
            rated_raw.get("prohibited_environments"), f"{cid}.rated.prohibited_environments"
        )
        has_rated_envs = "environments" in rated_raw and rated_raw["environments"] is not None
        for env in sorted(op_envs):
            if env in prohib_envs:
                num_statuses.append("FAIL")
                reasons.append(f"Operating environment '{env}' is explicitly prohibited by datasheet.")
            elif not has_rated_envs:
                num_statuses.append("INCONCLUSIVE")
                reasons.append(f"Missing datasheet 'rated.environments' to verify required environment '{env}'.")
            elif env not in rated_envs:
                num_statuses.append("FAIL")
                reasons.append(f"Operating environment '{env}' is not in rated environments {sorted(rated_envs)}.")

        if not op_channels and not op_envs:
            num_statuses.append("INCONCLUSIVE")
            reasons.append("No operating parameters or environments specified to verify.")

        num_st = _worst_status(num_statuses)
        prov_st = _worst_status(prov_statuses)
        item_rec: dict[str, Any] = {
            "id": cid,
            "part_number": item.get("part_number"),
            "status": _worst_status([num_st, prov_st]),
            "numeric_status": num_st,
            "provenance_status": prov_st,
            "evidence_status": evidence_status,
            "human_transcription_check_required": True,
            "verified": bool(verified is True),
            "datasheet_source": source if isinstance(source, str) else None,
            "source_type": source_type_norm,
            "checked_parameters": checked_params,
            "reasons": reasons,
        }
        if ev_file is not None:
            item_rec["evidence_file"] = ev_file.strip()
        if actual_sha is not None:
            item_rec["evidence_sha256_actual"] = actual_sha
        item_results.append(item_rec)

    overall = _worst_status([r["status"] for r in item_results])
    overall_num = _worst_status([r["numeric_status"] for r in item_results])
    overall_prov = _worst_status([r["provenance_status"] for r in item_results])
    return {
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
        "evidence_summary": {
            "artifact_hashed": [r["id"] for r in item_results if r["evidence_status"] == "artifact_hashed"],
            "self_attested": [r["id"] for r in item_results if r["evidence_status"] == "self_attested"],
            "unverified": [r["id"] for r in item_results if r["evidence_status"] == "unverified"],
            "hash_mismatch": [r["id"] for r in item_results if r["evidence_status"] == "hash_mismatch"],
        },
        "items": item_results,
    }


def _self_test() -> int:
    ok_spec = {
        "operating_envelope": {"T_min_K": 250, "T_max_K": 360, "V_max_V": 24, "environments": ["vacuum"]},
        "items": [{
            "id": "S1", "part_number": "RTD-100", "verified": True,
            "datasheet_source": "Datasheet Rev B, p.1", "source_type": "primary_datasheet",
            "rated": {"T_min_K": 200, "T_max_K": 420, "V_max_V": 30, "environments": ["vacuum", "ambient"]},
            "derating_factor": {"V_max_V": Decimal("0.8")},
        }],
    }
    r_ok = check_cots_envelope(ok_spec)
    assert r_ok["status"] == "PASS" and r_ok["numeric_status"] == "PASS"
    assert r_ok["items"][0]["evidence_status"] == "self_attested"
    r_req = check_cots_envelope(ok_spec, require_evidence_files=True)
    assert r_req["status"] == "INCONCLUSIVE" and r_req["numeric_status"] == "PASS"

    # Missing source_type fails closed (INCONCLUSIVE) while reporting numeric_status == PASS
    missing_st = {
        "operating_envelope": {"V_max_V": 12},
        "items": [{"id": "M1", "verified": True, "datasheet_source": "DS p.1", "rated": {"V_max_V": 24}}],
    }
    r_mst = check_cots_envelope(missing_st)
    assert r_mst["status"] == "INCONCLUSIVE" and r_mst["numeric_status"] == "PASS"
    assert r_mst["items"][0]["evidence_status"] == "unverified"

    # Piecewise derating curve mid-slope exact rational check
    curve_spec = {
        "operating_envelope": {"T_max_C": Decimal("97.5"), "P_watt_max_W": Decimal("5.0")},
        "items": [{
            "id": "R1", "verified": True, "datasheet_source": "DS p.2", "source_type": "primary_datasheet",
            "rated": {"T_max_C": 125, "P_watt_max_W": 10},
            "derating_curve": {"P_watt_max_W": {"x_param": "T_max_C", "points": [[25, 1], [70, 1], [125, 0]]}},
        }],
    }
    assert check_cots_envelope(curve_spec)["status"] == "PASS"
    # Distributor summary -> INCONCLUSIVE
    dist_spec = {
        "operating_envelope": {"V_max_V": 12},
        "items": [{
            "id": "D1", "verified": True, "datasheet_source": "Distributor web page",
            "source_type": "distributor_summary", "rated": {"V_max_V": 24},
        }],
    }
    assert check_cots_envelope(dist_spec)["status"] == "INCONCLUSIVE"
    # Warn headroom -> WARN
    warn_spec = {
        "operating_envelope": {"T_max_K": 396},
        "items": [{
            "id": "W1", "verified": True, "datasheet_source": "DS p.1", "source_type": "primary_datasheet",
            "rated": {"T_max_K": 400}, "warn_headroom": {"T_K": 10},
        }],
    }
    assert check_cots_envelope(warn_spec)["status"] == "WARN"
    print("OK: cots_envelope_check self-test passed (numeric vs provenance split, source_type required, derating_curve, warn_headroom).")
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
    p = _SilentArgParser(description="Fail-closed COTS operating-envelope audit.")
    p.add_argument("--input", required=True, help="JSON file with operating_envelope and items (or '-' for stdin)")
    p.add_argument("--base-dir", default=None, help="Base directory for resolving relative evidence_file paths")
    p.add_argument(
        "--require-evidence-files",
        action="store_true",
        help="Fail closed (INCONCLUSIVE) unless every item pins a local evidence_file + matching evidence_sha256",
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
        payload = check_cots_envelope(
            raw, base_dir=base_dir, require_evidence_files=bool(ns.require_evidence_files)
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
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

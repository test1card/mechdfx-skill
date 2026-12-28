#!/usr/bin/env python3
"""Shared Triad 1.0 contract helpers, VCRM <-> Charter requirement export, and working_clearance_cad.v1 witness.

Pure Python stdlib (Python 3.10+), zero external runtime dependencies, zero Lean dependency.
Optional lazy import of cad_dfa_audit.py only when measuring g_cad_min_um directly from a 3D STEP file.

Implements frozen Triad 1.0 contracts:
  - triad_envelope.v1       : standardized minimal report envelope for all MechDfX scripts
  - provenance enum         : measured_cad | extracted_drawing | catalog_datasheet |
                              computed_solver | confirmed_engineer | agent_assumption
                              (agent_assumption blocks PASS and logs explicit open_limitations)
  - triad_requirement.v1    : unified VCRM <-> Charter requirement record + validator/exporter
  - working_clearance_cad.v1: integer-micrometer CAD/tolerance clearance witness feeding cross-tool proofs

Fail-closed exit codes:
  0  : PASS
  1  : INCONCLUSIVE (missing cad_sha256, unconfirmed agent_assumption, or OCCT unavailable)
  2  : FAIL / REJECT (negative mechanical clearance, collision, or unmet g_req_um)
  3  : WARN / MARGINAL
  64 : USAGE_ERROR (invalid CLI arguments, missing file, invalid JSON, or schema error)

Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
import collections
import difflib
import hashlib
import json
import math
import numbers
import re
import sys
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
CHECK_NAME = "triad_contract"
TOOL_NAME = "mechdfx"
TOOL_VERSION = "0.7.0"
TRIAD_ENVELOPE_SCHEMA = "triad_envelope.v1"
TRIAD_REQUIREMENT_SCHEMA = "triad_requirement.v1"
TRIAD_VCRM_SCHEMA = "triad_vcrm.v1"
WORKING_CLEARANCE_CAD_SCHEMA = "working_clearance_cad.v1"

SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "schemas"
REQUIREMENT_SCHEMA_FILE = SCHEMAS_DIR / "triad_requirement.schema.json"
CLEARANCE_SCHEMA_FILE = SCHEMAS_DIR / "working_clearance_cad.schema.json"
QUANTITY_CATALOG_FILE = SCHEMAS_DIR / "quantity_catalog.json"

EXIT_CODES = {
    "PASS": 0,
    "DIAGNOSTIC": 0,
    "INCONCLUSIVE": 1,
    "FAIL": 2,
    "REJECT": 2,
    "WARN": 3,
    "MARGINAL": 3,
    "USAGE_ERROR": 64,
}
SEVERITY_ORDER = {
    "PASS": 0,
    "WARN": 1,
    "MARGINAL": 1,
    "DIAGNOSTIC": 2,
    "INCONCLUSIVE": 2,
    "FAIL": 3,
    "REJECT": 3,
    "USAGE_ERROR": 4,
}
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

PROVENANCE_VALUES: tuple[str, ...] = (
    "measured_cad",
    "extracted_drawing",
    "catalog_datasheet",
    "computed_solver",
    "confirmed_engineer",
    "agent_assumption",
)
PROVENANCE_SET = frozenset(PROVENANCE_VALUES)

CANONICAL_CHECK_TYPES: tuple[str, ...] = (
    "cad_dfa",
    "tolerance_bearing",
    "dfm_inspection",
    "ergonomics",
    "cots_envelope",
    "ssot_bom",
    "working_clearance_cad",
)
CANONICAL_CHECK_TYPE_SET = frozenset(CANONICAL_CHECK_TYPES)

def load_quantity_catalog() -> dict[str, Any]:
    """Load the frozen Triad 1.2 quantity & unit catalog (schemas/quantity_catalog.json)."""
    return json.loads(QUANTITY_CATALOG_FILE.read_text(encoding="utf-8"))


def _init_quantity_catalog() -> tuple[
    frozenset[str],
    dict[str, str],
    tuple[tuple[str, str], ...],
    tuple[tuple[str, re.Pattern[str], str], ...],
]:
    cat = load_quantity_catalog()
    unit_to_dim: dict[str, str] = {}
    for dim_name, dim_spec in cat.get("dimensions", {}).items():
        for u_name in dim_spec.get("units", {}):
            unit_to_dim[str(u_name)] = str(dim_name)
    raw_suffixes = cat.get("metric_suffix_dimensions", {})
    # Sort longest-suffix-first so _mm2 matches before _m, _m2K_per_W before _W, _deltaK before _K, etc.
    suffixes = tuple(
        sorted(
            ((str(suf), str(dim)) for suf, dim in raw_suffixes.items()),
            key=lambda kv: (-len(kv[0]), kv[0]),
        )
    )
    sem_rules = tuple(
        (str(r["id"]), re.compile(str(r["pattern"]), re.IGNORECASE), str(r["dimension"]))
        for r in cat.get("semantic_dimension_rules", [])
    )
    return frozenset(unit_to_dim.keys()), unit_to_dim, suffixes, sem_rules


CANONICAL_UNITS, UNIT_TO_DIMENSION, METRIC_SUFFIX_DIMENSIONS, SEMANTIC_DIMENSION_RULES = _init_quantity_catalog()


def infer_metric_dimensions(metric: str) -> tuple[str | None, str | None]:
    """Return (suffix_dim, semantic_dim) per Triad 1.2 Addendum 1.2.1 §A1."""
    base = metric.strip().split(":", 1)[0].strip()
    if not base:
        return None, None
    suffix_dim: str | None = None
    for suffix, dim in METRIC_SUFFIX_DIMENSIONS:
        if base.endswith(suffix):
            suffix_dim = dim
            break
    semantic_dim: str | None = None
    for _rid, pat, dim in SEMANTIC_DIMENSION_RULES:
        if pat.search(base):
            semantic_dim = dim
            break
    return suffix_dim, semantic_dim


def infer_metric_dimension(metric: str) -> str | None:
    """Infer the physical dimension implied by a metric name (raising ValueError on internal suffix/semantic conflict)."""
    suffix_dim, semantic_dim = infer_metric_dimensions(metric)
    if suffix_dim is not None and semantic_dim is not None and suffix_dim != semantic_dim:
        raise ValueError(
            f"Internal dimensional conflict in metric {metric.strip()!r}: "
            f"suffix implies {suffix_dim!r}, semantic name implies {semantic_dim!r} (Addendum 1.2.1 §A1)."
        )
    return suffix_dim or semantic_dim


def validate_metric_unit_dimension(metric: str, unit: str, context: str = "criterion") -> None:
    """Fail-closed dimensional check (Addendum 1.2.1 §A1): reject internal name conflicts & unit mismatches."""
    u_clean = unit.strip()
    if u_clean not in CANONICAL_UNITS:
        raise ValueError(
            f"{context}.unit must be a canonical physical unit in {sorted(CANONICAL_UNITS)}, got {unit!r}"
        )
    unit_dim = UNIT_TO_DIMENSION[u_clean]
    suffix_dim, semantic_dim = infer_metric_dimensions(metric)
    if suffix_dim is not None and semantic_dim is not None and suffix_dim != semantic_dim:
        raise ValueError(
            f"{context}: internal dimensional conflict in metric {metric.strip()!r} — "
            f"suffix implies {suffix_dim!r}, semantic name implies {semantic_dim!r} (Addendum 1.2.1 §A1)."
        )
    expected_dim = suffix_dim or semantic_dim
    if expected_dim is not None and expected_dim != unit_dim:
        raise ValueError(
            f"{context}: dimensional mismatch — metric {metric.strip()!r} implies dimension "
            f"{expected_dim!r}, incompatible with unit {u_clean!r} (dimension {unit_dim!r})."
        )
VALID_UPSTREAM_CAD_STATUSES = frozenset({"PASS", "DIAGNOSTIC", "WARN", "INCONCLUSIVE", "FAIL"})

VERIFICATION_METHODS = frozenset({
    "analysis",
    "inspection",
    "test",
    "analysis+test",
    "inspection+analysis",
    "demonstration",
})
OWNER_TOOLS = frozenset({"mechdfx", "femis", "engcert"})
CRITERION_OPS = frozenset({"<=", ">=", "<", ">", "==", "within"})
ANALYSIS_STATUSES = frozenset({
    "PENDING",
    "PASS",
    "FAIL",
    "WARN",
    "DIAGNOSTIC",
    "QUALIFIED",
    "PROVED",
    "INDETERMINATE",
    "REFUTED",
    "INCONCLUSIVE",
    "NOT_APPLICABLE",
})
EXPERIMENTAL_STATUSES = frozenset({
    "PENDING_HARDWARE",
    "IN_PROGRESS",
    "PASS",
    "FAIL",
    "FAILED",
    "INCONCLUSIVE",
    "NOT_REQUIRED",
})
FAILED_EXPERIMENTAL_STATUSES = frozenset({"FAIL", "FAILED"})
VCRM_METHOD_MAP = {
    "I": "inspection",
    "A": "analysis",
    "D": "demonstration",
    "T": "test",
}
_VCRM_PAIR_CANONICAL = {
    frozenset({"analysis", "test"}): "analysis+test",
    frozenset({"inspection", "analysis"}): "inspection+analysis",
}


class _CLIUsageError(Exception):
    pass


class _JSONFormatError(ValueError):
    pass


class _SilentArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _CLIUsageError(message)


def _is_bool_like(val: object) -> bool:
    return isinstance(val, bool) or type(val).__name__ == "bool_"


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


def _to_nonneg_int(val: object, name: str) -> int:
    if _is_bool_like(val) or not isinstance(val, int) or val < 0:
        raise ValueError(f"{name} must be a non-negative integer, got {val!r}")
    return val


def _to_finite_float(val: object, name: str) -> float:
    if _is_bool_like(val) or not isinstance(val, (int, float, Decimal, numbers.Real)):
        raise ValueError(f"{name} must be a finite real number, got {type(val).__name__}")
    try:
        fv = float(val)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{name} out of finite float64 range: {val!r}") from exc
    if not math.isfinite(fv):
        raise ValueError(f"{name} must be finite")
    return fv


def _to_exact_json_number(val: object, name: str) -> float:
    """Validate a finite numeric value via exact Decimal and fail closed on ANY IEEE-754 float64 precision loss (N7)."""
    if _is_bool_like(val):
        raise ValueError(f"{name} must be a finite real number, got bool")
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError(f"{name} must be finite")
        dec = val
    elif isinstance(val, int):
        dec = Decimal(val)
    elif isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"{name} must be finite")
        dec = Decimal(repr(val))
    elif isinstance(val, Fraction):
        try:
            fv = float(val)
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"{name} out of finite float64 range: {val!r}") from exc
        if not math.isfinite(fv):
            raise ValueError(f"{name} out of finite float64 range: {val!r}")
        if Fraction(Decimal(repr(fv))) != val:
            raise ValueError(
                f"{name} ({val}) loses precision in IEEE-754 float64 JSON export ({fv!r}); "
                "rejected fail-closed (use a finer unit or exact representable value)."
            )
        return fv
    else:
        raise ValueError(f"{name} must be a finite real number, got {type(val).__name__}")
    try:
        fv = float(dec)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{name} out of finite float64 range: {val!r}") from exc
    if not math.isfinite(fv):
        raise ValueError(f"{name} out of finite float64 range: {val!r}")
    if Decimal(repr(fv)) != dec:
        raise ValueError(
            f"{name} ({dec}) loses precision in IEEE-754 float64 JSON export ({fv!r}); "
            "rejected fail-closed (use a finer unit or exact representable value)."
        )
    return fv


def _to_exact_decimal(val: object, name: str) -> Decimal:
    if _is_bool_like(val):
        raise ValueError(f"{name} must be a finite real number, got bool")
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError(f"{name} must be finite")
        return val
    if isinstance(val, int):
        return Decimal(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"{name} must be finite")
        # Conservative exact lower representation across binary float and decimal text
        return min(Decimal(str(val)), Decimal.from_float(val))
    raise ValueError(f"{name} must be a finite real number, got {type(val).__name__}")


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


def hash_canonical_json(obj: Any) -> str:
    encoded = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_canonical_default).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_sha256(val: Any, name: str = "cad_sha256") -> str | None:
    if val is None:
        return None
    if not isinstance(val, str) or not SHA256_RE.fullmatch(val.strip()):
        raise ValueError(f"{name} must be a 64-character hex SHA-256 digest (or null), got {val!r}")
    return val.strip().lower()


def validate_provenance_value(val: Any, name: str = "provenance") -> str:
    if not isinstance(val, str) or val.strip() not in PROVENANCE_SET:
        raise ValueError(f"{name} must be one of {list(PROVENANCE_VALUES)}, got {val!r}")
    return val.strip()


def validate_provenance_map(raw: Any, context: str = "provenance") -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{context} must be a JSON object mapping parameter -> provenance enum")
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError(f"{context} keys must be non-empty strings")
        k_clean = k.strip()
        if k != k_clean:
            raise ValueError(f"{context}: key {k!r} contains leading/trailing whitespace")
        if k_clean in out:
            raise ValueError(f"{context}: duplicate provenance key {k_clean!r}")
        out[k_clean] = validate_provenance_value(v, f"{context}.{k_clean}")
    return out


def parse_provenance_cli(raw: str | list[str] | None) -> dict[str, str] | None:
    """Parse optional CLI --provenance-json (inline JSON object or path to JSON file; rejects duplicates)."""
    if raw is None:
        return None
    if isinstance(raw, list):
        if not raw:
            return None
        if len(raw) > 1:
            raise ValueError("--provenance-json may be specified at most once (repeated flags prohibited)")
        raw = raw[0]
    text = raw.strip()
    if text.startswith("{"):
        parsed = _loads_exact(text)
    else:
        p = Path(text)
        if not p.is_file():
            raise FileNotFoundError(f"Provenance JSON file not found: {p}")
        parsed = _loads_exact(p.read_text(encoding="utf-8"))
    return validate_provenance_map(parsed, "--provenance-json")


def find_agent_assumptions(prov: dict[str, str] | None, prefix: str = "") -> list[str]:
    if not prov:
        return []
    assumed: list[str] = []
    for k in sorted(prov):
        if prov[k] == "agent_assumption":
            assumed.append(f"{prefix}.{k}" if prefix else k)
    return assumed


def assumption_limitations(assumed_params: list[str]) -> list[str]:
    return [
        f"Unconfirmed agent_assumption on parameter '{p}': explicit engineer confirmation "
        "('confirmed_engineer') or authoritative primary source required before release."
        for p in assumed_params
    ]


def dedupe_strings(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for x in items:
        s = str(x).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def apply_provenance_gate(
    status: str,
    prov: dict[str, str] | None,
    *,
    prefix: str = "",
    open_limitations: list[str] | None = None,
    require_provenance: bool = False,
    required_keys: list[str] | tuple[str, ...] | None = None,
) -> tuple[str, list[str], list[str]]:
    """Block clean PASS whenever any parameter carries provenance='agent_assumption' (or missing when required).

    Escalates PASS/WARN -> INCONCLUSIVE while preserving FAIL; never silently passes assumptions.
    When `require_provenance=True` and `required_keys` is provided, every named key MUST be declared in `prov`.
    """
    assumed = find_agent_assumptions(prov, prefix=prefix)
    lims = list(open_limitations or [])
    if assumed:
        lims.extend(assumption_limitations(assumed))
        if SEVERITY_ORDER.get(status, 0) < SEVERITY_ORDER["INCONCLUSIVE"]:
            status = "INCONCLUSIVE"
    if require_provenance:
        label = prefix or "check"
        if required_keys is not None:
            prov_keys = set(prov.keys()) if isinstance(prov, dict) else set()
            missing_keys = [k for k in required_keys if k not in prov_keys]
            if missing_keys:
                lims.append(
                    f"--require-provenance active: '{label}' omits required provenance declaration(s) for {missing_keys}."
                )
                if SEVERITY_ORDER.get(status, 0) < SEVERITY_ORDER["INCONCLUSIVE"]:
                    status = "INCONCLUSIVE"
        elif not prov:
            lims.append(
                f"--require-provenance active: '{label}' omits physical parameter provenance declarations."
            )
            if SEVERITY_ORDER.get(status, 0) < SEVERITY_ORDER["INCONCLUSIVE"]:
                status = "INCONCLUSIVE"
    return status, assumed, dedupe_strings(lims)


def build_triad_envelope(
    *,
    check_type: str,
    status: str,
    input_sha256: str,
    cad_sha256: str | None = None,
    revision: str | None = None,
    modes_checked: list[str] | None = None,
    checked_items: list[str] | None = None,
    skipped_checks: list[str] | None = None,
    open_limitations: list[str] | None = None,
) -> dict[str, Any]:
    """Construct a strict triad_envelope.v1 object conforming to Triad 1.0 contract section 3."""
    if check_type not in CANONICAL_CHECK_TYPE_SET:
        raise ValueError(f"Unsupported check_type {check_type!r}; expected one of {list(CANONICAL_CHECK_TYPES)}")
    in_sha = normalize_sha256(input_sha256, "input_sha256")
    if in_sha is None:
        raise ValueError("input_sha256 must be a non-null 64-character hex SHA-256 digest")
    cad_sha = normalize_sha256(cad_sha256, "cad_sha256")
    rev_clean: str | None = None
    if revision is not None:
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("revision must be a non-empty string or null")
        rev_clean = revision.strip()
    return {
        "schema": TRIAD_ENVELOPE_SCHEMA,
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "check_type": check_type,
        "revision": rev_clean,
        "cad_sha256": cad_sha,
        "input_sha256": in_sha,
        "modes_checked": dedupe_strings(list(modes_checked or [])),
        "checked_items": dedupe_strings(list(checked_items or [])),
        "skipped_checks": dedupe_strings(list(skipped_checks or [])),
        "open_limitations": dedupe_strings(list(open_limitations or [])),
        "status": status,
    }


def attach_triad_envelope(
    payload: dict[str, Any],
    *,
    check_type: str,
    input_sha256: str,
    cad_sha256: str | None = None,
    revision: str | None = None,
    modes_checked: list[str] | None = None,
    checked_items: list[str] | None = None,
    skipped_checks: list[str] | None = None,
    open_limitations: list[str] | None = None,
) -> dict[str, Any]:
    """Attach triad_envelope.v1 directly to a tool output dict with matching top-level status."""
    status = str(payload["status"])
    env = build_triad_envelope(
        check_type=check_type,
        status=status,
        input_sha256=input_sha256,
        cad_sha256=cad_sha256,
        revision=revision,
        modes_checked=modes_checked,
        checked_items=checked_items,
        skipped_checks=skipped_checks,
        open_limitations=open_limitations,
    )
    payload["triad_envelope"] = env
    return payload


def validate_upstream_cad_artifact(
    obj: Any,
    *,
    required_checked_item: str,
    allowed_modes: set[str] | None,
    allowed_statuses: set[str],
    label: str,
) -> tuple[str, str, list[str]]:
    """Strictly validate an upstream MechDfX cad_dfa JSON artifact (anti-spoofing, digest, scope & status).

    Returns (cad_sha256, upstream_status, upstream_open_limitations).
    """
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be a JSON object")
    env = obj.get("triad_envelope")
    if not isinstance(env, dict):
        raise ValueError(f"{label} missing required 'triad_envelope' (unverified/non-Triad CAD artifact rejected)")
    if env.get("schema") != TRIAD_ENVELOPE_SCHEMA:
        raise ValueError(f"{label}.triad_envelope.schema must be {TRIAD_ENVELOPE_SCHEMA!r}, got {env.get('schema')!r}")
    if env.get("tool") != TOOL_NAME or env.get("check_type") != "cad_dfa":
        raise ValueError(
            f"Anti-spoofing failure in {label}: triad_envelope has tool={env.get('tool')!r}, "
            f"check_type={env.get('check_type')!r} (expected tool='mechdfx', check_type='cad_dfa')."
        )
    if obj.get("check") != "cad_dfa_audit":
        raise ValueError(f"{label}.check={obj.get('check')!r} is not 'cad_dfa_audit'")

    top_status = obj.get("status")
    env_status = env.get("status")
    if not isinstance(top_status, str) or top_status not in VALID_UPSTREAM_CAD_STATUSES:
        raise ValueError(
            f"{label}: invalid upstream status {top_status!r}; expected one of {sorted(VALID_UPSTREAM_CAD_STATUSES)}"
        )
    if top_status != env_status:
        raise ValueError(f"{label}: status mismatch between top-level ({top_status!r}) and triad_envelope ({env_status!r})")
    if allowed_modes is not None:
        mode = obj.get("mode")
        if mode not in allowed_modes:
            raise ValueError(f"{label}.mode={mode!r} not in allowed modes {sorted(allowed_modes)}")

    env_rev = env.get("revision")
    if env_rev is not None and (not isinstance(env_rev, str) or not env_rev.strip()):
        raise ValueError(f"{label}.triad_envelope.revision must be a non-empty string or null")
    top_rev = obj.get("revision")
    if top_rev is not None:
        if not isinstance(top_rev, str) or not top_rev.strip():
            raise ValueError(f"{label}.revision must be a non-empty string or null")
        if env_rev is not None and top_rev.strip() != env_rev.strip():
            raise ValueError(
                f"{label}: revision mismatch between top-level ({top_rev.strip()!r}) "
                f"and triad_envelope ({env_rev.strip()!r})"
            )

    env_sha = normalize_sha256(env.get("cad_sha256"), f"{label}.triad_envelope.cad_sha256")
    step_sha = normalize_sha256(obj.get("step_sha256"), f"{label}.step_sha256")
    if env_sha is None:
        raise ValueError(f"{label}.triad_envelope.cad_sha256 is required (64-hex SHA-256)")
    geom_manifest = obj.get("geometry_files_sha256")
    if isinstance(geom_manifest, dict):
        expected_manifest_sha = hash_canonical_json(geom_manifest)
        if expected_manifest_sha != env_sha:
            raise ValueError(
                f"{label}: geometry_files_sha256 manifest digest ({expected_manifest_sha}) "
                f"!= triad_envelope.cad_sha256 ({env_sha})"
            )
        if step_sha is not None and geom_manifest.get("primary_step_sha256") != step_sha:
            raise ValueError(
                f"{label}: conflicting step_sha256 ({step_sha}) and geometry_files_sha256.primary_step_sha256"
            )
    elif step_sha is not None and step_sha != env_sha:
        raise ValueError(f"{label}: conflicting step_sha256 ({step_sha}) and triad_envelope.cad_sha256 ({env_sha})")

    checked = env.get("checked_items")
    skipped = env.get("skipped_checks")
    if not isinstance(checked, list) or not isinstance(skipped, list):
        raise ValueError(f"{label}.triad_envelope checked_items and skipped_checks must be lists")

    checked_norm: list[str] = []
    for idx, item in enumerate(checked):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label}.triad_envelope.checked_items[{idx}] must be a non-empty string")
        if item != item.strip():
            raise ValueError(
                f"{label}.triad_envelope.checked_items[{idx}] has leading/trailing whitespace ({item!r}); rejected fail-closed"
            )
        checked_norm.append(item.strip())

    skipped_norm: list[str] = []
    for idx, item in enumerate(skipped):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label}.triad_envelope.skipped_checks[{idx}] must be a non-empty string")
        if item != item.strip():
            raise ValueError(
                f"{label}.triad_envelope.skipped_checks[{idx}] has leading/trailing whitespace ({item!r}); rejected fail-closed"
            )
        skipped_norm.append(item.strip())

    overlap_scope = sorted(set(checked_norm) & set(skipped_norm))
    if overlap_scope:
        raise ValueError(
            f"{label}.triad_envelope contradicts itself: item(s) {overlap_scope} appear in both checked_items and skipped_checks"
        )
    if required_checked_item not in checked_norm or required_checked_item in skipped_norm:
        raise ValueError(
            f"{label}: required scope item {required_checked_item!r} not completed "
            f"(checked={checked_norm}, skipped={skipped_norm})"
        )

    raw_lims = env.get("open_limitations", [])
    if not isinstance(raw_lims, list):
        raise ValueError(f"{label}.triad_envelope.open_limitations must be a list")
    upstream_lims = [str(x) for x in raw_lims if str(x).strip()]

    # M2: inspect top-level provenance & assumed_parameters BEFORE trusting upstream PASS/DIAGNOSTIC!
    top_assumptions: list[str] = []
    if obj.get("provenance") is not None:
        top_prov_map = validate_provenance_map(obj["provenance"], f"{label}.provenance")
        top_assumptions.extend(find_agent_assumptions(top_prov_map, prefix=label))
    raw_assumed = obj.get("assumed_parameters")
    if raw_assumed is not None:
        if not isinstance(raw_assumed, list) or not all(isinstance(x, str) and x.strip() for x in raw_assumed):
            raise ValueError(f"{label}.assumed_parameters must be a list of non-empty strings")
        top_assumptions.extend([x.strip() for x in raw_assumed])
    if top_assumptions:
        upstream_lims.extend(assumption_limitations(dedupe_strings(top_assumptions)))

    eff_status = top_status
    if top_status not in allowed_statuses:
        upstream_lims.append(f"Upstream {label} has status={top_status!r} (expected one of {sorted(allowed_statuses)}).")
    else:
        # Never allow an upstream PASS/DIAGNOSTIC carrying real non-extraction limitations (e.g. agent_assumption) to pass silently!
        real_lims = [
            lim for lim in upstream_lims
            if not (top_status == "DIAGNOSTIC" and lim.startswith("Geometry extraction only"))
        ]
        if (real_lims or top_assumptions) and eff_status in ("PASS", "DIAGNOSTIC"):
            eff_status = "INCONCLUSIVE"
    return env_sha, eff_status, dedupe_strings(upstream_lims)


# ---------------------------------------------------------------------------
# Unified Requirement (triad_requirement.v1 — VCRM <-> Charter)
# ---------------------------------------------------------------------------

REQUIREMENT_KEYS = frozenset({
    "schema",
    "id",
    "statement",
    "source_ref",
    "mode",
    "load_spec",
    "target_object",
    "verification_method",
    "owner_tool",
    "criterion",
    "depends_on",
    "analysis_status",
    "experimental_status",
    "human_approval",
    "evidence_ref",
    "provenance",
})


def validate_triad_requirement(req: dict[str, Any], context: str = "triad_requirement") -> dict[str, Any]:
    """Strictly validate a canonical triad_requirement.v1 dict."""
    if not isinstance(req, dict):
        raise ValueError(f"{context} must be a JSON object")
    _validate_allowed_keys(req, set(REQUIREMENT_KEYS), context)
    if req.get("schema") != TRIAD_REQUIREMENT_SCHEMA:
        raise ValueError(f"{context}.schema must be {TRIAD_REQUIREMENT_SCHEMA!r}")

    for field in ("id", "statement", "source_ref", "mode", "target_object"):
        val = req.get(field)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"{context}.{field} must be a non-empty string")

    load_spec = req.get("load_spec")
    if load_spec is not None and not isinstance(load_spec, str):
        raise ValueError(f"{context}.load_spec must be a string or null")

    vm = req.get("verification_method")
    if not isinstance(vm, str) or vm.strip() not in VERIFICATION_METHODS:
        raise ValueError(f"{context}.verification_method must be one of {sorted(VERIFICATION_METHODS)}")

    owner = req.get("owner_tool")
    if not isinstance(owner, str) or owner.strip() not in OWNER_TOOLS:
        raise ValueError(f"{context}.owner_tool must be one of {sorted(OWNER_TOOLS)}")

    crit = req.get("criterion")
    if not isinstance(crit, dict):
        raise ValueError(f"{context}.criterion must be an object")
    _validate_allowed_keys(crit, {"metric", "op", "limit", "unit", "abs_tol", "rel_tol"}, f"{context}.criterion")
    if not isinstance(crit.get("metric"), str) or not crit["metric"].strip():
        raise ValueError(f"{context}.criterion.metric must be a non-empty string")
    unit = crit.get("unit")
    if not isinstance(unit, str) or unit.strip() not in CANONICAL_UNITS:
        raise ValueError(f"{context}.criterion.unit must be a canonical physical unit in {sorted(CANONICAL_UNITS)}, got {unit!r}")
    validate_metric_unit_dimension(crit["metric"], unit, f"{context}.criterion")
    op = crit.get("op")
    if op not in CRITERION_OPS:
        raise ValueError(f"{context}.criterion.op must be one of {sorted(CRITERION_OPS)}")
    limit_val = _to_exact_json_number(crit.get("limit"), f"{context}.criterion.limit")

    abs_tol_val: float | None = None
    rel_tol_val: float | None = None
    if crit.get("abs_tol") is not None:
        abs_tol_val = _to_exact_json_number(crit["abs_tol"], f"{context}.criterion.abs_tol")
        if abs_tol_val < 0:
            raise ValueError(f"{context}.criterion.abs_tol must be >= 0")
    if crit.get("rel_tol") is not None:
        rel_tol_val = _to_exact_json_number(crit["rel_tol"], f"{context}.criterion.rel_tol")
        if rel_tol_val < 0:
            raise ValueError(f"{context}.criterion.rel_tol must be >= 0")
    if op == "within":
        if abs_tol_val is None and rel_tol_val is None:
            raise ValueError(f"{context}.criterion with op='within' requires non-null 'abs_tol' and/or 'rel_tol'")
    elif abs_tol_val is not None or rel_tol_val is not None:
        raise ValueError(f"{context}.criterion.abs_tol/rel_tol are only allowed when op='within'")

    deps = req.get("depends_on")
    if not isinstance(deps, list) or not all(isinstance(d, str) and d.strip() for d in deps):
        raise ValueError(f"{context}.depends_on must be a list of non-empty strings")

    a_st = req.get("analysis_status")
    if not isinstance(a_st, str) or a_st.strip() not in ANALYSIS_STATUSES:
        raise ValueError(f"{context}.analysis_status must be one of {sorted(ANALYSIS_STATUSES)}")

    e_st = req.get("experimental_status")
    if not isinstance(e_st, str) or e_st.strip() not in EXPERIMENTAL_STATUSES:
        raise ValueError(f"{context}.experimental_status must be one of {sorted(EXPERIMENTAL_STATUSES)}")

    h_app_raw = req.get("human_approval")
    h_app_clean: dict[str, str] | None = None
    if h_app_raw is not None:
        if not isinstance(h_app_raw, dict):
            raise ValueError(f"{context}.human_approval must be an object or null")
        _validate_allowed_keys(h_app_raw, {"approver", "approved_at", "signature_ref"}, f"{context}.human_approval")
        h_app_clean = {}
        for hf in ("approver", "approved_at", "signature_ref"):
            hv = h_app_raw.get(hf)
            if not isinstance(hv, str) or not hv.strip():
                raise ValueError(f"{context}.human_approval.{hf} must be a non-empty string")
            h_app_clean[hf] = hv.strip()

    ev_ref = req.get("evidence_ref")
    if ev_ref is not None and (not isinstance(ev_ref, str) or not ev_ref.strip()):
        raise ValueError(f"{context}.evidence_ref must be a non-empty string or null")

    prov = req.get("provenance")
    prov_clean = validate_provenance_value(prov, f"{context}.provenance") if prov is not None else None

    crit_out: dict[str, Any] = {
        "metric": crit["metric"].strip(),
        "op": op,
        "limit": limit_val,
        "unit": unit.strip(),
    }
    if abs_tol_val is not None:
        crit_out["abs_tol"] = abs_tol_val
    if rel_tol_val is not None:
        crit_out["rel_tol"] = rel_tol_val

    out: dict[str, Any] = {
        "schema": TRIAD_REQUIREMENT_SCHEMA,
        "id": req["id"].strip(),
        "statement": req["statement"].strip(),
        "source_ref": req["source_ref"].strip(),
        "mode": req["mode"].strip(),
        "load_spec": load_spec.strip() if isinstance(load_spec, str) else None,
        "target_object": req["target_object"].strip(),
        "verification_method": vm.strip(),
        "owner_tool": owner.strip(),
        "criterion": crit_out,
        "depends_on": [d.strip() for d in deps],
        "analysis_status": a_st.strip(),
        "experimental_status": e_st.strip(),
    }
    if h_app_clean is not None:
        out["human_approval"] = h_app_clean
    if ev_ref is not None:
        out["evidence_ref"] = ev_ref.strip()
    if prov_clean is not None:
        out["provenance"] = prov_clean
    return out


def validate_triad_requirement_doc(doc: dict[str, Any], *, input_sha256: str | None = None) -> dict[str, Any]:
    """Validate a triad_requirement.v1 or triad_vcrm.v1 document (standalone report — NEVER impersonates ssot_bom)."""
    if not isinstance(doc, dict):
        raise ValueError("Requirement document must be a JSON object")
    in_sha = input_sha256 or hash_canonical_json(doc)
    schema = doc.get("schema")
    reqs_validated: list[dict[str, Any]] = []
    revision: str | None = None
    cad_sha: str | None = None

    if schema == TRIAD_REQUIREMENT_SCHEMA:
        reqs_validated.append(validate_triad_requirement(doc))
    elif schema == TRIAD_VCRM_SCHEMA:
        _validate_allowed_keys(doc, {"schema", "revision", "cad_sha256", "requirements"}, "triad_vcrm")
        if doc.get("revision") is not None:
            if not isinstance(doc["revision"], str) or not doc["revision"].strip():
                raise ValueError("triad_vcrm.revision must be a non-empty string or null")
            revision = doc["revision"].strip()
        cad_sha = normalize_sha256(doc.get("cad_sha256"), "triad_vcrm.cad_sha256")
        raw_reqs = doc.get("requirements")
        if not isinstance(raw_reqs, list) or not raw_reqs:
            raise ValueError("triad_vcrm.requirements must be a non-empty list")
        seen_ids: set[str] = set()
        for idx, r in enumerate(raw_reqs):
            vr = validate_triad_requirement(r, f"requirements[{idx}]")
            if vr["id"] in seen_ids:
                raise ValueError(f"Duplicate requirement id {vr['id']!r} in triad_vcrm.requirements")
            seen_ids.add(vr["id"])
            reqs_validated.append(vr)
    else:
        raise ValueError(
            f"Unsupported requirement schema {schema!r}; expected {TRIAD_REQUIREMENT_SCHEMA!r} or {TRIAD_VCRM_SCHEMA!r}"
        )

    open_lims: list[str] = []
    closure_status = "PASS"
    for r in reqs_validated:
        if r.get("provenance") == "agent_assumption":
            open_lims.append(
                f"Requirement '{r['id']}' carries provenance='agent_assumption': engineer confirmation required."
            )
            if SEVERITY_ORDER[closure_status] < SEVERITY_ORDER["INCONCLUSIVE"]:
                closure_status = "INCONCLUSIVE"
        if r["analysis_status"] in ("FAIL", "REFUTED"):
            closure_status = "FAIL"
            open_lims.append(f"Requirement '{r['id']}' analysis_status={r['analysis_status']}.")
        elif r["analysis_status"] in ("PENDING", "INCONCLUSIVE", "INDETERMINATE", "DIAGNOSTIC"):
            open_lims.append(f"Requirement '{r['id']}' analysis_status={r['analysis_status']} (not yet closed).")
            if SEVERITY_ORDER[closure_status] < SEVERITY_ORDER["INCONCLUSIVE"]:
                closure_status = "INCONCLUSIVE"
        elif r["analysis_status"] == "WARN":
            open_lims.append(f"Requirement '{r['id']}' analysis_status=WARN.")
            if SEVERITY_ORDER[closure_status] < SEVERITY_ORDER["WARN"]:
                closure_status = "WARN"
        if r["experimental_status"] in FAILED_EXPERIMENTAL_STATUSES:
            closure_status = "FAIL"
            open_lims.append(f"Requirement '{r['id']}' experimental_status={r['experimental_status']}.")
        elif r["experimental_status"] in ("INCONCLUSIVE", "PENDING_HARDWARE", "IN_PROGRESS"):
            open_lims.append(f"Requirement '{r['id']}' experimental_status={r['experimental_status']} (physical verification not closed).")
            if SEVERITY_ORDER[closure_status] < SEVERITY_ORDER["INCONCLUSIVE"]:
                closure_status = "INCONCLUSIVE"

    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": "triad_requirement_validation",
        "schema": schema,
        "input_sha256": in_sha,
        "schema_validation_status": "PASS",
        "requirement_closure_status": closure_status,
        "status": closure_status,
        "count": len(reqs_validated),
        "requirements": reqs_validated,
        "open_limitations": dedupe_strings(open_lims),
    }
    if revision is not None:
        out["revision"] = revision
    if cad_sha is not None:
        out["cad_sha256"] = cad_sha
    return out


def convert_vcrm_to_triad_requirements(
    vcrm_doc: dict[str, Any],
    *,
    revision: str | None = None,
    cad_sha256: str | None = None,
) -> dict[str, Any]:
    """Convert MechDfX VCRM entries into a pure schema-valid triad_vcrm.v1 bundle (round-trippable)."""
    if not isinstance(vcrm_doc, dict):
        raise ValueError("VCRM input must be a JSON object")
    entries = vcrm_doc.get("entries") if "entries" in vcrm_doc else vcrm_doc.get("requirements")
    if not isinstance(entries, list) or not entries:
        raise ValueError("VCRM input must contain a non-empty 'entries' or 'requirements' list")

    rev = revision or vcrm_doc.get("revision")
    csha = normalize_sha256(cad_sha256 if cad_sha256 is not None else vcrm_doc.get("cad_sha256"), "cad_sha256")
    out_reqs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for idx, item in enumerate(entries):
        if not isinstance(item, dict):
            raise ValueError(f"VCRM entry[{idx}] must be an object")
        if item.get("schema") == TRIAD_REQUIREMENT_SCHEMA:
            vr = validate_triad_requirement(item, f"entries[{idx}]")
        else:
            rid = item.get("id") or item.get("req_id")
            stmt = item.get("statement") or item.get("requirement")
            raw_method = str(item.get("verification_method") or item.get("method") or "analysis").strip()
            parts = [VCRM_METHOD_MAP.get(tok.strip(), tok.strip().lower()) for tok in re.split(r"[+,/]", raw_method) if tok.strip()]
            uniq_parts = list(dict.fromkeys(parts))
            if len(uniq_parts) == 2 and frozenset(uniq_parts) in _VCRM_PAIR_CANONICAL:
                norm_method = _VCRM_PAIR_CANONICAL[frozenset(uniq_parts)]
            else:
                norm_method = "+".join(uniq_parts) if uniq_parts else "analysis"
            if norm_method not in VERIFICATION_METHODS:
                norm_method = raw_method

            raw_status = str(item.get("status", "PENDING")).strip().lower()
            if "analysis_status" in item:
                a_st = str(item["analysis_status"]).strip()
            elif raw_status in ("verified", "pass"):
                a_st = "PASS"
            elif raw_status in ("failed", "fail"):
                a_st = "FAIL"
            elif raw_status == "pending_hardware":
                a_st = "NOT_APPLICABLE" if norm_method in ("test", "demonstration") else "PENDING"
            else:
                a_st = "PENDING"

            if "experimental_status" in item:
                e_st = str(item["experimental_status"]).strip()
            elif "test" in norm_method or "demonstration" in norm_method or norm_method in ("T", "D"):
                e_st = "PENDING_HARDWARE"
            else:
                e_st = "NOT_REQUIRED"

            crit = item.get("criterion")
            if not isinstance(crit, dict):
                raise ValueError(
                    f"VCRM entry[{idx}] ({rid!r}) requires structured 'criterion': {{metric, op, limit, unit}} "
                    "for Charter synchronization."
                )

            candidate: dict[str, Any] = {
                "schema": TRIAD_REQUIREMENT_SCHEMA,
                "id": rid,
                "statement": stmt,
                "source_ref": item.get("source_ref") or "VCRM",
                "mode": item.get("mode") or item.get("phase") or "nominal",
                "load_spec": item.get("load_spec"),
                "target_object": item.get("target_object") or item.get("level") or "assembly",
                "verification_method": norm_method,
                "owner_tool": item.get("owner_tool") or "mechdfx",
                "criterion": crit,
                "depends_on": item.get("depends_on") if item.get("depends_on") is not None else [],
                "analysis_status": a_st,
                "experimental_status": e_st,
            }
            if item.get("human_approval") is not None:
                candidate["human_approval"] = item["human_approval"]
            if item.get("evidence_ref") is not None:
                candidate["evidence_ref"] = item["evidence_ref"]
            if item.get("provenance") is not None:
                candidate["provenance"] = item["provenance"]
            vr = validate_triad_requirement(candidate, f"entries[{idx}]")

        if vr["id"] in seen_ids:
            raise ValueError(f"Duplicate requirement id {vr['id']!r}")
        seen_ids.add(vr["id"])
        out_reqs.append(vr)

    return {
        "schema": TRIAD_VCRM_SCHEMA,
        "revision": rev.strip() if isinstance(rev, str) and rev.strip() else None,
        "cad_sha256": csha,
        "requirements": out_reqs,
    }


# ---------------------------------------------------------------------------
# Cross-Disciplinary CAD Working Clearance Witness (working_clearance_cad.v1)
# ---------------------------------------------------------------------------

def _conservative_mm_to_floor_um(gap_mm: Any, kernel_tol_mm: Any = 0) -> int:
    """Exact-rational conservative floor conversion from mm to integer um — ZERO upward rounding at any precision."""
    g_frac = Fraction(_to_exact_decimal(gap_mm, "gap_mm"))
    if g_frac < 0:
        raise ValueError(f"Measured CAD gap must be >= 0, got {gap_mm!r}")
    if _is_bool_like(kernel_tol_mm):
        raise ValueError("kernel_tol_mm must be a finite real number, got bool")
    if isinstance(kernel_tol_mm, Decimal):
        if not kernel_tol_mm.is_finite():
            raise ValueError("kernel_tol_mm must be finite")
        k_frac = Fraction(kernel_tol_mm)
    elif isinstance(kernel_tol_mm, int):
        k_frac = Fraction(kernel_tol_mm)
    elif isinstance(kernel_tol_mm, float):
        if not math.isfinite(kernel_tol_mm):
            raise ValueError("kernel_tol_mm must be finite")
        k_frac = max(Fraction(Decimal(str(kernel_tol_mm))), Fraction(Decimal.from_float(kernel_tol_mm)))
    else:
        raise ValueError(f"kernel_tol_mm must be a finite real number, got {type(kernel_tol_mm).__name__}")
    if k_frac < 0:
        raise ValueError(f"kernel_tol_mm must be >= 0, got {kernel_tol_mm!r}")
    eff_um = (g_frac - k_frac) * 1000
    if eff_um <= 0:
        return 0
    return int(eff_um.numerator // eff_um.denominator)


def _normalize_concrete_part_group(
    raw: Any,
    label: str,
    *,
    allow_duplicates: bool = False,
) -> list[str]:
    """Triad 1.1 §1.1: Validate non-empty, trimmed, wildcard-free concrete CAD part names, canonically sorted."""
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{label} must be a non-empty list of concrete CAD part names")
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label}[{idx}] must be a non-empty string")
        if item != item.strip():
            raise ValueError(
                f"{label}[{idx}] has leading/trailing whitespace ({item!r}); rejected fail-closed"
            )
        if "*" in item or "?" in item:
            raise ValueError(
                f"{label}[{idx}] contains wildcard ({item!r}); concrete CAD part names required in working_clearance_cad.v1"
            )
        if item in seen:
            if not allow_duplicates:
                raise ValueError(f"Duplicate part name {item!r} in {label}")
            continue
        seen.add(item)
        out.append(item)
    return sorted(out)


def _validate_disjoint_part_groups(
    group_a: list[str],
    group_b: list[str],
    context: str,
) -> tuple[list[str], list[str]]:
    overlap = sorted(set(group_a) & set(group_b))
    if overlap:
        raise ValueError(f"{context}: group_a and group_b overlap on part(s) {overlap}")
    return group_a, group_b


def _measure_gap_from_step(
    step_path: Path,
    group_a: list[str],
    group_b: list[str],
    backend_name: str = "auto",
    kernel_tol_mm: Any = Decimal("1e-6"),
) -> tuple[int, float, float, str, bool, list[str], list[str]]:
    """Measure exact 3D B-Rep minimum clearance between group_a and group_b directly via OCCT."""
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import cad_dfa_audit as cda  # noqa: E402

    if not step_path.is_file():
        raise FileNotFoundError(f"STEP file does not exist: {step_path}")
    cad_sha = hash_bytes(step_path.read_bytes())
    backend = cda.load_occt_backend(backend_name)
    if backend is None:
        raise RuntimeError("OCCT_UNAVAILABLE: No OCCT Python kernel found for direct STEP clearance measurement.")

    with cda._suppress_c_stdout(True):
        shapes = backend.load_step(step_path)
        all_parts = sorted(shapes)
        ga = cda._expand_part_patterns(group_a, all_parts, "working_clearance_cad.group_a")
        gb = cda._expand_part_patterns(group_b, all_parts, "working_clearance_cad.group_b")
        resolved_ga = _normalize_concrete_part_group(sorted(set(ga)), "working_clearance_cad.group_a")
        resolved_gb = _normalize_concrete_part_group(sorted(set(gb)), "working_clearance_cad.group_b")
        _validate_disjoint_part_groups(resolved_ga, resolved_gb, "working_clearance_cad")

        min_gap_mm = float("inf")
        collided = False
        for na in resolved_ga:
            for nb in resolved_gb:
                ov = backend.common_volume(shapes[na], shapes[nb])
                if ov > cda.DEFAULT_VOL_TOL_MM3:
                    collided = True
                    min_gap_mm = 0.0
                    break
                d_val, _, _ = backend.min_distance(shapes[na], shapes[nb])
                if d_val < min_gap_mm:
                    min_gap_mm = d_val
            if collided:
                break

    if not math.isfinite(min_gap_mm):
        raise ValueError("Unable to compute finite minimum clearance between group_a and group_b")
    eff_ktol = _to_finite_float(kernel_tol_mm, "kernel_tol_mm")
    g_um = 0 if collided else _conservative_mm_to_floor_um(min_gap_mm, kernel_tol_mm)
    return g_um, min_gap_mm, eff_ktol, cad_sha, collided, resolved_ga, resolved_gb


def _extract_upstream_cad_revision(obj: dict[str, Any]) -> str | None:
    env = obj.get("triad_envelope")
    if isinstance(env, dict) and isinstance(env.get("revision"), str) and env["revision"].strip():
        return env["revision"].strip()
    if isinstance(obj.get("revision"), str) and obj["revision"].strip():
        return obj["revision"].strip()
    return None


def _validate_closest_pair_membership(
    raw_pair: Any,
    ga_set: set[str],
    gb_set: set[str],
    context: str,
) -> tuple[str, str]:
    """M1: Verify a CAD witness closest_pair is a valid 2-element pair bridging group_a <-> group_b."""
    if not isinstance(raw_pair, list) or len(raw_pair) != 2:
        raise ValueError(f"{context}.closest_pair must be a 2-element list of part names, got {raw_pair!r}")
    p0, p1 = raw_pair[0], raw_pair[1]
    if (
        not isinstance(p0, str) or not p0.strip() or p0 != p0.strip() or "*" in p0 or "?" in p0
        or not isinstance(p1, str) or not p1.strip() or p1 != p1.strip() or "*" in p1 or "?" in p1
        or p0 == p1
    ):
        raise ValueError(f"{context}.closest_pair contains invalid part name(s): {raw_pair!r}")
    if not ((p0 in ga_set and p1 in gb_set) or (p0 in gb_set and p1 in ga_set)):
        raise ValueError(
            f"{context}.closest_pair {raw_pair!r} contradicts declared part groups "
            f"group_a={sorted(ga_set)}, group_b={sorted(gb_set)} (anti-profile-swap fail-closed)."
        )
    return p0, p1


def _strict_opt_bool(val: Any, context: str, *, default: bool = False) -> bool:
    if val is None:
        return default
    if not isinstance(val, bool):
        raise ValueError(f"{context} must be a JSON boolean, got {val!r}")
    return val


def _parse_pair_map_key(raw_key: Any, context: str) -> tuple[str, str]:
    if not isinstance(raw_key, str) or "||" not in raw_key:
        raise ValueError(f"{context}: pair key must be 'partA||partB', got {raw_key!r}")
    parts = raw_key.split("||")
    if len(parts) != 2:
        raise ValueError(f"{context}: pair key must contain exactly two parts separated by '||', got {raw_key!r}")
    p0, p1 = parts[0], parts[1]
    if (
        not p0.strip() or p0 != p0.strip() or "*" in p0 or "?" in p0
        or not p1.strip() or p1 != p1.strip() or "*" in p1 or "?" in p1
        or p0 == p1
    ):
        raise ValueError(f"{context}: invalid pair key {raw_key!r}")
    return p0, p1


def _collect_node_provenance_assumptions(
    node: dict[str, Any],
    context: str,
    *,
    gap_keys: tuple[str, ...] = ("gap_mm", "min_gap_mm", "g_cad_min_um"),
) -> tuple[list[str], str | None]:
    """Extract all agent_assumption entries (provenance + assumed_parameters) and any explicit gap provenance."""
    assumptions: list[str] = []
    explicit_prov: str | None = None
    raw_prov = node.get("provenance")
    if raw_prov is not None:
        if isinstance(raw_prov, str):
            pv = validate_provenance_value(raw_prov, f"{context}.provenance")
            explicit_prov = pv
            if pv == "agent_assumption":
                assumptions.append(f"{context}.provenance")
        else:
            pm = validate_provenance_map(raw_prov, f"{context}.provenance")
            assumptions.extend(find_agent_assumptions(pm, prefix=context))
            for gk in gap_keys:
                if gk in pm:
                    explicit_prov = pm[gk]
                    break
    raw_assumed = node.get("assumed_parameters")
    if raw_assumed is not None:
        if not isinstance(raw_assumed, list) or not all(isinstance(x, str) and x.strip() for x in raw_assumed):
            raise ValueError(f"{context}.assumed_parameters must be a list of non-empty strings")
        assumptions.extend([f"{context}.{x.strip()}" for x in raw_assumed])
    return assumptions, explicit_prov


DEFAULT_CAD_KERNEL_TOL_MM = Decimal("1e-6")
VALID_STATION_SOURCES = frozenset({"station_slice", "full_window_3d"})


def _validate_closest_points_distance(
    raw_pts: Any,
    claimed_gap_dec: Decimal,
    is_collision: bool,
    context: str,
    *,
    require_when_non_collision: bool = True,
) -> Decimal | None:
    """R4-06: Verify closest_points_mm [[x1,y1,z1],[x2,y2,z2]] exact Euclidean distance agrees with gap_mm within 1e-5 mm.

    Returns exact high-precision Decimal Euclidean distance d_pts (for upper-bounding effective min gap), or None on collision.
    """
    if raw_pts is None:
        if require_when_non_collision and not is_collision:
            raise ValueError(f"{context} missing required 'closest_points_mm' coordinate witness for non-colliding gap (R4-06).")
        return None
    if not isinstance(raw_pts, list) or len(raw_pts) != 2:
        raise ValueError(f"{context}.closest_points_mm must be a pair of 3D points [[x1,y1,z1],[x2,y2,z2]], got {raw_pts!r}")
    coords: list[list[Decimal]] = []
    for pi, pt in enumerate(raw_pts):
        if not isinstance(pt, list) or len(pt) != 3:
            raise ValueError(f"{context}.closest_points_mm[{pi}] must be a 3-element coordinate list")
        pt_dec: list[Decimal] = []
        for ci, v in enumerate(pt):
            dv = _to_exact_decimal(v, f"{context}.closest_points_mm[{pi}][{ci}]")
            # Reject extreme exponents that overflow finite geometry coordinates
            if dv != 0 and abs(dv.adjusted()) > 100:
                raise ValueError(f"{context}.closest_points_mm[{pi}][{ci}] coordinate out of finite physical range: {dv}")
            pt_dec.append(dv)
        coords.append(pt_dec)
    with localcontext() as ctx:
        ctx.prec = 50
        dx = coords[0][0] - coords[1][0]
        dy = coords[0][1] - coords[1][1]
        dz = coords[0][2] - coords[1][2]
        d_pts_dec = (dx * dx + dy * dy + dz * dz).sqrt()
    if abs(claimed_gap_dec - d_pts_dec) > Decimal("1e-5"):
        raise ValueError(
            f"{context}: claimed gap_mm={claimed_gap_dec} contradicts closest_points_mm Euclidean distance "
            f"{d_pts_dec:.8f} mm (|delta|={abs(claimed_gap_dec - d_pts_dec):.8f} > 1e-5 mm; anti-inflation R4-06)."
        )
    return d_pts_dec


def _normalize_optional_part_list(raw: Any, label: str) -> set[str]:
    if not isinstance(raw, list):
        raise ValueError(f"{label} must be a list of part name strings")
    out: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            raise ValueError(f"{label}[{i}] must be a non-empty trimmed string, got {item!r}")
        out.add(item)
    return out


def _check_report_cross_section_contacts(
    rep: dict[str, Any],
    pair_gap_map: dict[frozenset[str], Decimal],
    claimed_min_gap: Decimal,
    prof_status: str,
    profile_id: str,
    profile_parts: set[str],
) -> list[Decimal]:
    """R3-04, R4-05, R5-03 & R5-04: Cross-check declared support_checks completeness and zero-slack support/contact bounds.

    Returns exact Decimal distances observed for any matching pair in support_checks/contacts so callers
    bound eff_gap_dec from above BEFORE threshold checks and micrometer floor.
    """
    support_observed_gaps: list[Decimal] = []

    raw_ce = rep.get("checks_evaluated")
    if raw_ce is not None and not isinstance(raw_ce, list):
        raise ValueError("cad_report.checks_evaluated must be a list")
    env = rep.get("triad_envelope") if isinstance(rep.get("triad_envelope"), dict) else {}
    env_ci = env.get("checked_items")
    support_declared = (
        (isinstance(raw_ce, list) and "support_checks" in raw_ce)
        or (isinstance(env_ci, list) and "support_checks" in env_ci)
    )
    sg = rep.get("support_graph")
    sg_has_data = isinstance(sg, dict) and any(
        bool(sg.get(k)) for k in ("ground_parts", "grounded_parts", "ungrounded_parts", "unverified_parts")
    )

    # 1. support_checks[] (part, supported_by, valid_supporters, min_distance_mm, details)
    sup_checks = rep.get("support_checks")
    if support_declared or sg_has_data:
        raw_cnc = rep.get("checks_not_configured")
        if isinstance(raw_cnc, list) and "support_checks" in raw_cnc:
            raise ValueError(
                "cad_report contradicts itself: 'support_checks' appears in both evaluated/checked items and checks_not_configured (R5-03)."
            )
        if not isinstance(sup_checks, list) or not sup_checks:
            raise ValueError(
                "cad_report declares 'support_checks' (or populated support_graph) but omits or empties support_checks[] "
                "(R5-03 fail-closed; cannot grant measured_cad without complete support records)."
            )
        if not isinstance(sg, dict):
            raise ValueError(
                "cad_report declares 'support_checks' without a valid 'support_graph' object (R5-03 fail-closed)."
            )
        ground_set = _normalize_optional_part_list(sg.get("ground_parts"), "cad_report.support_graph.ground_parts")
        if not ground_set:
            raise ValueError("cad_report.support_graph.ground_parts must be non-empty when support_checks is declared (R5-03).")
        grounded_set = _normalize_optional_part_list(sg.get("grounded_parts"), "cad_report.support_graph.grounded_parts")
        ungrounded_set = _normalize_optional_part_list(sg.get("ungrounded_parts"), "cad_report.support_graph.ungrounded_parts")
        unverified_set = _normalize_optional_part_list(sg.get("unverified_parts"), "cad_report.support_graph.unverified_parts")
        has_exempt_field = "exempt_parts" in sg and sg.get("exempt_parts") is not None
        exempt_set = (
            _normalize_optional_part_list(sg.get("exempt_parts"), "cad_report.support_graph.exempt_parts")
            if has_exempt_field else set()
        )

        if rep.get("status") == "PASS" and (ungrounded_set or unverified_set):
            raise ValueError(
                f"cad_report claims status='PASS' while support_graph has ungrounded_parts={sorted(ungrounded_set)} "
                f"or unverified_parts={sorted(unverified_set)} (R5-03 fail-closed)."
            )

        checked_parts_set: set[str] = set()
        adj: dict[str, list[str]] = {}
        for sci, sc in enumerate(sup_checks):
            if not isinstance(sc, dict):
                raise ValueError(f"cad_report.support_checks[{sci}] must be an object")
            part_name = sc.get("part")
            if not isinstance(part_name, str) or not part_name.strip() or part_name != part_name.strip():
                raise ValueError(f"cad_report.support_checks[{sci}].part must be a non-empty trimmed string (R5-03)")
            if part_name in checked_parts_set:
                raise ValueError(f"cad_report.support_checks contains duplicate entry for part {part_name!r} (R5-03)")
            checked_parts_set.add(part_name)
            raw_sup_by = sc.get("supported_by")
            sup_by_set = (
                _normalize_optional_part_list(raw_sup_by, f"support_checks[{sci}].supported_by")
                if raw_sup_by is not None else set()
            )
            raw_valid = sc.get("valid_supporters")
            valid_sups_set = (
                _normalize_optional_part_list(raw_valid, f"support_checks[{sci}].valid_supporters")
                if raw_valid is not None else set()
            )
            if raw_sup_by is not None and not valid_sups_set.issubset(sup_by_set):
                raise ValueError(
                    f"cad_report.support_checks[{sci}] ({part_name!r}) valid_supporters {sorted(valid_sups_set)} "
                    f"exceeds supported_by {sorted(sup_by_set)} (R5-03)."
                )
            for s_name in valid_sups_set:
                adj.setdefault(s_name, []).append(part_name)

        missing_grounded = sorted(grounded_set - ground_set - checked_parts_set)
        if missing_grounded:
            raise ValueError(
                f"cad_report.support_checks is incomplete: grounded non-ground part(s) {missing_grounded} "
                f"missing from support_checks[] (R5-03 fail-closed; re-measure from --step)."
            )

        reachable: set[str] = set(ground_set)
        queue: collections.deque[str] = collections.deque(sorted(ground_set))
        while queue:
            cur = queue.popleft()
            for nxt in adj.get(cur, ()):
                if nxt not in reachable:
                    reachable.add(nxt)
                    queue.append(nxt)
        if reachable != grounded_set:
            raise ValueError(
                f"cad_report.support_graph.grounded_parts ({sorted(grounded_set)}) disagrees with support_checks[] "
                f"reachability from ground_parts ({sorted(reachable)}) (R5-03 fail-closed)."
            )

        accounted_support_parts = ground_set | checked_parts_set | exempt_set
        missing_profile_parts = sorted(p for p in profile_parts if p not in accounted_support_parts or p in unverified_set)
        if missing_profile_parts:
            raise ValueError(
                f"Clearance profile {profile_id!r} references part(s) {missing_profile_parts} omitted from "
                f"support_checks/ground_parts coverage (R5-03 fail-closed; re-measure from --step)."
            )
        if has_exempt_field and isinstance(rep.get("parts_loaded"), list):
            loaded_set = {p for p in rep["parts_loaded"] if isinstance(p, str)}
            unaccounted = sorted(loaded_set - accounted_support_parts - unverified_set)
            if unaccounted:
                raise ValueError(
                    f"cad_report.support_checks omits loaded part(s) {unaccounted} not in ground/checked/exempt/unverified "
                    f"(R5-03 fail-closed)."
                )

    if sup_checks is not None:
        if not isinstance(sup_checks, list):
            raise ValueError("cad_report.support_checks must be a list")
        for sci, sc in enumerate(sup_checks):
            if not isinstance(sc, dict):
                raise ValueError(f"cad_report.support_checks[{sci}] must be an object")
            part_name = sc.get("part")
            if not isinstance(part_name, str) or not part_name.strip():
                continue
            p_clean = part_name.strip()

            raw_sup_by = sc.get("supported_by")
            sup_by_list: list[str] = (
                [x.strip() for x in raw_sup_by if isinstance(x, str) and x.strip()]
                if isinstance(raw_sup_by, list) else []
            )
            raw_valid = sc.get("valid_supporters")
            valid_sups: set[str] = (
                {x.strip() for x in raw_valid if isinstance(x, str) and x.strip()}
                if isinstance(raw_valid, list) else set()
            )
            raw_details = sc.get("details")
            details_map: dict[str, dict[str, Any]] = {}
            if raw_details is not None:
                if not isinstance(raw_details, dict):
                    raise ValueError(f"support_checks[{sci}].details must be an object")
                for dk, dv in raw_details.items():
                    if isinstance(dk, str) and dk.strip() and isinstance(dv, dict):
                        details_map[dk.strip()] = dv

            raw_sc_min = sc.get("min_distance_mm")
            sc_min_dec: Decimal | None = (
                _to_exact_decimal(raw_sc_min, f"support_checks[{sci}].min_distance_mm")
                if raw_sc_min is not None else None
            )
            if sc_min_dec is not None and sc_min_dec < 0:
                raise ValueError(f"support_checks[{sci}].min_distance_mm must be >= 0")

            all_sups = set(sup_by_list) | valid_sups | set(details_map.keys())
            relevant_sups = [s for s in sorted(all_sups) if frozenset((p_clean, s)) in pair_gap_map]
            if not relevant_sups:
                continue

            # R4-05: verify internal consistency between summary sc.min_distance_mm and details[].min_distance_mm!
            if sc_min_dec is not None and details_map:
                det_dists: list[Decimal] = []
                all_sup_by_in_details = bool(sup_by_list) and all(s in details_map for s in sup_by_list)
                for s_name, det in details_map.items():
                    if det.get("min_distance_mm") is not None:
                        det_dists.append(
                            _to_exact_decimal(det["min_distance_mm"], f"support_checks[{sci}].details[{s_name}].min_distance_mm")
                        )
                if det_dists:
                    min_det = min(det_dists)
                    # If details covers all supporters (or no supported_by list), summary min_distance_mm MUST match min(details)!
                    if (all_sup_by_in_details or not sup_by_list) and abs(min_det - sc_min_dec) > Decimal("1e-5"):
                        raise ValueError(
                            f"support_checks[{sci}] ({p_clean!r}) internally inconsistent: summary min_distance_mm={sc_min_dec} "
                            f"contradicts details min={min_det} (R4-05 fail-closed)."
                        )
                    # Even with partial details, summary min_distance_mm can NEVER exceed an observed detail distance
                    if sc_min_dec > min_det + Decimal("1e-5"):
                        raise ValueError(
                            f"support_checks[{sci}] ({p_clean!r}) internally inconsistent: summary min_distance_mm={sc_min_dec} "
                            f"> details min={min_det} (R4-05 fail-closed)."
                        )

            for sup_name in relevant_sups:
                fkey = frozenset((p_clean, sup_name))
                claimed_pair = pair_gap_map[fkey]
                det = details_map.get(sup_name)

                # R4-05 & R5-04: missing/incomplete details for a relevant supporter cannot exclude contact (ZERO 1 um slack!)
                if det is None or det.get("min_distance_mm") is None:
                    if sup_name in valid_sups and (claimed_pair > Decimal("0") or claimed_min_gap > Decimal("0")):
                        raise ValueError(
                            f"Clearance profile {profile_id!r} claims positive gap ({claimed_pair} mm) for valid_supporter "
                            f"pair ({p_clean!r}, {sup_name!r}) without contradicting details in support_checks[{sci}] (R4-05/R5-04)."
                        )
                    if sc_min_dec is None or claimed_pair > sc_min_dec + Decimal("1e-9") or claimed_min_gap > sc_min_dec + Decimal("1e-9"):
                        raise ValueError(
                            f"Clearance profile {profile_id!r} claims gap ({claimed_pair} mm / min {claimed_min_gap} mm) "
                            f"for pair ({p_clean!r}, {sup_name!r}) while support_checks[{sci}] omits details[{sup_name!r}] "
                            f"(summary min_distance_mm={sc_min_dec}); contact cannot be ruled out (R4-05/R5-04; re-measure from --step)."
                        )
                    support_observed_gaps.append(sc_min_dec)
                    continue

                raw_md = det.get("min_distance_mm")
                sup_d = _to_exact_decimal(raw_md, f"support_checks[{sci}].details[{sup_name}].min_distance_mm")
                if sup_d < 0:
                    raise ValueError(f"support_checks[{sci}].details[{sup_name}].min_distance_mm must be >= 0")
                # R5-04: ZERO 0.001 mm slack! Reject ANY inflation above support min_distance_mm!
                if claimed_pair > sup_d + Decimal("1e-9") or claimed_min_gap > sup_d + Decimal("1e-9"):
                    raise ValueError(
                        f"Clearance profile {profile_id!r} claims gap ({claimed_pair} mm / min {claimed_min_gap} mm) "
                        f"for pair ({p_clean!r}, {sup_name!r}) contradicting same-report support_checks "
                        f"min_distance_mm={sup_d} mm (R3-04/R4-05/R5-04 zero-slack conflict; re-measure from --step)."
                    )
                raw_ov = det.get("preexisting_overlap_mm3")
                if raw_ov is not None:
                    ov_d = _to_exact_decimal(raw_ov, f"support_checks[{sci}].details[{sup_name}].preexisting_overlap_mm3")
                    if ov_d > 0 and (claimed_pair > Decimal("0") or claimed_min_gap > Decimal("0")):
                        raise ValueError(
                            f"Clearance profile {profile_id!r} claims positive gap for pair ({p_clean!r}, {sup_name!r}) "
                            f"contradicting same-report support_checks preexisting_overlap_mm3={ov_d} (R3-04/R5-04)."
                        )
                if det.get("within_contact_tol") is True and (sup_d < claimed_pair or sup_d < claimed_min_gap):
                    raise ValueError(
                        f"Clearance profile {profile_id!r} claims gap ({claimed_pair} mm / min {claimed_min_gap} mm) "
                        f"> support min_distance_mm={sup_d} mm with within_contact_tol=true on pair "
                        f"({p_clean!r}, {sup_name!r}) in same-report support_checks (R4-05/R5-04)."
                    )
                support_observed_gaps.append(sup_d)

    # 2. static_collisions.{collisions, allowed_interferences}
    stat_coll = rep.get("static_collisions")
    if isinstance(stat_coll, dict):
        for bucket in ("collisions", "allowed_interferences"):
            rows = stat_coll.get(bucket)
            if not isinstance(rows, list):
                continue
            for item in rows:
                if not isinstance(item, dict):
                    continue
                pts = item.get("parts")
                if isinstance(pts, list) and len(pts) == 2 and all(isinstance(x, str) for x in pts):
                    fkey = frozenset((pts[0].strip(), pts[1].strip()))
                elif isinstance(item.get("part_a"), str) and isinstance(item.get("part_b"), str):
                    fkey = frozenset((item["part_a"].strip(), item["part_b"].strip()))
                else:
                    continue
                if fkey in pair_gap_map and (pair_gap_map[fkey] > 0 or claimed_min_gap > 0 or prof_status == "PASS"):
                    raise ValueError(
                        f"Clearance profile {profile_id!r} contradicts same-report static_collisions.{bucket} "
                        f"for pair {sorted(fkey)} (R3-04)."
                    )

    # 3. Optional top-level contacts / collisions lists
    for top_key in ("contacts", "collisions"):
        rows = rep.get(top_key)
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, dict):
                continue
            pts = item.get("parts")
            if isinstance(pts, list) and len(pts) == 2 and all(isinstance(x, str) for x in pts):
                fkey = frozenset((pts[0].strip(), pts[1].strip()))
            elif isinstance(item.get("part_a"), str) and isinstance(item.get("part_b"), str):
                fkey = frozenset((item["part_a"].strip(), item["part_b"].strip()))
            else:
                continue
            if fkey not in pair_gap_map:
                continue
            raw_d = item.get("min_distance_mm", item.get("gap_mm", 0))
            item_d = _to_exact_decimal(raw_d, f"{top_key}.min_distance_mm")
            if item_d < 0:
                raise ValueError(f"{top_key}.min_distance_mm must be >= 0")
            if pair_gap_map[fkey] > item_d + Decimal("1e-9") or claimed_min_gap > item_d + Decimal("1e-9"):
                raise ValueError(
                    f"Clearance profile {profile_id!r} contradicts same-report {top_key} distance {item_d} mm "
                    f"for pair {sorted(fkey)} (R3-04/R5-04)."
                )
            support_observed_gaps.append(item_d)

    return support_observed_gaps


def _extract_gap_from_cad_report(
    report_path: Path,
    profile_id: str,
    caller_ktol_mm: Any = 0,
) -> tuple[int, float, float, str, bool, str, list[str], str, str | None, list[str], list[str]]:
    """Extract verified g_cad_min_um & part-pair binding from a cad_dfa_audit.py JSON report."""
    if not report_path.is_file():
        raise FileNotFoundError(f"CAD report file does not exist: {report_path}")
    rep = _loads_exact(report_path.read_text(encoding="utf-8"))
    cad_sha, up_status, up_lims = validate_upstream_cad_artifact(
        rep,
        required_checked_item="clearance_profiles",
        allowed_modes=None,
        allowed_statuses={"PASS"},
        label="cad_report",
    )
    up_rev = _extract_upstream_cad_revision(rep)

    profiles = rep.get("clearance_profiles")
    if not isinstance(profiles, list):
        raise ValueError("CAD report does not contain a 'clearance_profiles' list")
    matches = [p for p in profiles if isinstance(p, dict) and p.get("id") == profile_id]
    if not matches:
        raise ValueError(f"profile_id {profile_id!r} not found in CAD report clearance_profiles")
    if len(matches) > 1:
        raise ValueError(f"Ambiguous duplicate profile_id {profile_id!r} ({len(matches)} entries) in CAD report clearance_profiles")
    prof = matches[0]
    raw_ga = prof.get("group_a_parts") if prof.get("group_a_parts") is not None else prof.get("group_a")
    raw_gb = prof.get("group_b_parts") if prof.get("group_b_parts") is not None else prof.get("group_b")
    if raw_ga is None or raw_gb is None:
        raise ValueError(
            f"Clearance profile {profile_id!r} in CAD report is missing concrete part-pair lists "
            "('group_a_parts'/'group_b_parts' or 'group_a'/'group_b'); fail-closed per Triad 1.1 §1.1."
        )
    resolved_ga = _normalize_concrete_part_group(raw_ga, f"clearance_profiles[{profile_id}].group_a")
    resolved_gb = _normalize_concrete_part_group(raw_gb, f"clearance_profiles[{profile_id}].group_b")
    _validate_disjoint_part_groups(resolved_ga, resolved_gb, f"clearance_profiles[{profile_id}]")

    # M1: verify declared group_a/group_b actually exist in parts_loaded (when present)
    if rep.get("parts_loaded") is not None:
        loaded_parts = _normalize_concrete_part_group(rep["parts_loaded"], "cad_report.parts_loaded")
        loaded_set = set(loaded_parts)
        missing_loaded = sorted(p for p in (resolved_ga + resolved_gb) if p not in loaded_set)
        if missing_loaded:
            raise ValueError(
                f"Clearance profile {profile_id!r} references part(s) {missing_loaded} "
                f"absent from cad_report.parts_loaded ({loaded_parts})."
            )

    raw_gap = prof.get("min_gap_mm")
    if raw_gap is None:
        raise ValueError(f"Clearance profile {profile_id!r} has null min_gap_mm")
    gap_dec = _to_exact_decimal(raw_gap, "min_gap_mm")
    if gap_dec < 0:
        raise ValueError(f"Clearance profile {profile_id!r} has negative min_gap_mm={gap_dec}")

    # R3-05: require finite non-negative min_required_gap_mm to re-verify upstream PASS admissibility!
    raw_req_gap = prof.get("min_required_gap_mm")
    if raw_req_gap is None:
        raise ValueError(
            f"Clearance profile {profile_id!r} missing required numeric 'min_required_gap_mm' threshold (R3-05)."
        )
    req_gap_dec = _to_exact_decimal(raw_req_gap, f"clearance_profiles[{profile_id}].min_required_gap_mm")
    if req_gap_dec < 0:
        raise ValueError(f"Clearance profile {profile_id!r} min_required_gap_mm must be >= 0")

    # R4-07: require explicit finite non-negative kernel_tol_mm on producer profile (never silently default to 0!)
    raw_rep_ktol = prof.get("kernel_tol_mm")
    if raw_rep_ktol is None:
        raise ValueError(
            f"Clearance profile {profile_id!r} missing required numeric 'kernel_tol_mm' (R4-07; cannot assume zero uncertainty)."
        )
    rep_ktol_dec = _to_exact_decimal(raw_rep_ktol, "cad_report.kernel_tol_mm")
    if rep_ktol_dec < 0:
        raise ValueError(f"Clearance profile {profile_id!r} kernel_tol_mm must be >= 0")
    cal_ktol_dec = _to_exact_decimal(caller_ktol_mm, "kernel_tol_mm")
    eff_ktol_dec = max(rep_ktol_dec, cal_ktol_dec, DEFAULT_CAD_KERNEL_TOL_MM)

    prof_status = prof.get("status")
    if not isinstance(prof_status, str) or prof_status not in VALID_UPSTREAM_CAD_STATUSES:
        raise ValueError(f"Clearance profile {profile_id!r} has invalid status {prof_status!r}")
    if prof_status != "PASS":
        up_lims.append(f"Selected clearance profile '{profile_id}' has status={prof_status!r}.")
        if SEVERITY_ORDER[prof_status] > SEVERITY_ORDER[up_status]:
            up_status = prof_status

    ga_set, gb_set = set(resolved_ga), set(resolved_gb)

    # Q3: require complete pair_min_gaps_mm coverage across EVERY pair in group_a x group_b!
    raw_pair_gaps = prof.get("pair_min_gaps_mm")
    if not isinstance(raw_pair_gaps, dict) or not raw_pair_gaps:
        raise ValueError(
            f"Clearance profile {profile_id!r} missing required 'pair_min_gaps_mm' complete pair-coverage witness "
            "(Triad 1.1 §7 Q3); regenerate CAD report or measure directly from --step."
        )
    pair_gap_map: dict[frozenset[str], Decimal] = {}
    for pk, pv in raw_pair_gaps.items():
        p0, p1 = _parse_pair_map_key(pk, f"clearance_profiles[{profile_id}].pair_min_gaps_mm")
        if not ((p0 in ga_set and p1 in gb_set) or (p0 in gb_set and p1 in ga_set)):
            raise ValueError(
                f"clearance_profiles[{profile_id}].pair_min_gaps_mm contains out-of-group pair {pk!r} "
                f"outside group_a={resolved_ga} x group_b={resolved_gb} (anti-profile-swap fail-closed)."
            )
        fkey = frozenset((p0, p1))
        if fkey in pair_gap_map:
            raise ValueError(f"clearance_profiles[{profile_id}].pair_min_gaps_mm has duplicate symmetric pair {pk!r}")
        p_dec = _to_exact_decimal(pv, f"clearance_profiles[{profile_id}].pair_min_gaps_mm[{pk}]")
        if p_dec < 0:
            raise ValueError(f"clearance_profiles[{profile_id}].pair_min_gaps_mm[{pk}] must be >= 0")
        pair_gap_map[fkey] = p_dec

    missing_pairs = [
        (a, b) for a in resolved_ga for b in resolved_gb if frozenset((a, b)) not in pair_gap_map
    ]
    if missing_pairs:
        raise ValueError(
            f"Clearance profile {profile_id!r} pair_min_gaps_mm does not cover all group_a x group_b pairs: "
            f"missing {missing_pairs} (anti-group-expansion fail-closed, Triad 1.1 §7 Q3)."
        )

    pair_coll_map: dict[frozenset[str], bool] = {}
    raw_pair_colls = prof.get("pair_collisions")
    if raw_pair_colls is not None:
        if not isinstance(raw_pair_colls, dict):
            raise ValueError(f"clearance_profiles[{profile_id}].pair_collisions must be an object")
        for pk, pv in raw_pair_colls.items():
            p0, p1 = _parse_pair_map_key(pk, f"clearance_profiles[{profile_id}].pair_collisions")
            fkey = frozenset((p0, p1))
            if fkey not in pair_gap_map:
                raise ValueError(f"clearance_profiles[{profile_id}].pair_collisions contains unknown pair {pk!r}")
            pc = _strict_opt_bool(pv, f"clearance_profiles[{profile_id}].pair_collisions[{pk}]")
            if pc and pair_gap_map[fkey] > 0:
                raise ValueError(
                    f"clearance_profiles[{profile_id}]: pair_collisions[{pk}]=true contradicts positive pair_min_gaps_mm={pair_gap_map[fkey]}"
                )
            pair_coll_map[fkey] = pc

    # Q4: require non-empty stations[], consistent station_count/stations_evaluated, valid worst_station,
    #     full collision consistency, and anti-inflation min_gap_mm <= min(stations, worst_station, pair_min_gaps_mm)!
    stations = prof.get("stations")
    if not isinstance(stations, list) or not stations:
        raise ValueError(
            f"Clearance profile {profile_id!r} requires a non-empty 'stations' witness list (Triad 1.1 §7 Q4)."
        )
    if prof.get("station_count") is not None:
        sc = prof["station_count"]
        if isinstance(sc, bool) or not isinstance(sc, int) or sc != len(stations):
            raise ValueError(
                f"Clearance profile {profile_id!r} station_count={sc!r} != len(stations)={len(stations)}."
            )
    if prof.get("stations_evaluated") is not None:
        se = prof["stations_evaluated"]
        if isinstance(se, bool) or not isinstance(se, int) or se != len(stations):
            raise ValueError(
                f"Clearance profile {profile_id!r} stations_evaluated={se!r} != len(stations)={len(stations)}."
            )

    worst = prof.get("worst_station")
    if not isinstance(worst, dict) or not worst:
        raise ValueError(f"Clearance profile {profile_id!r} missing required 'worst_station' witness object.")
    _validate_closest_pair_membership(
        worst.get("closest_pair"), ga_set, gb_set,
        f"clearance_profiles[{profile_id}].worst_station",
    )
    if worst.get("gap_mm") is None:
        raise ValueError(f"Clearance profile {profile_id!r}.worst_station missing numeric 'gap_mm'.")
    worst_gap_dec = _to_exact_decimal(worst["gap_mm"], f"clearance_profiles[{profile_id}].worst_station.gap_mm")
    if worst_gap_dec < 0:
        raise ValueError(f"Clearance profile {profile_id!r}.worst_station.gap_mm must be >= 0")
    if "collision" in worst and worst["collision"] is None:
        raise ValueError(f"clearance_profiles[{profile_id}].worst_station.collision must be a boolean, not null")
    worst_coll = _strict_opt_bool(worst.get("collision"), f"clearance_profiles[{profile_id}].worst_station.collision", default=False)
    if worst_coll and worst_gap_dec > 0:
        raise ValueError(
            f"Clearance profile {profile_id!r}.worst_station has collision=true with positive gap_mm={worst_gap_dec}."
        )
    # R4-06: require valid station source AND mandatory closest_points_mm on worst_station (cannot strip keys to bypass!)
    if worst.get("source") not in VALID_STATION_SOURCES:
        raise ValueError(
            f"clearance_profiles[{profile_id}].worst_station.source={worst.get('source')!r} invalid; "
            f"expected one of {sorted(VALID_STATION_SOURCES)} (R4-06)."
        )
    worst_pts_dec = _validate_closest_points_distance(
        worst.get("closest_points_mm"), worst_gap_dec, worst_coll,
        f"clearance_profiles[{profile_id}].worst_station",
        require_when_non_collision=True,
    )

    observed_gaps: list[Decimal] = [worst_gap_dec, *pair_gap_map.values()]
    witnessed_pairs: set[frozenset[str]] = set()
    if worst_pts_dec is not None:
        observed_gaps.append(worst_pts_dec)
        witnessed_pairs.add(frozenset((worst["closest_pair"][0], worst["closest_pair"][1])))
    elif worst_coll:
        witnessed_pairs.add(frozenset((worst["closest_pair"][0], worst["closest_pair"][1])))

    # R5-03: validate optional pair_closest_points_mm witness map (emitted per evaluated pair by cad_dfa_audit.py)
    raw_pair_pts = prof.get("pair_closest_points_mm")
    if raw_pair_pts is not None:
        if not isinstance(raw_pair_pts, dict):
            raise ValueError(f"clearance_profiles[{profile_id}].pair_closest_points_mm must be an object")
        for pk, pts_val in raw_pair_pts.items():
            p0, p1 = _parse_pair_map_key(pk, f"clearance_profiles[{profile_id}].pair_closest_points_mm")
            fkey = frozenset((p0, p1))
            if fkey not in pair_gap_map:
                raise ValueError(f"clearance_profiles[{profile_id}].pair_closest_points_mm contains unknown pair {pk!r}")
            is_pair_coll = pair_coll_map.get(fkey, False)
            p_pts_dec = _validate_closest_points_distance(
                pts_val,
                pair_gap_map[fkey],
                is_pair_coll,
                f"clearance_profiles[{profile_id}].pair_closest_points_mm[{pk}]",
                require_when_non_collision=True,
            )
            if p_pts_dec is not None:
                observed_gaps.append(p_pts_dec)
            witnessed_pairs.add(fkey)

    any_collision = worst_coll or any(pair_coll_map.values())

    # Q5: scan provenance & assumed_parameters across report, profile, worst_station, AND EVERY station in stations[]!
    assumptions_found: list[str] = []
    top_assump, _ = _collect_node_provenance_assumptions(rep, "cad_report")
    assumptions_found.extend(top_assump)
    prof_assump, explicit_gap_prov = _collect_node_provenance_assumptions(prof, f"clearance_profiles[{profile_id}]")
    assumptions_found.extend(prof_assump)
    worst_assump, worst_prov = _collect_node_provenance_assumptions(worst, f"clearance_profiles[{profile_id}].worst_station")
    assumptions_found.extend(worst_assump)
    if explicit_gap_prov is None and worst_prov is not None:
        explicit_gap_prov = worst_prov

    non_measured_station_provs: list[str] = []
    worst_z = worst.get("z_range_mm")
    for si, st_rec in enumerate(stations):
        if not isinstance(st_rec, dict):
            raise ValueError(f"clearance_profiles[{profile_id}].stations[{si}] must be an object")
        _validate_closest_pair_membership(
            st_rec.get("closest_pair"), ga_set, gb_set,
            f"clearance_profiles[{profile_id}].stations[{si}]",
        )
        if st_rec.get("gap_mm") is None:
            raise ValueError(f"clearance_profiles[{profile_id}].stations[{si}] missing numeric 'gap_mm'")
        st_gap_dec = _to_exact_decimal(st_rec["gap_mm"], f"clearance_profiles[{profile_id}].stations[{si}].gap_mm")
        if st_gap_dec < 0:
            raise ValueError(f"clearance_profiles[{profile_id}].stations[{si}].gap_mm must be >= 0")
        if "collision" in st_rec and st_rec["collision"] is None:
            raise ValueError(f"clearance_profiles[{profile_id}].stations[{si}].collision must be a boolean, not null")
        st_coll = _strict_opt_bool(st_rec.get("collision"), f"clearance_profiles[{profile_id}].stations[{si}].collision", default=False)
        if st_coll and st_gap_dec > 0:
            raise ValueError(
                f"clearance_profiles[{profile_id}].stations[{si}] has collision=true with positive gap_mm={st_gap_dec}."
            )
        # R4-06: require valid station source AND mandatory closest_points_mm on EVERY station!
        if st_rec.get("source") not in VALID_STATION_SOURCES:
            raise ValueError(
                f"clearance_profiles[{profile_id}].stations[{si}].source={st_rec.get('source')!r} invalid; "
                f"expected one of {sorted(VALID_STATION_SOURCES)} (R4-06)."
            )
        st_pts_dec = _validate_closest_points_distance(
            st_rec.get("closest_points_mm"), st_gap_dec, st_coll,
            f"clearance_profiles[{profile_id}].stations[{si}]",
            require_when_non_collision=True,
        )
        if st_coll:
            any_collision = True
        observed_gaps.append(st_gap_dec)
        if st_pts_dec is not None:
            observed_gaps.append(st_pts_dec)
            witnessed_pairs.add(frozenset((st_rec["closest_pair"][0], st_rec["closest_pair"][1])))
        elif st_coll:
            witnessed_pairs.add(frozenset((st_rec["closest_pair"][0], st_rec["closest_pair"][1])))

        st_assump, st_prov = _collect_node_provenance_assumptions(
            st_rec, f"clearance_profiles[{profile_id}].stations[{si}]"
        )
        assumptions_found.extend(st_assump)
        if st_prov is not None and st_prov != "measured_cad":
            non_measured_station_provs.append(st_prov)
            # If this station corresponds to worst_station, forbid upgrading trust from station -> measured_cad!
            if worst_z is not None and st_rec.get("z_range_mm") == worst_z and worst_prov == "measured_cad":
                raise ValueError(
                    f"clearance_profiles[{profile_id}]: worst_station claims provenance='measured_cad' "
                    f"contradicting matching stations[{si}] provenance={st_prov!r}."
                )

    true_min_dec = min(observed_gaps)
    if (true_min_dec == 0 and gap_dec > 0) or (gap_dec > true_min_dec + Decimal("1e-9")):
        raise ValueError(
            f"Clearance profile {profile_id!r} claims min_gap_mm={gap_dec} > verified witness minimum "
            f"{true_min_dec} (anti-inflation fail-closed, Triad 1.1 §7 Q4)."
        )
    if any_collision and (gap_dec > 0 or prof_status == "PASS"):
        raise ValueError(
            f"Clearance profile {profile_id!r} has station/pair collision=true contradicting "
            f"min_gap_mm={gap_dec} / status={prof_status!r} (Triad 1.1 §7 Q4)."
        )

    eff_gap_dec = min(gap_dec, true_min_dec)

    # R3-04, R4-05, R5-03 & R5-04: verify support_checks completeness & zero-slack cross-section distance bounds!
    support_observed_gaps = _check_report_cross_section_contacts(
        rep, pair_gap_map, eff_gap_dec, prof_status, profile_id, ga_set | gb_set
    )
    if support_observed_gaps:
        observed_gaps.extend(support_observed_gaps)
        eff_gap_dec = min(gap_dec, min(observed_gaps))

    # R5-03: forbid granting measured_cad to any pair backed only by a bare summary number without a 3D witness!
    unwitnessed_pairs = [
        sorted(fkey) for fkey in pair_gap_map
        if not pair_coll_map.get(fkey, False) and fkey not in witnessed_pairs
    ]
    if unwitnessed_pairs:
        raise ValueError(
            f"Clearance profile {profile_id!r} pair(s) {unwitnessed_pairs} in pair_min_gaps_mm lack a 3D "
            f"closest_points_mm witness (bare summary number rejected per R5-03; regenerate report or measure from --step)."
        )

    # R3-05 & R4-07: re-verify upstream PASS/WARN admissibility with the SAME effective tolerance eff_ktol_dec used by floor!
    if eff_gap_dec < req_gap_dec - Decimal("1e-12"):
        if prof_status in ("PASS", "WARN") or up_status == "PASS":
            raise ValueError(
                f"Clearance profile {profile_id!r} claims status={prof_status!r} but confirmed min_gap_mm={eff_gap_dec} "
                f"< min_required_gap_mm={req_gap_dec} (upstream threshold mismatch R3-05)."
            )
    elif eff_ktol_dec > 0 and req_gap_dec > 0 and eff_gap_dec < req_gap_dec + eff_ktol_dec:
        if prof_status == "PASS" or up_status == "PASS":
            raise ValueError(
                f"Clearance profile {profile_id!r} claims status={prof_status!r} inside kernel uncertainty band "
                f"min_gap_mm={eff_gap_dec} < min_required_gap_mm + eff_kernel_tol_mm ({req_gap_dec + eff_ktol_dec}) (R3-05/R4-07)."
            )

    if assumptions_found:
        up_lims.extend(assumption_limitations(dedupe_strings(assumptions_found)))
        if SEVERITY_ORDER[up_status] < SEVERITY_ORDER["INCONCLUSIVE"]:
            up_status = "INCONCLUSIVE"
        rep_gap_prov = "agent_assumption"
    elif non_measured_station_provs and (explicit_gap_prov is None or explicit_gap_prov == "measured_cad"):
        rep_gap_prov = non_measured_station_provs[0]
    elif explicit_gap_prov is not None:
        rep_gap_prov = explicit_gap_prov
    else:
        rep_gap_prov = "measured_cad"

    collided = any_collision
    g_um = 0 if collided else _conservative_mm_to_floor_um(eff_gap_dec, eff_ktol_dec)
    return (
        g_um, float(eff_gap_dec), float(eff_ktol_dec), cad_sha, collided,
        up_status, dedupe_strings(up_lims), rep_gap_prov, up_rev, resolved_ga, resolved_gb,
    )


def _extract_gap_from_cad_facts(
    facts_path: Path,
    part_a: str,
    part_b: str,
    caller_ktol_mm: Any = 0,
) -> tuple[int, float, float, str, bool, str, list[str], str, str | None, list[str], list[str]]:
    """Extract verified g_cad_min_um & part-pair binding from a cad_dfa_audit.py --export-cad-facts JSON file."""
    resolved_ga = _normalize_concrete_part_group([part_a], "working_clearance_cad.part_a")
    resolved_gb = _normalize_concrete_part_group([part_b], "working_clearance_cad.part_b")
    _validate_disjoint_part_groups(resolved_ga, resolved_gb, "working_clearance_cad")
    if not facts_path.is_file():
        raise FileNotFoundError(f"CAD facts file does not exist: {facts_path}")
    facts = _loads_exact(facts_path.read_text(encoding="utf-8"))
    cad_sha, up_status, raw_up_lims = validate_upstream_cad_artifact(
        facts,
        required_checked_item="pairwise_min_clearances",
        allowed_modes={"export_cad_facts"},
        allowed_statuses={"DIAGNOSTIC", "PASS"},
        label="cad_facts",
    )
    up_rev = _extract_upstream_cad_revision(facts)
    # Filter only the routine extraction-only disclosure when status is valid DIAGNOSTIC; preserve all real blockers
    up_lims = [
        lim for lim in raw_up_lims
        if not (up_status == "DIAGNOSTIC" and lim.startswith("Geometry extraction only"))
    ]
    eff_up_status = "PASS" if up_status == "DIAGNOSTIC" else up_status

    pairs = facts.get("pairwise_min_clearances")
    if not isinstance(pairs, list):
        raise ValueError("CAD facts JSON does not contain 'pairwise_min_clearances'")
    if isinstance(facts.get("parts"), dict):
        known_parts = set(facts["parts"].keys())
        missing_fp = sorted(p for p in (resolved_ga[0], resolved_gb[0]) if p not in known_parts)
        if missing_fp:
            raise ValueError(f"CAD facts missing declared part(s) {missing_fp} in 'parts'")
    target = {resolved_ga[0], resolved_gb[0]}
    pair_matches: list[dict[str, Any]] = []
    for idx, rec in enumerate(pairs):
        if not isinstance(rec, dict):
            raise ValueError(f"cad_facts.pairwise_min_clearances[{idx}] must be an object")
        raw_parts = rec.get("parts")
        # M2: strictly require a 2-element list of distinct valid concrete part names BEFORE set comparison!
        if not isinstance(raw_parts, list) or len(raw_parts) != 2:
            raise ValueError(
                f"cad_facts.pairwise_min_clearances[{idx}].parts must be a 2-element list of distinct part names, "
                f"got {raw_parts!r}"
            )
        p0, p1 = raw_parts[0], raw_parts[1]
        if (
            not isinstance(p0, str) or not p0.strip() or p0 != p0.strip() or "*" in p0 or "?" in p0
            or not isinstance(p1, str) or not p1.strip() or p1 != p1.strip() or "*" in p1 or "?" in p1
            or p0 == p1
        ):
            raise ValueError(
                f"cad_facts.pairwise_min_clearances[{idx}].parts contains invalid or duplicate part names: {raw_parts!r}"
            )
        if {p0, p1} == target:
            pair_matches.append(rec)
    if not pair_matches:
        raise ValueError(f"Part pair ({part_a!r}, {part_b!r}) not found in pairwise_min_clearances")
    if len(pair_matches) > 1:
        raise ValueError(f"Ambiguous duplicate part pair ({part_a!r}, {part_b!r}) in pairwise_min_clearances")
    rec = pair_matches[0]
    gap_dec = _to_exact_decimal(rec["min_distance_mm"], "min_distance_mm")
    cal_ktol_dec = _to_exact_decimal(caller_ktol_mm, "kernel_tol_mm")
    collided = bool(rec.get("collision", False))
    rec_prov = validate_provenance_value(rec.get("provenance"), "cad_facts.pairwise_min_clearances.provenance")
    # M2: if top-level facts provenance or assumed_parameters contains agent_assumption, never emit measured_cad!
    facts_has_assumption = False
    if facts.get("provenance") is not None:
        facts_has_assumption = bool(find_agent_assumptions(validate_provenance_map(facts["provenance"], "cad_facts.provenance")))
    if isinstance(facts.get("assumed_parameters"), list) and any(str(x).strip() for x in facts["assumed_parameters"]):
        facts_has_assumption = True
    if facts_has_assumption:
        rec_prov = "agent_assumption"
    g_from_mm = 0 if collided else _conservative_mm_to_floor_um(gap_dec, cal_ktol_dec)
    if not collided and "min_distance_um" in rec and rec["min_distance_um"] is not None:
        rec_um = _to_nonneg_int(rec["min_distance_um"], "min_distance_um")
        # Exact rational floor ONCE from unrounded mm; never exceed certified rec_um (prevents double-quantization!)
        g_um = min(g_from_mm, rec_um)
    else:
        g_um = g_from_mm
    return (
        g_um, float(gap_dec), float(cal_ktol_dec), cad_sha, collided,
        eff_up_status, dedupe_strings(up_lims), rec_prov, up_rev, resolved_ga, resolved_gb,
    )


def build_working_clearance_cad(
    spec: dict[str, Any],
    *,
    base_dir: Path | None = None,
    backend_name: str = "auto",
    input_sha256: str | None = None,
) -> dict[str, Any]:
    """Build and verify a Triad 1.0 working_clearance_cad.v1 witness JSON."""
    if not isinstance(spec, dict):
        raise ValueError("working_clearance_cad specification must be a JSON object")
    allowed = {
        "clearance_id",
        "revision",
        "mode",
        "cad_sha256",
        "step_path",
        "group_a",
        "group_b",
        "cad_report_path",
        "profile_id",
        "cad_facts_path",
        "part_a",
        "part_b",
        "g_cad_min_um",
        "dg_mfg_um",
        "dg_asm_um",
        "g_req_um",
        "kernel_tol_mm",
        "provenance",
    }
    _validate_allowed_keys(spec, allowed, "working_clearance_cad")

    cid = spec.get("clearance_id")
    if not isinstance(cid, str) or not cid.strip():
        raise ValueError("working_clearance_cad requires non-empty 'clearance_id'")
    cid = cid.strip()

    dg_mfg_um = _to_nonneg_int(spec.get("dg_mfg_um"), "dg_mfg_um")
    dg_asm_um = _to_nonneg_int(spec.get("dg_asm_um"), "dg_asm_um")
    g_req_um = _to_nonneg_int(spec["g_req_um"], "g_req_um") if spec.get("g_req_um") is not None else None
    ktol_raw = spec.get("kernel_tol_mm", Decimal("1e-6"))
    ktol_dec = _to_exact_decimal(ktol_raw, "kernel_tol_mm")
    if ktol_dec < 0:
        raise ValueError("kernel_tol_mm must be >= 0")
    _to_exact_json_number(ktol_dec, "kernel_tol_mm")

    revision = spec.get("revision")
    if revision is not None and (not isinstance(revision, str) or not revision.strip()):
        raise ValueError("revision must be a non-empty string or null")
    caller_rev: str | None = revision.strip() if isinstance(revision, str) else None
    effective_rev: str | None = caller_rev
    mode = spec.get("mode")
    if mode is not None and (not isinstance(mode, str) or not mode.strip()):
        raise ValueError("mode must be a non-empty string or null")

    prov = validate_provenance_map(spec.get("provenance"), "working_clearance_cad.provenance")
    extra_prov = set(prov.keys()) - {"g_cad_min_um", "dg_mfg_um", "dg_asm_um"}
    if extra_prov:
        raise ValueError(f"working_clearance_cad.provenance: unexpected key(s) {sorted(extra_prov)}")

    resolved_base = Path(base_dir).resolve() if base_dir is not None else Path.cwd()
    sources = sum(
        1
        for flag in (
            spec.get("step_path") is not None,
            spec.get("cad_report_path") is not None,
            spec.get("cad_facts_path") is not None,
            spec.get("g_cad_min_um") is not None,
        )
        if flag
    )
    if sources != 1:
        raise ValueError(
            "Provide exactly one CAD clearance source: 'step_path' (+group_a/group_b), "
            "'cad_report_path' (+profile_id), 'cad_facts_path' (+part_a/part_b), or explicit 'g_cad_min_um'."
        )

    explicit_sha = normalize_sha256(spec.get("cad_sha256"), "cad_sha256")
    measured_mm: float | None = None
    eff_ktol_used: float | None = None
    collided = False
    measurement_source = "explicit"
    cad_sha = explicit_sha
    upstream_status = "PASS"
    upstream_lims: list[str] = []
    resolved_ga: list[str] = []
    resolved_gb: list[str] = []

    if spec.get("step_path") is not None:
        ga = spec.get("group_a")
        gb = spec.get("group_b")
        if not isinstance(ga, list) or not ga or not isinstance(gb, list) or not gb:
            raise ValueError("step_path requires non-empty 'group_a' and 'group_b' part name/glob lists")
        sp = Path(str(spec["step_path"]))
        full_sp = sp if sp.is_absolute() else (resolved_base / sp)
        g_cad_min_um, measured_mm, eff_ktol_used, step_sha, collided, resolved_ga, resolved_gb = _measure_gap_from_step(
            full_sp, [str(x) for x in ga], [str(x) for x in gb], backend_name=backend_name, kernel_tol_mm=ktol_raw
        )
        if explicit_sha is not None and explicit_sha != step_sha:
            raise ValueError(f"cad_sha256 mismatch: supplied {explicit_sha} != STEP file {step_sha}")
        cad_sha = step_sha
        prov.setdefault("g_cad_min_um", "measured_cad")
        measurement_source = "step_occt"
    elif spec.get("cad_report_path") is not None:
        pid = spec.get("profile_id")
        if not isinstance(pid, str) or not pid.strip():
            raise ValueError("cad_report_path requires non-empty 'profile_id'")
        rp = Path(str(spec["cad_report_path"]))
        full_rp = rp if rp.is_absolute() else (resolved_base / rp)
        (
            g_cad_min_um, measured_mm, eff_ktol_used, rep_sha, collided,
            upstream_status, upstream_lims, rep_gap_prov, up_rev, resolved_ga, resolved_gb,
        ) = _extract_gap_from_cad_report(full_rp, pid.strip(), caller_ktol_mm=ktol_raw)
        if spec.get("group_a") is not None or spec.get("group_b") is not None:
            cal_ga = _normalize_concrete_part_group(spec.get("group_a"), "working_clearance_cad.group_a")
            cal_gb = _normalize_concrete_part_group(spec.get("group_b"), "working_clearance_cad.group_b")
            _validate_disjoint_part_groups(cal_ga, cal_gb, "working_clearance_cad")
            if not (
                (cal_ga == resolved_ga and cal_gb == resolved_gb)
                or (cal_ga == resolved_gb and cal_gb == resolved_ga)
            ):
                raise ValueError(
                    f"Part-pair mismatch: caller ({cal_ga}, {cal_gb}) != cad_report ({resolved_ga}, {resolved_gb})"
                )
        if explicit_sha is not None and explicit_sha != rep_sha:
            raise ValueError(f"cad_sha256 mismatch: supplied {explicit_sha} != CAD report {rep_sha}")
        # N10: inherit upstream CAD report revision and reject conflicting caller revision fail-closed!
        if up_rev is not None:
            if caller_rev is not None and caller_rev != up_rev:
                raise ValueError(
                    f"Revision mismatch: caller revision={caller_rev!r} != upstream cad_report revision={up_rev!r} "
                    "(silently overwriting upstream CAD revision is prohibited)."
                )
            effective_rev = up_rev
        cad_sha = rep_sha
        # M2: preserve upstream report/profile provenance (NEVER silently upgrade agent_assumption -> measured_cad!)
        if "g_cad_min_um" in prov and prov["g_cad_min_um"] != rep_gap_prov:
            raise ValueError(
                f"Conflicting g_cad_min_um provenance: caller={prov['g_cad_min_um']!r} vs cad_report={rep_gap_prov!r}"
            )
        prov["g_cad_min_um"] = rep_gap_prov
        measurement_source = "cad_dfa_report"
    elif spec.get("cad_facts_path") is not None:
        pa = spec.get("part_a")
        pb = spec.get("part_b")
        if not isinstance(pa, str) or not pa.strip() or not isinstance(pb, str) or not pb.strip():
            raise ValueError("cad_facts_path requires non-empty 'part_a' and 'part_b'")
        fp = Path(str(spec["cad_facts_path"]))
        full_fp = fp if fp.is_absolute() else (resolved_base / fp)
        (
            g_cad_min_um, measured_mm, eff_ktol_used, facts_sha, collided,
            upstream_status, upstream_lims, rec_prov, up_rev, resolved_ga, resolved_gb,
        ) = _extract_gap_from_cad_facts(full_fp, pa, pb, caller_ktol_mm=ktol_raw)
        if spec.get("group_a") is not None or spec.get("group_b") is not None:
            cal_ga = _normalize_concrete_part_group(spec.get("group_a"), "working_clearance_cad.group_a")
            cal_gb = _normalize_concrete_part_group(spec.get("group_b"), "working_clearance_cad.group_b")
            _validate_disjoint_part_groups(cal_ga, cal_gb, "working_clearance_cad")
            if not (
                (cal_ga == resolved_ga and cal_gb == resolved_gb)
                or (cal_ga == resolved_gb and cal_gb == resolved_ga)
            ):
                raise ValueError(
                    f"Part-pair mismatch: caller ({cal_ga}, {cal_gb}) != cad_facts ({resolved_ga}, {resolved_gb})"
                )
        if explicit_sha is not None and explicit_sha != facts_sha:
            raise ValueError(f"cad_sha256 mismatch: supplied {explicit_sha} != CAD facts {facts_sha}")
        # N10: inherit upstream CAD facts revision and reject conflicting caller revision fail-closed!
        if up_rev is not None:
            if caller_rev is not None and caller_rev != up_rev:
                raise ValueError(
                    f"Revision mismatch: caller revision={caller_rev!r} != upstream cad_facts revision={up_rev!r} "
                    "(silently overwriting upstream CAD revision is prohibited)."
                )
            effective_rev = up_rev
        cad_sha = facts_sha
        # Preserve upstream measurement provenance (NEVER silently upgrade agent_assumption -> measured_cad!)
        if "g_cad_min_um" in prov and prov["g_cad_min_um"] != rec_prov:
            raise ValueError(
                f"Conflicting g_cad_min_um provenance: caller={prov['g_cad_min_um']!r} vs cad_facts={rec_prov!r}"
            )
        prov["g_cad_min_um"] = rec_prov
        measurement_source = "cad_facts"
    else:
        # M1: manual/explicit g_cad_min_um MUST NEVER forge provenance='measured_cad'!
        for pk, pv in prov.items():
            if pv == "measured_cad":
                raise ValueError(
                    f"working_clearance_cad.provenance[{pk!r}]='measured_cad' is forbidden for manual/explicit "
                    "g_cad_min_um without step_path, cad_report_path, or cad_facts_path; "
                    "extract from CAD or declare an honest source ('extracted_drawing' / 'confirmed_engineer')."
                )
        # Triad 1.1 §1.1: manual g_cad_min_um MUST declare explicit non-empty disjoint group_a/group_b (or part_a/part_b)
        has_groups = spec.get("group_a") is not None or spec.get("group_b") is not None
        has_parts = spec.get("part_a") is not None or spec.get("part_b") is not None
        if not has_groups and not has_parts:
            raise ValueError(
                "Manual/explicit g_cad_min_um requires explicit non-empty disjoint 'group_a' & 'group_b' "
                "(or 'part_a' & 'part_b') per Triad 1.1 §1.1 part-pair binding."
            )
        if has_groups:
            resolved_ga = _normalize_concrete_part_group(spec.get("group_a"), "working_clearance_cad.group_a")
            resolved_gb = _normalize_concrete_part_group(spec.get("group_b"), "working_clearance_cad.group_b")
        if has_parts:
            p_ga = _normalize_concrete_part_group([spec.get("part_a")], "working_clearance_cad.part_a")
            p_gb = _normalize_concrete_part_group([spec.get("part_b")], "working_clearance_cad.part_b")
            if has_groups and (p_ga != resolved_ga or p_gb != resolved_gb):
                raise ValueError(
                    f"Conflicting part-pair declarations: group_a/group_b ({resolved_ga}, {resolved_gb}) "
                    f"!= part_a/part_b ({p_ga}, {p_gb})"
                )
            resolved_ga, resolved_gb = p_ga, p_gb
        _validate_disjoint_part_groups(resolved_ga, resolved_gb, "working_clearance_cad")
        g_cad_min_um = _to_nonneg_int(spec["g_cad_min_um"], "g_cad_min_um")

    statuses: list[str] = ["PASS"]
    reasons: list[str] = []
    open_lims: list[str] = list(upstream_lims)

    if upstream_status != "PASS":
        statuses.append(upstream_status)
        reasons.extend(upstream_lims)

    if cad_sha is None:
        statuses.append("INCONCLUSIVE")
        msg = "Missing cad_sha256: working_clearance_cad.v1 requires a 64-hex SHA-256 STEP digest for cross-tool binding."
        reasons.append(msg)
        open_lims.append(msg)

    for pkey in ("g_cad_min_um", "dg_mfg_um", "dg_asm_um"):
        if pkey not in prov:
            statuses.append("INCONCLUSIVE")
            msg = f"Missing provenance declaration for '{pkey}'."
            reasons.append(msg)
            open_lims.append(msg)

    g_after_mech_um = g_cad_min_um - dg_mfg_um - dg_asm_um
    if collided:
        statuses.append("FAIL")
        reasons.append("CAD parts collide in nominal geometry (g_cad_min_um = 0 um).")
    if g_after_mech_um < 0:
        statuses.append("FAIL")
        reasons.append(
            f"Mechanical clearance already negative before FEM deformations: "
            f"g_cad_min_um ({g_cad_min_um}) - dg_mfg_um ({dg_mfg_um}) - dg_asm_um ({dg_asm_um}) = {g_after_mech_um} um < 0."
        )
    elif g_req_um is not None and g_after_mech_um < g_req_um:
        statuses.append("FAIL")
        reasons.append(
            f"Mechanical clearance {g_after_mech_um} um < required g_req_um {g_req_um} um "
            "(even before FEM thermal/mechanical deformations)."
        )

    status = max(statuses, key=lambda s: SEVERITY_ORDER.get(s, 2))
    status, assumed_params, open_lims = apply_provenance_gate(
        status, prov, prefix=cid, open_limitations=open_lims
    )
    if assumed_params:
        reasons.extend(assumption_limitations(assumed_params))

    in_sha = input_sha256 or hash_canonical_json(spec)
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "schema": WORKING_CLEARANCE_CAD_SCHEMA,
        "clearance_id": cid,
        "cad_sha256": cad_sha,
        "group_a": resolved_ga,
        "group_b": resolved_gb,
        "g_cad_min_um": g_cad_min_um,
        "dg_mfg_um": dg_mfg_um,
        "dg_asm_um": dg_asm_um,
        "g_cad_after_mech_um": g_after_mech_um,
        "measurement_source": measurement_source,
        "provenance": prov,
        "status": status,
        "reasons": dedupe_strings(reasons),
        "open_limitations": open_lims,
    }
    if measured_mm is not None:
        out["g_cad_measured_mm"] = measured_mm
        out["kernel_tol_mm"] = eff_ktol_used
    if g_req_um is not None:
        out["g_req_um"] = g_req_um
    if assumed_params:
        out["assumed_parameters"] = assumed_params

    return attach_triad_envelope(
        out,
        check_type="working_clearance_cad",
        input_sha256=in_sha,
        cad_sha256=cad_sha,
        revision=effective_rev,
        modes_checked=[mode.strip()] if isinstance(mode, str) else [],
        checked_items=["g_cad_min_um", "dg_mfg_um", "dg_asm_um", "part_pair_binding"],
        skipped_checks=[],
        open_limitations=open_lims,
    )


def _self_test() -> int:
    dummy_sha = "a" * 64
    wc_ok = build_working_clearance_cad({
        "clearance_id": "shield_to_housing_radial",
        "cad_sha256": dummy_sha,
        "group_a": ["Shield_S1"],
        "group_b": ["Vacuum_Vessel"],
        "g_cad_min_um": 2500,
        "dg_mfg_um": 350,
        "dg_asm_um": 250,
        "provenance": {
            "g_cad_min_um": "confirmed_engineer",
            "dg_mfg_um": "extracted_drawing",
            "dg_asm_um": "confirmed_engineer",
        },
    })
    assert wc_ok["status"] == "PASS" and wc_ok["g_cad_after_mech_um"] == 1900
    assert wc_ok["group_a"] == ["Shield_S1"] and wc_ok["group_b"] == ["Vacuum_Vessel"]
    assert wc_ok["triad_envelope"]["schema"] == TRIAD_ENVELOPE_SCHEMA
    assert wc_ok["triad_envelope"]["check_type"] == "working_clearance_cad"
    assert wc_ok["triad_envelope"]["status"] == "PASS"
    assert "part_pair_binding" in wc_ok["triad_envelope"]["checked_items"]

    # M1 guard: forged measured_cad on explicit g_cad_min_um MUST raise ValueError
    try:
        build_working_clearance_cad({
            "clearance_id": "forged_manual",
            "cad_sha256": dummy_sha,
            "group_a": ["Shield_S1"],
            "group_b": ["Vacuum_Vessel"],
            "g_cad_min_um": 9999,
            "dg_mfg_um": 100,
            "dg_asm_um": 100,
            "provenance": {
                "g_cad_min_um": "measured_cad",
                "dg_mfg_um": "extracted_drawing",
                "dg_asm_um": "confirmed_engineer",
            },
        })
        raise AssertionError("Expected ValueError for forged measured_cad on explicit g_cad_min_um")
    except ValueError:
        pass

    # Sound conservative flooring: 2.4999996 mm -> 2499 um (NEVER 2500!)
    assert _conservative_mm_to_floor_um(2.4999996, 0) == 2499
    assert _conservative_mm_to_floor_um(2.5000006, Decimal("0.000001")) == 2499

    # agent_assumption blocks PASS
    wc_assump = build_working_clearance_cad({
        "clearance_id": "shield_to_housing_radial",
        "cad_sha256": dummy_sha,
        "group_a": ["Shield_S1"],
        "group_b": ["Vacuum_Vessel"],
        "g_cad_min_um": 2500,
        "dg_mfg_um": 350,
        "dg_asm_um": 250,
        "provenance": {
            "g_cad_min_um": "confirmed_engineer",
            "dg_mfg_um": "extracted_drawing",
            "dg_asm_um": "agent_assumption",
        },
    })
    assert wc_assump["status"] == "INCONCLUSIVE"
    assert wc_assump["triad_envelope"]["status"] == "INCONCLUSIVE"
    assert wc_assump["triad_envelope"]["open_limitations"]

    # Unified requirement validation + round-trip VCRM export (NO fake ssot_bom envelope!)
    req = {
        "schema": TRIAD_REQUIREMENT_SCHEMA,
        "id": "CL-001",
        "statement": "Working radial clearance >= 1000 um across operating range",
        "source_ref": "Spec section 3.2",
        "mode": "cold_operating",
        "load_spec": "1 bar external pressure + thermal contraction",
        "target_object": "Shield-to-Housing Radial Gap",
        "verification_method": "analysis+test",
        "owner_tool": "mechdfx",
        "criterion": {"metric": "g_work_min_um", "op": ">=", "limit": 1000.0, "unit": "um"},
        "depends_on": ["material:shield", "wall_thickness:housing"],
        "analysis_status": "PASS",
        "experimental_status": "PENDING_HARDWARE",
    }
    vr = validate_triad_requirement_doc(req)
    assert vr["schema_validation_status"] == "PASS" and vr["requirement_closure_status"] == "INCONCLUSIVE" and "triad_envelope" not in vr
    vr_failed_hw = validate_triad_requirement_doc(dict(req, experimental_status="FAILED"))
    assert vr_failed_hw["status"] == "FAIL" and vr_failed_hw["requirement_closure_status"] == "FAIL"
    req_closed = dict(req, experimental_status="NOT_REQUIRED")
    vr_closed = validate_triad_requirement_doc(req_closed)
    assert vr_closed["status"] == "PASS" and vr_closed["count"] == 1 and "triad_envelope" not in vr_closed
    print("OK: triad_contract self-test passed (triad_envelope.v1, provenance gate, triad_requirement.v1, working_clearance_cad.v1).")
    return 0


def _print_schema(kind: str) -> int:
    target = REQUIREMENT_SCHEMA_FILE if kind == "requirement" else CLEARANCE_SCHEMA_FILE
    if not target.is_file():
        raise FileNotFoundError(f"Schema file not found: {target}")
    print(target.read_text(encoding="utf-8"), end="")
    return 0


def _emit_error(as_json: bool, error_code: str, msg: str, status: str = "USAGE_ERROR", check_type: str | None = None) -> int:
    if as_json:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "check": CHECK_NAME,
            "status": status,
            "error_code": error_code,
            "error": msg,
        }
        if check_type is not None:
            attach_triad_envelope(
                payload,
                check_type=check_type,
                input_sha256=hash_canonical_json({"error_code": error_code, "error": msg}),
                open_limitations=[msg],
            )
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(f"ERROR [{error_code}]: {msg}", file=sys.stderr)
    return EXIT_CODES[status]


def _build_parser() -> _SilentArgParser:
    p = _SilentArgParser(
        description="Triad 1.0 VCRM <-> Charter requirement validator/exporter and working_clearance_cad.v1 witness."
    )
    p.add_argument("--print-schema", action="store_true", help="Print JSON Schema and exit 0")
    p.add_argument(
        "--schema-kind",
        choices=("working-clearance", "requirement"),
        default="working-clearance",
        help="Schema to print with --print-schema",
    )
    p.add_argument("--input", default=None, help="Shortcut batch input for working-clearance-cad")
    p.add_argument("--json", action="store_true", dest="as_json", default=False, help="Emit strict JSON output")
    sub = p.add_subparsers(dest="cmd")

    def add_json(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", dest="as_json", default=argparse.SUPPRESS)

    wc = sub.add_parser("working-clearance-cad", help="Build and verify a working_clearance_cad.v1 witness")
    wc.add_argument("--input", default=None, help="JSON input file or '-' for stdin")
    wc.add_argument("--clearance-id", default=None)
    wc.add_argument("--step", type=Path, default=None)
    wc.add_argument("--group-a", nargs="+", default=None)
    wc.add_argument("--group-b", nargs="+", default=None)
    wc.add_argument("--cad-report", type=Path, default=None)
    wc.add_argument("--profile-id", default=None)
    wc.add_argument("--cad-facts", type=Path, default=None)
    wc.add_argument("--part-a", default=None)
    wc.add_argument("--part-b", default=None)
    wc.add_argument("--g-cad-min-um", type=int, default=None)
    wc.add_argument("--cad-sha256", default=None)
    wc.add_argument("--dg-mfg-um", type=int, default=None)
    wc.add_argument("--dg-asm-um", type=int, default=None)
    wc.add_argument("--g-req-um", type=int, default=None)
    wc.add_argument("--kernel-tol-mm", default=None)
    wc.add_argument("--prov-cad", action="append", default=None)
    wc.add_argument("--prov-mfg", action="append", default=None)
    wc.add_argument("--prov-asm", action="append", default=None)
    wc.add_argument("--revision", default=None)
    wc.add_argument("--mode", default=None)
    wc.add_argument("--base-dir", default=None)
    wc.add_argument("--backend", default="auto", choices=("auto", "freecad", "ocp"))
    add_json(wc)

    vr = sub.add_parser("validate-requirement", help="Validate triad_requirement.v1 or triad_vcrm.v1 JSON")
    vr.add_argument("--input", required=True, help="JSON file or '-' for stdin")
    add_json(vr)

    ve = sub.add_parser("vcrm-export", help="Convert MechDfX VCRM JSON to canonical triad_vcrm.v1 / triad_requirement.v1")
    ve.add_argument("--input", required=True, help="VCRM JSON file or '-' for stdin")
    ve.add_argument("--revision", default=None)
    ve.add_argument("--cad-sha256", default=None)
    add_json(ve)
    return p


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        return _self_test()
    want_json = "--json" in args_list
    invoked_wc = ("working-clearance-cad" in args_list) or ("--input" in args_list and "validate-requirement" not in args_list and "vcrm-export" not in args_list)
    err_check_type = "working_clearance_cad" if invoked_wc else None
    parser = _build_parser()
    try:
        ns = parser.parse_args(args_list)
    except SystemExit as exc:
        return 0 if exc.code == 0 else _emit_error(want_json, "INVALID_ARGS", "Invalid CLI arguments", check_type=err_check_type)
    except _CLIUsageError as exc:
        return _emit_error(want_json, "INVALID_ARGS", str(exc), check_type=err_check_type)

    as_json = bool(getattr(ns, "as_json", False) or want_json)
    if ns.cmd == "working-clearance-cad" or (ns.cmd is None and ns.input is not None):
        err_check_type = "working_clearance_cad"
    else:
        err_check_type = None

    try:
        if ns.print_schema:
            return _print_schema(ns.schema_kind)

        if ns.cmd is None and ns.input is not None:
            if ns.input == "-":
                text = sys.stdin.read()
                base_dir = Path.cwd()
            else:
                in_path = Path(ns.input)
                text = in_path.read_text(encoding="utf-8")
                base_dir = in_path.resolve().parent
            raw = _loads_exact(text)
            payload = build_working_clearance_cad(raw, base_dir=base_dir, input_sha256=hash_text(text))
        elif ns.cmd == "working-clearance-cad":
            if ns.input is not None:
                # Reject conflicting CLI parameter flags alongside --input (fail-closed!)
                conflict_flags = [
                    name for name, val in (
                        ("--clearance-id", ns.clearance_id), ("--step", ns.step),
                        ("--group-a", ns.group_a), ("--group-b", ns.group_b),
                        ("--cad-report", ns.cad_report), ("--profile-id", ns.profile_id),
                        ("--cad-facts", ns.cad_facts), ("--part-a", ns.part_a), ("--part-b", ns.part_b),
                        ("--g-cad-min-um", ns.g_cad_min_um), ("--cad-sha256", ns.cad_sha256),
                        ("--dg-mfg-um", ns.dg_mfg_um), ("--dg-asm-um", ns.dg_asm_um),
                        ("--g-req-um", ns.g_req_um), ("--kernel-tol-mm", ns.kernel_tol_mm),
                        ("--prov-cad", ns.prov_cad), ("--prov-mfg", ns.prov_mfg), ("--prov-asm", ns.prov_asm),
                        ("--revision", ns.revision), ("--mode", ns.mode),
                    )
                    if val is not None
                ]
                if conflict_flags:
                    return _emit_error(
                        as_json,
                        "INVALID_ARGS",
                        f"Cannot combine --input with explicit CLI parameter flag(s): {', '.join(conflict_flags)}",
                        check_type="working_clearance_cad",
                    )
                if ns.input == "-":
                    text = sys.stdin.read()
                    base_dir = Path(ns.base_dir) if ns.base_dir else Path.cwd()
                else:
                    in_path = Path(ns.input)
                    text = in_path.read_text(encoding="utf-8")
                    base_dir = Path(ns.base_dir) if ns.base_dir else in_path.resolve().parent
                raw = _loads_exact(text)
                payload = build_working_clearance_cad(
                    raw, base_dir=base_dir, backend_name=ns.backend, input_sha256=hash_text(text)
                )
            else:
                prov: dict[str, str] = {}
                for flag_name, key_name, raw_vals in (
                    ("--prov-cad", "g_cad_min_um", ns.prov_cad),
                    ("--prov-mfg", "dg_mfg_um", ns.prov_mfg),
                    ("--prov-asm", "dg_asm_um", ns.prov_asm),
                ):
                    if raw_vals is not None:
                        if len(raw_vals) > 1:
                            return _emit_error(
                                as_json, "INVALID_ARGS",
                                f"{flag_name} may be specified at most once (repeated provenance flags prohibited)",
                                check_type="working_clearance_cad",
                            )
                        prov[key_name] = raw_vals[0]
                spec: dict[str, Any] = {
                    "clearance_id": ns.clearance_id,
                    "dg_mfg_um": ns.dg_mfg_um,
                    "dg_asm_um": ns.dg_asm_um,
                    "kernel_tol_mm": Decimal(ns.kernel_tol_mm) if ns.kernel_tol_mm is not None else Decimal("1e-6"),
                }
                if ns.step is not None:
                    spec["step_path"] = str(ns.step)
                if ns.cad_report is not None:
                    spec["cad_report_path"] = str(ns.cad_report)
                    spec["profile_id"] = ns.profile_id
                if ns.cad_facts is not None:
                    spec["cad_facts_path"] = str(ns.cad_facts)
                if ns.group_a is not None:
                    spec["group_a"] = ns.group_a
                if ns.group_b is not None:
                    spec["group_b"] = ns.group_b
                if ns.part_a is not None:
                    spec["part_a"] = ns.part_a
                if ns.part_b is not None:
                    spec["part_b"] = ns.part_b
                if ns.g_cad_min_um is not None:
                    spec["g_cad_min_um"] = ns.g_cad_min_um
                if ns.cad_sha256 is not None:
                    spec["cad_sha256"] = ns.cad_sha256
                if ns.g_req_um is not None:
                    spec["g_req_um"] = ns.g_req_um
                if ns.revision is not None:
                    spec["revision"] = ns.revision
                if ns.mode is not None:
                    spec["mode"] = ns.mode
                if prov:
                    spec["provenance"] = prov
                base_dir = Path(ns.base_dir) if ns.base_dir else Path.cwd()
                payload = build_working_clearance_cad(spec, base_dir=base_dir, backend_name=ns.backend)
        elif ns.cmd == "validate-requirement":
            text = sys.stdin.read() if ns.input == "-" else Path(ns.input).read_text(encoding="utf-8")
            raw = _loads_exact(text)
            payload = validate_triad_requirement_doc(raw, input_sha256=hash_text(text))
        elif ns.cmd == "vcrm-export":
            text = sys.stdin.read() if ns.input == "-" else Path(ns.input).read_text(encoding="utf-8")
            raw = _loads_exact(text)
            # Emit pure schema-valid triad_vcrm.v1 bundle (round-trips directly into validate-requirement)
            bundle = convert_vcrm_to_triad_requirements(raw, revision=ns.revision, cad_sha256=ns.cad_sha256)
            if as_json:
                print(json.dumps(bundle, indent=2, allow_nan=False))
            else:
                print(f"EXPORTED: {len(bundle['requirements'])} requirement(s) ({TRIAD_VCRM_SCHEMA})")
            return 0
        else:
            return _emit_error(
                as_json,
                "INVALID_ARGS",
                "Provide --print-schema, --input <clearance.json>, or subcommand: working-clearance-cad, validate-requirement, vcrm-export",
                check_type=err_check_type,
            )
    except FileNotFoundError as exc:
        return _emit_error(as_json, "MISSING_FILE", str(exc), check_type=err_check_type)
    except OSError as exc:
        return _emit_error(as_json, "IO_ERROR", str(exc), check_type=err_check_type)
    except _JSONFormatError as exc:
        return _emit_error(as_json, "INVALID_JSON", str(exc), check_type=err_check_type)
    except RuntimeError as exc:
        if "OCCT_UNAVAILABLE" in str(exc):
            return _emit_error(as_json, "OCCT_UNAVAILABLE", str(exc), status="INCONCLUSIVE", check_type="working_clearance_cad")
        return _emit_error(as_json, "RUNTIME_ERROR", str(exc), status="INCONCLUSIVE", check_type=err_check_type)
    except (ValueError, InvalidOperation, KeyError, TypeError, OverflowError) as exc:
        return _emit_error(as_json, "SCHEMA_ERROR", str(exc), check_type=err_check_type)

    if as_json:
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(f"STATUS: {payload['status']}")
        for r in payload.get("reasons", []):
            print(f"  - {r}")
        for lim in payload.get("open_limitations", []):
            print(f"  - [limitation] {lim}")
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

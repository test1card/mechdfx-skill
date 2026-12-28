#!/usr/bin/env python3
"""Deterministic SSOT 1:1 reconciliation across CAD, BOM, drawings, schematics, native sources & ECO baselines.

Catches hardware release drift before machining or procurement using exact Decimal JSON ingestion,
symmetric presence checks, native cross-file verification, and fail-closed revision governance:
  - Duplicate part numbers, (drawing_id, balloon) keys, or expanded schematic designators
  - CAD <-> BOM 1:1 reconciliation: cad_status ('modeled' | 'unmodeled_discrete' | 'bulk_consumable'),
    qty (including 'AR' for bulk_consumable), uom, per-part mass (0.2 g / 1%), material, length,
    multi-level hierarchy (`parent_assembly`), and `definition_type` (`inline_bom_dimensions`
    requires non-empty `envelope_dims_mm` + `stock_spec`)
  - Tiered mass rollups + optional `mass_ledger` reconciling CAD dry mass and explicit adjustments
    against `title_block_mass_kg`
  - BOM <-> Drawing callouts (scoped by optional `drawing_id`; `assembly_drawings` rejects 0-balloon sheets)
  - Schematic <-> BOM designators: range expansion (`R1-R4`, `EK4.1–EK4.4` <-> qty), `scope`
    (`product` vs `external_support`), and mandatory `requires_designator=true` enforcement
  - Assembly-manual fastener torques <-> BOM (bidirectional + optional `lube_or_locker_pn`)
  - Optional `port_connections` (capacity vs connected count) and `routed_lengths` (cable/tube slack)
  - Anti-tautology native source checks: SHA-256 `source_artifacts`, declarative `extract_checks`,
    `upstream_step_sha256_path` staleness guard, `--bom-csv` external tabular cross-check, and
    external pluggable `--standards-registry <json>` (0% hardcoded regional standards)
  - Fail-closed ECO baseline check: non-initial `document_header.revision` requires `--baseline`
    (or explicit `--initial-release`) to verify FFF interchangeability deltas

Fail-closed exit codes:
  0  : PASS
  1  : INCONCLUSIVE (missing required mass, missing source artifact, or non-initial revision without --baseline)
  2  : FAIL / REJECT (genuine SSOT / FFF / SHA-256 / native-source / registry discrepancy)
  3  : WARN / MARGINAL
  64 : USAGE_ERROR (invalid CLI arguments, missing file, invalid JSON, or schema error)

Stdlib only (Python 3.10+). Run with no arguments for a built-in self-test.
"""
from __future__ import annotations

import argparse
import copy
import csv
import difflib
import hashlib
import json
import math
import numbers
import os
import re
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import triad_contract as tc  # noqa: E402

SCHEMA_VERSION = "1.0"
CHECK_NAME = "ssot_bom"
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schemas" / "ssot_package.schema.json"
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
YEAR_RE = re.compile(r"(?:[:\-]\s*(?:19|20)\d{2}\b|-\d{2}\b)")
RANGE_RE = re.compile(r"\A([A-Za-z][A-Za-z0-9_.-]*?)(\d+)\s*(?:-|\u2013|\.\.)\s*([A-Za-z][A-Za-z0-9_.-]*?)?(\d+)\Z")
UNICODE_DASH_RE = re.compile(r"[\u2010-\u2015\u2212]")
TITLE_SPLIT_RE = re.compile(r"\s+(?:\u2014|\u2013|--)\s+")
PAREN_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")
INLINE_CLAUSE_RE = re.compile(
    r"^(?P<std>.+?)(?:\s*,\s*|\s+)(?:clause|cl\.|section|sec\.|\u043f\.|\u0440\u0430\u0437\u0434\.)\s*(?P<cl>[A-Za-z0-9]+(?:[.\-][A-Za-z0-9]+)*)\s*$",
    re.IGNORECASE,
)
CLAUSE_PREFIX_RE = re.compile(r"^(?:clause|cl\.|section|sec\.|\u043f\.|\u0440\u0430\u0437\u0434\.)\s*", re.IGNORECASE)
_STANDARDS_FILE_CACHE: dict[tuple[str, str], tuple[bytes, dict[str, Any] | None]] = {}

_DEFAULT_CODE_KEYS: tuple[str, ...] = ("code", "designation", "standard", "number", "doc_id", "document_id", "id")
_DEFAULT_TITLE_KEYS: tuple[str, ...] = ("title", "name", "standard", "description")
_DEFAULT_VERIFIED_KEYS: tuple[str, ...] = ("verified", "status", "quality")
_DEFAULT_COMPLETE_KEYS: tuple[str, ...] = ("complete", "is_complete")
_DEFAULT_CLAUSES_KEYS: tuple[str, ...] = ("clauses", "sections", "items", "articles")
_DEFAULT_CLAUSE_ID_KEYS: tuple[str, ...] = ("clause", "id", "number", "section", "code")
_DEFAULT_VERIFIED_VALUES: frozenset[str] = frozenset({
    "verified", "approved", "active", "released", "published", "valid", "current",
})
_DEFAULT_BOOL_TRUE_VALUES: frozenset[str] = frozenset({"true", "yes", "1"})
_DEFAULT_BOOL_FALSE_VALUES: frozenset[str] = frozenset({"false", "no", "0", "off", "n", "none", "null"})
_DEFAULT_UNVERIFIED_VALUES: frozenset[str] = frozenset({
    "false", "no", "0", "off", "n", "none", "null",
    "partial", "draft", "preliminary", "unverified", "incomplete", "pending",
    "deprecated", "withdrawn", "superseded", "revoked", "invalid", "obsolete", "rejected", "failed",
})
_MD_HEADING_CLAUSE_RE = re.compile(
    r"^#{1,6}\s+(?:(?:clause|cl\.|section|sec\.|\u043f\.|\u0440\u0430\u0437\u0434(?:\u0435\u043b)?\.?)\s*)?"
    r"([A-Za-z]?\d+(?:[.\-]\d+)*)\b",
    re.IGNORECASE,
)
_TXT_CLAUSE_RE = re.compile(
    r"^(?:(?:clause|cl\.|section|sec\.|\u043f\.|\u0440\u0430\u0437\u0434(?:\u0435\u043b)?\.?)\s+([A-Za-z]?\d+(?:[.\-]\d+)*)"
    r"|(\d+(?:\.\d+)+)\s+\S)",
    re.IGNORECASE,
)
_CORPUS_SUPPORTED_EXTS: frozenset[str] = frozenset({".json", ".yaml", ".yml", ".md", ".txt", ".pdf"})

VERIFICATION_BOUNDARY = (
    "Calculator verifies 1:1 tabular consistency across supplied JSON/CSV exports, declarative extract_checks, "
    "and SHA-256 artifact digests; human verification that drawings/PDFs match native geometry (incl. >=200 dpi "
    "visual inspection of 2D sheets) remains mandatory."
)
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}
CAD_STATUSES = {"modeled", "unmodeled_discrete", "bulk_consumable", "consumable", "reference"}
CONSUMABLE_OR_REF_STATUSES = {"bulk_consumable", "consumable", "reference"}
DEFINITION_TYPES = {"detail_drawing", "inline_bom_dimensions", "assembly_drawing", "cots_or_standard"}
DESIGNATOR_SCOPES = {"product", "external_support"}
INITIAL_REVISIONS = {"0", "1", "A", "0.0", "0.1", "REV0", "REV1", "REVA", "REV 0", "REV 1", "REV A", "INITIAL", "DRAFT", "WIP"}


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


def _to_nonneg_int(val: object, name: str) -> int:
    if _is_bool_like(val) or not isinstance(val, int) or val < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return val


def _to_pos_int(val: object, name: str) -> int:
    if _is_bool_like(val) or not isinstance(val, int) or val < 1:
        raise ValueError(f"{name} must be a positive integer >= 1")
    return val


def _norm_str(val: Any) -> str:
    return " ".join(str(val).strip().lower().split())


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


def _close_exact(a: Fraction, b: Fraction, abs_tol: Fraction, rel_tol: Fraction) -> bool:
    diff = abs(a - b)
    scale = max(abs(a), abs(b))
    bound = max(abs_tol, rel_tol * scale)
    return diff <= bound


def _expand_designator_token(raw_des: str, context: str) -> list[str]:
    """Expand compact designator ranges ('R1-R4', 'EK4.1-EK4.4', 'BT1..BT3') into discrete tokens."""
    tok = raw_des.strip()
    m = RANGE_RE.fullmatch(tok)
    if not m:
        return [tok]
    p1, n1_s, p2, n2_s = m.group(1), m.group(2), m.group(3), m.group(4)
    if p2 is not None and p2 != p1:
        # Distinct prefixes (e.g. 'J1-P2') represent a single hyphenated designator, not a range
        return [tok]
    n1, n2 = int(n1_s), int(n2_s)
    if n2 < n1:
        raise ValueError(f"{context}: invalid descending designator range {tok!r}")
    if n2 - n1 > 1000:
        raise ValueError(f"{context}: designator range {tok!r} exceeds 1000 instances")
    width = len(n1_s) if (len(n1_s) > 1 and n1_s.startswith("0")) else 0
    return [f"{p1}{str(k).zfill(width) if width else k}" for k in range(n1, n2 + 1)]


def _resolve_json_path(obj: Any, path_expr: str) -> Any:
    cur = obj
    for part in path_expr.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                idx = int(part)
                cur = cur[idx]
            except (ValueError, IndexError) as exc:
                raise KeyError(f"Path segment {part!r} not found in {path_expr!r}") from exc
        else:
            raise KeyError(f"Path segment {part!r} not found in {path_expr!r}")
    return cur


def _resolve_cad_status(row: dict[str, Any], label: str) -> str:
    has_status = "cad_status" in row and row["cad_status"] is not None
    has_legacy = "non_cad_consumable" in row and row["non_cad_consumable"] is not None
    status = "modeled"
    if has_status:
        st = row["cad_status"]
        if not isinstance(st, str) or st not in CAD_STATUSES:
            raise ValueError(f"{label}.cad_status must be one of {sorted(CAD_STATUSES)}")
        status = st
    if has_legacy:
        legacy = _require_bool(row["non_cad_consumable"], f"{label}.non_cad_consumable")
        if has_status:
            if legacy and status not in ("bulk_consumable", "consumable"):
                raise ValueError(
                    f"{label}: conflicting cad_status={status!r} and non_cad_consumable=true "
                    "(legacy non_cad_consumable=true applies only to 'bulk_consumable' or 'consumable')"
                )
            if (not legacy) and status != "modeled":
                raise ValueError(f"{label}: conflicting cad_status={status!r} and non_cad_consumable=false")
        elif legacy:
            status = "bulk_consumable"
    return status


def _round_half_up_milli(q_frac: Fraction) -> int:
    """Exact infinite-precision ROUND_HALF_UP for non-negative qty * 1000 (Addendum 1.0.1 §9.3 X5).

    Matches exact Decimal ROUND_HALF_UP identically for all decimals:
      1.0005 -> 1001, 0.0005 -> 1, 0.0004999... -> 0.
    """
    scaled = q_frac * 1000
    return (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)


def _parse_bom_qty(
    raw_qty: Any,
    cad_status: str,
    uom: Any,
    label: str,
    *,
    notes: Any = None,
) -> tuple[str | Fraction, bool, str, int | None, str | None]:
    if isinstance(raw_qty, str):
        if raw_qty == "AR":
            if cad_status not in CONSUMABLE_OR_REF_STATUSES:
                raise ValueError(
                    f"{label}.qty='AR' is allowed only for cad_status in {sorted(CONSUMABLE_OR_REF_STATUSES)}"
                )
            has_uom = isinstance(uom, str) and bool(uom.strip())
            has_notes = isinstance(notes, str) and bool(notes.strip())
            if not (has_uom or has_notes):
                raise ValueError(
                    f"{label}: qty='AR' requires non-empty 'uom' or explicit mass/justification in 'notes'"
                )
            ar_just = "uom+notes" if (has_uom and has_notes) else ("uom" if has_uom else "notes")
            return "AR", True, "as_required", None, ar_just
        raise ValueError(f"{label}.qty string must be exact 'AR', got {raw_qty!r}")
    if cad_status in CONSUMABLE_OR_REF_STATUSES:
        q_frac = _to_fraction(raw_qty, f"{label}.qty")
        if q_frac < 0:
            raise ValueError(f"{label}.qty must be >= 0")
        if q_frac.denominator != 1:
            if not isinstance(uom, str) or not uom.strip():
                raise ValueError(f"{label}: non-integer {cad_status} qty requires non-empty 'uom'")
            return q_frac, False, "continuous_milli", _round_half_up_milli(q_frac), None
        return q_frac, False, "discrete", None, None
    if cad_status == "modeled":
        return Fraction(_to_pos_int(raw_qty, f"{label}.qty")), False, "discrete", None, None
    return Fraction(_to_nonneg_int(raw_qty, f"{label}.qty")), False, "discrete", None, None


def _parse_drawing_qty(raw_qty: Any, label: str) -> tuple[str | Fraction, bool, int | None]:
    if isinstance(raw_qty, str):
        if raw_qty == "AR":
            return "AR", True, None
        raise ValueError(f"{label}.qty string must be exact 'AR', got {raw_qty!r}")
    q = _to_fraction(raw_qty, f"{label}.qty")
    if q < 0:
        raise ValueError(f"{label}.qty must be >= 0")
    q_milli = _round_half_up_milli(q) if q.denominator != 1 else None
    return q, False, q_milli


def _index_unique(rows: list[dict[str, Any]], key: str, label: str, diffs: list[str]) -> dict[str, dict[str, Any]]:
    idx: dict[str, dict[str, Any]] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"{label}[{i}] must be an object")
        raw = row.get(key)
        if raw is None or not str(raw).strip():
            raise ValueError(f"{label}[{i}] missing non-empty '{key}'")
        k = str(raw).strip()
        if k in idx:
            diffs.append(f"Duplicate {key} '{k}' in {label}.")
        else:
            idx[k] = row
    return idx


DOCUMENT_HEADER_KEYS = frozenset({
    "designation", "doc_id", "document_id", "revision", "date_of_issue", "owner",
    "lifecycle_state", "designation_standard", "eco_id", "title", "sheet",
})
LENGTH_UOM_TO_M: dict[str, Fraction] = {
    "m": Fraction(1),
    "meter": Fraction(1),
    "meters": Fraction(1),
    "mm": Fraction(1, 1000),
    "cm": Fraction(1, 100),
    "ft": Fraction(3048, 10000),
    "in": Fraction(254, 10000),
}


def _validate_document_header(hdr: Any) -> dict[str, str] | None:
    if hdr is None:
        return None
    if not isinstance(hdr, dict):
        raise ValueError("'document_header' must be an object")
    _validate_allowed_keys(hdr, set(DOCUMENT_HEADER_KEYS), "document_header")
    out: dict[str, str] = {}
    for k, v in hdr.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError("document_header keys must be non-empty strings")
        if not isinstance(v, str) or not v.strip():
            raise ValueError(f"document_header.{k} must be a non-empty string")
        out[k] = v.strip()
    id_fields = [(k, out[k]) for k in ("designation", "doc_id", "document_id") if k in out]
    for i in range(len(id_fields)):
        for j in range(i + 1, len(id_fields)):
            k1, v1 = id_fields[i]
            k2, v2 = id_fields[j]
            if v1 != v2:
                raise ValueError(f"document_header: conflicting {k1} ({v1!r}) and {k2} ({v2!r})")
    return out


def _header_doc_id(hdr: dict[str, str] | None) -> str | None:
    if not hdr:
        return None
    return hdr.get("designation") or hdr.get("doc_id") or hdr.get("document_id")


def _parse_csv_decimal(raw_str: str, csv_path: Path, row_num: int, col_name: str) -> Fraction:
    try:
        val = Decimal(raw_str)
    except InvalidOperation as exc:
        raise ValueError(
            f"BOM CSV '{csv_path.name}' row {row_num} column '{col_name}': invalid numeric value {raw_str!r}"
        ) from exc
    if not val.is_finite():
        raise ValueError(
            f"BOM CSV '{csv_path.name}' row {row_num} column '{col_name}': non-finite numeric value {raw_str!r}"
        )
    return Fraction(val)


def _check_bom_csv_against_bom(
    csv_path: Path,
    bom_by_pn: dict[str, dict[str, Any]],
    bom_meta: dict[str, dict[str, Any]],
    mass_abs_tol: Fraction,
    mass_rel_tol: Fraction,
    diffs: list[str],
) -> dict[str, Any]:
    """Reconcile an independent external BOM CSV file 1:1 against JSON bom_items."""
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f"BOM CSV '{csv_path}' has no header row")
        col_map = {h.strip().lower(): h for h in reader.fieldnames if h}
        pn_col = col_map.get("part_number") or col_map.get("pn") or col_map.get("partnumber")
        qty_col = col_map.get("qty") or col_map.get("quantity")
        if not pn_col or not qty_col:
            raise ValueError(
                f"BOM CSV '{csv_path}' requires 'part_number' and 'qty' columns (found {reader.fieldnames})"
            )
        mass_col = col_map.get("mass_each_kg")
        mat_col = col_map.get("material")

        csv_rows: dict[str, tuple[int, dict[str, str]]] = {}
        for r_idx, row in enumerate(reader, start=2):
            pn = (row.get(pn_col) or "").strip()
            if not pn:
                continue
            if pn in csv_rows:
                diffs.append(f"External BOM CSV duplicate part_number '{pn}' at row {r_idx}.")
            else:
                csv_rows[pn] = (r_idx, row)

    for pn, (r_idx, crow) in sorted(csv_rows.items()):
        if pn not in bom_by_pn:
            diffs.append(f"External BOM CSV contains part '{pn}' missing from JSON bom_items.")
            continue
        q_raw = (crow.get(qty_col) or "").strip()
        if not q_raw:
            raise ValueError(f"BOM CSV '{csv_path.name}' row {r_idx} column '{qty_col}': empty qty for '{pn}'")
        b_qty = bom_meta[pn]["qty"]
        if q_raw == "AR":
            if b_qty != "AR":
                diffs.append(f"External BOM CSV qty mismatch for '{pn}': CSV='AR' vs JSON={bom_by_pn[pn]['qty']}.")
        else:
            q_csv = _parse_csv_decimal(q_raw, csv_path, r_idx, qty_col)
            if b_qty == "AR" or q_csv != b_qty:
                diffs.append(f"External BOM CSV qty mismatch for '{pn}': CSV={q_raw} vs JSON={bom_by_pn[pn]['qty']}.")
        if mass_col and (crow.get(mass_col) or "").strip():
            m_csv = _parse_csv_decimal(crow[mass_col].strip(), csv_path, r_idx, mass_col)
            bm = bom_by_pn[pn].get("mass_each_kg")
            if bm is None:
                diffs.append(f"External BOM CSV specifies mass for '{pn}' ({float(m_csv):g} kg) missing in JSON.")
            elif not _close_exact(m_csv, _to_fraction(bm, "bom.mass"), mass_abs_tol, mass_rel_tol):
                diffs.append(
                    f"External BOM CSV mass mismatch for '{pn}': CSV={float(m_csv):.6g} kg vs JSON={float(_to_fraction(bm, 'bom.mass')):.6g} kg."
                )
        if mat_col and (crow.get(mat_col) or "").strip():
            mat_csv = crow[mat_col].strip()
            bmat = bom_by_pn[pn].get("material")
            if bmat is None or _norm_str(mat_csv) != _norm_str(bmat):
                diffs.append(f"External BOM CSV material mismatch for '{pn}': CSV='{mat_csv}' vs JSON={bmat!r}.")

    for pn in sorted(bom_by_pn):
        if pn not in csv_rows:
            diffs.append(f"JSON bom_items part '{pn}' missing from external BOM CSV '{csv_path.name}'.")

    return {
        "path": str(csv_path.name),
        "rows_checked": len(csv_rows),
        "sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
    }


def _check_standards_registry(
    registry: dict[str, Any],
    bom_rows: list[dict[str, Any]],
    diffs: list[str],
) -> int:
    """Validate optional BOM standard_ref entries against an external pluggable standards registry JSON."""
    if not isinstance(registry, dict) or not isinstance(registry.get("standards"), dict):
        raise ValueError("standards registry JSON must be an object containing a 'standards' mapping")
    _validate_allowed_keys(registry, {"standards", "require_year", "schema_version"}, "standards_registry")
    require_year = _require_bool(registry.get("require_year", False), "standards_registry.require_year")
    stds = registry["standards"]
    allowed_entry_keys = {
        "status", "superseded_by", "replaced_by",
        "min_size_mm", "size_min_mm", "max_size_mm", "size_max_mm",
        "allowed_materials", "allowed_material_families",
    }
    for s_key, s_entry in stds.items():
        if not isinstance(s_entry, dict):
            raise ValueError(f"standards_registry.standards[{s_key!r}] must be an object")
        _validate_allowed_keys(s_entry, allowed_entry_keys, f"standards_registry.standards[{s_key!r}]")
    checked = 0
    for row in bom_rows:
        sref = row.get("standard_ref")
        if sref is None:
            continue
        if not isinstance(sref, str) or not sref.strip():
            raise ValueError(f"bom_items[{row['part_number']}].standard_ref must be a non-empty string")
        checked += 1
        pn = str(row["part_number"]).strip()
        s_clean = sref.strip()
        if require_year and not YEAR_RE.search(s_clean):
            diffs.append(f"Part '{pn}' standard_ref '{s_clean}' omits publication year/edition.")
        entry = stds.get(s_clean)
        if entry is None:
            continue
        st = entry.get("status", "active")
        if st in ("withdrawn", "invalid", "superseded"):
            rep = entry.get("superseded_by") or entry.get("replaced_by")
            hint = f" (replaced by {rep})" if rep else ""
            diffs.append(f"Part '{pn}' cites {st} standard '{s_clean}'{hint}.")
        min_sz_raw = entry.get("min_size_mm") if entry.get("min_size_mm") is not None else entry.get("size_min_mm")
        max_sz_raw = entry.get("max_size_mm") if entry.get("max_size_mm") is not None else entry.get("size_max_mm")
        if row.get("governing_size_mm") is not None:
            sz = _to_fraction(row["governing_size_mm"], f"bom_items[{pn}].governing_size_mm")
            if min_sz_raw is not None and sz < _to_fraction(min_sz_raw, "min_size_mm"):
                diffs.append(
                    f"Part '{pn}' governing_size_mm={float(sz):g} below '{s_clean}' minimum {min_sz_raw} mm."
                )
            if max_sz_raw is not None and sz > _to_fraction(max_sz_raw, "max_size_mm"):
                diffs.append(
                    f"Part '{pn}' governing_size_mm={float(sz):g} exceeds '{s_clean}' maximum {max_sz_raw} mm."
                )
        if row.get("material_family") is not None and entry.get("allowed_material_families") is not None:
            mf = _norm_str(row["material_family"])
            allowed_mf = {_norm_str(x) for x in entry["allowed_material_families"]}
            if mf not in allowed_mf:
                diffs.append(
                    f"Part '{pn}' material_family '{row['material_family']}' conflicts with '{s_clean}' "
                    f"(allowed: {entry['allowed_material_families']})."
                )
        if row.get("material") is not None and entry.get("allowed_materials") is not None:
            mat_n = _norm_str(row["material"])
            allowed_mat = {_norm_str(x) for x in entry["allowed_materials"]}
            if mat_n not in allowed_mat:
                diffs.append(
                    f"Part '{pn}' material '{row['material']}' conflicts with '{s_clean}' "
                    f"(allowed: {entry['allowed_materials']})."
                )
    return checked


def _normalize_standard_designation(raw: str) -> str:
    """Normalize a standard code (Unicode dashes, title split, whitespace, uppercase) while preserving year/edition."""
    s = raw.strip()
    s = TITLE_SPLIT_RE.split(s, maxsplit=1)[0].strip()
    s = UNICODE_DASH_RE.sub("-", s)
    s = re.sub(r"\s*-\s*", "-", s)
    s = re.sub(r"\s+", " ", s)
    return s.upper()


def _compact_standard_key(norm_code: str) -> str:
    return re.sub(r"[\s:._-]+", "-", norm_code).strip("-")


def _normalize_clause_id(raw: str) -> str:
    s = CLAUSE_PREFIX_RE.sub("", raw.strip())
    s = UNICODE_DASH_RE.sub("-", s)
    s = re.sub(r"\s+", "", s).rstrip(".")
    return s.upper()


def _split_inline_standard_clause(raw_ref: str) -> tuple[str, str | None]:
    m = INLINE_CLAUSE_RE.match(raw_ref.strip())
    if m:
        return m.group("std").strip(), m.group("cl").strip()
    return raw_ref.strip(), None


def _coerce_key_list(raw: Any, defaults: tuple[str, ...], field_name: str) -> tuple[str, ...]:
    if raw is None:
        return defaults
    if isinstance(raw, str):
        if not raw.strip():
            raise ValueError(f".standards-map.json.{field_name} must be non-empty")
        custom = [raw.strip()]
    elif isinstance(raw, list) and all(isinstance(x, str) and x.strip() for x in raw):
        custom = [x.strip() for x in raw]
    else:
        raise ValueError(f".standards-map.json.{field_name} must be a string or list of non-empty strings")
    out: list[str] = []
    for k in (*custom, *defaults):
        if k not in out:
            out.append(k)
    return tuple(out)


def _load_standards_field_map(standards_dir: Path) -> tuple[dict[str, Any], int]:
    """Load optional corpus-local .standards-map.json key overrides."""
    map_path = standards_dir / ".standards-map.json"
    if not map_path.is_file():
        return {
            "code_keys": _DEFAULT_CODE_KEYS,
            "title_keys": _DEFAULT_TITLE_KEYS,
            "verified_keys": _DEFAULT_VERIFIED_KEYS,
            "complete_keys": _DEFAULT_COMPLETE_KEYS,
            "clauses_keys": _DEFAULT_CLAUSES_KEYS,
            "clause_id_keys": _DEFAULT_CLAUSE_ID_KEYS,
            "verified_values": _DEFAULT_VERIFIED_VALUES,
            "unverified_values": _DEFAULT_UNVERIFIED_VALUES,
        }, 0
    raw = json.loads(map_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(".standards-map.json must be a JSON object")
    allowed_map_keys = {
        "code_keys", "title_keys", "verified_keys", "complete_keys",
        "clauses_keys", "clause_id_keys", "verified_values", "unverified_values",
    }
    _validate_allowed_keys(raw, allowed_map_keys, ".standards-map.json")
    v_vals = (
        frozenset(x.lower() for x in _coerce_key_list(raw["verified_values"], tuple(_DEFAULT_VERIFIED_VALUES), "verified_values"))
        if "verified_values" in raw else _DEFAULT_VERIFIED_VALUES
    )
    u_vals = (
        frozenset(x.lower() for x in _coerce_key_list(raw["unverified_values"], tuple(_DEFAULT_UNVERIFIED_VALUES), "unverified_values"))
        if "unverified_values" in raw else _DEFAULT_UNVERIFIED_VALUES
    )
    return {
        "code_keys": _coerce_key_list(raw.get("code_keys"), _DEFAULT_CODE_KEYS, "code_keys"),
        "title_keys": _coerce_key_list(raw.get("title_keys"), _DEFAULT_TITLE_KEYS, "title_keys"),
        "verified_keys": _coerce_key_list(raw.get("verified_keys"), _DEFAULT_VERIFIED_KEYS, "verified_keys"),
        "complete_keys": _coerce_key_list(raw.get("complete_keys"), _DEFAULT_COMPLETE_KEYS, "complete_keys"),
        "clauses_keys": _coerce_key_list(raw.get("clauses_keys"), _DEFAULT_CLAUSES_KEYS, "clauses_keys"),
        "clause_id_keys": _coerce_key_list(raw.get("clause_id_keys"), _DEFAULT_CLAUSE_ID_KEYS, "clause_id_keys"),
        "verified_values": v_vals,
        "unverified_values": u_vals,
    }, map_path.stat().st_mtime_ns


def _parse_yaml_scalar(raw: str) -> Any:
    v = raw.strip()
    if not v:
        return ""
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    low = v.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    return v


def _parse_simple_yaml_mapping(text: str) -> dict[str, Any]:
    """Pure-stdlib YAML subset parser (flat keys, frontmatter, and simple lists of scalars/mappings)."""
    try:
        import yaml  # type: ignore

        loaded = yaml.safe_load(text)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        pass
    out: dict[str, Any] = {}
    cur_list_key: str | None = None
    cur_item: dict[str, Any] | None = None
    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        if indent == 0 and ":" in line and not line.startswith("-"):
            k, rest = line.split(":", 1)
            key = k.strip().strip('"').strip("'")
            rest_s = rest.strip()
            if rest_s:
                out[key] = _parse_yaml_scalar(rest_s)
                cur_list_key = None
                cur_item = None
            else:
                out[key] = []
                cur_list_key = key
                cur_item = None
        elif cur_list_key is not None and line.startswith("-"):
            after = line[1:].strip()
            if ":" in after:
                k, rest = after.split(":", 1)
                cur_item = {k.strip().strip('"').strip("'"): _parse_yaml_scalar(rest)}
                out[cur_list_key].append(cur_item)
            elif after:
                out[cur_list_key].append(_parse_yaml_scalar(after))
                cur_item = None
        elif cur_list_key is not None and cur_item is not None and ":" in line:
            k, rest = line.split(":", 1)
            cur_item[k.strip().strip('"').strip("'")] = _parse_yaml_scalar(rest)
    return out


def _classify_flag_value(v: Any, fmap: dict[str, Any]) -> str:
    """Classify a non-None verification/completeness flag value as 'pos', 'neg', or 'unknown' (M3)."""
    if isinstance(v, bool):
        return "pos" if v else "neg"
    if isinstance(v, (int, float, Decimal)):
        if isinstance(v, float) and not math.isfinite(v):
            return "neg"
        if v == 0:
            return "neg"
        if v == 1:
            return "pos"
        return "unknown"
    if isinstance(v, str):
        low = v.strip().lower()
        if not low:
            return "unknown"
        if low in _DEFAULT_BOOL_FALSE_VALUES or low in fmap["unverified_values"]:
            return "neg"
        if low in fmap["verified_values"] or low in _DEFAULT_BOOL_TRUE_VALUES:
            return "pos"
        return "unknown"
    return "unknown"


def _infer_verified_status(doc: dict[str, Any], fmap: dict[str, Any]) -> str:
    """Resolve explicit verification status ('verified' | 'unverified' | 'file_present') with strict negative/unknown precedence (M3)."""
    pos = False
    neg = False
    for k in fmap["complete_keys"]:
        if k in doc and doc[k] is not None:
            cls = _classify_flag_value(doc[k], fmap)
            if cls != "pos":
                neg = True
    for k in fmap["verified_keys"]:
        if k not in doc or doc[k] is None:
            continue
        cls = _classify_flag_value(doc[k], fmap)
        if cls == "pos":
            pos = True
        else:
            # Explicit negative (False, 0, 0.0, "false", "0", "draft", ...) OR unrecognized non-null value
            # (e.g. verified: 2, verified: "maybe", verified: []) MUST block upgrading via status: "active"
            neg = True
    if neg:
        return "unverified"
    if pos:
        return "verified"
    return "file_present"


def _extract_clauses_from_mapping(doc: dict[str, Any], fmap: dict[str, Any]) -> set[str] | None:
    """Extract normalized clause IDs from flexible clause keys; returns None when document omits clauses."""
    for ck in fmap["clauses_keys"]:
        if ck not in doc or doc[ck] is None:
            continue
        raw = doc[ck]
        if isinstance(raw, list):
            ids: set[str] = set()
            for item in raw:
                if isinstance(item, str) and item.strip():
                    ids.add(_normalize_clause_id(item))
                elif isinstance(item, dict):
                    for idk in fmap["clause_id_keys"]:
                        val = item.get(idk)
                        if isinstance(val, (str, int)) and str(val).strip():
                            ids.add(_normalize_clause_id(str(val)))
                            break
            return ids
        if isinstance(raw, dict):
            return {_normalize_clause_id(str(k)) for k in raw.keys() if str(k).strip()}
    return None


def _parse_markdown_or_text_header(text: str, stem: str, fmap: dict[str, Any]) -> tuple[str, str, str, list[str]]:
    """Extract (canonical_code, title, verified_status, aliases) from Markdown/TXT frontmatter, heading, or stem."""
    fm: dict[str, Any] = {}
    body = text
    if text.startswith("---\n") or text.startswith("---\r\n"):
        parts = re.split(r"\r?\n---\r?\n", text[4:], maxsplit=1)
        if len(parts) == 2:
            fm = _parse_simple_yaml_mapping(parts[0])
            body = parts[1]

    verified_status = _infer_verified_status(fm, fmap) if fm else "file_present"
    code_raw: str | None = None
    title_raw: str | None = None
    aliases: list[str] = []

    for k in fmap["code_keys"]:
        v = fm.get(k)
        if isinstance(v, str) and v.strip():
            if code_raw is None:
                code_raw = v.strip()
            else:
                aliases.append(v.strip())
    for k in fmap["title_keys"]:
        v = fm.get(k)
        if isinstance(v, str) and v.strip():
            title_raw = v.strip()
            break

    first_heading: str | None = None
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            first_heading = s.lstrip("#").strip()
            break
        if first_heading is None:
            first_heading = s
            break

    if code_raw is None and first_heading:
        code_raw = first_heading
    if title_raw is None:
        title_raw = first_heading or stem
    if code_raw is None:
        code_raw = stem.replace("_", " ")
    aliases.append(stem.replace("_", " "))
    aliases.append(stem)
    return _normalize_standard_designation(code_raw), title_raw, verified_status, aliases


def _extract_clauses_from_text(text: str, is_markdown: bool) -> set[str] | None:
    body = text
    if text.startswith("---\n") or text.startswith("---\r\n"):
        parts = re.split(r"\r?\n---\r?\n", text[4:], maxsplit=1)
        if len(parts) == 2:
            body = parts[1]
    ids: set[str] = set()
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        if is_markdown and s.startswith("#"):
            m = _MD_HEADING_CLAUSE_RE.match(s)
            if m:
                ids.add(_normalize_clause_id(m.group(1)))
        else:
            m = _TXT_CLAUSE_RE.match(s)
            if m:
                cl = m.group(1) or m.group(2)
                if cl:
                    ids.add(_normalize_clause_id(cl))
    return ids if ids else None


def _parse_structured_entry(doc: dict[str, Any], fp: Path, fmt: str, fmap: dict[str, Any]) -> dict[str, Any] | None:
    """Build lightweight internal index record from a JSON/YAML mapping using flexible key aliases."""
    code_candidates: list[str] = []
    for k in fmap["code_keys"]:
        v = doc.get(k)
        if isinstance(v, str) and v.strip():
            code_candidates.append(v.strip())

    title_val: str | None = None
    for k in fmap["title_keys"]:
        v = doc.get(k)
        if isinstance(v, str) and v.strip():
            title_val = v.strip()
            break

    has_std_markers = bool(code_candidates) or any(
        k in doc for k in (*fmap["clauses_keys"], *fmap["verified_keys"], *fmap["title_keys"])
    )
    if not has_std_markers:
        return None

    primary_raw = code_candidates[0] if code_candidates else fp.stem.replace("_", " ")
    canonical_code = _normalize_standard_designation(primary_raw)
    if not canonical_code:
        return None
    verified_status = _infer_verified_status(doc, fmap)
    aliases = [*code_candidates[1:], fp.stem, fp.stem.replace("_", " ")]
    return {
        "path": fp,
        "filename": fp.name,
        "source_format": fmt,
        "canonical_code": canonical_code,
        "title": title_val or primary_raw,
        "verified_status": verified_status,
        "aliases": aliases,
    }


def _register_index_entry(
    entry: dict[str, Any],
    primary_idx: dict[str, list[dict[str, Any]]],
    compact_idx: dict[str, list[dict[str, Any]]],
    alias_idx: dict[str, list[dict[str, Any]]],
) -> None:
    p_key = entry["canonical_code"]
    if p_key:
        primary_idx.setdefault(p_key, []).append(entry)
        c_key = _compact_standard_key(p_key)
        if c_key:
            compact_idx.setdefault(c_key, []).append(entry)
        stripped = PAREN_SUFFIX_RE.sub("", p_key).strip()
        if stripped and stripped != p_key:
            alias_idx.setdefault(stripped, []).append(entry)
            sc_key = _compact_standard_key(stripped)
            if sc_key:
                alias_idx.setdefault(sc_key, []).append(entry)
    for raw_a in entry.get("aliases") or ():
        a_key = _normalize_standard_designation(raw_a)
        if a_key:
            alias_idx.setdefault(a_key, []).append(entry)
            ac_key = _compact_standard_key(a_key)
            if ac_key:
                alias_idx.setdefault(ac_key, []).append(entry)


def _parse_corpus_bytes(
    raw_bytes: bytes,
    fp: Path,
    fmap: dict[str, Any],
    *,
    include_clauses: bool = False,
) -> dict[str, Any] | None:
    """Parse a single byte snapshot into a normalized corpus record (single-snapshot consistency, M2)."""
    ext = fp.suffix.lower()
    entry: dict[str, Any] | None = None
    clauses_or_none: set[str] | None = None
    if ext == ".json":
        try:
            doc = json.loads(raw_bytes)
        except Exception:
            return None
        if isinstance(doc, dict):
            entry = _parse_structured_entry(doc, fp, "json", fmap)
            if entry is not None and include_clauses:
                clauses_or_none = _extract_clauses_from_mapping(doc, fmap)
    elif ext in (".yaml", ".yml"):
        try:
            doc = _parse_simple_yaml_mapping(raw_bytes.decode("utf-8", errors="replace"))
        except Exception:
            return None
        if isinstance(doc, dict):
            entry = _parse_structured_entry(doc, fp, "yaml", fmap)
            if entry is not None and include_clauses:
                clauses_or_none = _extract_clauses_from_mapping(doc, fmap)
    elif ext in (".md", ".txt"):
        txt = raw_bytes.decode("utf-8", errors="replace")
        fmt = "markdown" if ext == ".md" else "text"
        code, title, v_st, aliases = _parse_markdown_or_text_header(txt, fp.stem, fmap)
        if code:
            entry = {
                "path": fp,
                "filename": fp.name,
                "source_format": fmt,
                "canonical_code": code,
                "title": title,
                "verified_status": v_st,
                "aliases": aliases,
            }
            if include_clauses:
                clauses_or_none = _extract_clauses_from_text(txt, is_markdown=(fmt == "markdown"))
    elif ext == ".pdf":
        code = _normalize_standard_designation(fp.stem.replace("_", " "))
        if code:
            entry = {
                "path": fp,
                "filename": fp.name,
                "source_format": "pdf",
                "canonical_code": code,
                "title": fp.stem,
                "verified_status": "file_present",
                "aliases": [fp.stem],
            }
            clauses_or_none = None
    if entry is not None and include_clauses:
        entry = {
            **entry,
            "clause_ids_or_none": clauses_or_none,
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        }
    return entry


def load_standards_corpus_index(standards_dir: Path) -> dict[str, Any]:
    """Load a format-agnostic index over a heterogeneous standards directory with content-hash cache invalidation (M2)."""
    resolved = standards_dir.resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Standards corpus directory does not exist: {standards_dir}")
    fmap, _ = _load_standards_field_map(resolved)
    fmap_sig = tc.hash_canonical_json({
        k: sorted(v) if isinstance(v, frozenset) else list(v)
        for k, v in fmap.items()
    })
    all_files = sorted(
        p for p in resolved.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in _CORPUS_SUPPORTED_EXTS
    )

    primary_idx: dict[str, list[dict[str, Any]]] = {}
    compact_idx: dict[str, list[dict[str, Any]]] = {}
    alias_idx: dict[str, list[dict[str, Any]]] = {}
    indexed_count = 0
    format_counts: dict[str, int] = {}

    for fp in all_files:
        try:
            raw_bytes = fp.read_bytes()
        except OSError:
            continue
        digest = hashlib.sha256(raw_bytes).digest()
        ck = (str(fp), fmap_sig)
        cached = _STANDARDS_FILE_CACHE.get(ck)
        if cached is not None and cached[0] == digest:
            entry = cached[1]
        else:
            entry = _parse_corpus_bytes(raw_bytes, fp, fmap, include_clauses=False)
            _STANDARDS_FILE_CACHE[ck] = (digest, entry)

        if entry is None:
            continue
        indexed_count += 1
        format_counts[entry["source_format"]] = format_counts.get(entry["source_format"], 0) + 1
        _register_index_entry(entry, primary_idx, compact_idx, alias_idx)

    return {
        "indexed_count": indexed_count,
        "total_files_scanned": len(all_files),
        "format_counts": format_counts,
        "field_map": fmap,
        "primary": primary_idx,
        "compact": compact_idx,
        "alias": alias_idx,
    }


def _lookup_standard_in_corpus(
    index_obj: dict[str, Any],
    code: str,
) -> tuple[list[dict[str, Any]], str]:
    p_key = _normalize_standard_designation(code)
    c_key = _compact_standard_key(p_key)
    for bucket_name, key in (
        ("primary", p_key),
        ("compact", c_key),
        ("alias", p_key),
        ("alias", c_key),
    ):
        hits = index_obj[bucket_name].get(key)
        if hits:
            seen_p: set[Path] = set()
            uniq = []
            for h in hits:
                if h["path"] not in seen_p:
                    seen_p.add(h["path"])
                    uniq.append(h)
            return uniq, bucket_name
    return [], "none"


def _load_matched_record(entry: dict[str, Any], fmap: dict[str, Any]) -> dict[str, Any]:
    """Materialize the minimal §6 internal record from ONE byte snapshot (zero TOCTOU between status/clauses/sha256, M2)."""
    fp: Path = entry["path"]
    raw_bytes = fp.read_bytes()
    parsed = _parse_corpus_bytes(raw_bytes, fp, fmap, include_clauses=True)
    if parsed is None:
        raise ValueError(f"Matched standards file '{fp.name}' changed or became unparseable during verification")
    return {
        "canonical_code": parsed["canonical_code"],
        "title": parsed["title"],
        "verified_status": parsed["verified_status"],
        "clause_ids_or_none": parsed.get("clause_ids_or_none"),
        "source_file": parsed["filename"],
        "source_format": parsed["source_format"],
        "sha256": parsed["sha256"],
    }


def _check_standards_corpus(
    standards_dir: Path,
    doc_header: dict[str, str] | None,
    bom_rows: list[dict[str, Any]],
    standard_references: list[Any] | None,
    diffs: list[str],
    inconclusive_reasons: list[str],
) -> dict[str, Any]:
    """Format-agnostic verification of cited standards & optional clauses against --standards-dir / TRIAD_STANDARDS_DIR.

    Honesty invariant: emits 'reference_verified' / 'reference_file_present' confirming reference/clause existence
    with exact SHA-256 — never asserts automatic substantive technical compliance with the cited standard.
    """
    index_obj = load_standards_corpus_index(standards_dir)
    fmap = index_obj["field_map"]
    citations: list[tuple[str, str | None, str]] = []

    if doc_header and doc_header.get("designation_standard"):
        std_c, cl_c = _split_inline_standard_clause(doc_header["designation_standard"])
        citations.append((std_c, cl_c, "document_header.designation_standard"))

    for row in bom_rows:
        sref = row.get("standard_ref")
        sclause = row.get("standard_clause")
        pn = str(row.get("part_number", "")).strip()
        if sclause is not None and (not isinstance(sclause, str) or not sclause.strip()):
            raise ValueError(f"bom_items[{pn}].standard_clause must be a non-empty string or null")
        if sclause is not None and sref is None:
            raise ValueError(f"bom_items[{pn}].standard_clause requires 'standard_ref'")
        if sref is not None:
            if not isinstance(sref, str) or not sref.strip():
                raise ValueError(f"bom_items[{pn}].standard_ref must be a non-empty string")
            std_c, inline_cl = _split_inline_standard_clause(sref)
            eff_cl = sclause.strip() if isinstance(sclause, str) else inline_cl
            citations.append((std_c, eff_cl, f"bom_items[{pn}]"))

    if standard_references is not None:
        if not isinstance(standard_references, list):
            raise ValueError("'standard_references' must be a list of strings or {standard, clause, context} objects")
        for idx, item in enumerate(standard_references):
            if isinstance(item, str):
                if not item.strip():
                    raise ValueError(f"standard_references[{idx}] must be a non-empty string")
                std_c, cl_c = _split_inline_standard_clause(item)
                citations.append((std_c, cl_c, f"standard_references[{idx}]"))
            elif isinstance(item, dict):
                _validate_allowed_keys(item, {"standard", "clause", "context"}, f"standard_references[{idx}]")
                raw_s = item.get("standard")
                if not isinstance(raw_s, str) or not raw_s.strip():
                    raise ValueError(f"standard_references[{idx}].standard must be a non-empty string")
                raw_cl = item.get("clause")
                if raw_cl is not None and (not isinstance(raw_cl, str) or not raw_cl.strip()):
                    raise ValueError(f"standard_references[{idx}].clause must be a non-empty string or null")
                raw_ctx = item.get("context")
                if raw_ctx is not None and (not isinstance(raw_ctx, str) or not raw_ctx.strip()):
                    raise ValueError(f"standard_references[{idx}].context must be a non-empty string or null")
                std_c, inline_cl = _split_inline_standard_clause(raw_s)
                eff_cl = raw_cl.strip() if isinstance(raw_cl, str) else inline_cl
                ctx = raw_ctx.strip() if isinstance(raw_ctx, str) else f"standard_references[{idx}]"
                citations.append((std_c, eff_cl, ctx))
            else:
                raise ValueError(f"standard_references[{idx}] must be a string or object")

    results: list[dict[str, Any]] = []
    any_fail = False
    any_inconclusive = False
    any_file_present_only = False

    for std_code, clause_id, ctx in citations:
        hits, match_tier = _lookup_standard_in_corpus(index_obj, std_code)
        if not hits:
            any_fail = True
            diffs.append(f"Standard reference '{std_code}' ({ctx}) not found in external standards corpus.")
            results.append({
                "cited_standard": std_code,
                "cited_clause": clause_id,
                "context": ctx,
                "status": "not_found",
                "sha256": None,
            })
            continue

        verified_hits = [h for h in hits if h["verified_status"] == "verified"]
        present_hits = [h for h in hits if h["verified_status"] == "file_present"]
        if len(verified_hits) > 1:
            any_inconclusive = True
            cand_files = [h["filename"] for h in verified_hits]
            inconclusive_reasons.append(
                f"Ambiguous standards corpus match for '{std_code}' ({ctx}): multiple verified entries {cand_files}."
            )
            results.append({
                "cited_standard": std_code,
                "cited_clause": clause_id,
                "context": ctx,
                "status": "ambiguous_match",
                "candidates": cand_files,
                "sha256": None,
            })
            continue

        if len(verified_hits) == 1:
            chosen = verified_hits[0]
        elif len(present_hits) == 1:
            chosen = present_hits[0]
        elif len(present_hits) > 1:
            # Prefer structured/text over binary PDF when both sit side-by-side for the same standard
            rank = {"json": 0, "yaml": 1, "markdown": 2, "text": 3, "pdf": 4}
            present_hits.sort(key=lambda h: (rank.get(h["source_format"], 9), h["filename"]))
            chosen = present_hits[0]
        else:
            chosen = hits[0]

        rec_data = _load_matched_record(chosen, fmap)
        v_status = rec_data["verified_status"]
        clauses_set = rec_data["clause_ids_or_none"]

        clause_found: bool | None = None
        if clause_id is not None and clauses_set is not None:
            clause_found = _normalize_clause_id(clause_id) in clauses_set

        if clause_found is False:
            any_fail = True
            diffs.append(
                f"Clause '{clause_id}' not found in standard '{rec_data['canonical_code']}' "
                f"(file={rec_data['source_file']!r}, {ctx})."
            )
            ref_status = "clause_not_found"
        elif v_status == "unverified":
            any_inconclusive = True
            inconclusive_reasons.append(
                f"Standard '{std_code}' ({ctx}) matched unverified/incomplete corpus entry "
                f"'{rec_data['source_file']}'."
            )
            ref_status = "unverified_corpus_entry"
        elif clause_id is not None and clauses_set is None:
            any_inconclusive = True
            inconclusive_reasons.append(
                f"Standard '{std_code}' ({ctx}) matched '{rec_data['source_file']}' ({rec_data['source_format']}), "
                f"but clause '{clause_id}' could not be machine-verified (no parsed clause index; manual check required)."
            )
            ref_status = "clause_unverified"
        elif v_status == "verified":
            ref_status = "reference_verified"
        else:
            any_file_present_only = True
            ref_status = "reference_file_present"

        rec: dict[str, Any] = {
            "cited_standard": std_code,
            "cited_clause": clause_id,
            "context": ctx,
            "status": ref_status,
            "match_tier": match_tier,
            "canonical_code": rec_data["canonical_code"],
            "title": rec_data["title"],
            "verified_status": v_status,
            "source_file": rec_data["source_file"],
            "source_format": rec_data["source_format"],
            "sha256": rec_data["sha256"],
        }
        if clause_found is not None:
            rec["clause_found"] = clause_found
        if ref_status in ("reference_verified", "reference_file_present"):
            rec["compliance_note"] = (
                "Reference existence verified in external standards corpus only; "
                "substantive technical compliance requires human engineering verification."
            )
        results.append(rec)

    if not results:
        summary = "no_references_cited"
    elif any_fail:
        summary = "failed"
    elif any_inconclusive:
        summary = "incomplete"
    elif any_file_present_only:
        summary = "reference_file_present"
    else:
        summary = "reference_verified"

    return {
        "corpus_indexed_count": index_obj["indexed_count"],
        "format_counts": index_obj["format_counts"],
        "verification_scope": "reference_existence_only",
        "summary_status": summary,
        "references": results,
    }


def check_ssot_consistency(
    spec: dict[str, Any],
    baseline: dict[str, Any] | None = None,
    *,
    base_dir: Path | None = None,
    require_source_artifacts: bool = False,
    initial_release: bool = False,
    bom_csv_path: Path | None = None,
    standards_registry: dict[str, Any] | None = None,
    standards_dir: Path | None = None,
    input_sha256: str | None = None,
) -> dict[str, Any]:
    """Reconcile CAD, BOM, drawings, schematics, torques, ledger, ports, native sources & ECO baseline."""
    if not isinstance(spec, dict):
        raise ValueError("Specification must be a JSON object")
    allowed_top = {
        "document_header",
        "source_artifacts",
        "mass_rel_tol", "mass_abs_tol_kg", "mass_rollup_rel_tol", "mass_rollup_abs_tol_kg",
        "torque_abs_tol_nm", "length_abs_tol_mm", "require_drawing_material",
        "assembly_drawings",
        "cad_parts", "bom_items", "drawing_callouts", "schematic_designators",
        "bom_designators", "assembly_torques", "declared_total_mass_kg",
        "mass_ledger", "port_connections", "routed_lengths",
        "standard_references",
        "provenance",
    }
    _validate_allowed_keys(spec, allowed_top, "ssot_package")

    doc_header = _validate_document_header(spec.get("document_header"))
    top_prov = tc.validate_provenance_map(spec.get("provenance"), "ssot_package.provenance")
    assumed_params: list[str] = tc.find_agent_assumptions(top_prov)
    mass_rel_tol = _to_fraction(spec.get("mass_rel_tol", Fraction(1, 100)), "mass_rel_tol")
    mass_abs_tol = _to_fraction(spec.get("mass_abs_tol_kg", Fraction(2, 10000)), "mass_abs_tol_kg")
    default_rollup_rel = min(mass_rel_tol, Fraction(5, 1000))
    rollup_rel_tol = _to_fraction(spec.get("mass_rollup_rel_tol", default_rollup_rel), "mass_rollup_rel_tol")
    rollup_abs_tol = _to_fraction(spec.get("mass_rollup_abs_tol_kg", mass_abs_tol), "mass_rollup_abs_tol_kg")
    torque_tol = _to_fraction(spec.get("torque_abs_tol_nm", 0), "torque_abs_tol_nm")
    length_tol = _to_fraction(spec.get("length_abs_tol_mm", 0), "length_abs_tol_mm")
    req_drw_mat = _require_bool(spec.get("require_drawing_material", False), "require_drawing_material")
    if any(x < 0 for x in (mass_rel_tol, mass_abs_tol, rollup_rel_tol, rollup_abs_tol, torque_tol, length_tol)):
        raise ValueError("Tolerances must be >= 0")

    cad_rows = spec.get("cad_parts")
    bom_rows = spec.get("bom_items")
    if not isinstance(cad_rows, list) or not isinstance(bom_rows, list):
        raise ValueError("Both 'cad_parts' and 'bom_items' lists are required")
    if not cad_rows and not bom_rows:
        raise ValueError("'cad_parts' and 'bom_items' cannot both be empty")

    allowed_cad_keys = {"part_number", "qty", "mass_each_kg", "material", "length_mm", "provenance"}
    for ci, row in enumerate(cad_rows):
        if not isinstance(row, dict):
            raise ValueError(f"cad_parts[{ci}] must be an object")
        _validate_allowed_keys(row, allowed_cad_keys, f"cad_parts[{ci}]")
        if row.get("provenance") is not None:
            cp = tc.validate_provenance_map(row["provenance"], f"cad_parts[{ci}].provenance")
            assumed_params.extend(tc.find_agent_assumptions(cp, prefix=f"cad_parts[{row.get('part_number', ci)}]"))

    allowed_bom_keys = {
        "part_number", "balloon", "drawing_id", "parent_assembly",
        "definition_type", "envelope_dims_mm", "stock_spec", "subassembly_bom_ref",
        "qty", "uom", "mass_each_kg", "material", "material_family", "governing_size_mm",
        "standard_ref", "standard_clause", "length_mm", "torque_nm",
        "cad_status", "non_cad_consumable", "requires_designator",
        "fff_interchangeable", "fff_rationale", "notes", "provenance",
    }
    for bi, row in enumerate(bom_rows):
        if not isinstance(row, dict):
            raise ValueError(f"bom_items[{bi}] must be an object")
        _validate_allowed_keys(row, allowed_bom_keys, f"bom_items[{bi}]")
        if row.get("provenance") is not None:
            bp = tc.validate_provenance_map(row["provenance"], f"bom_items[{bi}].provenance")
            assumed_params.extend(tc.find_agent_assumptions(bp, prefix=f"bom_items[{row.get('part_number', bi)}]"))

    diffs: dict[str, list[str]] = {
        "duplicates": [],
        "cad_vs_bom": [],
        "hierarchy_and_definition": [],
        "mass_rollup": [],
        "bom_vs_drawing": [],
        "schematic_vs_bom": [],
        "assembly_torques": [],
        "ports_and_routing": [],
        "standards_registry": [],
        "standards_corpus": [],
        "fff_baseline_delta": [],
        "source_artifacts": [],
        "native_sources": [],
    }
    inconclusive_reasons: list[str] = []
    fff_signoffs: list[dict[str, str]] = []
    checked_sections = ["cad_vs_bom"]
    unchecked_sections: list[str] = []

    cad_by_pn = _index_unique(cad_rows, "part_number", "cad_parts", diffs["duplicates"])
    bom_by_pn = _index_unique(bom_rows, "part_number", "bom_items", diffs["duplicates"])

    # 1. CAD <-> BOM 1:1 reconciliation + hierarchy & definition_type checks
    cad_total_mass = Fraction(0)
    bom_modeled_mass = Fraction(0)
    bom_unmodeled_mass = Fraction(0)
    bom_consumable_mass = Fraction(0)
    unquantified_ar_items: list[str] = []
    ar_mass_allowance_items: list[str] = []
    missing_mass_items: list[str] = []
    cad_has_all_masses = True
    bom_has_all_required_masses = True
    bom_consumables_have_all_masses = True
    bom_meta: dict[str, dict[str, Any]] = {}

    for pn, c_row in sorted(cad_by_pn.items()):
        c_qty = _to_pos_int(c_row["qty"], f"cad_parts[{pn}].qty")
        if c_row.get("mass_each_kg") is not None:
            cm = _to_fraction(c_row["mass_each_kg"], f"cad_parts[{pn}].mass_each_kg")
            if cm < 0:
                raise ValueError(f"cad_parts[{pn}].mass_each_kg must be >= 0")
            cad_total_mass += c_qty * cm
        else:
            cad_has_all_masses = False
            missing_mass_items.append(f"cad_parts:{pn}")
        if pn not in bom_by_pn:
            diffs["cad_vs_bom"].append(f"Part '{pn}' present in CAD (qty={c_qty}) but missing from BOM.")

    parent_links: dict[str, str] = {}
    children_of: dict[str, list[str]] = {}
    top_doc_id = _header_doc_id(doc_header)
    bom_qty_classification: dict[str, dict[str, Any]] = {}

    for pn, b_row in sorted(bom_by_pn.items()):
        status = _resolve_cad_status(b_row, f"bom_items[{pn}]")
        uom = b_row.get("uom")
        if uom is not None and (not isinstance(uom, str) or not uom.strip()):
            raise ValueError(f"bom_items[{pn}].uom must be a non-empty string when provided")
        notes_val = b_row.get("notes")
        if notes_val is not None and not isinstance(notes_val, str):
            raise ValueError(f"bom_items[{pn}].notes must be a string or null")
        b_qty_val, is_ar, qty_kind, qty_milli, ar_just = _parse_bom_qty(
            b_row["qty"],
            status,
            uom,
            f"bom_items[{pn}]",
            notes=notes_val,
        )
        req_des = _require_bool(b_row.get("requires_designator", False), f"bom_items[{pn}].requires_designator")
        if "fff_interchangeable" in b_row:
            _require_bool(b_row["fff_interchangeable"], f"bom_items[{pn}].fff_interchangeable")

        def_type = b_row.get("definition_type")
        if def_type is not None:
            if not isinstance(def_type, str) or def_type not in DEFINITION_TYPES:
                raise ValueError(f"bom_items[{pn}].definition_type must be one of {sorted(DEFINITION_TYPES)}")
            if def_type == "inline_bom_dimensions":
                dims = b_row.get("envelope_dims_mm")
                stock = b_row.get("stock_spec")
                if not isinstance(dims, str) or not dims.strip():
                    diffs["hierarchy_and_definition"].append(
                        f"Part '{pn}' uses definition_type='inline_bom_dimensions' without non-empty 'envelope_dims_mm' "
                        "(prevents grouping differently sized non-drawn parts under one P/N)."
                    )
                if not isinstance(stock, str) or not stock.strip():
                    diffs["hierarchy_and_definition"].append(
                        f"Part '{pn}' uses definition_type='inline_bom_dimensions' without non-empty 'stock_spec'."
                    )

        parent_asm = b_row.get("parent_assembly")
        if parent_asm is not None:
            if not isinstance(parent_asm, str) or not parent_asm.strip():
                raise ValueError(f"bom_items[{pn}].parent_assembly must be a non-empty string")
            p_clean = parent_asm.strip()
            parent_links[pn] = p_clean
            children_of.setdefault(p_clean, []).append(pn)

        bom_meta[pn] = {
            "cad_status": status, "qty": b_qty_val, "is_ar": is_ar,
            "qty_kind": qty_kind, "qty_milli": qty_milli,
            "uom": uom, "requires_designator": req_des, "definition_type": def_type,
        }
        qty_export: str | int | float = (
            "AR" if is_ar else (int(b_qty_val) if isinstance(b_qty_val, Fraction) and b_qty_val.denominator == 1 else float(b_qty_val))
        )
        cls_rec: dict[str, Any] = {
            "cad_status": status,
            "qty_kind": qty_kind,
            "qty": qty_export,
            "qty_exact": "AR" if is_ar else str(b_row["qty"]),
            "qty_milli": qty_milli,
            "uom": uom.strip() if isinstance(uom, str) else None,
            "notes": notes_val.strip() if isinstance(notes_val, str) and notes_val.strip() else None,
        }
        if ar_just is not None:
            cls_rec["ar_justification"] = ar_just
        if b_row.get("mass_each_kg") is not None:
            cls_rec["mass_each_kg"] = float(_to_fraction(b_row["mass_each_kg"], f"bom_items[{pn}].mass_each_kg"))
        if qty_kind == "continuous_milli" and isinstance(b_qty_val, Fraction):
            cls_rec["qty_milli_rounded"] = (b_qty_val * 1000).denominator != 1
            if b_qty_val > 0 and qty_milli == 0:
                inconclusive_reasons.append(
                    f"Part '{pn}' positive fractional qty ({b_row['qty']}) rounds to 0 milli; use finer uom."
                )
        bom_qty_classification[pn] = cls_rec

        if is_ar:
            if b_row.get("mass_each_kg") is not None:
                bm = _to_fraction(b_row["mass_each_kg"], f"bom_items[{pn}].mass_each_kg")
                if bm < 0:
                    raise ValueError(f"bom_items[{pn}].mass_each_kg must be >= 0")
                # Addendum 1.2.1 §A3 (P1 #1 parity with EngCert): explicit numeric AR mass allowance counts ONCE (1 x mass_each_kg)
                bom_consumable_mass += bm
                ar_mass_allowance_items.append(pn)
            else:
                unquantified_ar_items.append(pn)
        elif b_row.get("mass_each_kg") is not None:
            bm = _to_fraction(b_row["mass_each_kg"], f"bom_items[{pn}].mass_each_kg")
            if bm < 0:
                raise ValueError(f"bom_items[{pn}].mass_each_kg must be >= 0")
            assert isinstance(b_qty_val, Fraction)
            m_contrib = b_qty_val * bm
            if status == "modeled":
                bom_modeled_mass += m_contrib
            elif status == "unmodeled_discrete":
                bom_unmodeled_mass += m_contrib
            elif status in ("bulk_consumable", "consumable"):
                bom_consumable_mass += m_contrib
        else:
            # Addendum 1.2.1 §A3 (M1): ANY quantitative (qty > 0) non-reference item — INCLUDING consumable/bulk_consumable —
            # with mass_each_kg: null MUST NEVER default to 0 kg!
            assert isinstance(b_qty_val, Fraction)
            if status in ("modeled", "unmodeled_discrete", "bulk_consumable", "consumable") and b_qty_val > 0:
                bom_has_all_required_masses = False
                missing_mass_items.append(f"bom_items:{pn}")
                if status in ("bulk_consumable", "consumable"):
                    bom_consumables_have_all_masses = False

        if pn not in cad_by_pn:
            if status == "modeled":
                diffs["cad_vs_bom"].append(
                    f"Part '{pn}' present in BOM (qty={b_row['qty']}) but missing from CAD (cad_status='modeled')."
                )
            continue

        if status != "modeled":
            diffs["cad_vs_bom"].append(
                f"Contradiction for '{pn}': part appears in cad_parts but BOM marks cad_status='{status}'."
            )
            continue

        c_row = cad_by_pn[pn]
        c_qty = _to_pos_int(c_row["qty"], f"cad_parts[{pn}].qty")
        if Fraction(c_qty) != b_qty_val:
            diffs["cad_vs_bom"].append(f"Qty mismatch for '{pn}': CAD={c_qty} vs BOM={b_row['qty']}.")

        c_mass, b_mass = c_row.get("mass_each_kg"), b_row.get("mass_each_kg")
        if (c_mass is None) != (b_mass is None):
            diffs["cad_vs_bom"].append(f"Mass specified on only one side for '{pn}': CAD={c_mass} vs BOM={b_mass}.")
        elif c_mass is not None and b_mass is not None:
            cm = _to_fraction(c_mass, f"cad_parts[{pn}].mass_each_kg")
            bm = _to_fraction(b_mass, f"bom_items[{pn}].mass_each_kg")
            if not _close_exact(cm, bm, mass_abs_tol, mass_rel_tol):
                diffs["cad_vs_bom"].append(
                    f"Mass mismatch for '{pn}': CAD={float(cm):.6g} kg vs BOM={float(bm):.6g} kg."
                )

        c_mat, b_mat = c_row.get("material"), b_row.get("material")
        if (c_mat is None) != (b_mat is None):
            diffs["cad_vs_bom"].append(f"Material specified on only one side for '{pn}': CAD={c_mat!r} vs BOM={b_mat!r}.")
        elif c_mat is not None and b_mat is not None:
            if _norm_str(c_mat) != _norm_str(b_mat):
                diffs["cad_vs_bom"].append(f"Material mismatch for '{pn}': CAD='{c_mat}' vs BOM='{b_mat}'.")

        c_len, b_len = c_row.get("length_mm"), b_row.get("length_mm")
        if (c_len is None) != (b_len is None):
            diffs["cad_vs_bom"].append(f"Length specified on only one side for '{pn}': CAD={c_len} vs BOM={b_len}.")
        elif c_len is not None and b_len is not None:
            cl = _to_fraction(c_len, f"cad_parts[{pn}].length_mm")
            bl = _to_fraction(b_len, f"bom_items[{pn}].length_mm")
            if abs(cl - bl) > length_tol:
                diffs["cad_vs_bom"].append(
                    f"Length mismatch for '{pn}': CAD={float(cl):.3g} mm vs BOM={float(bl):.3g} mm."
                )

    # Validate hierarchy references, cycles, and subassembly child BOMs
    if parent_links or any(m["definition_type"] is not None for m in bom_meta.values()):
        checked_sections.append("hierarchy_and_definition")
        for pn, parent in sorted(parent_links.items()):
            if parent != top_doc_id and parent not in bom_by_pn:
                diffs["hierarchy_and_definition"].append(
                    f"BOM item '{pn}' references unknown parent_assembly '{parent}'."
                )
            # Cycle detection
            seen_chain = {pn}
            cur = parent
            while cur in parent_links:
                if cur in seen_chain:
                    diffs["hierarchy_and_definition"].append(f"Cyclic parent_assembly chain involving '{pn}'.")
                    break
                seen_chain.add(cur)
                cur = parent_links[cur]
        for pn, m in sorted(bom_meta.items()):
            if m["definition_type"] == "assembly_drawing":
                has_kids = bool(children_of.get(pn))
                sub_ref = bom_by_pn[pn].get("subassembly_bom_ref")
                if not has_kids and (not isinstance(sub_ref, str) or not sub_ref.strip()):
                    diffs["hierarchy_and_definition"].append(
                        f"Subassembly '{pn}' (definition_type='assembly_drawing') has no child bom_items and no 'subassembly_bom_ref'."
                    )

    bom_total_mass = bom_modeled_mass + bom_unmodeled_mass + bom_consumable_mass

    # 2. Mass rollup consistency + optional mass_ledger
    missing_mass_items = sorted(set(missing_mass_items))
    if cad_has_all_masses and bom_has_all_required_masses:
        checked_sections.append("mass_rollup")
        if not _close_exact(cad_total_mass, bom_modeled_mass, rollup_abs_tol, rollup_rel_tol):
            diffs["mass_rollup"].append(
                f"Total modeled mass mismatch: CAD={float(cad_total_mass):.6g} kg vs "
                f"BOM(modeled)={float(bom_modeled_mass):.6g} kg."
            )
    else:
        unchecked_sections.append("mass_rollup")
        inconclusive_reasons.append(
            f"Mass rollup incomplete: missing mass_each_kg on quantitative part(s) {missing_mass_items} "
            f"(known partial BOM mass={float(bom_total_mass):.6g} kg; Addendum 1.2.1 §A3)."
        )

    if spec.get("declared_total_mass_kg") is not None:
        decl = _to_fraction(spec["declared_total_mass_kg"], "declared_total_mass_kg")
        if decl < 0:
            raise ValueError("declared_total_mass_kg must be >= 0")
        if not bom_has_all_required_masses:
            diffs["mass_rollup"].append(
                f"declared_total_mass_kg provided ({float(decl):.6g} kg), but quantitative BOM item(s) "
                f"{[x for x in missing_mass_items if x.startswith('bom_items:')]} omit mass_each_kg "
                f"(known partial BOM mass={float(bom_total_mass):.6g} kg; Addendum 1.2.1 §A3)."
            )
        elif not _close_exact(bom_total_mass, decl, rollup_abs_tol, rollup_rel_tol):
            diffs["mass_rollup"].append(
                f"Declared total mass {float(decl):.6g} kg != BOM rollup {float(bom_total_mass):.6g} kg."
            )

    mass_ledger_out: dict[str, Any] | None = None
    if spec.get("mass_ledger") is not None:
        ml = spec["mass_ledger"]
        if not isinstance(ml, dict):
            raise ValueError("'mass_ledger' must be an object")
        _validate_allowed_keys(
            ml,
            {
                "title_block_mass_kg", "rounding_tol_kg",
                "oem_datasheet_overrides_kg", "excluded_payload_or_tooling_kg",
                "unmodeled_discrete_kg", "fluids_or_consumables_kg", "notes",
            },
            "mass_ledger",
        )
        if "title_block_mass_kg" not in ml:
            raise ValueError("mass_ledger requires 'title_block_mass_kg'")
        tb_m = _to_fraction(ml["title_block_mass_kg"], "mass_ledger.title_block_mass_kg")
        r_tol = _to_fraction(ml.get("rounding_tol_kg", Fraction(1, 100)), "mass_ledger.rounding_tol_kg")
        oem_d = _to_fraction(ml.get("oem_datasheet_overrides_kg", 0), "mass_ledger.oem_datasheet_overrides_kg")
        excl = _to_fraction(ml.get("excluded_payload_or_tooling_kg", 0), "mass_ledger.excluded_payload_or_tooling_kg")
        unmod = (
            _to_fraction(ml["unmodeled_discrete_kg"], "mass_ledger.unmodeled_discrete_kg")
            if ml.get("unmodeled_discrete_kg") is not None
            else bom_unmodeled_mass
        )
        fluids = (
            _to_fraction(ml["fluids_or_consumables_kg"], "mass_ledger.fluids_or_consumables_kg")
            if ml.get("fluids_or_consumables_kg") is not None
            else bom_consumable_mass
        )
        if tb_m < 0 or r_tol < 0:
            raise ValueError("mass_ledger title_block_mass_kg and rounding_tol_kg must be >= 0")
        if "mass_ledger" not in checked_sections:
            checked_sections.append("mass_ledger")
        # P0-G2: explicit unmodeled_discrete_kg / fluids_or_consumables_kg CANNOT silently override BOM row sums!
        if ml.get("unmodeled_discrete_kg") is not None and abs(unmod - bom_unmodeled_mass) > r_tol:
            diffs["mass_rollup"].append(
                f"mass_ledger.unmodeled_discrete_kg ({float(unmod):.6g} kg) disagrees with BOM unmodeled_discrete sum "
                f"({float(bom_unmodeled_mass):.6g} kg; |delta| > tol {float(r_tol):g} kg)."
            )
        if ml.get("fluids_or_consumables_kg") is not None and abs(fluids - bom_consumable_mass) > r_tol:
            diffs["mass_rollup"].append(
                f"mass_ledger.fluids_or_consumables_kg ({float(fluids):.6g} kg) disagrees with BOM consumable sum "
                f"({float(bom_consumable_mass):.6g} kg; |delta| > tol {float(r_tol):g} kg)."
            )
        if not cad_has_all_masses or not bom_has_all_required_masses:
            inconclusive_reasons.append(
                f"mass_ledger cannot reconcile because quantitative CAD/BOM rows omit mass_each_kg: {missing_mass_items}."
            )
        else:
            reconciled = cad_total_mass + oem_d + excl + bom_unmodeled_mass + bom_consumable_mass
            delta = reconciled - tb_m
            mass_ledger_out = {
                "cad_dry_mass_kg": float(cad_total_mass),
                "reconciled_mass_kg": float(reconciled),
                "title_block_mass_kg": float(tb_m),
                "delta_kg": float(delta),
                "rounding_tol_kg": float(r_tol),
            }
            if abs(delta) > r_tol:
                diffs["mass_rollup"].append(
                    f"mass_ledger drift: cad_dry + adjustments = {float(reconciled):.6g} kg vs "
                    f"title_block_mass_kg = {float(tb_m):.6g} kg (|delta|={float(abs(delta)):.6g} > tol {float(r_tol):g} kg)."
                )

    # 3. BOM <-> Drawing balloon callouts (supporting optional drawing_id scope & assembly_drawings 0-balloon guard)
    if "drawing_callouts" in spec and spec["drawing_callouts"] is not None:
        checked_sections.append("bom_vs_drawing")
        drw_rows = spec["drawing_callouts"]
        if not isinstance(drw_rows, list):
            raise ValueError("'drawing_callouts' must be a list")
        allowed_drw_keys = {"drawing_id", "balloon", "part_number", "qty", "uom", "material", "length_mm", "torque_nm"}
        for di, drow in enumerate(drw_rows):
            if not isinstance(drow, dict):
                raise ValueError(f"drawing_callouts[{di}] must be an object")
            _validate_allowed_keys(drow, allowed_drw_keys, f"drawing_callouts[{di}]")

        use_drw_scope = any(r.get("drawing_id") is not None for r in drw_rows) or any(
            r.get("drawing_id") is not None for r in bom_rows
        )

        def _bkey(row: dict[str, Any]) -> str:
            bl = str(row["balloon"]).strip()
            if use_drw_scope and row.get("drawing_id") is not None:
                return f"{str(row['drawing_id']).strip()}::{bl}"
            return bl

        any_drw_mat = req_drw_mat or any(r.get("material") is not None for r in drw_rows)
        bom_by_balloon: dict[str, dict[str, Any]] = {}
        for r in bom_rows:
            if r.get("balloon") is None:
                diffs["bom_vs_drawing"].append(
                    f"BOM item '{r['part_number']}' has no balloon number while drawing_callouts are audited."
                )
                continue
            bk = _bkey(r)
            if bk in bom_by_balloon:
                diffs["duplicates"].append(f"Duplicate balloon '{bk}' in bom_items.")
            else:
                bom_by_balloon[bk] = r

        drw_by_balloon: dict[str, dict[str, Any]] = {}
        drw_counts_by_sheet: dict[str, int] = {}
        for i, drow in enumerate(drw_rows):
            if drow.get("balloon") is None or not str(drow["balloon"]).strip():
                raise ValueError(f"drawing_callouts[{i}] missing non-empty 'balloon'")
            bk = _bkey(drow)
            if bk in drw_by_balloon:
                diffs["duplicates"].append(f"Duplicate balloon '{bk}' in drawing_callouts.")
            else:
                drw_by_balloon[bk] = drow
            if drow.get("drawing_id") is not None:
                did = str(drow["drawing_id"]).strip()
                drw_counts_by_sheet[did] = drw_counts_by_sheet.get(did, 0) + 1

        if spec.get("assembly_drawings") is not None:
            asm_drws = spec["assembly_drawings"]
            if not isinstance(asm_drws, list) or not all(isinstance(x, str) and x.strip() for x in asm_drws):
                raise ValueError("'assembly_drawings' must be a list of non-empty drawing IDs")
            for did in asm_drws:
                if drw_counts_by_sheet.get(did.strip(), 0) == 0:
                    diffs["bom_vs_drawing"].append(
                        f"Assembly drawing '{did.strip()}' has 0 balloon callouts in drawing_callouts."
                    )

        for bl, b_row in sorted(bom_by_balloon.items()):
            if bl not in drw_by_balloon:
                diffs["bom_vs_drawing"].append(f"BOM balloon '{bl}' ({b_row['part_number']}) missing from drawing callouts.")
                continue
            d_row = drw_by_balloon[bl]
            pn = str(b_row["part_number"]).strip()
            if str(d_row.get("part_number", "")).strip() != pn:
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' P/N mismatch: BOM='{pn}' vs drawing='{d_row.get('part_number')}'."
                )
            b_qty_val = bom_meta[pn]["qty"]
            d_qty_val, _, d_qty_milli = _parse_drawing_qty(d_row["qty"], f"drawing_callouts[{bl}]")
            if isinstance(d_qty_val, Fraction) and d_qty_val > 0 and d_qty_milli == 0:
                inconclusive_reasons.append(
                    f"Drawing callout '{bl}' ({pn}) positive fractional qty ({d_row['qty']}) rounds to 0 milli; use finer uom."
                )
            if b_qty_val != d_qty_val:
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({pn}) qty mismatch: BOM={b_row['qty']} vs drawing={d_row['qty']}."
                )
            d_uom = d_row.get("uom")
            b_uom = bom_meta[pn]["uom"]
            if d_uom is not None:
                if not isinstance(d_uom, str) or not d_uom.strip():
                    raise ValueError(f"drawing_callouts[{bl}].uom must be a non-empty string")
                if b_uom is None or _norm_str(d_uom) != _norm_str(b_uom):
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) uom mismatch: BOM={b_uom!r} vs drawing={d_uom!r}."
                    )
            b_mat, d_mat = b_row.get("material"), d_row.get("material")
            if d_mat is not None:
                if b_mat is None:
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) material '{d_mat}' present on drawing but missing from BOM."
                    )
                elif _norm_str(b_mat) != _norm_str(d_mat):
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) material mismatch: BOM='{b_mat}' vs drawing='{d_mat}'."
                    )
            elif any_drw_mat and b_mat is not None:
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({pn}) material '{b_mat}' present in BOM but missing from drawing callout."
                )
            b_tq, d_tq = b_row.get("torque_nm"), d_row.get("torque_nm")
            if (b_tq is None) != (d_tq is None):
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({pn}) torque specified on only one side (BOM={b_tq}, drawing={d_tq})."
                )
            elif b_tq is not None and d_tq is not None:
                if abs(_to_fraction(b_tq, "bom.torque") - _to_fraction(d_tq, "drw.torque")) > torque_tol:
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) torque mismatch: BOM={b_tq} N*m vs drawing={d_tq} N*m."
                    )
            b_len, d_len = b_row.get("length_mm"), d_row.get("length_mm")
            if (b_len is None) != (d_len is None):
                diffs["bom_vs_drawing"].append(
                    f"Balloon '{bl}' ({pn}) length_mm specified on only one side (BOM={b_len}, drawing={d_len})."
                )
            elif b_len is not None and d_len is not None:
                if abs(_to_fraction(b_len, "bom.length") - _to_fraction(d_len, "drw.length")) > length_tol:
                    diffs["bom_vs_drawing"].append(
                        f"Balloon '{bl}' ({pn}) length mismatch: BOM={b_len} mm vs drawing={d_len} mm."
                    )

        for bl, d_row in sorted(drw_by_balloon.items()):
            if bl not in bom_by_balloon:
                diffs["bom_vs_drawing"].append(f"Drawing balloon '{bl}' ({d_row.get('part_number')}) missing from BOM.")
    else:
        unchecked_sections.append("bom_vs_drawing")
        if spec.get("assembly_drawings"):
            diffs["bom_vs_drawing"].append("assembly_drawings declared without 'drawing_callouts'.")

    # 4. Schematic <-> BOM designators (range expansion + product/external_support scope + requires_designator)
    req_des_pns = sorted(pn for pn, m in bom_meta.items() if m["requires_designator"])
    has_sch_section = spec.get("schematic_designators") is not None or spec.get("bom_designators") is not None
    if has_sch_section or req_des_pns:
        checked_sections.append("schematic_vs_bom")
        sch_rows = spec.get("schematic_designators")
        bdes_rows = spec.get("bom_designators")
        if not has_sch_section:
            diffs["schematic_vs_bom"].append(
                f"BOM item(s) {req_des_pns} set requires_designator=true, but schematic_designators / bom_designators are missing."
            )
            sch_rows, bdes_rows = [], []
        else:
            sch_rows = sch_rows or []
            bdes_rows = bdes_rows or []
        if not isinstance(sch_rows, list) or not isinstance(bdes_rows, list):
            raise ValueError("'schematic_designators' and 'bom_designators' must be lists")

        def _expand_des_rows(rows: list[dict[str, Any]], label: str) -> dict[str, tuple[str, str]]:
            out_map: dict[str, tuple[str, str]] = {}
            for i, row in enumerate(rows):
                if not isinstance(row, dict):
                    raise ValueError(f"{label}[{i}] must be an object")
                _validate_allowed_keys(row, {"designator", "part_number", "scope"}, f"{label}[{i}]")
                raw_d = row.get("designator")
                raw_p = row.get("part_number")
                sc = row.get("scope", "product")
                if not isinstance(raw_d, str) or not raw_d.strip():
                    raise ValueError(f"{label}[{i}] missing non-empty 'designator'")
                if not isinstance(raw_p, str) or not raw_p.strip():
                    raise ValueError(f"{label}[{i}] missing non-empty 'part_number'")
                if not isinstance(sc, str) or sc not in DESIGNATOR_SCOPES:
                    raise ValueError(f"{label}[{i}].scope must be one of {sorted(DESIGNATOR_SCOPES)}")
                for expanded_d in _expand_designator_token(raw_d, f"{label}[{i}]"):
                    if expanded_d in out_map:
                        diffs["duplicates"].append(f"Duplicate designator '{expanded_d}' in {label}.")
                    else:
                        out_map[expanded_d] = (raw_p.strip(), sc)
            return out_map

        sch_by_des = _expand_des_rows(sch_rows, "schematic_designators")
        bom_by_des = _expand_des_rows(bdes_rows, "bom_designators")

        counts_by_pn: dict[str, int] = {}
        for des, (s_pn, s_scope) in sorted(sch_by_des.items()):
            if s_scope == "external_support":
                if des in bom_by_des and bom_by_des[des][0] != s_pn:
                    diffs["schematic_vs_bom"].append(
                        f"External-support designator '{des}' P/N mismatch: schematic='{s_pn}' vs BOM='{bom_by_des[des][0]}'."
                    )
                continue
            counts_by_pn[s_pn] = counts_by_pn.get(s_pn, 0) + 1
            if des not in bom_by_des:
                diffs["schematic_vs_bom"].append(f"Schematic designator '{des}' ({s_pn}) missing from bom_designators.")
            else:
                b_pn, b_scope = bom_by_des[des]
                if b_pn != s_pn:
                    diffs["schematic_vs_bom"].append(
                        f"Designator '{des}' P/N mismatch: schematic='{s_pn}' vs BOM='{b_pn}'."
                    )
                if b_scope != s_scope:
                    diffs["schematic_vs_bom"].append(
                        f"Designator '{des}' scope mismatch: schematic='{s_scope}' vs BOM='{b_scope}'."
                    )
            if s_pn not in bom_by_pn:
                diffs["schematic_vs_bom"].append(
                    f"Schematic designator '{des}' references P/N '{s_pn}' absent from bom_items."
                )

        for des, (b_pn, b_scope) in sorted(bom_by_des.items()):
            if b_scope == "external_support":
                continue
            if des not in sch_by_des:
                diffs["schematic_vs_bom"].append(f"BOM designator '{des}' ({b_pn}) missing from schematic.")

        for pn, sch_count in sorted(counts_by_pn.items()):
            if pn in bom_by_pn and not bom_meta[pn]["is_ar"]:
                if Fraction(sch_count) != bom_meta[pn]["qty"]:
                    diffs["schematic_vs_bom"].append(
                        f"Designator count mismatch for '{pn}': schematic has {sch_count} instance(s), BOM qty={bom_by_pn[pn]['qty']}."
                    )

        for pn in req_des_pns:
            if has_sch_section:
                sch_count = counts_by_pn.get(pn, 0)
                if sch_count == 0:
                    diffs["schematic_vs_bom"].append(
                        f"BOM item '{pn}' has requires_designator=true but zero entries in schematic_designators."
                    )
                elif not bom_meta[pn]["is_ar"] and Fraction(sch_count) != bom_meta[pn]["qty"]:
                    if not any(f"'{pn}'" in msg for msg in diffs["schematic_vs_bom"]):
                        diffs["schematic_vs_bom"].append(
                            f"Designator count mismatch for '{pn}': schematic has {sch_count}, BOM qty={bom_by_pn[pn]['qty']}."
                        )
    else:
        unchecked_sections.append("schematic_vs_bom")

    # 5. Assembly-manual fastener/torque cross-check (bidirectional + lube_or_locker_pn)
    if spec.get("assembly_torques") is not None:
        checked_sections.append("assembly_torques")
        at_rows = spec["assembly_torques"]
        if not isinstance(at_rows, list):
            raise ValueError("'assembly_torques' must be a list")
        allowed_at_keys = {"part_number", "qty", "torque_nm", "lube_or_locker_pn", "friction_condition", "k_factor_assumed"}
        for ai, arow in enumerate(at_rows):
            if not isinstance(arow, dict):
                raise ValueError(f"assembly_torques[{ai}] must be an object")
            _validate_allowed_keys(arow, allowed_at_keys, f"assembly_torques[{ai}]")
        at_by_pn = _index_unique(at_rows, "part_number", "assembly_torques", diffs["duplicates"])
        for pn, a_row in sorted(at_by_pn.items()):
            if pn not in bom_by_pn:
                diffs["assembly_torques"].append(f"Assembly torque entry '{pn}' missing from BOM.")
                continue
            b_row = bom_by_pn[pn]
            if a_row.get("qty") is None:
                diffs["assembly_torques"].append(f"Assembly torque entry '{pn}' omits 'qty'.")
            else:
                aq = _to_nonneg_int(a_row["qty"], f"assembly_torques[{pn}].qty")
                if bom_meta[pn]["is_ar"] or Fraction(aq) != bom_meta[pn]["qty"]:
                    diffs["assembly_torques"].append(
                        f"Fastener count mismatch for '{pn}': assembly_torques={aq} vs BOM={b_row['qty']}."
                    )
            a_tq, b_tq = a_row.get("torque_nm"), b_row.get("torque_nm")
            if (a_tq is None) != (b_tq is None):
                diffs["assembly_torques"].append(
                    f"Torque specified on only one side for '{pn}': assembly={a_tq} vs BOM={b_tq}."
                )
            elif a_tq is not None and b_tq is not None:
                atq = _to_fraction(a_tq, "assembly.torque")
                btq = _to_fraction(b_tq, "bom.torque")
                if abs(atq - btq) > torque_tol:
                    diffs["assembly_torques"].append(
                        f"Torque mismatch for '{pn}': assembly={float(atq):.4g} N*m vs BOM={float(btq):.4g} N*m."
                    )
            elif a_tq is None and b_tq is None:
                diffs["assembly_torques"].append(f"Assembly torque entry '{pn}' has no torque_nm value.")

            if "lube_or_locker_pn" in a_row and a_row["lube_or_locker_pn"] is not None:
                lpn = a_row["lube_or_locker_pn"]
                if not isinstance(lpn, str) or not lpn.strip():
                    raise ValueError(f"assembly_torques[{pn}].lube_or_locker_pn must be a non-empty string")
                if lpn.strip() not in bom_by_pn:
                    diffs["assembly_torques"].append(
                        f"Assembly torque '{pn}' calls out lube_or_locker_pn='{lpn.strip()}' missing from bom_items."
                    )
            if "friction_condition" in a_row and a_row["friction_condition"] is not None:
                fc = a_row["friction_condition"]
                if not isinstance(fc, str) or not fc.strip():
                    raise ValueError(f"assembly_torques[{pn}].friction_condition must be a non-empty string")
            if "k_factor_assumed" in a_row and a_row["k_factor_assumed"] is not None:
                kf = _to_fraction(a_row["k_factor_assumed"], f"assembly_torques[{pn}].k_factor_assumed")
                if kf <= 0:
                    raise ValueError(f"assembly_torques[{pn}].k_factor_assumed must be > 0")

        for pn, b_row in sorted(bom_by_pn.items()):
            if b_row.get("torque_nm") is not None and pn not in at_by_pn:
                diffs["assembly_torques"].append(
                    f"Torque-controlled BOM item '{pn}' ({b_row['torque_nm']} N*m) is missing from assembly_torques."
                )
    else:
        tq_bom_pns = sorted(pn for pn, r in bom_by_pn.items() if r.get("torque_nm") is not None)
        if tq_bom_pns:
            checked_sections.append("assembly_torques")
            diffs["assembly_torques"].append(
                f"BOM contains torque-controlled item(s) {tq_bom_pns}, but 'assembly_torques' is missing or null."
            )
        else:
            unchecked_sections.append("assembly_torques")

    # 6. Optional port cardinality & routed cable/tube length balance
    if spec.get("port_connections") is not None or spec.get("routed_lengths") is not None:
        checked_sections.append("ports_and_routing")
        for pi, pc in enumerate(spec.get("port_connections") or []):
            if not isinstance(pc, dict):
                raise ValueError(f"port_connections[{pi}] must be an object")
            _validate_allowed_keys(pc, {"manifold_or_connector_id", "port_capacity", "connected_ids"}, f"port_connections[{pi}]")
            mid = pc.get("manifold_or_connector_id")
            if not isinstance(mid, str) or not mid.strip():
                raise ValueError(f"port_connections[{pi}] requires non-empty 'manifold_or_connector_id'")
            cap = _to_nonneg_int(pc.get("port_capacity"), f"port_connections[{mid}].port_capacity")
            conns = pc.get("connected_ids")
            if not isinstance(conns, list) or not all(isinstance(x, str) and x.strip() for x in conns):
                raise ValueError(f"port_connections[{mid}].connected_ids must be a list of non-empty strings")
            if len(set(conns)) != len(conns):
                diffs["ports_and_routing"].append(f"Port manifold/connector '{mid}' has duplicate connected_ids.")
            if len(conns) > cap:
                diffs["ports_and_routing"].append(
                    f"Port overflow on '{mid}': {len(conns)} connected device(s) exceed port_capacity {cap}."
                )
        for ri, rl in enumerate(spec.get("routed_lengths") or []):
            if not isinstance(rl, dict):
                raise ValueError(f"routed_lengths[{ri}] must be an object")
            _validate_allowed_keys(rl, {"part_number", "routed_length_m", "min_slack_factor"}, f"routed_lengths[{ri}]")
            rpn = rl.get("part_number")
            if not isinstance(rpn, str) or not rpn.strip():
                raise ValueError(f"routed_lengths[{ri}] requires non-empty 'part_number'")
            rlen = _to_fraction(rl.get("routed_length_m"), f"routed_lengths[{rpn}].routed_length_m")
            sfac = _to_fraction(rl.get("min_slack_factor", 1), f"routed_lengths[{rpn}].min_slack_factor")
            if rlen < 0 or sfac < 1:
                raise ValueError(f"routed_lengths[{rpn}]: require routed_length_m >= 0 and min_slack_factor >= 1")
            if rpn not in bom_by_pn:
                diffs["ports_and_routing"].append(f"Routed cable/tube '{rpn}' missing from bom_items.")
            elif bom_meta[rpn]["is_ar"]:
                inconclusive_reasons.append(
                    f"Routed length for '{rpn}' cannot be verified against BOM qty='AR' (unquantified purchase length)."
                )
            else:
                bom_q = bom_meta[rpn]["qty"]
                assert isinstance(bom_q, Fraction)
                uom_raw = bom_by_pn[rpn].get("uom")
                uom_key = _norm_str(uom_raw) if isinstance(uom_raw, str) and uom_raw.strip() else ""
                if uom_key not in LENGTH_UOM_TO_M:
                    inconclusive_reasons.append(
                        f"Routed cable/tube '{rpn}' BOM uom={uom_raw!r} is missing or not a recognized length unit "
                        f"({sorted(LENGTH_UOM_TO_M)}); cannot compare against routed_length_m."
                    )
                else:
                    bom_len_m = bom_q * LENGTH_UOM_TO_M[uom_key]
                    req_len = rlen * sfac
                    if bom_len_m < req_len:
                        diffs["ports_and_routing"].append(
                            f"Under-ordered length for '{rpn}': BOM {float(bom_q):.4g} {uom_raw} "
                            f"({float(bom_len_m):.4g} m) < required {float(req_len):.4g} m "
                            f"(routed {float(rlen):.4g} m * slack {float(sfac):g})."
                        )

    # 7. Optional external standards registry & pluggable standards corpus checks
    if standards_registry is not None:
        checked_sections.append("standards_registry")
        _check_standards_registry(standards_registry, bom_rows, diffs["standards_registry"])

    standards_corpus_out: dict[str, Any] | None = None
    if standards_dir is not None:
        checked_sections.append("standards_corpus")
        standards_corpus_out = _check_standards_corpus(
            standards_dir,
            doc_header,
            bom_rows,
            spec.get("standard_references"),
            diffs["standards_corpus"],
            inconclusive_reasons,
        )

    # 8. Optional baseline FFF interchangeability delta check + fail-closed non-initial revision guard
    base_header: dict[str, str] | None = None
    if baseline is not None:
        if not isinstance(baseline, dict) or not isinstance(baseline.get("bom_items"), list) or not baseline["bom_items"]:
            raise ValueError("Baseline SSOT must be a JSON object with a non-empty 'bom_items' list")
        _validate_allowed_keys(baseline, allowed_top, "baseline")
        if baseline.get("cad_parts") is not None and not isinstance(baseline["cad_parts"], list):
            raise ValueError("baseline.cad_parts must be a list")
        # P0-07: validate baseline provenance (agent_assumption in baseline MUST block clean PASS!)
        if baseline.get("provenance") is not None:
            b_top_p = tc.validate_provenance_map(baseline["provenance"], "baseline.provenance")
            assumed_params.extend(tc.find_agent_assumptions(b_top_p, prefix="baseline"))
        for bci, bcrow in enumerate(baseline.get("cad_parts") or []):
            if not isinstance(bcrow, dict):
                raise ValueError(f"baseline.cad_parts[{bci}] must be an object")
            _to_pos_int(bcrow.get("qty"), f"baseline.cad_parts[{bci}].qty")
            if bcrow.get("provenance") is not None:
                bcp = tc.validate_provenance_map(bcrow["provenance"], f"baseline.cad_parts[{bci}].provenance")
                assumed_params.extend(tc.find_agent_assumptions(bcp, prefix=f"baseline.cad_parts[{bcrow.get('part_number', bci)}]"))
        for bbi, bbrow in enumerate(baseline["bom_items"]):
            if not isinstance(bbrow, dict):
                raise ValueError(f"baseline.bom_items[{bbi}] must be an object")
            b_st = _resolve_cad_status(bbrow, f"baseline.bom_items[{bbi}]")
            b_q_val, _, b_q_kind, b_q_milli, _ = _parse_bom_qty(
                bbrow.get("qty"), b_st, bbrow.get("uom"), f"baseline.bom_items[{bbi}]", notes=bbrow.get("notes")
            )
            if b_q_kind == "continuous_milli" and isinstance(b_q_val, Fraction) and b_q_val > 0 and b_q_milli == 0:
                inconclusive_reasons.append(
                    f"Baseline BOM item '{bbrow.get('part_number', bbi)}' positive fractional qty ({bbrow.get('qty')}) rounds to 0 milli; use finer uom."
                )
            if bbrow.get("provenance") is not None:
                bbp = tc.validate_provenance_map(bbrow["provenance"], f"baseline.bom_items[{bbi}].provenance")
                assumed_params.extend(tc.find_agent_assumptions(bbp, prefix=f"baseline.bom_items[{bbrow.get('part_number', bbi)}]"))
        checked_sections.append("fff_baseline_delta")
        base_header = _validate_document_header(baseline.get("document_header"))
        cur_doc = _header_doc_id(doc_header)
        base_doc = _header_doc_id(base_header)
        cur_rev = doc_header.get("revision") if doc_header else None
        base_rev = base_header.get("revision") if base_header else None
        if not cur_doc or not base_doc:
            diffs["fff_baseline_delta"].append(
                "Baseline ECO check requires non-empty document_header.doc_id (or document_id) on both current and baseline SSOT packages."
            )
        elif cur_doc != base_doc:
            diffs["fff_baseline_delta"].append(
                f"Baseline doc_id mismatch: baseline='{base_doc}' vs current='{cur_doc}'."
            )
        if not cur_rev or not base_rev:
            diffs["fff_baseline_delta"].append(
                "Baseline ECO check requires non-empty document_header.revision on both current and baseline SSOT packages."
            )
        elif cur_rev.strip().upper() == base_rev.strip().upper():
            diffs["fff_baseline_delta"].append(
                f"Self-baseline rejected: baseline revision '{base_rev}' equals current revision '{cur_rev}'."
            )
        base_dups: list[str] = []
        base_by_pn = _index_unique(baseline["bom_items"], "part_number", "baseline.bom_items", base_dups)
        if base_dups:
            raise ValueError(f"Invalid baseline BOM: {'; '.join(base_dups)}")
        fff_mass_abs = Fraction(2, 10000)
        fff_mass_rel = Fraction(5, 1000)
        for pn, b_row in sorted(bom_by_pn.items()):
            if pn not in base_by_pn:
                continue
            prev = base_by_pn[pn]
            changed_fields: list[str] = []

            prev_status = _resolve_cad_status(prev, f"baseline.bom_items[{pn}]")
            cur_status = bom_meta[pn]["cad_status"]
            if prev_status != cur_status:
                changed_fields.append(f"cad_status ({prev_status} -> {cur_status})")

            p_mat, c_mat = prev.get("material"), b_row.get("material")
            if (p_mat is None) != (c_mat is None) or (
                p_mat is not None and c_mat is not None and _norm_str(p_mat) != _norm_str(c_mat)
            ):
                changed_fields.append(f"material ({p_mat!r} -> {c_mat!r})")

            p_uom, c_uom = prev.get("uom"), b_row.get("uom")
            if (p_uom is None) != (c_uom is None) or (
                p_uom is not None and c_uom is not None and _norm_str(p_uom) != _norm_str(c_uom)
            ):
                changed_fields.append(f"uom ({p_uom!r} -> {c_uom!r})")

            p_std, c_std = prev.get("standard_ref"), b_row.get("standard_ref")
            if (p_std is None) != (c_std is None) or (
                p_std is not None and c_std is not None and _norm_str(p_std) != _norm_str(c_std)
            ):
                changed_fields.append(f"standard_ref ({p_std!r} -> {c_std!r})")

            p_len, c_len = prev.get("length_mm"), b_row.get("length_mm")
            if (p_len is None) != (c_len is None):
                changed_fields.append(f"length_mm ({p_len} -> {c_len})")
            elif p_len is not None and c_len is not None:
                if abs(_to_fraction(p_len, "base.len") - _to_fraction(c_len, "cur.len")) > length_tol:
                    changed_fields.append(f"length_mm ({p_len} -> {c_len})")

            p_m, c_m = prev.get("mass_each_kg"), b_row.get("mass_each_kg")
            if (p_m is None) != (c_m is None):
                changed_fields.append(f"mass_each_kg ({p_m} -> {c_m})")
            elif p_m is not None and c_m is not None:
                pm_f = _to_fraction(p_m, "base.mass")
                cm_f = _to_fraction(c_m, "cur.mass")
                if abs(cm_f - pm_f) > max(fff_mass_abs, fff_mass_rel * abs(pm_f)):
                    changed_fields.append(f"mass_each_kg ({float(pm_f):.6g} -> {float(cm_f):.6g})")

            p_tq, c_tq = prev.get("torque_nm"), b_row.get("torque_nm")
            if (p_tq is None) != (c_tq is None):
                changed_fields.append(f"torque_nm ({p_tq} -> {c_tq})")
            elif p_tq is not None and c_tq is not None:
                if abs(_to_fraction(p_tq, "base.torque") - _to_fraction(c_tq, "cur.torque")) > torque_tol:
                    changed_fields.append(f"torque_nm ({p_tq} -> {c_tq})")

            if changed_fields:
                fff_ok = (
                    _require_bool(b_row["fff_interchangeable"], f"bom_items[{pn}].fff_interchangeable")
                    if "fff_interchangeable" in b_row
                    else False
                )
                rationale = b_row.get("fff_rationale")
                if fff_ok:
                    if not isinstance(rationale, str) or not rationale.strip():
                        diffs["fff_baseline_delta"].append(
                            f"Part '{pn}' sets fff_interchangeable=true for delta [{', '.join(changed_fields)}] "
                            "without a non-empty 'fff_rationale'."
                        )
                    else:
                        fff_signoffs.append({
                            "part_number": pn,
                            "deltas": ", ".join(changed_fields),
                            "fff_rationale": rationale.strip(),
                        })
                else:
                    diffs["fff_baseline_delta"].append(
                        f"Unchanged P/N '{pn}' modified across baseline [{', '.join(changed_fields)}]: "
                        "assign a new P/N if two-way FFF interchangeability is broken, or record "
                        "fff_interchangeable=true with fff_rationale."
                    )
    else:
        unchecked_sections.append("fff_baseline_delta")
        rev_str = doc_header.get("revision") if doc_header else None
        if rev_str and rev_str.strip().upper() not in INITIAL_REVISIONS and not initial_release:
            inconclusive_reasons.append(
                f"Non-initial revision '{rev_str}' audited without --baseline <prev_ssot.json> "
                "(provide previous release SSOT for FFF delta audit or pass --initial-release)."
            )

    tabular_diff_count = sum(len(v) for k, v in diffs.items() if k not in ("source_artifacts", "native_sources"))
    if tabular_diff_count > 0:
        tabular_status = "FAIL"
    elif inconclusive_reasons:
        tabular_status = "INCONCLUSIVE"
    else:
        tabular_status = "PASS"

    # 9. SHA-256 source_artifacts + declarative extract_checks + upstream_step_sha256 + optional --bom-csv
    resolved_base = Path(base_dir).resolve() if base_dir is not None else Path.cwd()
    verified_artifacts: dict[str, dict[str, Any]] = {}
    native_checks_out: dict[str, Any] = {}
    sa_raw = spec.get("source_artifacts")
    provenance_status = "unpinned_json_only"
    verified_shas: dict[str, str] = {}
    parsed_json_artifacts: dict[str, tuple[str, Any]] = {}

    if sa_raw is not None:
        if not isinstance(sa_raw, dict) or not sa_raw:
            raise ValueError("'source_artifacts' must be a non-empty object mapping role -> {path, sha256, ...}")
        checked_sections.append("source_artifacts")
        any_missing = False
        any_mismatch = False
        for role, info in sorted(sa_raw.items()):
            if not isinstance(role, str) or not role.strip():
                raise ValueError("source_artifacts keys must be non-empty strings")
            if not isinstance(info, dict):
                raise ValueError(f"source_artifacts.{role} must be an object with 'path' and 'sha256'")
            _validate_allowed_keys(
                info,
                {"path", "sha256", "upstream_step_sha256_path", "extract_checks", "cad_mass_props_sync"},
                f"source_artifacts.{role}",
            )
            rel_p = info.get("path")
            exp_sha = info.get("sha256")
            if not isinstance(rel_p, str) or not rel_p.strip():
                raise ValueError(f"source_artifacts.{role}.path must be a non-empty string")
            if not isinstance(exp_sha, str) or not SHA256_RE.fullmatch(exp_sha.strip()):
                raise ValueError(f"source_artifacts.{role}.sha256 must be a 64-character hex SHA-256 digest")
            p_obj = Path(rel_p.strip())
            full_p = p_obj if p_obj.is_absolute() else (resolved_base / p_obj)
            if not full_p.is_file():
                any_missing = True
                inconclusive_reasons.append(f"source_artifacts.{role} file not found on disk: {rel_p.strip()}")
                verified_artifacts[role] = {
                    "path": rel_p.strip(), "expected_sha256": exp_sha.strip().lower(), "status": "missing",
                }
            else:
                raw_bytes = full_p.read_bytes()
                act_sha = hashlib.sha256(raw_bytes).hexdigest()
                if act_sha != exp_sha.strip().lower():
                    any_mismatch = True
                    diffs["source_artifacts"].append(
                        f"source_artifacts.{role} ('{rel_p.strip()}') SHA-256 mismatch: "
                        f"expected {exp_sha.strip().lower()}, actual {act_sha}."
                    )
                    verified_artifacts[role] = {
                        "path": rel_p.strip(),
                        "expected_sha256": exp_sha.strip().lower(),
                        "actual_sha256": act_sha,
                        "status": "hash_mismatch",
                    }
                else:
                    verified_shas[role] = act_sha
                    verified_artifacts[role] = {
                        "path": rel_p.strip(), "sha256": act_sha, "status": "verified",
                    }
                    if (
                        info.get("upstream_step_sha256_path")
                        or info.get("extract_checks")
                        or info.get("cad_mass_props_sync")
                    ):
                        if full_p.suffix.lower() == ".json":
                            parsed_json_artifacts[role] = (rel_p.strip(), _loads_exact(raw_bytes.decode("utf-8")))
                        else:
                            parsed_json_artifacts[role] = (rel_p.strip(), full_p)

        # Evaluate cross-file extract_checks, upstream_step_sha256_path & cad_mass_props_sync
        cad_step_sha = verified_shas.get("cad_step")
        # S1: if baseline carries a cad_step SHA-256 identical to current while modeled CAD parts changed -> FAIL!
        if baseline is not None and cad_step_sha is not None:
            b_sa = baseline.get("source_artifacts") if isinstance(baseline.get("source_artifacts"), dict) else None
            b_step_sha = (
                str(b_sa["cad_step"].get("sha256", "")).strip().lower()
                if b_sa and isinstance(b_sa.get("cad_step"), dict)
                else None
            )
            if b_step_sha and b_step_sha == cad_step_sha:
                b_cad_raw = baseline.get("cad_parts") if isinstance(baseline.get("cad_parts"), list) else []
                b_cad_sig = sorted(
                    (str(r.get("part_number", "")).strip(), str(r.get("qty")), str(r.get("mass_each_kg")))
                    for r in b_cad_raw
                    if isinstance(r, dict)
                )
                c_cad_sig = sorted(
                    (str(r.get("part_number", "")).strip(), str(r.get("qty")), str(r.get("mass_each_kg")))
                    for r in cad_rows
                )
                if b_cad_sig != c_cad_sig:
                    diffs["source_artifacts"].append(
                        f"Stale cad_step: current source_artifacts.cad_step sha256 ({cad_step_sha[:12]}...) "
                        "is identical to baseline cad_step despite modeled cad_parts changes across revisions."
                    )

        for role, info in sorted(sa_raw.items()):
            if role not in parsed_json_artifacts:
                continue
            rel_p, obj = parsed_json_artifacts[role]
            if info.get("upstream_step_sha256_path"):
                if "native_sources" not in checked_sections:
                    checked_sections.append("native_sources")
                if cad_step_sha is None:
                    inconclusive_reasons.append(
                        f"source_artifacts.{role}.upstream_step_sha256_path requires verified source_artifacts.cad_step."
                    )
                elif not isinstance(obj, (dict, list)):
                    raise ValueError(f"source_artifacts.{role}: upstream_step_sha256_path requires a JSON artifact")
                else:
                    up_path = str(info["upstream_step_sha256_path"])
                    try:
                        got_sha = str(_resolve_json_path(obj, up_path)).strip().lower()
                    except KeyError as exc:
                        diffs["native_sources"].append(f"source_artifacts.{role} missing upstream SHA path {up_path!r}: {exc}")
                    else:
                        if got_sha != cad_step_sha:
                            diffs["native_sources"].append(
                                f"Stale derived report '{role}' ({rel_p}): {up_path}={got_sha[:12]}... "
                                f"!= current cad_step sha256={cad_step_sha[:12]}..."
                            )

            if info.get("cad_mass_props_sync"):
                _require_bool(info["cad_mass_props_sync"], f"source_artifacts.{role}.cad_mass_props_sync")
                if info["cad_mass_props_sync"]:
                    if "native_sources" not in checked_sections:
                        checked_sections.append("native_sources")
                    if not isinstance(obj, dict) or "parts" not in obj:
                        raise ValueError(f"source_artifacts.{role}: cad_mass_props_sync expects cad_dfa_audit --export-mass-props JSON")
                    mp_sha_raw = obj.get("step_sha256")
                    if cad_step_sha is None:
                        inconclusive_reasons.append(
                            f"cad_mass_props_sync ({role}): source_artifacts.cad_step is required to verify mass-props STEP provenance."
                        )
                    elif not isinstance(mp_sha_raw, str) or not mp_sha_raw.strip():
                        inconclusive_reasons.append(
                            f"cad_mass_props_sync ({role}): mass-props JSON missing required 'step_sha256' (re-export via cad_dfa_audit.py --export-mass-props)."
                        )
                    else:
                        mp_sha = mp_sha_raw.strip().lower()
                        if not SHA256_RE.fullmatch(mp_sha):
                            diffs["native_sources"].append(
                                f"cad_mass_props_sync ({role}): malformed step_sha256 {mp_sha_raw!r} (expected 64-hex SHA-256)."
                            )
                        elif mp_sha != cad_step_sha:
                            diffs["native_sources"].append(
                                f"Stale mass-props export ({role}): step_sha256={mp_sha[:12]}... "
                                f"!= current cad_step sha256={cad_step_sha[:12]}..."
                            )
                    exp_count = sum(_to_nonneg_int(c["qty"], "cad.qty") for c in cad_rows)
                    got_count = int(obj.get("part_count", len(obj["parts"])))
                    if got_count != exp_count:
                        diffs["native_sources"].append(
                            f"CAD body-count drift ({role}): STEP export has {got_count} part(s) vs cad_parts total qty {exp_count}."
                        )
                    if obj.get("total_mass_kg") is None:
                        inconclusive_reasons.append(
                            f"cad_mass_props_sync ({role}): STEP export has total_mass_kg=null (re-export with --densities-json)."
                        )
                    elif cad_has_all_masses:
                        mp_mass = _to_fraction(obj["total_mass_kg"], "cad_mass_props.total_mass_kg")
                        if not _close_exact(mp_mass, cad_total_mass, rollup_abs_tol, rollup_rel_tol):
                            diffs["native_sources"].append(
                                f"CAD mass drift ({role}): STEP export total_mass_kg={float(mp_mass):.6g} kg "
                                f"vs cad_parts={float(cad_total_mass):.6g} kg."
                            )
                    # P0-07: propagate any agent_assumption density/mass provenance from synced CAD mass-props export!
                    if isinstance(obj.get("assumed_parameters"), list):
                        for ap in obj["assumed_parameters"]:
                            if isinstance(ap, str) and ap.strip():
                                assumed_params.append(f"{role}.{ap.strip()}")
                    if isinstance(obj.get("parts"), dict):
                        for mp_pn, mp_info in sorted(obj["parts"].items()):
                            if isinstance(mp_info, dict) and isinstance(mp_info.get("provenance"), dict):
                                mp_prov = tc.validate_provenance_map(mp_info["provenance"], f"{role}.parts[{mp_pn}].provenance")
                                assumed_params.extend(tc.find_agent_assumptions(mp_prov, prefix=f"{role}.parts[{mp_pn}]"))

            for ci, chk in enumerate(info.get("extract_checks") or []):
                if "native_sources" not in checked_sections:
                    checked_sections.append("native_sources")
                if not isinstance(chk, dict):
                    raise ValueError(f"source_artifacts.{role}.extract_checks[{ci}] must be an object")
                _validate_allowed_keys(
                    chk, {"json_path", "expected", "abs_tol", "rel_tol"}, f"source_artifacts.{role}.extract_checks[{ci}]"
                )
                jpath = chk.get("json_path")
                if not isinstance(jpath, str) or not jpath.strip() or "expected" not in chk:
                    raise ValueError(f"source_artifacts.{role}.extract_checks[{ci}] requires 'json_path' and 'expected'")
                if not isinstance(obj, (dict, list)):
                    raise ValueError(f"source_artifacts.{role}: extract_checks requires a JSON artifact")
                try:
                    actual_v = _resolve_json_path(obj, jpath)
                except KeyError as exc:
                    diffs["native_sources"].append(f"source_artifacts.{role}: missing path {jpath!r} ({exc}).")
                    continue
                exp_v = chk["expected"]
                if isinstance(exp_v, str) or isinstance(actual_v, str):
                    if str(actual_v).strip() != str(exp_v).strip():
                        diffs["native_sources"].append(
                            f"Cross-file mismatch in {role}.{jpath}: file={actual_v!r} vs expected={exp_v!r}."
                        )
                else:
                    af = _to_fraction(actual_v, f"{role}.{jpath}")
                    ef = _to_fraction(exp_v, f"{role}.expected")
                    at = _to_fraction(chk.get("abs_tol", 0), "abs_tol")
                    rt = _to_fraction(chk.get("rel_tol", 0), "rel_tol")
                    if not _close_exact(af, ef, at, rt):
                        diffs["native_sources"].append(
                            f"Cross-file numeric drift in {role}.{jpath}: file={float(af):.6g} vs expected={float(ef):.6g}."
                        )

        if any_mismatch:
            provenance_status = "hash_mismatch"
        elif any_missing:
            provenance_status = "missing_artifact"
        else:
            provenance_status = "artifact_hashed"
    else:
        unchecked_sections.append("source_artifacts")
        if require_source_artifacts:
            inconclusive_reasons.append(
                "--require-source-artifacts active: SSOT JSON has no SHA-256 pinned 'source_artifacts'."
            )

    if bom_csv_path is not None:
        if "native_sources" not in checked_sections:
            checked_sections.append("native_sources")
        native_checks_out["bom_csv"] = _check_bom_csv_against_bom(
            bom_csv_path, bom_by_pn, bom_meta, mass_abs_tol, mass_rel_tol, diffs["native_sources"]
        )

    assumed_params = tc.dedupe_strings(assumed_params)
    assumption_lims = tc.assumption_limitations(assumed_params)
    if assumption_lims:
        inconclusive_reasons.extend(assumption_lims)

    total_diffs = sum(len(v) for v in diffs.values())
    if total_diffs > 0:
        status = "FAIL"
    elif inconclusive_reasons:
        status = "INCONCLUSIVE"
    else:
        status = "PASS"

    open_limitations = tc.dedupe_strings(list(inconclusive_reasons))
    in_sha = input_sha256 or tc.hash_canonical_json(spec)
    cad_sha = verified_shas.get("cad_step")
    revision_val = doc_header.get("revision") if doc_header else None

    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": status,
        "tabular_consistency_status": tabular_status,
        "provenance_status": provenance_status,
        "verification_boundary": VERIFICATION_BOUNDARY,
        "document_header": doc_header,
        "total_discrepancies": total_diffs,
        "checked_sections": checked_sections,
        "unchecked_sections": unchecked_sections,
        "inconclusive_reasons": inconclusive_reasons,
        "open_limitations": open_limitations,
        "verified_source_artifacts": verified_artifacts,
        "cad_total_mass_kg": float(cad_total_mass) if cad_has_all_masses else None,
        "bom_total_mass_kg": float(bom_total_mass) if bom_has_all_required_masses else None,
        "bom_known_partial_mass_kg": float(bom_total_mass),
        "bom_modeled_mass_kg": float(bom_modeled_mass) if bom_has_all_required_masses else None,
        "bom_unmodeled_discrete_mass_kg": float(bom_unmodeled_mass) if bom_has_all_required_masses else None,
        "bom_consumable_mass_kg": float(bom_consumable_mass) if bom_consumables_have_all_masses else None,
        "missing_mass_items": missing_mass_items,
        "bom_qty_classification": bom_qty_classification,
        "unquantified_ar_items": sorted(unquantified_ar_items),
        "ar_mass_allowance_items": sorted(ar_mass_allowance_items),
        "fff_interchangeability_signoffs": fff_signoffs,
        "discrepancies": diffs,
    }
    if assumed_params:
        out["assumed_parameters"] = assumed_params
    if mass_ledger_out is not None:
        out["mass_ledger"] = mass_ledger_out
    if native_checks_out:
        out["native_source_checks"] = native_checks_out
    if standards_corpus_out is not None:
        out["standards_corpus_checks"] = standards_corpus_out
    return tc.attach_triad_envelope(
        out,
        check_type="ssot_bom",
        input_sha256=in_sha,
        cad_sha256=cad_sha,
        revision=revision_val,
        modes_checked=[],
        checked_items=checked_sections,
        skipped_checks=unchecked_sections,
        open_limitations=open_limitations,
    )


def _self_test() -> int:
    clean = {
        "document_header": {"doc_id": "ASSY-001", "revision": "A", "designation_standard": "ASME Y14.44"},
        "cad_parts": [
            {"part_number": "HSG-01", "qty": 1, "mass_each_kg": Decimal("1.2"), "material": "Al 6061-T6"},
            {"part_number": "SHCS-M6x20", "qty": 6, "mass_each_kg": Decimal("0.008"), "length_mm": 20},
        ],
        "bom_items": [
            {"part_number": "HSG-01", "balloon": "1", "qty": 1, "mass_each_kg": Decimal("1.2"), "material": "al 6061-t6"},
            {"part_number": "SHCS-M6x20", "balloon": "2", "qty": 6, "mass_each_kg": Decimal("0.008"), "length_mm": 20, "torque_nm": Decimal("9.5")},
            {"part_number": "HTR-10", "balloon": "3", "qty": 4, "mass_each_kg": Decimal("0.01"), "cad_status": "unmodeled_discrete", "requires_designator": True},
            {"part_number": "LOCK-MED-243", "balloon": "4", "qty": "AR", "uom": "mL", "cad_status": "bulk_consumable"},
        ],
        "drawing_callouts": [
            {"balloon": "1", "part_number": "HSG-01", "qty": 1, "material": "Al 6061-T6"},
            {"balloon": "2", "part_number": "SHCS-M6x20", "qty": 6, "length_mm": 20, "torque_nm": Decimal("9.5")},
            {"balloon": "3", "part_number": "HTR-10", "qty": 4},
            {"balloon": "4", "part_number": "LOCK-MED-243", "qty": "AR", "uom": "mL"},
        ],
        "schematic_designators": [
            {"designator": "EK4.1-EK4.4", "part_number": "HTR-10"},
            {"designator": "PSU-BENCH", "part_number": "EXT-PSU", "scope": "external_support"},
        ],
        "bom_designators": [{"designator": "EK4.1-EK4.4", "part_number": "HTR-10"}],
        "assembly_torques": [
            {"part_number": "SHCS-M6x20", "qty": 6, "torque_nm": Decimal("9.5"), "lube_or_locker_pn": "LOCK-MED-243"}
        ],
        "declared_total_mass_kg": Decimal("1.288"),
        "mass_ledger": {"title_block_mass_kg": Decimal("1.29"), "rounding_tol_kg": Decimal("0.01")},
    }
    assert check_ssot_consistency(clean)["status"] == "PASS"

    # Non-initial revision B without baseline fails closed as INCONCLUSIVE
    rev_b = copy.deepcopy(clean)
    rev_b["document_header"]["revision"] = "B"
    assert check_ssot_consistency(rev_b)["status"] == "INCONCLUSIVE"
    assert check_ssot_consistency(rev_b, baseline=clean)["status"] == "PASS"

    # inline_bom_dimensions without dimensions fails
    bad_inline = copy.deepcopy(clean)
    bad_inline["bom_items"][0]["definition_type"] = "inline_bom_dimensions"
    assert check_ssot_consistency(bad_inline)["status"] == "FAIL"

    # Baseline FFF delta under unchanged P/N fails without fff_interchangeable sign-off
    mut = copy.deepcopy(clean)
    mut["document_header"]["revision"] = "B"
    mut["cad_parts"][0]["mass_each_kg"] = Decimal("1.35")
    mut["bom_items"][0]["mass_each_kg"] = Decimal("1.35")
    mut["declared_total_mass_kg"] = Decimal("1.438")
    mut["mass_ledger"]["title_block_mass_kg"] = Decimal("1.44")
    assert check_ssot_consistency(mut, baseline=clean)["status"] == "FAIL"

    print("OK: ssot_bom_check self-test passed (tiered mass, ledger, ranges/scope, inline-dims, FFF baseline gate).")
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
            check_type="ssot_bom",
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
    p = _SilentArgParser(
        description="1:1 SSOT reconciliation across CAD, BOM, drawings, schematics, native sources & ECO baseline."
    )
    p.add_argument("--input", default=None, help="JSON SSOT package file (or '-' for stdin)")
    p.add_argument("--print-schema", action="store_true", help="Print the Draft 2020-12 JSON Schema and exit 0")
    p.add_argument("--baseline", default=None, help="Optional previous-release SSOT JSON for FFF delta audit")
    p.add_argument(
        "--initial-release",
        action="store_true",
        help="Explicitly mark a non-initial revision label as having no prior baseline",
    )
    p.add_argument("--base-dir", default=None, help="Base directory for resolving relative source_artifacts paths")
    p.add_argument(
        "--require-source-artifacts",
        action="store_true",
        help="Fail closed (INCONCLUSIVE) unless source_artifacts pins local files with verified SHA-256 digests",
    )
    p.add_argument("--bom-csv", type=Path, default=None, help="External tabular BOM CSV file to reconcile 1:1 with bom_items")
    p.add_argument(
        "--standards-registry",
        type=Path,
        default=None,
        help="External pluggable standards-registry JSON for checking bom_items[].standard_ref status/size/material",
    )
    p.add_argument(
        "--standards-dir",
        type=Path,
        default=None,
        help="External format-agnostic standards directory (JSON/YAML/MD/TXT/PDF + optional .standards-map.json; or TRIAD_STANDARDS_DIR)",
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
            return _emit_error(ns.json, "INVALID_ARGS", "Provide --input <ssot.json|-> or --print-schema")
        if ns.input == "-":
            text = sys.stdin.read()
            base_dir = Path(ns.base_dir) if ns.base_dir else Path.cwd()
        else:
            in_path = Path(ns.input)
            text = in_path.read_text(encoding="utf-8")
            base_dir = Path(ns.base_dir) if ns.base_dir else in_path.resolve().parent
        raw = _loads_exact(text)
        base_raw = _loads_exact(Path(ns.baseline).read_text(encoding="utf-8")) if ns.baseline else None
        reg_raw = _loads_exact(ns.standards_registry.read_text(encoding="utf-8")) if ns.standards_registry else None
        eff_standards_dir: Path | None = ns.standards_dir
        if eff_standards_dir is None:
            env_std_dir = os.environ.get("TRIAD_STANDARDS_DIR", "").strip()
            if env_std_dir:
                eff_standards_dir = Path(env_std_dir)
        if ns.bom_csv is not None and not ns.bom_csv.is_file():
            raise FileNotFoundError(f"BOM CSV file does not exist: {ns.bom_csv}")
        payload = check_ssot_consistency(
            raw,
            baseline=base_raw,
            base_dir=base_dir,
            require_source_artifacts=bool(ns.require_source_artifacts),
            initial_release=bool(ns.initial_release),
            bom_csv_path=ns.bom_csv,
            standards_registry=reg_raw,
            standards_dir=eff_standards_dir,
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
        print(f"STATUS: {payload['status']} (discrepancies={payload['total_discrepancies']})")
        for group, items in payload["discrepancies"].items():
            for msg in items:
                print(f"  - [{group}] {msg}")
        for msg in payload.get("inconclusive_reasons", []):
            print(f"  - [inconclusive] {msg}")
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())

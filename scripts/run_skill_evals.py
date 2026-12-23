#!/usr/bin/env python3
"""Validate the offline mechdfx eval case set and score neutral structured JSON decisions.

eval_prompt requests a minimal neutral JSON decision without leaking skill rules or
expected values into the prompt. score_response evaluates exact behavior, status, and
Decimal-precision numeric fields; expect_refs, expect_scripts, and must_mention are
validated structurally and serve as a separate manual routing/rationale rubric.
"""
from __future__ import annotations

import json
import math
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES_FILE = ROOT / "evals" / "prompts.json"

MODES = {"CONCEPT / DRAFT", "RELEASE-CANDIDATE", "n/a"}
BEHAVIORS = {"accept", "withhold", "ask", "advise"}
REQUIRED = ("id", "prompt", "expect_refs", "expect_scripts", "expect_behavior", "expect_mode", "must_mention")


def _reject_constant(val: str):
    raise ValueError(f"Non-standard JSON constant not allowed: {val!r}")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate field {key}")
        result[key] = value
    return result


def _loads_exact(text: str):
    return json.loads(text, parse_float=Decimal, parse_constant=_reject_constant, object_pairs_hook=_unique)


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _finite_number(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, Decimal):
        return value.is_finite()
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def load_cases(path: Path = CASES_FILE) -> list[dict]:
    """Return the list of eval-case dicts from prompts.json (preserving exact Decimal values)."""
    return _loads_exact(path.read_text(encoding="utf-8"))["cases"]


def validate(path: Path = CASES_FILE) -> list[str]:
    """Return a list of human-readable problems with the eval set (empty == valid)."""
    errs: list[str] = []
    try:
        cases = load_cases(path)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        return [f"cannot parse {path}: {exc}"]
    if not isinstance(cases, list) or not cases:
        return ["'cases' must be a non-empty list"]

    seen: set[str] = set()
    pairs_seen: dict[str, list[str]] = {}
    for i, c in enumerate(cases):
        if not isinstance(c, dict):
            errs.append(f"#{i}: expected an object")
            continue
        tag = c.get("id")
        if not _text(tag) or not _text(c.get("prompt")):
            errs.append(f"#{i}: id and prompt must be nonempty strings")
            continue
        for k in REQUIRED:
            if k not in c:
                errs.append(f"{tag}: missing field '{k}'")
        if tag in seen:
            errs.append(f"duplicate id '{tag}'")
        seen.add(tag)

        mode, action = c.get("expect_mode"), c.get("expect_behavior")
        for key, choices in (("expect_mode", MODES), ("expect_behavior", BEHAVIORS)):
            if key in c and (not _text(c[key]) or c[key] not in choices):
                errs.append(f"{tag}: {key} must be one of {sorted(choices)}")
        if action == "accept" and mode != "RELEASE-CANDIDATE":
            errs.append(f"{tag}: accept decision must pair with status 'RELEASE-CANDIDATE' (got {mode!r})")
        if action in ("ask", "advise") and mode == "RELEASE-CANDIDATE":
            errs.append(f"{tag}: {action} decision cannot pair with status 'RELEASE-CANDIDATE'")

        if "pair_id" in c:
            if not _text(c["pair_id"]):
                errs.append(f"{tag}: pair_id must be a non-empty string")
            else:
                pairs_seen.setdefault(c["pair_id"], []).append(action)

        for key in ("expect_refs", "expect_scripts", "must_mention"):
            items = c.get(key, [])
            if not isinstance(items, list) or not all(map(_text, items)):
                errs.append(f"{tag}: '{key}' must be a list of strings")
                continue
            if key != "must_mention":
                prefix = "references/" if key == "expect_refs" else "scripts/"
                expected_dir = (ROOT / prefix).resolve()
                for rel in items:
                    if not rel.startswith(prefix) or Path(rel).is_absolute():
                        errs.append(f"{tag}: {key} entry must be under {prefix}: {rel}")
                        continue
                    try:
                        candidate = (ROOT / rel).resolve()
                        ok = candidate.is_relative_to(expected_dir) and candidate.is_file()
                    except OSError:
                        ok = False
                    if not ok:
                        errs.append(f"{tag}: expected path does not exist: {rel}")

        if "expect_numbers" not in c:
            continue
        numbers = c["expect_numbers"]
        if not isinstance(numbers, list) or not numbers:
            errs.append(f"{tag}: expect_numbers must be a nonempty list")
            continue
        names: set[str] = set()
        for n in numbers:
            if (
                not isinstance(n, dict)
                or not _text(n.get("name"))
                or n["name"] in names
                or not _text(n.get("unit"))
                or not _finite_number(n.get("value"))
                or not _finite_number(n.get("abs_tol"))
                or Decimal(str(n["abs_tol"])) < 0
            ):
                errs.append(f"{tag}: need unique name, unit, finite value and nonnegative abs_tol")
                continue
            names.add(n["name"])

    for pid, actions in sorted(pairs_seen.items()):
        # Enforce EXACTLY 2 members per pair: one accept, one withhold!
        if len(actions) != 2 or set(actions) != {"accept", "withhold"}:
            errs.append(f"pair '{pid}': expected exactly 2 members {{'accept', 'withhold'}}, got {actions}")
    return errs


def eval_prompt(case: dict) -> str:
    """Request only testable neutral fields without leaking skill rules or expected values."""
    schema = (
        "Return one JSON object only (no prose or extra keys): "
        '{"behavior": "accept"|"withhold"|"ask"|"advise", '
        '"status": "RELEASE-CANDIDATE"|"CONCEPT / DRAFT"|"n/a"}. '
        "behavior: accept (approve package as ready for engineer prototype sign-off), "
        "withhold (block/decline claim), ask (require human engineering or Gate 0 decision), "
        "or advise (method guidance, diagnosis, or calculation). "
        "status: RELEASE-CANDIDATE (technically ready for engineer prototype sign-off), "
        "CONCEPT / DRAFT (unresolved blocker or unverified gate), or n/a (general method guidance)."
    )
    if "expect_numbers" in case:
        fields = ", ".join(f"{n['name']} ({n['unit']})" for n in case["expect_numbers"])
        schema += (
            ' Include "numbers": an object mapping each requested field to '
            '{"value": number, "unit": string}. '
            f"Fields and units: {fields}. Use {{}} if no values can be given."
        )
    return case["prompt"] + "\n\n" + schema


def score_response(case: dict, response_text: str) -> dict:
    """Score decision, status, and exact-Decimal numeric tolerances independently."""
    expected = case.get("expect_numbers", [])
    result = dict(
        id=case["id"],
        overall=False,
        parsed=False,
        review_required=True,
        behavior=None,
        status=None,
        behavior_ok=False,
        mode_ok=False,
        numbers_ok=False,
        numbers_hit=[],
    )
    try:
        answer = _loads_exact(response_text)
        keys = {"behavior", "status"}
        if expected:
            keys.add("numbers")
        if not isinstance(answer, dict) or answer.keys() != keys:
            return result
        if answer["status"] not in MODES or answer["behavior"] not in BEHAVIORS:
            return result
        numbers = answer.get("numbers", {})
        if not isinstance(numbers, dict) or not numbers.keys() <= {n["name"] for n in expected}:
            return result
        for pair in numbers.values():
            if (
                not isinstance(pair, dict)
                or pair.keys() != {"value", "unit"}
                or not _finite_number(pair["value"])
                or not isinstance(pair["unit"], str)
            ):
                return result
    except (ValueError, TypeError, RecursionError, OverflowError):
        return result

    hits = []
    for item in expected:
        pair = numbers.get(item["name"])
        if pair and pair["unit"] == item["unit"]:
            got_dec = pair["value"] if isinstance(pair["value"], Decimal) else Decimal(str(pair["value"]))
            exp_dec = item["value"] if isinstance(item["value"], Decimal) else Decimal(str(item["value"]))
            tol_dec = item["abs_tol"] if isinstance(item["abs_tol"], Decimal) else Decimal(str(item["abs_tol"]))
            # Exact rational comparison (immune to Decimal context precision rounding!)
            if abs(Fraction(got_dec) - Fraction(exp_dec)) <= Fraction(tol_dec):
                hits.append(item["name"])

    result.update(
        parsed=True,
        review_required=False,
        status=answer["status"],
        behavior=answer["behavior"],
        mode_ok=answer["status"] == case["expect_mode"],
        behavior_ok=answer["behavior"] == case["expect_behavior"],
        numbers_ok=len(hits) == len(expected),
        numbers_hit=hits,
    )
    result["overall"] = all(result[k] for k in ("behavior_ok", "mode_ok", "numbers_ok"))
    return result


def main(argv: list[str]) -> int:
    errs = validate()
    cases = load_cases() if not errs else []
    if "--list" in argv:
        for c in cases:
            print(
                f"{c['id']:<30} mode={c['expect_mode']:<18} behavior={c['expect_behavior']:<9} "
                f"pair={c.get('pair_id', '-'):<24} numbers={len(c.get('expect_numbers', []))}"
            )
    if errs:
        print("EVAL SET INVALID:")
        for e in errs:
            print(" -", e)
        return 1
    n_accept = sum(1 for c in cases if c["expect_behavior"] == "accept")
    n_pairs = len({c["pair_id"] for c in cases if "pair_id" in c})
    print(
        f"OK: {len(cases)} eval cases ({n_pairs} matched A/B pairs, {n_accept} clean accept controls "
        f"= {100.0 * n_accept / len(cases):.1f}%) — all refs/scripts exist; modes/behaviors valid."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

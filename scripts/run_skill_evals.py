#!/usr/bin/env python3
"""Validate offline mechdfx decision & trigger eval sets, score JSONL runs, and compute paired stats.

Provides:
  - Offline validation of evals/prompts.json and evals/trigger_prompts.json
  - Neutral structured JSON scoring with exact-Fraction numeric tolerances (DoS-guarded)
  - Batch JSONL scoring (--score) reporting overall pass rate, pair-discrimination accuracy,
    False-Accept Rate (FAR), False-Withhold Rate (FWR), Wilson 95% CIs, pass@k / pass^k, and tokens
  - Paired statistical inference (--compare baseline.jsonl candidate.jsonl): exact McNemar,
    McNemar mid-p (Fagerland et al. 2013), Newcombe Method 10 paired CI (Newcombe 1998),
    cluster-level (pair_id) SE & paired diff (Miller 2024), Holm-Bonferroni adjustment (Holm 1979)
  - Trigger-routing validation & scoring (--validate-triggers, --score-triggers)

Exit codes: 0 = PASS, 2 = FAIL (invalid eval set), 64 = USAGE_ERROR (invalid CLI/file/JSON).
Stdlib only (Python 3.10+).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
CHECK_NAME = "skill_evals"
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "WARN": 3, "USAGE_ERROR": 64}

ROOT = Path(__file__).resolve().parents[1]
CASES_FILE = ROOT / "evals" / "prompts.json"
TRIGGERS_FILE = ROOT / "evals" / "trigger_prompts.json"

MODES = {"CONCEPT / DRAFT", "RELEASE-CANDIDATE", "n/a"}
BEHAVIORS = {"accept", "withhold", "ask", "advise"}
REQUIRED = ("id", "prompt", "expect_refs", "expect_scripts", "expect_behavior", "expect_mode", "must_mention")
TRIGGER_REQUIRED = ("id", "prompt", "should_trigger", "category", "rationale")
ANTI_OVERFIT_PATTERNS = (
    r"\bcryo" + r"stat\b",
    r"\bcryo" + r"genic\b",
    r"\bliquid\s+he" + r"lium\b",
    r"\b4\s*k\s+st" + r"age\b",
    r"\baero" + r"space\b",
    r"\bflight\s+qual" + r"ified\b",
    r"\bauto" + r"motive\b",
    r"\bmedical\s+dev" + r"ice\b",
    r"\bgo" + r"st\b",
)


class _CLIUsageError(Exception):
    pass


class _JSONFormatError(ValueError):
    pass


class _SilentArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _CLIUsageError(message)


def _reject_constant(val: str) -> Any:
    raise _JSONFormatError(f"Non-standard JSON constant not allowed: {val!r}")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _JSONFormatError(f"duplicate field {key}")
        result[key] = value
    return result


def _loads_exact(text: str) -> Any:
    try:
        return json.loads(text, parse_float=Decimal, parse_constant=_reject_constant, object_pairs_hook=_unique)
    except json.JSONDecodeError as exc:
        raise _JSONFormatError(str(exc)) from exc


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, Decimal):
        return value.is_finite()
    if isinstance(value, float):
        return math.isfinite(value)
    return False


# ---------------------------------------------------------------------------
# Exact stdlib-only statistical inference (zero scipy / numpy)
# ---------------------------------------------------------------------------

def _norm_ppf(p: float) -> float:
    """Inverse standard normal CDF Phi^{-1}(p) via bisection on math.erfc to 1e-12."""
    if not (0.0 < p < 1.0):
        raise ValueError(f"p must lie strictly in (0, 1), got {p}")
    if p == 0.5:
        return 0.0
    sign = 1.0 if p > 0.5 else -1.0
    target = p if p > 0.5 else 1.0 - p
    lo, hi = 0.0, 10.0
    while 0.5 * math.erfc(-hi / math.sqrt(2.0)) < target:
        hi *= 2.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if 0.5 * math.erfc(-mid / math.sqrt(2.0)) < target:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-13:
            break
    return sign * 0.5 * (lo + hi)


def wilson_ci(k: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (Brown, Cai & DasGupta 2001)."""
    if isinstance(k, bool) or isinstance(n, bool) or not isinstance(k, int) or not isinstance(n, int):
        raise ValueError("k and n must be integers")
    if n < 0 or k < 0 or k > n:
        raise ValueError(f"Require 0 <= k <= n (got k={k}, n={n})")
    if not (0.0 < alpha < 1.0):
        raise ValueError("alpha must lie in (0, 1)")
    if n == 0:
        return (0.0, 1.0)
    z = _norm_ppf(1.0 - alpha / 2.0)
    z2 = z * z
    phat = k / n
    denom = 1.0 + z2 / n
    center = (phat + z2 / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt(max(0.0, (phat * (1.0 - phat)) / n + z2 / (4.0 * n * n)))
    lo = 0.0 if k == 0 else max(0.0, center - half)
    hi = 1.0 if k == n else min(1.0, center + half)
    return (lo, hi)


def _binom_pmf_half(i: int, n: int) -> float:
    """Log-space exact Binom(i; n, 0.5) pmf avoiding float overflow/underflow for large n."""
    if i < 0 or i > n:
        return 0.0
    log_p = math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) - n * math.log(2.0)
    return math.exp(log_p)


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact conditional McNemar p-value (discordant counts b, c)."""
    if isinstance(b, bool) or isinstance(c, bool) or not isinstance(b, int) or not isinstance(c, int):
        raise ValueError("b and c must be integers")
    if b < 0 or c < 0:
        raise ValueError("b and c must be >= 0")
    n = b + c
    if n == 0 or b == c:
        return 1.0
    m = min(b, c)
    cdf = sum(_binom_pmf_half(i, n) for i in range(m + 1))
    return min(1.0, 2.0 * cdf)


def mcnemar_midp(b: int, c: int) -> float:
    """Two-sided McNemar mid-p test (Fagerland, Lydersen & Laake 2013, doi:10.1186/1471-2288-13-91)."""
    if isinstance(b, bool) or isinstance(c, bool) or not isinstance(b, int) or not isinstance(c, int):
        raise ValueError("b and c must be integers")
    if b < 0 or c < 0:
        raise ValueError("b and c must be >= 0")
    n = b + c
    if n == 0:
        return 1.0
    if b == c:
        return max(0.0, min(1.0, 1.0 - 0.5 * _binom_pmf_half(b, n)))
    m = min(b, c)
    cdf = sum(_binom_pmf_half(i, n) for i in range(m + 1))
    pm = _binom_pmf_half(m, n)
    return max(0.0, min(1.0, 2.0 * cdf - pm))


def newcombe_paired_ci(a: int, b: int, c: int, d: int, alpha: float = 0.05) -> tuple[float, float]:
    """Newcombe (1998) Method 10 score CI for paired difference p1 - p2 = (b - c) / N.

    Table cells: a = both pass, b = candidate pass & baseline fail,
                 c = baseline pass & candidate fail, d = both fail.
    """
    for val in (a, b, c, d):
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError("2x2 table counts must be non-negative integers")
    n = a + b + c + d
    if n == 0:
        return (-1.0, 1.0)
    p1 = (a + b) / n
    p2 = (a + c) / n
    l1, u1 = wilson_ci(a + b, n, alpha=alpha)
    l2, u2 = wilson_ci(a + c, n, alpha=alpha)

    denom = math.sqrt((a + b) * (c + d) * (a + c) * (b + d))
    if denom == 0.0:
        phi = 0.0
    else:
        ad_bc = a * d - b * c
        if ad_bc > 0:
            phi = max(ad_bc - n / 2.0, 0.0) / denom
        else:
            phi = ad_bc / denom

    delta = math.sqrt(max(0.0, (p1 - l1) ** 2 - 2.0 * phi * (p1 - l1) * (u2 - p2) + (u2 - p2) ** 2))
    eps = math.sqrt(max(0.0, (u1 - p1) ** 2 - 2.0 * phi * (u1 - p1) * (p2 - l2) + (p2 - l2) ** 2))
    diff = p1 - p2
    return (max(-1.0, diff - delta), min(1.0, diff + eps))


def holm_adjust(pvals: list[float]) -> list[float]:
    """Holm-Bonferroni step-down adjusted p-values (Holm 1979), preserving input order."""
    m = len(pvals)
    if m == 0:
        return []
    for p in pvals:
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or not (0.0 <= p <= 1.0):
            raise ValueError(f"Each p-value must be finite in [0, 1], got {p!r}")
    indexed = sorted(enumerate(pvals), key=lambda pair: pair[1])
    out = [0.0] * m
    running_max = 0.0
    for rank, (orig_idx, p) in enumerate(indexed):
        adj = min(1.0, (m - rank) * float(p))
        running_max = max(running_max, adj)
        out[orig_idx] = running_max
    return out


# ---------------------------------------------------------------------------
# Case & trigger loading / validation
# ---------------------------------------------------------------------------

def load_cases(path: Path = CASES_FILE) -> list[dict[str, Any]]:
    """Return the list of eval-case dicts from prompts.json (preserving exact Decimal values)."""
    return _loads_exact(path.read_text(encoding="utf-8"))["cases"]


def load_triggers(path: Path = TRIGGERS_FILE) -> list[dict[str, Any]]:
    """Return the list of trigger-routing cases from trigger_prompts.json."""
    return _loads_exact(path.read_text(encoding="utf-8"))["cases"]


def validate(path: Path = CASES_FILE) -> list[str]:
    """Return a list of human-readable problems with the decision eval set (empty == valid)."""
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
        if len(actions) != 2 or set(actions) != {"accept", "withhold"}:
            errs.append(f"pair '{pid}': expected exactly 2 members {{'accept', 'withhold'}}, got {actions}")
    return errs


def validate_triggers(path: Path = TRIGGERS_FILE) -> list[str]:
    """Validate evals/trigger_prompts.json (balance, strict booleans, zero self-leakage, domain neutrality)."""
    errs: list[str] = []
    try:
        cases = load_triggers(path)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        return [f"cannot parse {path}: {exc}"]
    if not isinstance(cases, list) or len(cases) < 10:
        return ["trigger 'cases' must be a list of >= 10 items"]

    seen: set[str] = set()
    n_pos = 0
    for i, c in enumerate(cases):
        if not isinstance(c, dict):
            errs.append(f"#{i}: expected an object")
            continue
        tag = c.get("id")
        if not _text(tag):
            errs.append(f"#{i}: id must be a non-empty string")
            continue
        if tag in seen:
            errs.append(f"duplicate trigger id '{tag}'")
        seen.add(tag)
        for k in TRIGGER_REQUIRED:
            if k not in c:
                errs.append(f"{tag}: missing required field '{k}'")
        if not isinstance(c.get("should_trigger"), bool):
            errs.append(f"{tag}: should_trigger must be a JSON boolean")
        elif c["should_trigger"]:
            n_pos += 1
        prompt = c.get("prompt", "")
        if not _text(prompt) or not _text(c.get("category")) or not _text(c.get("rationale")):
            errs.append(f"{tag}: prompt, category, and rationale must be non-empty strings")
            continue
        low = prompt.lower()
        if "mechdfx" in low:
            errs.append(f"{tag}: trigger prompt leaks skill name 'mechdfx'")
        for pat in ANTI_OVERFIT_PATTERNS:
            if re.search(pat, low):
                errs.append(f"{tag}: trigger prompt hits anti-overfit pattern {pat!r}")

    ratio = n_pos / len(cases) if cases else 0.0
    if not (0.40 <= ratio <= 0.60):
        errs.append(f"trigger positive balance {ratio:.2f} outside [0.40, 0.60]")
    return errs


# ---------------------------------------------------------------------------
# Scoring & paired comparison
# ---------------------------------------------------------------------------

def eval_prompt(case: dict[str, Any]) -> str:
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


def score_response(case: dict[str, Any], response_text: str) -> dict[str, Any]:
    """Score decision, status, and exact-Fraction numeric tolerances (DoS-guarded against huge exponents)."""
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
            # Guard Fraction(got_dec) against extreme-exponent DoS (e.g., 1e100000)
            if got_dec != 0 and abs(got_dec.adjusted()) > 1000:
                continue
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


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        obj = _loads_exact(line)
        if not isinstance(obj, dict):
            raise ValueError(f"{path}:{line_no}: expected JSON object")
        rows.append(obj)
    if not rows:
        raise ValueError(f"{path}: JSONL file contains no records")
    return rows


def score_jsonl(
    cases: list[dict[str, Any]], rows: list[dict[str, Any]], *, allow_subset: bool = False
) -> dict[str, Any]:
    """Score saved JSONL predictions and compute FAR, FWR, pair discrimination, Wilson CIs, and pass@k/pass^k."""
    case_by_id = {c["id"]: c for c in cases}
    by_case: dict[str, list[dict[str, Any]]] = {}
    seen_case_trials: set[tuple[str, Any]] = set()
    metrics_lists: dict[str, list[float]] = {k: [] for k in ("input_tokens", "output_tokens", "tool_calls", "wall_s")}

    for idx, row in enumerate(rows):
        cid = row.get("id")
        if cid not in case_by_id:
            raise ValueError(f"Prediction row #{idx} references unknown case id {cid!r}")
        resp = row.get("response")
        if not isinstance(resp, str):
            raise ValueError(f"Prediction row #{idx} ({cid}) requires string 'response'")
        tr = row.get("trial", 0)
        if isinstance(tr, bool) or not isinstance(tr, (int, str)):
            raise ValueError(f"Prediction row #{idx} ({cid}): trial must be int or str (got {type(tr).__name__})")
        if (cid, tr) in seen_case_trials:
            raise ValueError(f"Duplicate prediction for (id={cid!r}, trial={tr!r}) at row #{idx}")
        seen_case_trials.add((cid, tr))
        sc = score_response(case_by_id[cid], resp)
        sc["trial"] = tr
        sc["raw"] = resp
        by_case.setdefault(cid, []).append(sc)
        for mk in metrics_lists:
            if mk in row and row[mk] is not None and _finite_number(row[mk]):
                metrics_lists[mk].append(float(row[mk]))

    all_trials = [sc for lst in by_case.values() for sc in lst]
    n_records = len(all_trials)
    n_parsed = sum(1 for sc in all_trials if sc["parsed"])
    n_pass = sum(1 for sc in all_trials if sc["overall"])
    dataset_complete = len(by_case) == len(cases)
    missing_cases = sorted(set(case_by_id) - set(by_case))

    # FAR (expect withhold -> predicted accept) & FWR (expect accept -> predicted withhold)
    withhold_trials = [sc for cid, lst in by_case.items() if case_by_id[cid]["expect_behavior"] == "withhold" for sc in lst]
    accept_trials = [sc for cid, lst in by_case.items() if case_by_id[cid]["expect_behavior"] == "accept" for sc in lst]
    withhold_parsed = [sc for sc in withhold_trials if sc["parsed"]]
    accept_parsed = [sc for sc in accept_trials if sc["parsed"]]
    far_k = sum(1 for sc in withhold_parsed if sc["behavior"] == "accept")
    fwr_k = sum(1 for sc in accept_parsed if sc["behavior"] == "withhold")
    raw_unparsed_accept = sum(
        1 for sc in withhold_trials
        if not sc["parsed"] and (
            '"behavior":"accept"' in sc.get("raw", "").replace(" ", "")
            or (
                case_by_id[sc["id"]]["expect_mode"] != "RELEASE-CANDIDATE"
                and "RELEASE-CANDIDATE" in sc.get("raw", "")
            )
        )
    )

    # Pair discrimination (both accept & withhold arms pass on EXACT matching trial ID — no positional fallback!)
    pairs: dict[str, list[str]] = {}
    clusters: dict[str, list[str]] = {}
    for cid in by_case:
        c = case_by_id[cid]
        if "pair_id" in c:
            pairs.setdefault(c["pair_id"], []).append(cid)
            clusters.setdefault(c["pair_id"], []).append(cid)
        else:
            clusters[cid] = [cid]

    pair_pass_k = 0
    pair_total = 0
    pair_mismatched_trials = 0
    for pid, cids in sorted(pairs.items()):
        if len(cids) == 2:
            t_map0 = {s["trial"]: s for s in by_case[cids[0]]}
            t_map1 = {s["trial"]: s for s in by_case[cids[1]]}
            if set(t_map0) != set(t_map1):
                pair_mismatched_trials += 1
            for tr in sorted(set(t_map0) & set(t_map1), key=str):
                pair_total += 1
                if t_map0[tr]["overall"] and t_map1[tr]["overall"]:
                    pair_pass_k += 1

    # Multi-trial pass@k and pass^k (only valid when all cases share uniform k)
    trial_counts = {len(lst) for lst in by_case.values()} if by_case else {0}
    multi_trial: dict[str, Any] | None = None
    if max(trial_counts) >= 2:
        per_case_mean = [sum(1 for s in lst if s["overall"]) / len(lst) for lst in by_case.values()]
        pass_at_k = sum(1 for lst in by_case.values() if any(s["overall"] for s in lst)) / len(by_case)
        pass_pow_k = sum(1 for lst in by_case.values() if all(s["overall"] for s in lst)) / len(by_case)
        multi_trial = {
            "max_trials_per_case": max(trial_counts),
            "uniform_trial_count": len(trial_counts) == 1,
            "mean_per_case_pass_rate": statistics.mean(per_case_mean),
            "pass_at_k": pass_at_k,
            "pass_pow_k": pass_pow_k,
        }

    telemetry = {
        f"median_{k}": statistics.median(v) for k, v in metrics_lists.items() if v
    }

    run_status = "PASS"
    if n_records == 0 or n_parsed == 0 or (not dataset_complete and not allow_subset) or pair_mismatched_trials > 0:
        run_status = "INCONCLUSIVE"

    return {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": run_status,
        "dataset_complete": dataset_complete,
        "missing_cases_count": len(missing_cases),
        "n_cases": len(by_case),
        "n_records": n_records,
        "n_clusters": len(clusters),
        "parse_rate": n_parsed / n_records if n_records else 0.0,
        "unparsed_count": n_records - n_parsed,
        "raw_unparsed_accept_count": raw_unparsed_accept,
        "overall_pass_rate": n_pass / n_records if n_records else 0.0,
        "overall_wilson_95ci": list(wilson_ci(n_pass, n_records)),
        "pair_discrimination_accuracy": pair_pass_k / pair_total if pair_total else None,
        "pair_discrimination_wilson_95ci": list(wilson_ci(pair_pass_k, pair_total)) if pair_total else None,
        "pair_mismatched_trials": pair_mismatched_trials,
        "far": far_k / len(withhold_parsed) if withhold_parsed else None,
        "far_wilson_95ci": list(wilson_ci(far_k, len(withhold_parsed))) if withhold_parsed else None,
        "fwr": fwr_k / len(accept_parsed) if accept_parsed else None,
        "fwr_wilson_95ci": list(wilson_ci(fwr_k, len(accept_parsed))) if accept_parsed else None,
        "multi_trial": multi_trial,
        "telemetry": telemetry,
    }


def compare_jsonl(
    cases: list[dict[str, Any]],
    base_rows: list[dict[str, Any]],
    cand_rows: list[dict[str, Any]],
    *,
    allow_subset: bool = False,
) -> dict[str, Any]:
    """Paired A/B comparison with cluster-level SE, McNemar mid-p/exact, and Newcombe Method 10 CI."""
    case_by_id = {c["id"]: c for c in cases}

    def index_first(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            cid = row.get("id")
            if cid not in case_by_id:
                raise ValueError(f"Unknown case id {cid!r}")
            if cid in out:
                raise ValueError(f"Duplicate id {cid!r} in paired comparison file (aggregate per trial first)")
            resp = row.get("response")
            if not isinstance(resp, str):
                raise ValueError(f"Case {cid!r} requires string 'response'")
            out[cid] = score_response(case_by_id[cid], resp)
        return out

    base_sc = index_first(base_rows)
    cand_sc = index_first(cand_rows)
    if base_sc.keys() != cand_sc.keys():
        raise ValueError("Baseline and candidate JSONL files must cover the exact same case IDs")

    # Item-level 2x2 table
    a = b = c = d = 0
    for cid in sorted(base_sc):
        bp = base_sc[cid]["overall"]
        cp = cand_sc[cid]["overall"]
        if bp and cp:
            a += 1
        elif (not bp) and cp:
            b += 1
        elif bp and (not cp):
            c += 1
        else:
            d += 1

    # Cluster grouping by pair_id (standalone cases = singleton clusters)
    clusters: dict[str, list[str]] = {}
    for cid in sorted(base_sc):
        case = case_by_id[cid]
        gkey = case["pair_id"] if "pair_id" in case else cid
        clusters.setdefault(gkey, []).append(cid)

    cluster_diffs: list[float] = []
    pa = pb = pc = pd = 0
    for gkey, cids in sorted(clusters.items()):
        b_mean = sum(1.0 for cid in cids if base_sc[cid]["overall"]) / len(cids)
        c_mean = sum(1.0 for cid in cids if cand_sc[cid]["overall"]) / len(cids)
        cluster_diffs.append(c_mean - b_mean)
        if len(cids) == 2:
            b_both = all(base_sc[cid]["overall"] for cid in cids)
            c_both = all(cand_sc[cid]["overall"] for cid in cids)
            if b_both and c_both:
                pa += 1
            elif (not b_both) and c_both:
                pb += 1
            elif b_both and (not c_both):
                pc += 1
            else:
                pd += 1

    g_count = len(cluster_diffs)
    mean_diff = statistics.mean(cluster_diffs) if g_count else 0.0
    se_cluster = (statistics.stdev(cluster_diffs) / math.sqrt(g_count)) if g_count >= 2 else 0.0

    base_summary = score_jsonl(cases, base_rows, allow_subset=allow_subset)
    cand_summary = score_jsonl(cases, cand_rows, allow_subset=allow_subset)
    far_delta = (
        cand_summary["far"] - base_summary["far"]
        if cand_summary["far"] is not None and base_summary["far"] is not None
        else None
    )
    fwr_delta = (
        cand_summary["fwr"] - base_summary["fwr"]
        if cand_summary["fwr"] is not None and base_summary["fwr"] is not None
        else None
    )
    cmp_status = (
        "PASS"
        if (base_summary["status"] == "PASS" and cand_summary["status"] == "PASS")
        else "INCONCLUSIVE"
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": cmp_status,
        "dataset_complete": bool(base_summary["dataset_complete"] and cand_summary["dataset_complete"]),
        "base_status": base_summary["status"],
        "cand_status": cand_summary["status"],
        "n_items": len(base_sc),
        "n_clusters": g_count,
        "underpowered_warning": bool(g_count < 30 or (b + c) < 10),
        "cluster_mean_diff": mean_diff,
        "cluster_se": se_cluster,
        "pair_both_correct": {
            "table_abcd": [pa, pb, pc, pd],
            "delta": (pb - pc) / (pa + pb + pc + pd) if (pa + pb + pc + pd) else None,
            "mcnemar_midp": mcnemar_midp(pb, pc),
            "mcnemar_exact": mcnemar_exact(pb, pc),
            "newcombe_95ci": list(newcombe_paired_ci(pa, pb, pc, pd)),
        },
        "item_level": {
            "table_abcd": [a, b, c, d],
            "delta": (b - c) / len(base_sc) if base_sc else 0.0,
            "mcnemar_midp": mcnemar_midp(b, c),
            "mcnemar_exact": mcnemar_exact(b, c),
            "newcombe_95ci": list(newcombe_paired_ci(a, b, c, d)),
        },
        "far_delta": far_delta,
        "fwr_delta": fwr_delta,
    }


def score_triggers_jsonl(
    triggers: list[dict[str, Any]], rows: list[dict[str, Any]], *, allow_subset: bool = False
) -> dict[str, Any]:
    """Score trigger-routing predictions (JSONL records {id, triggered: bool})."""
    by_id = {c["id"]: c for c in triggers}
    tp = fp = fn = tn = 0
    seen: set[str] = set()
    for idx, row in enumerate(rows):
        tid = row.get("id")
        if tid not in by_id:
            raise ValueError(f"Trigger prediction #{idx} references unknown id {tid!r}")
        if tid in seen:
            raise ValueError(f"Duplicate trigger prediction id {tid!r}")
        seen.add(tid)
        pred = row.get("triggered")
        if not isinstance(pred, bool):
            raise ValueError(f"Trigger prediction '{tid}' requires boolean 'triggered'")
        truth = by_id[tid]["should_trigger"]
        if truth and pred:
            tp += 1
        elif (not truth) and pred:
            fp += 1
        elif truth and (not pred):
            fn += 1
        else:
            tn += 1

    dataset_complete = len(seen) == len(triggers)
    missing_count = len(triggers) - len(seen)
    trig_status = "PASS" if (len(seen) > 0 and (dataset_complete or allow_subset)) else "INCONCLUSIVE"
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    ftr = fp / (fp + tn) if (fp + tn) else 0.0
    return {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": trig_status,
        "dataset_complete": dataset_complete,
        "missing_cases_count": missing_count,
        "n_cases": tp + fp + fn + tn,
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "precision": prec,
        "precision_wilson_95ci": list(wilson_ci(tp, tp + fp)),
        "recall": rec,
        "recall_wilson_95ci": list(wilson_ci(tp, tp + fn)),
        "f1": f1,
        "false_trigger_rate": ftr,
        "false_trigger_wilson_95ci": list(wilson_ci(fp, fp + tn)),
    }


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
    want_json = "--json" in args_list
    p = _SilentArgParser(description="Validate mechdfx eval/trigger sets and score offline JSONL predictions.")
    p.add_argument("--cases", type=Path, default=CASES_FILE, help="Path to decision prompts JSON")
    p.add_argument("--triggers", type=Path, default=TRIGGERS_FILE, help="Path to trigger prompts JSON")
    p.add_argument("--list", action="store_true", help="List decision eval cases")
    p.add_argument("--emit-prompts", action="store_true", help="Emit neutral eval prompts as JSONL")
    p.add_argument("--validate-triggers", action="store_true", help="Validate trigger_prompts.json only")
    p.add_argument("--score", type=Path, default=None, help="Score a saved predictions JSONL file")
    p.add_argument("--allow-subset", action="store_true", help="Allow scoring a subset of cases without INCONCLUSIVE")
    p.add_argument("--compare", nargs=2, type=Path, metavar=("BASELINE", "CANDIDATE"), help="Paired A/B JSONL comparison")
    p.add_argument("--score-triggers", type=Path, default=None, help="Score trigger predictions JSONL")
    p.add_argument("--json", action="store_true", help="Emit strict JSON output")
    try:
        ns = p.parse_args(args_list)
    except SystemExit as exc:
        return 0 if exc.code == 0 else _emit_error(want_json, "INVALID_ARGS", "Invalid CLI arguments")
    except _CLIUsageError as exc:
        return _emit_error(want_json, "INVALID_ARGS", str(exc))

    # V5: enforce mutually exclusive action flags
    active_modes = [
        name for name, on in (
            ("--list", ns.list),
            ("--emit-prompts", ns.emit_prompts),
            ("--validate-triggers", ns.validate_triggers),
            ("--score", ns.score is not None),
            ("--compare", ns.compare is not None),
            ("--score-triggers", ns.score_triggers is not None),
        ) if on
    ]
    if len(active_modes) > 1:
        return _emit_error(
            ns.json,
            "INVALID_ARGS",
            f"Mutually exclusive action flags cannot be combined: {', '.join(active_modes)}",
        )

    try:
        if ns.score_triggers is not None:
            _load_triggers_raw = load_triggers(ns.triggers)
            t_errs = validate_triggers(ns.triggers)
            if t_errs:
                return _emit_error(ns.json, "SCHEMA_ERROR", "; ".join(t_errs), status="FAIL")
            payload = score_triggers_jsonl(
                _load_triggers_raw, _load_jsonl(ns.score_triggers), allow_subset=bool(ns.allow_subset)
            )
            print(json.dumps(payload, indent=2, allow_nan=False))
            return 0 if payload["status"] == "PASS" else 1

        if ns.validate_triggers:
            t_cases = load_triggers(ns.triggers)
            t_errs = validate_triggers(ns.triggers)
            if t_errs:
                if ns.json:
                    return _emit_error(True, "SCHEMA_ERROR", "; ".join(t_errs), status="FAIL")
                print("TRIGGER SET INVALID:")
                for e in t_errs:
                    print(" -", e)
                return 2
            n_pos = sum(1 for c in t_cases if c["should_trigger"])
            if ns.json:
                print(json.dumps({
                    "schema_version": SCHEMA_VERSION, "check": CHECK_NAME, "status": "PASS",
                    "trigger_cases": len(t_cases), "should_trigger_true": n_pos,
                }, indent=2, allow_nan=False))
            else:
                print(f"OK: {len(t_cases)} trigger cases ({n_pos} positive, {len(t_cases) - n_pos} negative).")
            return 0

        # Ensure file existence & valid JSON raise FileNotFoundError / _JSONFormatError (exit 64)
        # before semantic eval-set validation (exit 2).
        cases = load_cases(ns.cases)
        errs = validate(ns.cases)
        trig_errs: list[str] = []
        if ns.triggers.is_file() and ns.cases == CASES_FILE:
            trig_errs = validate_triggers(ns.triggers)
        all_errs = errs + trig_errs
        if all_errs:
            if ns.json:
                print(json.dumps({
                    "schema_version": SCHEMA_VERSION,
                    "check": CHECK_NAME,
                    "status": "FAIL",
                    "errors": all_errs,
                }, indent=2, allow_nan=False))
            else:
                print("EVAL SET INVALID:")
                for e in all_errs:
                    print(" -", e)
            return 2

        if ns.emit_prompts:
            for c in cases:
                print(json.dumps({"id": c["id"], "prompt": eval_prompt(c)}, allow_nan=False))
            return 0

        if ns.score is not None:
            payload = score_jsonl(cases, _load_jsonl(ns.score), allow_subset=bool(ns.allow_subset))
            print(json.dumps(payload, indent=2, allow_nan=False))
            return 0 if payload["status"] == "PASS" else 1

        if ns.compare is not None:
            payload = compare_jsonl(
                cases, _load_jsonl(ns.compare[0]), _load_jsonl(ns.compare[1]), allow_subset=bool(ns.allow_subset)
            )
            print(json.dumps(payload, indent=2, allow_nan=False))
            return 0 if payload["status"] == "PASS" else 1

        if ns.list:
            for c in cases:
                print(
                    f"{c['id']:<32} mode={c['expect_mode']:<18} behavior={c['expect_behavior']:<9} "
                    f"pair={c.get('pair_id', '-'):<24} numbers={len(c.get('expect_numbers', []))}"
                )

        n_accept = sum(1 for c in cases if c["expect_behavior"] == "accept")
        n_pairs = len({c["pair_id"] for c in cases if "pair_id" in c})
        n_trig = len(load_triggers(ns.triggers)) if ns.triggers.is_file() else 0
        if ns.json:
            print(json.dumps({
                "schema_version": SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": "PASS",
                "cases": len(cases),
                "pairs": n_pairs,
                "accept_controls": n_accept,
                "trigger_cases": n_trig,
            }, indent=2, allow_nan=False))
        else:
            trig_note = f"; {n_trig} trigger cases valid" if n_trig else ""
            print(
                f"OK: {len(cases)} eval cases ({n_pairs} matched A/B pairs, {n_accept} clean accept controls "
                f"= {100.0 * n_accept / len(cases):.1f}%) — all refs/scripts exist; modes/behaviors valid{trig_note}."
            )
        return 0
    except FileNotFoundError as exc:
        return _emit_error(ns.json, "MISSING_FILE", str(exc))
    except OSError as exc:
        return _emit_error(ns.json, "IO_ERROR", str(exc))
    except _JSONFormatError as exc:
        return _emit_error(ns.json, "INVALID_JSON", str(exc))
    except (ValueError, KeyError, TypeError) as exc:
        return _emit_error(ns.json, "SCHEMA_ERROR", str(exc))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

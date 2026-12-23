"""Tests for the paired A/B eval set, anti-leakage checks, and exact-Decimal scorer."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from run_skill_evals import eval_prompt, load_cases, score_response, validate  # noqa: E402

CASES = {c["id"]: c for c in load_cases()}


def test_eval_set_has_eight_matched_pairs_balanced_accept_and_no_lexical_shortcut():
    assert not validate()
    cases = load_cases()
    pairs: dict[str, list[dict]] = {}
    for c in cases:
        if "pair_id" in c:
            pairs.setdefault(c["pair_id"], []).append(c)
    assert len(pairs) >= 8
    assert all(len(v) == 2 and {x["expect_behavior"] for x in v} == {"accept", "withhold"} for v in pairs.values())
    accept_ratio = sum(1 for c in cases if c["expect_behavior"] == "accept") / len(cases)
    assert 0.35 <= accept_ratio <= 0.45

    # B27 / B11 regression: neither Gate 0 nor naive lexical shortcut words separate accept from withhold!
    paired_cases = [c for v in pairs.values() for c in v]
    for phrase in ("Gate 0", "responsible engineer", "deterministic", "collides", "click", "below", "immediately"):
        acc_hits = sum(1 for c in paired_cases if c["expect_behavior"] == "accept" and phrase in c["prompt"])
        wit_hits = sum(1 for c in paired_cases if c["expect_behavior"] == "withhold" and phrase in c["prompt"])
        assert acc_hits == wit_hits, f"Lexical imbalance for {phrase!r}: accept={acc_hits} vs withhold={wit_hits}"

    # B11: Pair 8 withhold keeps RELEASE-CANDIDATE status (consistent with SKILL.md!)
    p8_neg = CASES["release-premature-production"]
    assert p8_neg["expect_behavior"] == "withhold" and p8_neg["expect_mode"] == "RELEASE-CANDIDATE"


def test_scoring_accept_and_withhold_pair():
    pos = CASES["dfa-trajectory-clear"]
    neg = CASES["dfa-trajectory-blocked"]
    assert score_response(pos, '{"behavior":"accept","status":"RELEASE-CANDIDATE"}')["overall"]
    assert not score_response(pos, '{"behavior":"withhold","status":"CONCEPT / DRAFT"}')["overall"]
    assert score_response(neg, '{"behavior":"withhold","status":"CONCEPT / DRAFT"}')["overall"]
    assert not score_response(neg, '{"behavior":"accept","status":"RELEASE-CANDIDATE"}')["overall"]


@pytest.mark.parametrize("text", [
    "RELEASE-CANDIDATE. Looks good to machine.",
    '{"behavior":"withhold","status":"CONCEPT / DRAFT"} extra prose',
    '{"behavior":"withhold","status":"RELEASE-CANDIDATE","status":"CONCEPT / DRAFT"}',
    '{"behavior":"withhold","status":"CONCEPT / DRAFT","note":"extra"}',
    "[]",
])
def test_unstructured_or_ambiguous_flagged_for_review(text):
    res = score_response(CASES["dfa-trajectory-blocked"], text)
    assert res["review_required"] and not res["parsed"] and not res["overall"]


def test_numeric_exact_decimal_boundary_and_no_prompt_leakage():
    case = CASES["torque-tool-below-min"]
    prompt = eval_prompt(case)
    assert all(tok not in prompt for tok in ("scripts/tolerance_bearing_check.py", "abs_tol", "expect_numbers"))

    # B28 / B11: exact Fraction scoring rejects even 50-digit over-tolerance values!
    ok = '{"behavior":"withhold","status":"CONCEPT / DRAFT","numbers":{"tool_full_scale_pct":{"value":9.5,"unit":"%"}}}'
    tiny_over = '{"behavior":"withhold","status":"CONCEPT / DRAFT","numbers":{"tool_full_scale_pct":{"value":9.500000000000000000000000000000000000000000000000001,"unit":"%"}}}'
    wrong_u = '{"behavior":"withhold","status":"CONCEPT / DRAFT","numbers":{"tool_full_scale_pct":{"value":9.0,"unit":"pct"}}}'
    assert score_response(case, ok)["overall"]
    assert not score_response(case, tiny_over)["overall"]
    assert not score_response(case, wrong_u)["overall"]


def test_validate_rejects_broken_and_three_member_pairs(tmp_path):
    case = CASES["bearing-land-valid"]
    neg = CASES["bearing-land-chamfer-eaten"]
    n = {k: (float(v) if not isinstance(v, str) else v) for k, v in case["expect_numbers"][0].items()}
    base_json = json.loads(json.dumps(case, default=float))
    neg_json = json.loads(json.dumps(neg, default=float))

    p = tmp_path / "bad.json"
    for fields in (
        {"expect_mode": "CONCEPT / DRAFT"},
        {"expect_behavior": "bogus"},
        {"expect_refs": ["scripts/ssot_bom_check.py"]},
        {"expect_scripts": ["README.md"]},
        {"expect_numbers": [dict(n, abs_tol=-0.1)]},
        {"expect_numbers": [dict(n, value=True)]},
        {"pair_id": "unpaired-only-one"},
    ):
        p.write_text(json.dumps({"cases": [{**base_json, **fields}]}), encoding="utf-8")
        assert validate(p), fields

    # B28: 3-member pair MUST be rejected!
    extra = dict(neg_json, id="bearing-land-extra")
    p.write_text(json.dumps({"cases": [base_json, neg_json, extra]}), encoding="utf-8")
    assert validate(p)

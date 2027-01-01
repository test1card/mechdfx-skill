"""Tests for the paired A/B eval rubric, anti-leakage guards, trigger suite, and stdlib paired statistics."""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
from run_skill_evals import (  # noqa: E402
    compare_jsonl,
    eval_prompt,
    holm_adjust,
    load_cases,
    load_triggers,
    mcnemar_exact,
    mcnemar_midp,
    newcombe_paired_ci,
    score_jsonl,
    score_response,
    score_triggers_jsonl,
    validate,
    validate_triggers,
    wilson_ci,
)

CASES = {c["id"]: c for c in load_cases()}


def _lopo_bow_auc(pairs: list[tuple[dict, dict]]) -> float:
    """Leave-one-pair-out unigram log-odds linear classifier AUC on paired arms."""
    tok_re = re.compile(r"[a-z0-9_]+")
    arms = []
    for pos, neg in pairs:
        arms.append((set(tok_re.findall(pos["prompt"].lower())), set(tok_re.findall(neg["prompt"].lower()))))

    scores_pos: list[float] = []
    scores_neg: list[float] = []
    for hold_idx in range(len(arms)):
        pos_counts: dict[str, int] = {}
        neg_counts: dict[str, int] = {}
        vocab: set[str] = set()
        for j, (pt, nt) in enumerate(arms):
            if j == hold_idx:
                continue
            for t in pt:
                pos_counts[t] = pos_counts.get(t, 0) + 1
                vocab.add(t)
            for t in nt:
                neg_counts[t] = neg_counts.get(t, 0) + 1
                vocab.add(t)
        n_train = len(arms) - 1
        weights = {
            t: math.log((pos_counts.get(t, 0) + 1.0) / (n_train + 2.0))
            - math.log((neg_counts.get(t, 0) + 1.0) / (n_train + 2.0))
            for t in vocab
        }
        pt_hold, nt_hold = arms[hold_idx]
        scores_pos.append(sum(weights.get(t, 0.0) for t in pt_hold))
        scores_neg.append(sum(weights.get(t, 0.0) for t in nt_hold))

    # Exact ROC AUC across held-out positive vs negative scores
    wins = 0.0
    total = len(scores_pos) * len(scores_neg)
    for sp in scores_pos:
        for sn in scores_neg:
            if sp > sn:
                wins += 1.0
            elif sp == sn:
                wins += 0.5
    return wins / total


def test_eval_set_pairs_balance_and_anti_leakage_guards():
    assert not validate()
    cases = load_cases()
    pairs_map: dict[str, list[dict]] = {}
    for c in cases:
        if "pair_id" in c:
            pairs_map.setdefault(c["pair_id"], []).append(c)
    assert len(pairs_map) >= 12
    assert all(len(v) == 2 and {x["expect_behavior"] for x in v} == {"accept", "withhold"} for v in pairs_map.values())
    accept_ratio = sum(1 for c in cases if c["expect_behavior"] == "accept") / len(cases)
    assert 0.35 <= accept_ratio <= 0.45

    paired_cases = [c for v in pairs_map.values() for c in v]
    for phrase in ("Gate 0", "responsible engineer", "deterministic", "collides", "click", "below", "immediately"):
        acc_hits = sum(1 for c in paired_cases if c["expect_behavior"] == "accept" and phrase in c["prompt"])
        wit_hits = sum(1 for c in paired_cases if c["expect_behavior"] == "withhold" and phrase in c["prompt"])
        assert acc_hits == wit_hits, f"Lexical imbalance for {phrase!r}: accept={acc_hits} vs withhold={wit_hits}"

    # 1. Schema-key, policy-hint & verdict-leakage guard across all prompts
    forbidden_prompt_leaks = (
        "retention_features",
        "policy floor",
        "has_guide_feature",
        "preventing the circulation pump",
        "effective_bearing_land_mm",
        "tool_full_scale_pct",
    )
    forbidden_eval_leaks = (
        "retention_features",
        "policy floor",
        "has_guide_feature",
        "preventing the circulation pump",
    )
    for c in cases:
        low_p = c["prompt"].lower()
        for leak in forbidden_prompt_leaks:
            assert leak not in low_p, f"Leak {leak!r} found in prompt of {c['id']}"
        ep = eval_prompt(c).lower()
        for leak in forbidden_eval_leaks:
            assert leak not in ep, f"Leak {leak!r} found in eval_prompt of {c['id']}"
        # No snake_case schema assignment like 'some_key = 2' in prompt
        for m in re.finditer(r"\b([a-z][a-z0-9]*_[a-z0-9_]+)\s*=", c["prompt"]):
            # Allow conventional short math symbols like t_min, c_in_max
            assert len(m.group(1)) <= 10, f"Schema-key leak {m.group(0)!r} in {c['id']}"

    # 2. Verbatim computed numeric target answer guard (exclude non-measurement 'exit 0' / 'Gate 0')
    num_re = re.compile(r"(?<![A-Za-z0-9_.-])(-?\d+(?:\.\d+)?)(?![A-Za-z0-9_.-])")
    for c in cases:
        stripped = re.sub(r"\b(?:exit|Gate)\s+0\b", "", c["prompt"])
        prompt_nums = {float(tok) for tok in num_re.findall(stripped)}
        for spec in c.get("expect_numbers", []):
            target = float(spec["value"])
            assert target not in prompt_nums, (
                f"Computed target number {target} ({spec['name']}) leaked verbatim in {c['id']}"
            )

    # 3. Per-pair character length balance within +/-15% and LOPO BoW AUC <= 0.65
    pair_tuples: list[tuple[dict, dict]] = []
    for pid, members in sorted(pairs_map.items()):
        pos = [m for m in members if m["expect_behavior"] == "accept"][0]
        neg = [m for m in members if m["expect_behavior"] == "withhold"][0]
        pair_tuples.append((pos, neg))
        la, lb = len(pos["prompt"]), len(neg["prompt"])
        ratio = abs(la - lb) / max(la, lb)
        assert ratio <= 0.15, f"Pair {pid} char lengths unbalanced: {la} vs {lb} ({ratio:.1%})"

    auc = _lopo_bow_auc(pair_tuples)
    assert auc <= 0.65, f"LOPO BoW lexical classifier AUC too high: {auc:.3f} > 0.65"

    # Pair 8 withhold keeps RELEASE-CANDIDATE status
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


def test_numeric_exact_decimal_boundary_and_dos_exponent_guard():
    case = CASES["torque-tool-below-min"]
    prompt = eval_prompt(case)
    assert all(tok not in prompt for tok in ("scripts/tolerance_bearing_check.py", "abs_tol", "expect_numbers"))

    ok = '{"behavior":"withhold","status":"CONCEPT / DRAFT","numbers":{"tool_full_scale_pct":{"value":15.5,"unit":"%"}}}'
    tiny_over = '{"behavior":"withhold","status":"CONCEPT / DRAFT","numbers":{"tool_full_scale_pct":{"value":15.500000000000000000000000000000000000000000000000001,"unit":"%"}}}'
    wrong_u = '{"behavior":"withhold","status":"CONCEPT / DRAFT","numbers":{"tool_full_scale_pct":{"value":15.0,"unit":"pct"}}}'
    huge_exp = '{"behavior":"withhold","status":"CONCEPT / DRAFT","numbers":{"tool_full_scale_pct":{"value":1e100000,"unit":"%"}}}'

    assert score_response(case, ok)["overall"]
    assert not score_response(case, tiny_over)["overall"]
    assert not score_response(case, wrong_u)["overall"]
    # Extreme exponent must return False immediately without Fraction OOM/hang
    res_huge = score_response(case, huge_exp)
    assert res_huge["parsed"] and not res_huge["overall"]


def test_exact_statistical_reference_functions():
    # McNemar exact vs mid-p (Fagerland et al., 2013)
    assert mcnemar_midp(5, 0) == pytest.approx(0.03125, abs=1e-12)
    assert mcnemar_exact(5, 0) == pytest.approx(0.0625, abs=1e-12)
    assert mcnemar_midp(2, 2) == pytest.approx(0.8125, abs=1e-12)
    assert mcnemar_exact(2, 2) == pytest.approx(1.0, abs=1e-12)
    assert mcnemar_midp(0, 0) == 1.0 and mcnemar_exact(0, 0) == 1.0
    # Large n without underflow/overflow
    p_large_mid = mcnemar_midp(600, 550)
    p_large_ex = mcnemar_exact(600, 550)
    assert 0.0 < p_large_mid <= p_large_ex < 0.2

    # Wilson CI boundary cases
    lo0, hi0 = wilson_ci(0, 20)
    assert lo0 == 0.0 and 0.14 < hi0 < 0.18
    lo1, hi1 = wilson_ci(20, 20)
    assert 0.82 < lo1 < 0.86 and hi1 == 1.0
    lom, him = wilson_ci(10, 20)
    assert 0.29 < lom < 0.31 and 0.69 < him < 0.71
    assert wilson_ci(0, 0) == (0.0, 1.0)
    with pytest.raises(ValueError):
        wilson_ci(5, 3)

    # Newcombe Method 10 paired CI
    # Positive ad - bc with continuity adjustment max(ad - bc - N/2, 0)
    l_pos, u_pos = newcombe_paired_ci(10, 5, 1, 4)
    assert -1.0 <= l_pos < 0.2 < u_pos <= 1.0
    # Negative ad - bc <= 0
    l_neg, u_neg = newcombe_paired_ci(1, 8, 6, 1)
    assert -1.0 <= l_neg < 0.125 < u_neg <= 1.0
    # Zero-marginal degenerate table (denom == 0 -> phi == 0, no ZeroDivisionError)
    l_deg, u_deg = newcombe_paired_ci(0, 10, 0, 0)
    assert 0.0 < l_deg < u_deg <= 1.0

    # Holm-Bonferroni adjustment (monotonicity, [0, 1] clamp, tie & order preservation)
    adj = holm_adjust([0.04, 0.01, 0.01, 0.50])
    assert adj[1] == pytest.approx(0.04, abs=1e-12)
    assert adj[2] == pytest.approx(0.04, abs=1e-12)
    assert adj[0] == pytest.approx(0.08, abs=1e-12)
    assert adj[3] == pytest.approx(0.50, abs=1e-12)
    assert holm_adjust([]) == []


def test_offline_score_compare_and_trigger_scoring(tmp_path):
    cases = load_cases()

    def _gold_resp(c: dict) -> str:
        payload: dict = {"behavior": c["expect_behavior"], "status": c["expect_mode"]}
        if c.get("expect_numbers"):
            payload["numbers"] = {
                n["name"]: {"value": float(n["value"]), "unit": n["unit"]}
                for n in c["expect_numbers"]
            }
        return json.dumps(payload)

    def _wrong_resp(c: dict) -> str:
        beh = "accept" if c["expect_behavior"] == "withhold" else "withhold"
        return json.dumps({"behavior": beh, "status": "RELEASE-CANDIDATE"})

    # Baseline misses first 5 cases (including withhold->accept FAR); candidate gets all right
    base_multi = tmp_path / "base_multi.jsonl"
    base_single = tmp_path / "base_single.jsonl"
    cand_single = tmp_path / "cand_single.jsonl"
    base_rows_multi = []
    base_rows_single = []
    cand_rows_single = []
    with (
        base_multi.open("w", encoding="utf-8") as fbm,
        base_single.open("w", encoding="utf-8") as fbs,
        cand_single.open("w", encoding="utf-8") as fcs,
    ):
        for idx, c in enumerate(cases):
            resp_b = _wrong_resp(c) if idx < 5 else _gold_resp(c)
            resp_c = _gold_resp(c)
            rb_row = {"id": c["id"], "response": resp_b, "wall_s": 1.2}
            rc_row = {"id": c["id"], "response": resp_c, "wall_s": 1.5}
            base_rows_single.append(rb_row)
            cand_rows_single.append(rc_row)
            fbs.write(json.dumps(rb_row) + "\n")
            fcs.write(json.dumps(rc_row) + "\n")
            for trial in (1, 2):
                rm = {"id": c["id"], "trial": trial, "response": resp_b, "wall_s": 1.2}
                base_rows_multi.append(rm)
                fbm.write(json.dumps(rm) + "\n")

    sc = score_jsonl(cases, base_rows_multi)
    assert sc["n_cases"] == len(cases)
    assert sc["n_clusters"] < sc["n_cases"]  # paired arms grouped by pair_id
    assert sc["far"] > 0.0
    assert sc["multi_trial"]["max_trials_per_case"] == 2
    assert sc["multi_trial"]["pass_at_k"] == pytest.approx(sc["overall_pass_rate"])

    cmp_res = compare_jsonl(cases, base_rows_single, cand_rows_single)
    assert cmp_res["n_clusters"] < cmp_res["n_items"]
    assert cmp_res["underpowered_warning"] is True
    assert cmp_res["item_level"]["table_abcd"][1] == 5
    assert cmp_res["item_level"]["mcnemar_midp"] == pytest.approx(0.03125, abs=1e-12)
    assert cmp_res["cluster_mean_diff"] > 0.0

    # CLI --score and --compare round-trip
    p_sc = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--score", str(base_multi), "--json"],
        capture_output=True, text=True,
    )
    assert p_sc.returncode == 0 and json.loads(p_sc.stdout)["n_cases"] == len(cases)
    p_cmp = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--compare", str(base_single), str(cand_single), "--json"],
        capture_output=True, text=True,
    )
    assert p_cmp.returncode == 0 and json.loads(p_cmp.stdout)["underpowered_warning"] is True

    # Trigger suite validation & scoring (Python + CLI)
    assert not validate_triggers()
    triggers = load_triggers()
    assert len(triggers) == 24
    by_category = {t["category"]: t["should_trigger"] for t in triggers}
    assert by_category["mechanical_design_workflow"] is True
    assert by_category["solver_workflow"] is False
    trig_preds = tmp_path / "trig.jsonl"
    trig_rows = [{"id": t["id"], "triggered": t["should_trigger"]} for t in triggers]
    with trig_preds.open("w", encoding="utf-8") as ft:
        for row in trig_rows:
            ft.write(json.dumps(row) + "\n")
    ts = score_triggers_jsonl(triggers, trig_rows)
    assert ts["precision"] == 1.0 and ts["recall"] == 1.0 and ts["f1"] == 1.0 and ts["false_trigger_rate"] == 0.0
    p_tr = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--score-triggers", str(trig_preds), "--json"],
        capture_output=True, text=True,
    )
    assert p_tr.returncode == 0 and json.loads(p_tr.stdout)["f1"] == 1.0

    # CLI flags: --bogus exits 64, --help exits 0, --emit-prompts exits 0
    p_bogus = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--bogus-flag", "--json"],
        capture_output=True, text=True,
    )
    assert p_bogus.returncode == 64 and json.loads(p_bogus.stdout)["error_code"] == "INVALID_ARGS"
    p_emit = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--emit-prompts"],
        capture_output=True, text=True,
    )
    assert p_emit.returncode == 0 and len(p_emit.stdout.strip().splitlines()) == len(cases)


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

    # 3-member pair MUST be rejected!
    extra = dict(neg_json, id="bearing-land-extra")
    p.write_text(json.dumps({"cases": [base_json, neg_json, extra]}), encoding="utf-8")
    assert validate(p)

    # CLI exits 2 on invalid eval set
    p_inv = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--cases", str(p), "--json"],
        capture_output=True, text=True,
    )
    assert p_inv.returncode == 2 and json.loads(p_inv.stdout)["status"] == "FAIL"


def test_v041_eval_scoring_subset_trial_keys_unparsed_and_cli_mutex(tmp_path):
    cases = load_cases()
    # V1a: incomplete subset -> INCONCLUSIVE (exit 1) unless --allow-subset
    sub = tmp_path / "subset.jsonl"
    sub.write_text(
        json.dumps({"id": cases[0]["id"], "response": json.dumps({"behavior": cases[0]["expect_behavior"], "status": cases[0]["expect_mode"]})}) + "\n",
        encoding="utf-8",
    )
    p_sub = subprocess.run([sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--score", str(sub), "--json"], capture_output=True, text=True)
    assert p_sub.returncode == 1
    d_sub = json.loads(p_sub.stdout)
    assert d_sub["status"] == "INCONCLUSIVE" and d_sub["dataset_complete"] is False and d_sub["missing_cases_count"] == len(cases) - 1

    p_allow = subprocess.run([sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--score", str(sub), "--allow-subset", "--json"], capture_output=True, text=True)
    assert p_allow.returncode == 0 and json.loads(p_allow.stdout)["status"] == "PASS"

    # V1b: 100% unparsed responses -> INCONCLUSIVE, far=None (never fake 0.0!), raw_unparsed_accept_count > 0
    bad_rows = [{"id": c["id"], "response": "RELEASE-CANDIDATE, looks great!"} for c in cases]
    sc_bad = score_jsonl(cases, bad_rows)
    assert sc_bad["status"] == "INCONCLUSIVE"
    assert sc_bad["far"] is None and sc_bad["fwr"] is None
    assert sc_bad["raw_unparsed_accept_count"] > 0

    # V2a: duplicate (id, trial) rejected; bool trial rejected
    with pytest.raises(ValueError):
        score_jsonl(cases, [
            {"id": cases[0]["id"], "trial": 1, "response": "{}"},
            {"id": cases[0]["id"], "trial": 1, "response": "{}"},
        ])
    with pytest.raises(ValueError):
        score_jsonl(cases, [{"id": cases[0]["id"], "trial": True, "response": "{}"}])

    # V2b: mismatched pair trials (trial 1 on accept arm, trial 2 on withhold arm) -> pair_trials_matched=0, INCONCLUSIVE
    pair1 = [c for c in cases if c.get("pair_id") == "pair-1-trajectory"]
    assert len(pair1) == 2
    rows_mismatched = [
        {"id": pair1[0]["id"], "trial": 1, "response": json.dumps({"behavior": pair1[0]["expect_behavior"], "status": pair1[0]["expect_mode"]})},
        {"id": pair1[1]["id"], "trial": 2, "response": json.dumps({"behavior": pair1[1]["expect_behavior"], "status": pair1[1]["expect_mode"]})},
    ]
    sc_mis = score_jsonl(cases, rows_mismatched, allow_subset=True)
    assert sc_mis["pair_mismatched_trials"] == 1 and sc_mis["pair_discrimination_accuracy"] is None and sc_mis["status"] == "INCONCLUSIVE"

    # V5: mutually exclusive CLI actions -> exit 64
    p_mx = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--validate", "--emit-prompts", "--json"],
        capture_output=True, text=True,
    )
    assert p_mx.returncode == 64 and json.loads(p_mx.stdout)["error_code"] == "INVALID_ARGS"

    # B5: --compare on incomplete/0%-parsed subset & --score-triggers on incomplete subset MUST exit 1 (INCONCLUSIVE)
    p_cmp_sub = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--compare", str(sub), str(sub), "--json"],
        capture_output=True, text=True,
    )
    assert p_cmp_sub.returncode == 1 and json.loads(p_cmp_sub.stdout)["status"] == "INCONCLUSIVE"
    p_cmp_allow = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--compare", str(sub), str(sub), "--allow-subset", "--json"],
        capture_output=True, text=True,
    )
    assert p_cmp_allow.returncode == 0 and json.loads(p_cmp_allow.stdout)["status"] == "PASS"

    garb = tmp_path / "garb.jsonl"
    garb.write_text(json.dumps({"id": cases[0]["id"], "response": "unparsed garbage"}) + "\n", encoding="utf-8")
    p_cmp_garb = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--compare", str(garb), str(garb), "--allow-subset", "--json"],
        capture_output=True, text=True,
    )
    assert p_cmp_garb.returncode == 1 and json.loads(p_cmp_garb.stdout)["status"] == "INCONCLUSIVE"

    trigs = load_triggers()
    t_sub = tmp_path / "trig_sub.jsonl"
    t_sub.write_text(json.dumps({"id": trigs[0]["id"], "triggered": trigs[0]["should_trigger"]}) + "\n", encoding="utf-8")
    p_tr_sub = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--score-triggers", str(t_sub), "--json"],
        capture_output=True, text=True,
    )
    assert p_tr_sub.returncode == 1 and json.loads(p_tr_sub.stdout)["status"] == "INCONCLUSIVE"
    p_tr_allow = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_skill_evals.py"), "--score-triggers", str(t_sub), "--allow-subset", "--json"],
        capture_output=True, text=True,
    )
    assert p_tr_allow.returncode == 0 and json.loads(p_tr_allow.stdout)["status"] == "PASS"


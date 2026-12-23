"""Verify the single-source flanged-housing example reproduces Rev A FAIL and Rev B PASS."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
EX_DIR = ROOT / "examples" / "flanged-housing-dfa"

sys.path.insert(0, str(SCRIPTS))
import cad_dfa_audit as cda  # noqa: E402


def _run_json(script: str, args: list[str]) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args, "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return proc.returncode, json.loads(proc.stdout)


def test_examples_index_and_files_exist():
    index = (ROOT / "examples" / "README.md").read_text(encoding="utf-8")
    assert "`flanged-housing-dfa`" in index
    for fname in (
        "README.md",
        "generate_example.py",
        "assembly_plan.json",
        "rev_a_defective.step",
        "rev_b_fixed.step",
        "rev_a_tolerance.json",
        "rev_b_tolerance.json",
        "rev_a_ergonomics.json",
        "rev_b_ergonomics.json",
        "rev_a_cots.json",
        "rev_b_cots.json",
        "rev_a_ssot.json",
        "rev_b_ssot.json",
    ):
        assert (EX_DIR / fname).is_file(), f"Missing example file: {fname}"


def test_example_cross_artifact_ssot_consistency():
    # B29: Verify Rev A and Rev B COTS part numbers, ergonomics masses, and BOM masses agree 1:1!
    for rev, expected_rtd in (("a", "RTD-STD-100"), ("b", "RTD-WIDE-100")):
        cots = json.loads((EX_DIR / f"rev_{rev}_cots.json").read_text(encoding="utf-8"))
        ssot = json.loads((EX_DIR / f"rev_{rev}_ssot.json").read_text(encoding="utf-8"))
        erg = json.loads((EX_DIR / f"rev_{rev}_ergonomics.json").read_text(encoding="utf-8"))

        assert cots["items"][0]["part_number"] == expected_rtd
        assert any(b["part_number"] == expected_rtd for b in ssot["bom_items"])
        cad_mass = sum(p["qty"] * p["mass_each_kg"] for p in ssot["cad_parts"])
        erg_mass = sum(c["mass_kg"] for c in erg["cog_stability"]["states"][0]["components"])
        assert abs(cad_mass - erg_mass) < 1e-4


def test_rev_a_fails_all_four_stdlib_gates():
    rc, tol = _run_json("tolerance_bearing_check.py", ["--input", str(EX_DIR / "rev_a_tolerance.json")])
    assert rc == 2 and tol["status"] == "FAIL"
    failed_ids = {r["id"] for r in tol["results"] if r["status"] == "FAIL"}
    assert failed_ids == {"seat_ring_to_base_thrust_land", "clamp_bolt_m6"}

    rc, erg = _run_json("ergonomics_check.py", ["--input", str(EX_DIR / "rev_a_ergonomics.json")])
    assert rc == 2 and erg["status"] == "FAIL"

    rc, cots = _run_json("cots_envelope_check.py", ["--input", str(EX_DIR / "rev_a_cots.json")])
    assert rc == 2 and cots["status"] == "FAIL" and cots["failed_items"] == ["SENS-T1"]

    rc, ssot = _run_json("ssot_bom_check.py", ["--input", str(EX_DIR / "rev_a_ssot.json")])
    assert rc == 2 and ssot["status"] == "FAIL" and ssot["total_discrepancies"] == 1


def test_rev_b_passes_all_four_stdlib_gates():
    for script, fname in (
        ("tolerance_bearing_check.py", "rev_b_tolerance.json"),
        ("ergonomics_check.py", "rev_b_ergonomics.json"),
        ("cots_envelope_check.py", "rev_b_cots.json"),
        ("ssot_bom_check.py", "rev_b_ssot.json"),
    ):
        rc, payload = _run_json(script, ["--input", str(EX_DIR / fname)])
        assert rc == 0 and payload["status"] == "PASS", (script, payload)


def test_rev_a_and_rev_b_step_cad_audit(tmp_path):
    backend = cda.load_occt_backend("auto")
    plan = str(EX_DIR / "assembly_plan.json")
    if backend is None:
        rc, payload = _run_json("cad_dfa_audit.py", ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", plan])
        assert rc == 1 and payload["status"] == "INCONCLUSIVE"
        return

    rc_a, a = _run_json("cad_dfa_audit.py", ["--step", str(EX_DIR / "rev_a_defective.step"), "--plan", plan])
    assert rc_a == 2 and a["status"] == "FAIL"
    assert a["static_collisions"]["status"] == "PASS"
    assert a["trajectory_sweep"][4]["status"] == "FAIL"  # cartridge_carrier blocked
    assert a["tool_checks"][1]["status"] == "FAIL"  # 60 deg finite-width wrench blocked
    ball_a = [s for s in a["support_checks"] if s["part"] == "alignment_ball"][0]
    assert ball_a["status"] == "FAIL" and ball_a["drop_blocked"] is False
    assert a["clearance_profiles"][0]["status"] == "FAIL"
    assert abs(a["clearance_profiles"][0]["min_gap_mm"] - 0.7) < 0.05

    rc_b, b = _run_json("cad_dfa_audit.py", ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", plan])
    assert rc_b == 0 and b["status"] == "PASS"
    # B05 / B06: explicitly verify ALL 12 solids are grounded (incl. seat_ring, alignment_ball, bottom_service_cover!)
    assert "seat_ring" in b["support_graph"]["grounded_parts"]
    assert "alignment_ball" in b["support_graph"]["grounded_parts"]
    assert "bottom_service_cover" in b["support_graph"]["grounded_parts"]
    assert len(b["support_graph"]["grounded_parts"]) == 12
    assert not b["support_graph"]["ungrounded_parts"]
    assert not b["support_graph"]["unverified_parts"]
    assert abs(b["clearance_profiles"][0]["min_gap_mm"] - 2.5) < 0.05

    # B06: exact inclusive boundary min_required_gap_mm = 2.5 MUST PASS (no 2.4999999999999956 false fail!)
    plan_25 = json.loads((EX_DIR / "assembly_plan.json").read_text(encoding="utf-8"))
    plan_25["clearance_profiles"][0]["min_required_gap_mm"] = 2.5
    p25 = tmp_path / "plan_25.json"
    p25.write_text(json.dumps(plan_25), encoding="utf-8")
    rc_25, b25 = _run_json("cad_dfa_audit.py", ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", str(p25)])
    assert rc_25 == 0 and b25["clearance_profiles"][0]["status"] == "PASS"

"""Verify the single-source flanged-housing example reproduces Rev A FAIL and Rev B PASS (incl. ECO baseline)."""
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
        "rev_a_dfm.json",
        "rev_b_dfm.json",
        "rev_a_cots.json",
        "rev_b_cots.json",
        "rtd_wide_100_datasheet.txt",
        "rev_a_ssot.json",
        "rev_b_ssot.json",
    ):
        assert (EX_DIR / fname).is_file(), f"Missing example file: {fname}"


def test_example_cross_artifact_ssot_consistency_and_fff_pns():
    for rev, expected_rtd, suffix in (("a", "RTD-STD-100", "01"), ("b", "RTD-WIDE-100", "02")):
        cots = json.loads((EX_DIR / f"rev_{rev}_cots.json").read_text(encoding="utf-8"))
        ssot = json.loads((EX_DIR / f"rev_{rev}_ssot.json").read_text(encoding="utf-8"))
        erg = json.loads((EX_DIR / f"rev_{rev}_ergonomics.json").read_text(encoding="utf-8"))

        assert cots["items"][0]["part_number"] == expected_rtd
        assert cots["items"][0]["source_type"] == "primary_datasheet"

        bom_by_pn = {b["part_number"]: b for b in ssot["bom_items"]}
        assert expected_rtd in bom_by_pn
        assert bom_by_pn[expected_rtd]["cad_status"] == "unmodeled_discrete"
        assert bom_by_pn[expected_rtd]["requires_designator"] is True
        assert bom_by_pn["TLK-MED-243"]["cad_status"] == "bulk_consumable"
        assert bom_by_pn["TLK-MED-243"]["qty"] == "AR"
        assert bom_by_pn["ORING-AS568-234"]["cad_status"] == "unmodeled_discrete"
        assert ssot["assembly_torques"][0]["lube_or_locker_pn"] == "TLK-MED-243"
        assert ssot["document_header"]["designation_standard"] == "ASME Y14.44"
        for prefix in ("FLG-BASE", "COV-BOT", "SHD-OUT", "CAR-INN", "SEAT-RNG"):
            assert f"{prefix}-{suffix}" in bom_by_pn
        assert "BALL-D18" in bom_by_pn and "SHCS-M6x20" in bom_by_pn

        cad_mass = sum(p["qty"] * p["mass_each_kg"] for p in ssot["cad_parts"])
        lib = erg["cog_stability"]["component_library"]
        erg_mass = sum(
            (lib[c]["mass_kg"] if isinstance(c, str) else c["mass_kg"])
            for c in erg["cog_stability"]["states"][0]["components"]
        )
        assert abs(cad_mass - erg_mass) < 1e-4


def test_rev_a_fails_all_four_stdlib_gates():
    rc, tol = _run_json("tolerance_bearing_check.py", ["--input", str(EX_DIR / "rev_a_tolerance.json")])
    assert rc == 2 and tol["status"] == "FAIL"
    failed_ids = {r["id"] for r in tol["results"] if r["status"] == "FAIL"}
    assert failed_ids == {"seat_ring_to_base_thrust_land", "clamp_bolt_m6"}

    rc, erg = _run_json("ergonomics_check.py", ["--input", str(EX_DIR / "rev_a_ergonomics.json")])
    assert rc == 2 and erg["status"] == "FAIL"

    rc, dfm = _run_json("dfm_inspection_check.py", ["--input", str(EX_DIR / "rev_a_dfm.json")])
    assert rc == 2 and dfm["status"] == "FAIL"
    assert {r["id"] for r in dfm["results"] if r["status"] == "FAIL"} == {"seat_bore_tur", "flange_plate_stock"}

    rc, cots = _run_json("cots_envelope_check.py", ["--input", str(EX_DIR / "rev_a_cots.json")])
    assert rc == 2 and cots["status"] == "FAIL" and cots["failed_items"] == ["SENS-T1"]

    rc, ssot = _run_json("ssot_bom_check.py", ["--input", str(EX_DIR / "rev_a_ssot.json")])
    assert rc == 2 and ssot["status"] == "FAIL" and ssot["total_discrepancies"] == 1


def test_rev_b_passes_all_four_stdlib_gates_and_fff_baseline():
    for script, args in (
        ("tolerance_bearing_check.py", ["--input", str(EX_DIR / "rev_b_tolerance.json")]),
        ("ergonomics_check.py", ["--input", str(EX_DIR / "rev_b_ergonomics.json")]),
        ("dfm_inspection_check.py", ["--input", str(EX_DIR / "rev_b_dfm.json")]),
        ("cots_envelope_check.py", ["--input", str(EX_DIR / "rev_b_cots.json"), "--require-evidence-files"]),
    ):
        rc, payload = _run_json(script, args)
        assert rc == 0 and payload["status"] == "PASS", (script, payload)
        if script == "cots_envelope_check.py":
            assert payload["provenance_status"] == "PASS"
            assert payload["evidence_summary"]["artifact_hashed"] == ["SENS-T1"]
            assert payload["items"][0]["evidence_quote_matched"] is True

    # Non-initial revision B without --baseline MUST fail closed (INCONCLUSIVE, exit 1)
    rc_nobase, nobase_payload = _run_json("ssot_bom_check.py", ["--input", str(EX_DIR / "rev_b_ssot.json")])
    assert rc_nobase == 1 and nobase_payload["status"] == "INCONCLUSIVE"
    assert any("baseline" in r.lower() for r in nobase_payload["inconclusive_reasons"])

    rc_base, base_payload = _run_json(
        "ssot_bom_check.py",
        [
            "--input", str(EX_DIR / "rev_b_ssot.json"),
            "--baseline", str(EX_DIR / "rev_a_ssot.json"),
            "--require-source-artifacts",
        ],
    )
    assert rc_base == 0 and base_payload["status"] == "PASS"
    assert base_payload["tabular_consistency_status"] == "PASS"
    assert base_payload["provenance_status"] == "artifact_hashed"
    assert base_payload["verified_source_artifacts"]["cad_step"]["status"] == "verified"
    assert "fff_baseline_delta" in base_payload["checked_sections"]
    assert base_payload["unquantified_ar_items"] == ["TLK-MED-243"]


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
    wrench_a = [tc for tc in a["tool_checks"] if tc["id"] == "clamp_bolt_1_wrench_60deg"][0]
    assert wrench_a["status"] == "FAIL"  # 60 deg finite-width wrench blocked
    ball_a = [s for s in a["support_checks"] if s["part"] == "alignment_ball"][0]
    assert ball_a["status"] == "FAIL" and ball_a["drop_blocked"] is False
    assert a["clearance_profiles"][0]["status"] == "FAIL"
    assert abs(a["clearance_profiles"][0]["min_gap_mm"] - 0.7) < 0.05
    assert len(a["clearance_profiles"][0]["stations"]) == a["clearance_profiles"][0]["stations_evaluated"] > 0

    rc_b, b = _run_json("cad_dfa_audit.py", ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", plan])
    assert rc_b == 0 and b["status"] == "PASS"
    assert len(b["tool_checks"]) == 7 and all(tc["status"] == "PASS" for tc in b["tool_checks"])
    assert b["bop_warning_count"] == 0
    assert "seat_ring" in b["support_graph"]["grounded_parts"]
    assert "alignment_ball" in b["support_graph"]["grounded_parts"]
    assert "bottom_service_cover" in b["support_graph"]["grounded_parts"]
    assert len(b["support_graph"]["grounded_parts"]) == 12
    assert not b["support_graph"]["ungrounded_parts"]
    assert not b["support_graph"]["unverified_parts"]
    assert abs(b["clearance_profiles"][0]["min_gap_mm"] - 2.5) < 0.05
    assert len(b["clearance_profiles"][0]["stations"]) == b["clearance_profiles"][0]["stations_evaluated"] > 0

    # Conservative 3-band gap(z) boundary: with default kernel_tol=1e-4, gap == req (2.5) -> WARN (3);
    # with kernel_tol=0.0, exact boundary 2.5 -> PASS (0)!
    plan_25 = json.loads((EX_DIR / "assembly_plan.json").read_text(encoding="utf-8"))
    plan_25["clearance_profiles"][0]["min_required_gap_mm"] = 2.5
    p25 = tmp_path / "plan_25.json"
    p25.write_text(json.dumps(plan_25), encoding="utf-8")
    rc_25_w, b25_w = _run_json("cad_dfa_audit.py", ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", str(p25)])
    assert rc_25_w == 3 and b25_w["clearance_profiles"][0]["status"] == "WARN"

    plan_25["kernel_tol_mm"] = 0.0
    p25_zero = tmp_path / "plan_25_zero.json"
    p25_zero.write_text(json.dumps(plan_25), encoding="utf-8")
    rc_25_p, b25_p = _run_json("cad_dfa_audit.py", ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", str(p25_zero)])
    assert rc_25_p == 0 and b25_p["clearance_profiles"][0]["status"] == "PASS"


def test_rev_b_oring_groove_wall_continuous_at_guide_stud_angles():
    """Witness probe confirming Rev B O-ring outer groove wall (R=40.80 mm) is unbroken at guide-stud angles."""
    import math

    backend = cda.load_occt_backend("auto")
    if backend is None:
        return
    parts = backend.load_step(EX_DIR / "rev_b_fixed.step")
    cover = parts["bottom_service_cover"]
    # Outer wall of O-ring groove spans R = 40.80..43.60 mm over Z = -2.70..0.0 mm (+2.80 mm ligament!)
    full_cyl_vol = math.pi * (0.20 ** 2) * 2.70
    for r_probe in (41.20, 43.00):
        for deg in (0.0, 30.0, 200.0):
            rad = math.radians(deg)
            probe = backend.make_cylinder(
                (r_probe * math.cos(rad), r_probe * math.sin(rad), -2.70),
                (0.0, 0.0, 1.0),
                0.20,
                2.70,
            )
            ov = backend.common_volume(cover, probe)
            assert abs(ov - full_cyl_vol) < 1e-4, (r_probe, deg, ov, full_cyl_vol)


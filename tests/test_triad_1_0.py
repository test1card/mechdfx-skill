"""Triad 1.0 / 1.1 / 1.2 integration, contract, and adversarial regression tests for MechDfX (v0.7.0).

Covers:
  1. Shared triad_envelope.v1 emitted by all 6 deterministic scripts (and error envelopes)
  2. RKD/SSOT schema alignment: `designation` alias + fail-closed conflict, `modeled` qty >= 1,
     `AR` & fractional `consumable`/`bulk_consumable`/`reference` classification (`qty_kind`, `qty_milli`, `qty_exact`)
  3. CAD extraction (`--export-cad-facts` / `--export-mass-props`) + mandatory regression test:
     36 mm overall height flange (14 mm base + 22 mm protruding boss/neck) vs 15 mm plate stock -> FAIL
  4. Canonical parameter provenance enum + fail-closed `agent_assumption` release gate across all checkers
  5. VCRM <-> Charter `triad_requirement.v1` round-trip validation/export + `working_clearance_cad.v1` witness
  6. All P0/P1 adversarial regressions (anti-spoofing, sound um flooring, 3D billet + finished_max,
     no inward bbox rounding, baseline provenance, input manifest binding, schema-code parity, zero tracebacks)
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SCHEMAS = ROOT / "schemas"
EX_DIR = ROOT / "examples" / "flanged-housing-dfa"

sys.path.insert(0, str(SCRIPTS))
import cad_dfa_audit as cda  # noqa: E402
import cots_envelope_check as cec  # noqa: E402
import dfm_inspection_check as dfm  # noqa: E402
import ergonomics_check as erg  # noqa: E402
import ssot_bom_check as ssot  # noqa: E402
import tolerance_bearing_check as tbc  # noqa: E402
import triad_contract as tc  # noqa: E402

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ENVELOPE_REQUIRED_KEYS = {
    "schema",
    "tool",
    "tool_version",
    "check_type",
    "revision",
    "cad_sha256",
    "input_sha256",
    "modes_checked",
    "checked_items",
    "skipped_checks",
    "open_limitations",
    "status",
}


def _require_occt_or_skip():
    be = cda.load_occt_backend("auto")
    if be is None:
        if os.environ.get("MECHDFX_REQUIRE_OCCT") == "1":
            pytest.fail("MECHDFX_REQUIRE_OCCT=1 set, but no OCCT backend was loaded!")
        return None
    return be


def _run_json(script: str, args: list[str], stdin_text: str | None = None) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args, "--json"],
        cwd=ROOT,
        input=stdin_text,
        capture_output=True,
        text=True,
    )
    assert not proc.stderr.strip(), (script, proc.returncode, proc.stderr)
    return proc.returncode, json.loads(proc.stdout)


def _assert_valid_envelope(payload: dict, expected_check_type: str) -> dict:
    assert "triad_envelope" in payload, f"Missing triad_envelope in {payload.keys()}"
    env = payload["triad_envelope"]
    assert set(env.keys()) == ENVELOPE_REQUIRED_KEYS
    assert env["schema"] == "triad_envelope.v1"
    assert env["tool"] == "mechdfx"
    assert env["tool_version"] == tc.TOOL_VERSION == "0.7.0"
    assert env["check_type"] == expected_check_type
    assert env["check_type"] in tc.CANONICAL_CHECK_TYPE_SET
    assert env["status"] == payload["status"]
    assert SHA256_RE.fullmatch(env["input_sha256"])
    if env["cad_sha256"] is not None:
        assert SHA256_RE.fullmatch(env["cad_sha256"])
    assert isinstance(env["modes_checked"], list)
    assert isinstance(env["checked_items"], list)
    assert isinstance(env["skipped_checks"], list)
    assert isinstance(env["open_limitations"], list)
    return env


def _export_shapes_to_step(backend, named_shapes: list[tuple[str, object]], out_step: Path) -> None:
    if backend.name == "freecad":
        FC, Import = backend.FreeCAD, backend.Import
        doc = FC.newDocument("triad_step_test")
        try:
            objs = []
            for label, sh in named_shapes:
                o = doc.addObject("Part::Feature", label)
                o.Label = label
                o.Shape = sh
                objs.append(o)
            doc.recompute()
            Import.export(objs, str(out_step))
        finally:
            FC.closeDocument(doc.Name)
    else:
        import build123d as b3d

        children = []
        for label, sh in named_shapes:
            s = b3d.Solid(sh)
            s.label = label
            children.append(s)
        b3d.export_step(b3d.Compound(children=children), str(out_step))


# ---------------------------------------------------------------------------
# 1. triad_envelope.v1 across all 6 deterministic scripts
# ---------------------------------------------------------------------------


def test_triad_envelope_emitted_by_all_six_scripts_on_rev_b():
    cases = [
        ("tolerance_bearing_check.py", ["--input", str(EX_DIR / "rev_b_tolerance.json")], "tolerance_bearing"),
        ("ergonomics_check.py", ["--input", str(EX_DIR / "rev_b_ergonomics.json")], "ergonomics"),
        ("dfm_inspection_check.py", ["--input", str(EX_DIR / "rev_b_dfm.json")], "dfm_inspection"),
        ("cots_envelope_check.py", ["--input", str(EX_DIR / "rev_b_cots.json"), "--require-evidence-files"], "cots_envelope"),
        (
            "ssot_bom_check.py",
            [
                "--input", str(EX_DIR / "rev_b_ssot.json"),
                "--baseline", str(EX_DIR / "rev_a_ssot.json"),
                "--require-source-artifacts",
            ],
            "ssot_bom",
        ),
    ]
    for script, args, expected_type in cases:
        rc, payload = _run_json(script, args)
        assert rc == 0 and payload["status"] == "PASS", (script, payload)
        env = _assert_valid_envelope(payload, expected_type)
        assert env["open_limitations"] == []
        assert env["checked_items"]
        if expected_type == "ssot_bom":
            assert env["revision"] == "B"
            assert env["cad_sha256"] == payload["verified_source_artifacts"]["cad_step"]["sha256"]

    # Subcommand CLI paths also emit triad_envelope.v1
    rc_sub, p_sub = _run_json("tolerance_bearing_check.py", ["bearing-wall", "--t-min", "2"])
    assert rc_sub == 0
    _assert_valid_envelope(p_sub, "tolerance_bearing")

    rc_dfm, p_dfm = _run_json("dfm_inspection_check.py", ["stock-allowance", "--raw-stock-nom", "20", "--finished-max", "16"])
    assert rc_dfm == 0
    _assert_valid_envelope(p_dfm, "dfm_inspection")

    # 6th script: cad_dfa_audit.py
    backend = _require_occt_or_skip()
    rc_cad, p_cad = _run_json(
        "cad_dfa_audit.py",
        ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", str(EX_DIR / "assembly_plan.json")],
    )
    env_cad = _assert_valid_envelope(p_cad, "cad_dfa")
    if backend is not None:
        assert rc_cad == 0 and p_cad["status"] == "PASS"
        assert env_cad["cad_sha256"] == hashlib.sha256((EX_DIR / "rev_b_fixed.step").read_bytes()).hexdigest()
        assert env_cad["open_limitations"] == []
    else:
        assert rc_cad == 1 and p_cad["status"] == "INCONCLUSIVE"


# ---------------------------------------------------------------------------
# 2. SSOT / RKD schema alignment: designation alias, modeled qty>=1, AR & fractional
# ---------------------------------------------------------------------------


def test_ssot_designation_alias_and_fail_closed_conflict(tmp_path):
    base_pkg = {
        "document_header": {"designation": "ASM-2026-001", "revision": "A"},
        "cad_parts": [{"part_number": "FLG-01", "qty": 1, "mass_each_kg": 1.25}],
        "bom_items": [
            {"part_number": "FLG-01", "parent_assembly": "ASM-2026-001", "qty": 1, "mass_each_kg": 1.25},
        ],
    }
    schema = json.loads((SCHEMAS / "ssot_package.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(base_pkg)

    res_ok = ssot.check_ssot_consistency(base_pkg)
    assert res_ok["status"] == "PASS"
    assert res_ok["document_header"]["designation"] == "ASM-2026-001"
    _assert_valid_envelope(res_ok, "ssot_bom")

    rev_b = {
        "document_header": {"designation": "ASM-2026-001", "doc_id": "ASM-2026-001", "revision": "B"},
        "cad_parts": [{"part_number": "FLG-01", "qty": 1, "mass_each_kg": 1.25}],
        "bom_items": [{"part_number": "FLG-01", "parent_assembly": "ASM-2026-001", "qty": 1, "mass_each_kg": 1.25}],
    }
    assert ssot.check_ssot_consistency(rev_b, baseline=base_pkg)["status"] == "PASS"

    bad_conflict = {
        "document_header": {"designation": "ASM-2026-001", "doc_id": "ASM-9999-999", "revision": "A"},
        "cad_parts": [{"part_number": "FLG-01", "qty": 1, "mass_each_kg": 1.25}],
        "bom_items": [{"part_number": "FLG-01", "qty": 1, "mass_each_kg": 1.25}],
    }
    with pytest.raises(ValueError, match="conflicting designation"):
        ssot.check_ssot_consistency(bad_conflict)

    p_bad = tmp_path / "conflict.json"
    p_bad.write_text(json.dumps(bad_conflict), encoding="utf-8")
    rc, payload = _run_json("ssot_bom_check.py", ["--input", str(p_bad)])
    assert rc == 64 and payload["status"] == "USAGE_ERROR" and payload["error_code"] == "SCHEMA_ERROR"
    _assert_valid_envelope(payload, "ssot_bom")

    bad_conflict2 = {
        "document_header": {"designation": "ASM-2026-001", "document_id": "OTHER-002", "revision": "A"},
        "cad_parts": [{"part_number": "FLG-01", "qty": 1}],
        "bom_items": [{"part_number": "FLG-01", "qty": 1}],
    }
    with pytest.raises(ValueError, match="conflicting designation"):
        ssot.check_ssot_consistency(bad_conflict2)


def test_ssot_ar_fractional_consumables_modeled_qty_ge_1_and_baseline_provenance():
    schema = json.loads((SCHEMAS / "ssot_package.schema.json").read_text(encoding="utf-8"))
    val = Draft202012Validator(schema)

    pkg = {
        "document_header": {"designation": "ASM-2026-002", "revision": "A"},
        "cad_parts": [{"part_number": "BODY-01", "qty": 1, "mass_each_kg": Decimal("2.0")}],
        "bom_items": [
            {"part_number": "BODY-01", "qty": 1, "mass_each_kg": Decimal("2.0"), "cad_status": "modeled"},
            {"part_number": "GREASE-V1", "qty": "AR", "notes": "Thin coat on O-ring per step 4", "cad_status": "consumable"},
            {"part_number": "SEALANT-S2", "qty": "AR", "uom": "mL", "cad_status": "bulk_consumable"},
            {"part_number": "WIRE-PTFE", "qty": Decimal("1.375"), "uom": "m", "mass_each_kg": Decimal("0.04"), "cad_status": "consumable"},
            {"part_number": "DWG-REF-01", "qty": 1, "cad_status": "reference"},
        ],
    }
    val.validate(pkg)
    res = ssot.check_ssot_consistency(pkg)
    assert res["status"] == "PASS"
    cls = res["bom_qty_classification"]
    assert cls["BODY-01"]["qty_kind"] == "discrete" and cls["BODY-01"]["qty"] == 1
    assert cls["GREASE-V1"]["qty_kind"] == "as_required" and cls["GREASE-V1"]["ar_justification"] == "notes"
    assert cls["SEALANT-S2"]["qty_kind"] == "as_required" and cls["SEALANT-S2"]["uom"] == "mL"
    assert cls["WIRE-PTFE"]["qty_kind"] == "continuous_milli" and cls["WIRE-PTFE"]["qty_milli"] == 1375
    assert cls["WIRE-PTFE"]["qty_exact"] == "1.375" and cls["WIRE-PTFE"]["qty_milli_rounded"] is False
    assert cls["DWG-REF-01"]["cad_status"] == "reference" and cls["DWG-REF-01"]["qty_kind"] == "discrete"
    assert set(res["unquantified_ar_items"]) == {"GREASE-V1", "SEALANT-S2"}

    # P0-06: modeled qty == 0 MUST be rejected by BOTH JSON Schema and Python!
    bad_zero = {
        "document_header": {"designation": "ASM-000", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 0, "mass_each_kg": 1}],
        "bom_items": [{"part_number": "P1", "qty": 0, "mass_each_kg": 1}],
    }
    with pytest.raises(ValidationError):
        val.validate(bad_zero)
    with pytest.raises(ValueError, match="positive integer >= 1"):
        ssot.check_ssot_consistency(bad_zero)

    # P1-09: modeled AR and fractional qty rejected by BOTH schema and Python
    for bad_q in ("AR", 1.5):
        bad_m = {
            "cad_parts": [{"part_number": "P1", "qty": 1}],
            "bom_items": [{"part_number": "P1", "qty": bad_q, "uom": "ea", "cad_status": "modeled"}],
        }
        with pytest.raises(ValidationError):
            val.validate(bad_m)
        with pytest.raises(ValueError):
            ssot.check_ssot_consistency(bad_m)

    # P1-03: bare AR with ONLY mass_each_kg (no uom and no notes) rejected fail-closed!
    bad_ar_mass = {
        "document_header": {"designation": "ASM-002", "revision": "A"},
        "cad_parts": [{"part_number": "BODY-01", "qty": 1, "mass_each_kg": 2.0}],
        "bom_items": [
            {"part_number": "BODY-01", "qty": 1, "mass_each_kg": 2.0},
            {"part_number": "BARE-AR", "qty": "AR", "mass_each_kg": 2.0, "cad_status": "bulk_consumable"},
        ],
    }
    with pytest.raises(ValueError, match="qty='AR' requires"):
        ssot.check_ssot_consistency(bad_ar_mass)

    # P1-04: positive fractional qty rounding to 0 milli triggers INCONCLUSIVE + exact qty preserved
    tiny_frac = {
        "document_header": {"designation": "ASM-002", "revision": "A"},
        "cad_parts": [{"part_number": "BODY-01", "qty": 1, "mass_each_kg": 2.0}],
        "bom_items": [
            {"part_number": "BODY-01", "qty": 1, "mass_each_kg": 2.0},
            {"part_number": "DROP-01", "qty": Decimal("0.0004"), "uom": "L", "cad_status": "consumable"},
        ],
    }
    r_tiny = ssot.check_ssot_consistency(tiny_frac)
    assert r_tiny["status"] == "INCONCLUSIVE"
    assert r_tiny["bom_qty_classification"]["DROP-01"]["qty_exact"] == "0.0004"
    assert r_tiny["bom_qty_classification"]["DROP-01"]["qty_milli_rounded"] is True

    # P0-07 (2): baseline with agent_assumption MUST block clean PASS!
    base_assump = {
        "document_header": {"designation": "ASM-003", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
        "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0, "provenance": {"mass_each_kg": "agent_assumption"}}],
    }
    cur_clean = {
        "document_header": {"designation": "ASM-003", "revision": "B"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
        "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0, "provenance": {"mass_each_kg": "measured_cad"}}],
    }
    r_bp = ssot.check_ssot_consistency(cur_clean, baseline=base_assump)
    assert r_bp["status"] == "INCONCLUSIVE"
    assert any("baseline.bom_items[P1].mass_each_kg" in m for m in r_bp["triad_envelope"]["open_limitations"])


# ---------------------------------------------------------------------------
# 3. Mandatory Integration Regression Test: 36 mm overall flange vs 15 mm plate
#    + P0-04, P0-05, P0-08, P1-10, P1-11
# ---------------------------------------------------------------------------


def test_mandatory_regression_36mm_flange_from_15mm_plate_fails_with_cad_extraction(tmp_path):
    # Direct bbox / envelope / 3D billet checks (pure stdlib, always runs)
    r_bbox = dfm.check_stock_allowance(
        stock_thickness_mm=15,
        finished_max_mm=14,
        cad_bbox_mm=[-100, -100, 0, 100, 100, 36],
    )
    assert r_bbox["status"] == "FAIL" and r_bbox["finished_max_mm"] == 36.0
    assert any("understates CAD overall dimension" in r for r in r_bbox["reasons"])

    r_env = dfm.check_stock_allowance(raw_stock_nom_mm=15, part_envelope_mm=[200, 200, 36], stock_axis="min")
    assert r_env["status"] == "FAIL" and r_env["finished_max_mm"] == 36.0

    # P0-04: 3D billet check MUST enforce finished_max_mm AND report consistent negative margin!
    r_p04 = dfm.check_stock_allowance(
        raw_stock_mm=[15, 15, 15],
        part_envelope_mm=[10, 10, 10],
        finished_max_mm=36,
    )
    assert r_p04["status"] == "FAIL"
    assert r_p04["finished_max_mm"] == 36.0
    assert r_p04["required_raw_min_mm"] == 37.0
    assert r_p04["allowance_margin_mm"] == -22.0

    # P0-04: explicit stock_axis="z" respected on 3D billet (Z stock 15 < Z part 36 -> FAIL even though X stock 250 > 36!)
    r_p04_ax = dfm.check_stock_allowance(
        raw_stock_mm=[250, 250, 15],
        part_envelope_mm=[200, 200, 36],
        stock_axis="z",
    )
    assert r_p04_ax["status"] == "FAIL" and r_p04_ax["allowance_margin_mm"] < 0

    r_ok = dfm.check_stock_allowance(
        stock_thickness_mm=40,
        part_envelope_mm=[200, 200, 36],
        stock_minus_tol_mm=Decimal("0.8"),
        machined_sides=2,
        min_skim_per_side_mm=Decimal("0.5"),
    )
    assert r_ok["status"] == "PASS"

    # Full end-to-end 3D STEP -> cad_dfa_audit --export-cad-facts -> dfm_inspection_check stock-allowance
    backend = _require_occt_or_skip()
    if backend is None:
        return

    base_disc = backend.make_cylinder((0, 0, 0), (0, 0, 1), 100.0, 14.0)
    neck_boss = backend.make_cylinder((0, 0, 14.0), (0, 0, 1), 40.0, 22.0)
    flange_36mm = backend.fuse(base_disc, neck_boss)
    mating_ring = backend.make_cylinder((0, 0, 38.5), (0, 0, 1), 40.0, 10.0)

    step_path = tmp_path / "flange_36mm_assembly.step"
    _export_shapes_to_step(backend, [("flange_36mm", flange_36mm), ("mating_ring", mating_ring)], step_path)
    expected_step_sha = hashlib.sha256(step_path.read_bytes()).hexdigest()

    # 1) Export CAD facts WITHOUT densities -> status is DIAGNOSTIC (P0-08: never impersonates cad_dfa PASS!)
    rc_f, facts = _run_json("cad_dfa_audit.py", ["--step", str(step_path), "--export-cad-facts"])
    assert rc_f == 0 and facts["status"] == "DIAGNOSTIC"
    assert facts["step_sha256"] == expected_step_sha
    assert facts["total_mass_kg"] is None
    f_part = facts["parts"]["flange_36mm"]
    assert f_part["overall_dims_mm"] == pytest.approx([200.0, 200.0, 36.0], abs=1e-2)
    assert f_part["min_dim_mm"] == pytest.approx(36.0, abs=1e-2)
    assert f_part["provenance"]["overall_dims_mm"] == "measured_cad"
    assert facts["global_min_clearance_mm"] == pytest.approx(2.5, abs=1e-3)
    env_f = _assert_valid_envelope(facts, "cad_dfa")
    assert env_f["cad_sha256"] == expected_step_sha
    assert set(cda.EXTRACTION_SKIPPED_DFA_CHECKS) <= set(env_f["skipped_checks"])

    # P1-11: changing --densities-json changes input_sha256 AND records density/mass provenance
    d1 = tmp_path / "dens1.json"
    d2 = tmp_path / "dens2.json"
    d1.write_text(json.dumps({"default": 2700}), encoding="utf-8")
    d2.write_text(json.dumps({"default": {"density_kg_m3": 7850, "provenance": "catalog_datasheet"}}), encoding="utf-8")
    _, f_d1 = _run_json("cad_dfa_audit.py", ["--step", str(step_path), "--export-mass-props", "--densities-json", str(d1)])
    _, f_d2 = _run_json("cad_dfa_audit.py", ["--step", str(step_path), "--export-mass-props", "--densities-json", str(d2)])
    assert f_d1["triad_envelope"]["input_sha256"] != f_d2["triad_envelope"]["input_sha256"]
    assert f_d2["parts"]["flange_36mm"]["provenance"]["density_kg_m3"] == "catalog_datasheet"
    assert f_d2["parts"]["flange_36mm"]["provenance"]["mass_kg"] == "computed_solver"

    facts_path = tmp_path / "cad_facts.json"
    facts_path.write_text(json.dumps(facts, indent=2), encoding="utf-8")

    # 2) DFM stock-allowance CLI against exported CAD facts with 15 mm plate -> FAIL (exit 2)
    rc_dfm_fail, dfm_fail = _run_json(
        "dfm_inspection_check.py",
        [
            "stock-allowance",
            "--stock-thickness", "15",
            "--finished-max", "14",
            "--cad-facts", str(facts_path),
            "--part", "flange_36mm",
        ],
    )
    assert rc_dfm_fail == 2 and dfm_fail["status"] == "FAIL"
    assert dfm_fail["finished_max_mm"] == pytest.approx(36.0, abs=1e-2)
    assert dfm_fail["cad_sha256"] == expected_step_sha
    env_dfm = _assert_valid_envelope(dfm_fail, "dfm_inspection")
    assert env_dfm["cad_sha256"] == expected_step_sha and env_dfm["status"] == "FAIL"

    # 3) Batch JSON DFM referencing cad_facts_file with 15 mm -> FAIL; 40 mm -> PASS
    schema_dfm = json.loads((SCHEMAS / "dfm_inspection.schema.json").read_text(encoding="utf-8"))
    batch_fail = {
        "checks": [{
            "id": "flange_plate_stock_36mm",
            "type": "stock_allowance",
            "stock_thickness_mm": 15,
            "finished_max_mm": 14,
            "cad_facts_file": facts_path.name,
            "part_name": "flange_36mm",
        }]
    }
    Draft202012Validator(schema_dfm).validate(batch_fail)
    bp_fail = tmp_path / "dfm_fail.json"
    bp_fail.write_text(json.dumps(batch_fail), encoding="utf-8")
    rc_bf, res_bf = _run_json("dfm_inspection_check.py", ["--input", str(bp_fail)])
    assert rc_bf == 2 and res_bf["status"] == "FAIL"
    assert res_bf["triad_envelope"]["cad_sha256"] == expected_step_sha
    assert res_bf["triad_envelope"]["checked_items"] == ["stock_allowance"]

    batch_pass = {
        "checks": [{
            "id": "flange_plate_stock_40mm",
            "type": "stock_allowance",
            "stock_thickness_mm": 40,
            "cad_facts_file": facts_path.name,
            "part_name": "flange_36mm",
        }]
    }
    bp_pass = tmp_path / "dfm_pass.json"
    bp_pass.write_text(json.dumps(batch_pass), encoding="utf-8")
    rc_bp, res_bp = _run_json("dfm_inspection_check.py", ["--input", str(bp_pass)])
    assert rc_bp == 0 and res_bp["status"] == "PASS"

    # P1-10: 14.00004 mm OCCT solid MUST NOT round inward to 14.0000 mm and falsely pass 15 mm stock (+1 mm skim)!
    plate_over = backend.make_box(50.0, 50.0, 14.00004, (0, 0, 0))
    step_over = tmp_path / "plate_14_00004.step"
    _export_shapes_to_step(backend, [("plate_over", plate_over)], step_over)
    _, facts_over = _run_json("cad_dfa_audit.py", ["--step", str(step_over), "--export-cad-facts"])
    fp_over = tmp_path / "facts_over.json"
    fp_over.write_text(json.dumps(facts_over), encoding="utf-8")
    rc_over, res_over = _run_json(
        "dfm_inspection_check.py",
        ["stock-allowance", "--stock-thickness", "15", "--cad-facts", str(fp_over), "--part", "plate_over"],
    )
    assert rc_over == 2 and res_over["status"] == "FAIL"


def test_p0_05_p0_08_dfm_rejects_contradictory_facts_and_cad_rejects_conflicting_modes(tmp_path):
    sha_a = "a" * 64
    sha_b = "b" * 64

    # P0-05: contradictory bbox (14 mm) vs overall_dims_mm (36 mm) -> SCHEMA_ERROR
    bad_contradict = {
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "mode": "export_cad_facts",
        "status": "DIAGNOSTIC",
        "step_sha256": sha_b,
        "parts": {
            "flange": {
                "bbox_mm": [0, 0, 0, 200, 200, 14],
                "overall_dims_mm": [200, 200, 36],
                "provenance": {"bbox_mm": "measured_cad", "overall_dims_mm": "measured_cad"},
            }
        },
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="DIAGNOSTIC", input_sha256=sha_b, cad_sha256=sha_b,
            checked_items=["bounding_boxes"],
        ),
    }
    fp_c = tmp_path / "contradict.json"
    fp_c.write_text(json.dumps(bad_contradict), encoding="utf-8")
    with pytest.raises(ValueError, match="Conflicting CAD bounding dimensions"):
        dfm.check_stock_allowance(stock_thickness_mm=15, cad_facts_file=str(fp_c), part_name="flange")

    # P0-05: upstream status="FAIL" + bbox agent_assumption -> NEVER PASS!
    bad_fail_facts = {
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "mode": "export_cad_facts",
        "status": "FAIL",
        "step_sha256": sha_b,
        "parts": {
            "flange": {
                "bbox_mm": [0, 0, 0, 200, 200, 14],
                "overall_dims_mm": [200, 200, 14],
                "provenance": {"bbox_mm": "agent_assumption"},
            }
        },
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="FAIL", input_sha256=sha_b, cad_sha256=sha_b,
            checked_items=["bounding_boxes"], open_limitations=["Upstream failure"],
        ),
    }
    fp_f = tmp_path / "fail_facts.json"
    fp_f.write_text(json.dumps(bad_fail_facts), encoding="utf-8")
    r_f = dfm.check_stock_allowance(stock_thickness_mm=40, cad_facts_file=str(fp_f), part_name="flange")
    assert r_f["status"] == "FAIL" and any("agent_assumption" in m for m in r_f["open_limitations"])

    # P0-05: conflicting batch cad_sha256 (A) vs cad_facts step_sha256 (B) -> fail closed ValueError!
    clean_b_facts = dict(bad_fail_facts, status="DIAGNOSTIC")
    clean_b_facts["parts"]["flange"]["provenance"] = {"bbox_mm": "measured_cad"}
    clean_b_facts["triad_envelope"] = tc.build_triad_envelope(
        check_type="cad_dfa", status="DIAGNOSTIC", input_sha256=sha_b, cad_sha256=sha_b,
        checked_items=["bounding_boxes"],
    )
    fp_b = tmp_path / "clean_b.json"
    fp_b.write_text(json.dumps(clean_b_facts), encoding="utf-8")
    with pytest.raises(ValueError, match="Conflicting cad_sha256"):
        dfm.evaluate_batch({
            "cad_sha256": sha_a,
            "checks": [{"type": "stock_allowance", "stock_thickness_mm": 40, "cad_facts_file": fp_b.name, "part_name": "flange"}],
        }, base_dir=tmp_path)

    # P0-08: --export-mass-props --plan missing.json MUST fail closed INVALID_ARGS (exit 64)
    rc_conf, p_conf = _run_json(
        "cad_dfa_audit.py",
        ["--step", str(EX_DIR / "rev_b_fixed.step"), "--export-mass-props", "--plan", "missing.json"],
    )
    assert rc_conf == 64 and p_conf["error_code"] == "INVALID_ARGS"

    # P0-08: --export-cad-facts on rev_a_defective.step emits DIAGNOSTIC + skipped DFA scopes (NEVER cad_dfa PASS!)
    if _require_occt_or_skip() is not None:
        rc_a, facts_a = _run_json("cad_dfa_audit.py", ["--step", str(EX_DIR / "rev_a_defective.step"), "--export-cad-facts"])
        assert rc_a == 0 and facts_a["status"] == "DIAGNOSTIC"
        assert set(cda.EXTRACTION_SKIPPED_DFA_CHECKS) <= set(facts_a["triad_envelope"]["skipped_checks"])
        assert facts_a["triad_envelope"]["open_limitations"]


# ---------------------------------------------------------------------------
# 4. Parameter Provenance Gate, P0-07, P1-01, P1-02, P1-08, P1-09
# ---------------------------------------------------------------------------


def test_agent_assumption_provenance_bypasses_and_checked_items_anti_spoofing(tmp_path):
    # P0-07 (1): colliding whitespace-padded provenance keys rejected fail-closed!
    with pytest.raises(ValueError, match="whitespace"):
        tc.validate_provenance_map({"t_min_mm": "agent_assumption", " t_min_mm": "confirmed_engineer"})

    # P1-01: untrusted user item IDs MUST NOT forge checked_items!
    r_tol = tbc.evaluate_batch({
        "checks": [{
            "id": "bolt_torque",
            "type": "bearing_wall",
            "t_min_mm": 3.0,
            "chamfer_in_max_mm": 0.5,
            "chamfer_out_max_mm": 0.5,
        }]
    })
    assert r_tol["status"] == "PASS"
    assert r_tol["triad_envelope"]["checked_items"] == ["bearing_wall"]

    r_dfm_id = dfm.evaluate_batch({
        "checks": [{
            "id": "stock_allowance",
            "type": "sheet_metal",
            "thickness_mm": 2,
            "bend_radius_mm": 2,
        }]
    })
    assert r_dfm_id["status"] == "PASS"
    assert r_dfm_id["triad_envelope"]["checked_items"] == ["sheet_metal"]

    # agent_assumption blocks clean PASS across all checkers
    r_dfm = dfm.evaluate_batch({
        "checks": [{
            "id": "stock_1",
            "type": "stock_allowance",
            "raw_stock_nom_mm": 40,
            "finished_max_mm": 36,
            "provenance": {"raw_stock_nom_mm": "agent_assumption", "finished_max_mm": "extracted_drawing"},
        }]
    })
    assert r_dfm["status"] == "INCONCLUSIVE"
    assert r_dfm["triad_envelope"]["status"] == "INCONCLUSIVE"
    assert r_dfm["triad_envelope"]["open_limitations"] == r_dfm["open_limitations"]

    # FAIL is NEVER downgraded to INCONCLUSIVE
    r_dfm_fail = dfm.evaluate_batch({
        "checks": [{
            "type": "stock_allowance",
            "raw_stock_nom_mm": 15,
            "finished_max_mm": 36,
            "provenance": {"raw_stock_nom_mm": "agent_assumption"},
        }]
    })
    assert r_dfm_fail["status"] == "FAIL" and r_dfm_fail["triad_envelope"]["open_limitations"]

    # P1-02: scalar CLI subcommands support --provenance-json and --require-provenance
    rc_req, p_req = _run_json("tolerance_bearing_check.py", ["bearing-wall", "--t-min", "2", "--require-provenance"])
    assert rc_req == 1 and p_req["status"] == "INCONCLUSIVE"
    rc_assump, p_assump = _run_json(
        "tolerance_bearing_check.py",
        ["bearing-wall", "--t-min", "2", "--provenance-json", '{"t_min_mm": "agent_assumption"}'],
    )
    assert rc_assump == 1 and p_assump["status"] == "INCONCLUSIVE"

    # Ergonomics & COTS & SSOT agent_assumption checks
    assert erg.evaluate_batch({"handling": [{"part_id": "c", "mass_kg": 4, "provenance": {"mass_kg": "agent_assumption"}}]})["status"] == "INCONCLUSIVE"
    assert cec.check_cots_envelope({
        "operating_envelope": {"V_max_V": 12},
        "items": [{
            "id": "S1", "part_number": "RTD-100", "verified": True,
            "datasheet_source": "DS", "source_type": "primary_datasheet",
            "rated": {"V_max_V": 24}, "provenance": {"V_max_V": "agent_assumption"},
        }],
    }, allow_self_attested=True)["status"] == "INCONCLUSIVE"

    # P1-08: zero tracebacks on directory --densities-json, numeric part_name, and 401-digit integer limit
    rc_dir, p_dir = _run_json(
        "cad_dfa_audit.py",
        ["--step", str(EX_DIR / "rev_b_fixed.step"), "--export-mass-props", "--densities-json", str(tmp_path)],
    )
    assert rc_dir == 64 and p_dir["error_code"] == "IO_ERROR"

    p_num = tmp_path / "num_part.json"
    p_num.write_text(json.dumps({
        "checks": [{"type": "stock_allowance", "stock_thickness_mm": 20, "cad_facts_file": "x.json", "part_name": 123}]
    }), encoding="utf-8")
    rc_num, d_num = _run_json("dfm_inspection_check.py", ["--input", str(p_num)])
    assert rc_num == 64 and d_num["error_code"] == "SCHEMA_ERROR"

    p_big = tmp_path / "big_limit.json"
    p_big.write_text(
        '{"schema":"triad_requirement.v1","id":"R1","statement":"x","source_ref":"s","mode":"m",'
        '"target_object":"t","verification_method":"analysis","owner_tool":"mechdfx",'
        f'"criterion":{{"metric":"m","op":"<=","limit":{"9" * 401},"unit":"mm"}},'
        '"depends_on":[],"analysis_status":"PASS","experimental_status":"NOT_REQUIRED"}',
        encoding="utf-8",
    )
    rc_big, d_big = _run_json("triad_contract.py", ["validate-requirement", "--input", str(p_big)])
    assert rc_big == 64 and d_big["error_code"] == "SCHEMA_ERROR" and "triad_envelope" not in d_big

    # P1-09: negative schema parity checks
    dfm_v = Draft202012Validator(json.loads((SCHEMAS / "dfm_inspection.schema.json").read_text(encoding="utf-8")))
    with pytest.raises(ValidationError):
        dfm_v.validate({"checks": [{"type": "stock_allowance"}]})

    erg_v = Draft202012Validator(json.loads((SCHEMAS / "ergonomics.schema.json").read_text(encoding="utf-8")))
    with pytest.raises(ValidationError):
        erg_v.validate({"revision": "Rev B"})

    wc_v = Draft202012Validator(json.loads((SCHEMAS / "working_clearance_cad.schema.json").read_text(encoding="utf-8")))
    with pytest.raises(ValidationError):
        wc_v.validate({"clearance_id": "c1", "dg_mfg_um": 100, "dg_asm_um": 100})


# ---------------------------------------------------------------------------
# 5. VCRM <-> Charter (triad_requirement.v1) & working_clearance_cad.v1
#    + P0-01, P0-02, P0-03, P0-07(3), P1-05, P1-06, P1-07
# ---------------------------------------------------------------------------


def test_triad_requirement_v1_round_trip_no_ssot_spoofing_and_approval_guards(tmp_path):
    req_schema = json.loads((SCHEMAS / "triad_requirement.schema.json").read_text(encoding="utf-8"))
    req_v = Draft202012Validator(req_schema)

    vcrm_input = {
        "revision": "Rev B",
        "cad_sha256": "b" * 64,
        "entries": [
            {
                "req_id": "CL-001",
                "requirement": "Working radial clearance >= 1000 um across all operating modes",
                "source_ref": "Spec section 4.2",
                "mode": "cold_operating",
                "load_spec": "1 bar pressure + thermal contraction",
                "target_object": "Outer Shroud to Carrier",
                "method": "A+T",
                "owner_tool": "mechdfx",
                "criterion": {"metric": "g_work_min_um", "op": ">=", "limit": 1000.0, "unit": "um"},
                "depends_on": ["material:outer_shroud", "wall_thickness:housing_base"],
                "status": "verified",
                "evidence_ref": "working_clearance_cad.json",
            },
            {
                "req_id": "ER-002",
                "requirement": "Cover breakaway jack screw force >= 750 N",
                "source_ref": "Spec section 5.1",
                "mode": "service",
                "target_object": "Bottom Service Cover",
                "method": "A",
                "owner_tool": "mechdfx",
                "criterion": {"metric": "jack_total_capacity_N", "op": ">=", "limit": 750.0, "unit": "N"},
                "depends_on": ["fastener:jack_m6"],
                "status": "verified",
                "evidence_ref": "rev_b_ergonomics.json#disassembly",
            },
        ],
    }
    p_vcrm = tmp_path / "vcrm.json"
    p_vcrm.write_text(json.dumps(vcrm_input), encoding="utf-8")

    # P0-01 & P1-05: vcrm-export emits pure schema-valid triad_vcrm.v1 (NO fake ssot_bom envelope!)
    rc_exp, exported = _run_json("triad_contract.py", ["vcrm-export", "--input", str(p_vcrm)])
    assert rc_exp == 0 and exported["schema"] == "triad_vcrm.v1" and "triad_envelope" not in exported
    req_v.validate(exported)

    # Full CLI round-trip: pipe vcrm-export stdout directly into validate-requirement --input -
    # Entry 0 has experimental_status=PENDING_HARDWARE -> schema valid, closure INCONCLUSIVE (not PASS!)
    rc_rt, validated = _run_json("triad_contract.py", ["validate-requirement", "--input", "-"], stdin_text=json.dumps(exported))
    assert rc_rt == 1 and validated["schema_validation_status"] == "PASS" and validated["requirement_closure_status"] == "INCONCLUSIVE"
    assert "triad_envelope" not in validated  # NEVER impersonates ssot_bom!

    # Entry 1 alone (experimental_status=NOT_REQUIRED, analysis_status=PASS) closes cleanly as PASS
    rc_rt2, val2 = _run_json("triad_contract.py", ["validate-requirement", "--input", "-"], stdin_text=json.dumps(exported["requirements"][1]))
    assert rc_rt2 == 0 and val2["status"] == "PASS" and "triad_envelope" not in val2

    # P1-05: arbitrary non-canonical unit ("bananas") rejected by BOTH schema and Python
    bad_unit = dict(exported["requirements"][0], criterion={"metric": "m", "op": ">=", "limit": 1, "unit": "bananas"})
    with pytest.raises(ValidationError):
        req_v.validate(bad_unit)
    with pytest.raises(ValueError, match="canonical physical unit"):
        tc.validate_triad_requirement(bad_unit)

    # P1-06 / X4: experimental_status="APPROVED" rejected outright (Addendum 1.0.1); experimental_status="FAIL" forces FAIL!
    unsigned_app = dict(exported["requirements"][0], experimental_status="APPROVED")
    with pytest.raises(ValidationError):
        req_v.validate(unsigned_app)
    with pytest.raises(ValueError, match="experimental_status"):
        tc.validate_triad_requirement(unsigned_app)

    failed_exp = dict(exported["requirements"][0], experimental_status="FAIL")
    res_fe = tc.validate_triad_requirement_doc(failed_exp)
    assert res_fe["status"] == "FAIL" and res_fe["requirement_closure_status"] == "FAIL"


def test_working_clearance_cad_v1_sound_flooring_strict_upstream_and_cli_conflicts(tmp_path):
    wc_schema = json.loads((SCHEMAS / "working_clearance_cad.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(wc_schema)

    # 1) Negative mechanical clearance -> FAIL; missing cad_sha256 -> INCONCLUSIVE
    bad_neg = {
        "clearance_id": "tight_radial_gap",
        "cad_sha256": "c" * 64,
        "group_a": ["Shield_S1"],
        "group_b": ["Vacuum_Vessel"],
        "g_cad_min_um": 500,
        "dg_mfg_um": 350,
        "dg_asm_um": 250,
        "provenance": {
            "g_cad_min_um": "confirmed_engineer",
            "dg_mfg_um": "extracted_drawing",
            "dg_asm_um": "confirmed_engineer",
        },
    }
    Draft202012Validator(wc_schema).validate(bad_neg)
    r_neg = tc.build_working_clearance_cad(bad_neg)
    assert r_neg["status"] == "FAIL" and r_neg["g_cad_after_mech_um"] == -100
    _assert_valid_envelope(r_neg, "working_clearance_cad")

    # P0-07 (3) & P1-07: --input combined with CLI overrides fails closed INVALID_ARGS with canonical check_type!
    p_wc = tmp_path / "wc.json"
    p_wc.write_text(json.dumps(dict(bad_neg, g_cad_min_um=2500)), encoding="utf-8")
    rc_ov, p_ov = _run_json(
        "triad_contract.py",
        ["working-clearance-cad", "--input", str(p_wc), "--prov-mfg", "agent_assumption"],
    )
    assert rc_ov == 64 and p_ov["error_code"] == "INVALID_ARGS"
    _assert_valid_envelope(p_ov, "working_clearance_cad")

    # P0-02: envelope-free CAD facts file rejected fail-closed!
    no_env_facts = tmp_path / "no_env_facts.json"
    no_env_facts.write_text(json.dumps({
        "pairwise_min_clearances": [{"parts": ["A", "B"], "min_distance_mm": 2.5, "collision": False, "provenance": "agent_assumption"}]
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="triad_envelope"):
        tc.build_working_clearance_cad({
            "clearance_id": "no_env",
            "cad_facts_path": str(no_env_facts),
            "part_a": "A",
            "part_b": "B",
            "dg_mfg_um": 100,
            "dg_asm_um": 100,
            "cad_sha256": "d" * 64,
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })

    # P0-03: report path honors caller's larger kernel_tol_mm and reports the exact tolerance actually applied!
    sha_r = "e" * 64
    rep_tol = tmp_path / "rep_tol.json"
    rep_tol.write_text(json.dumps({
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "status": "PASS",
        "step_sha256": sha_r,
        "clearance_profiles": [{
            "id": "gap_1",
            "group_a_parts": ["Shield_S1"],
            "group_b_parts": ["Vacuum_Vessel"],
            "status": "PASS",
            "min_gap_mm": 2.55,
            "min_required_gap_mm": 1.0,
            "kernel_tol_mm": 0.001,
            "station_count": 1,
            "stations_evaluated": 1,
            "worst_station": {"source": "station_slice", "collision": False, "gap_mm": 2.55, "closest_pair": ["Shield_S1", "Vacuum_Vessel"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.55, 0.0, 0.0]]},
            "stations": [{"source": "station_slice", "collision": False, "gap_mm": 2.55, "closest_pair": ["Shield_S1", "Vacuum_Vessel"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.55, 0.0, 0.0]]}],
            "pair_min_gaps_mm": {"Shield_S1||Vacuum_Vessel": 2.55},
            "pair_collisions": {"Shield_S1||Vacuum_Vessel": False},
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="PASS", input_sha256=sha_r, cad_sha256=sha_r,
            checked_items=["clearance_profiles"],
        ),
    }), encoding="utf-8")
    r_ktol = tc.build_working_clearance_cad({
        "clearance_id": "gap_tol_check",
        "cad_report_path": str(rep_tol),
        "profile_id": "gap_1",
        "dg_mfg_um": 0,
        "dg_asm_um": 0,
        "kernel_tol_mm": Decimal("0.2"),
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    })
    assert r_ktol["g_cad_min_um"] == 2350 and r_ktol["kernel_tol_mm"] == 0.2

    # Live OCCT tests: P0-02 (INCONCLUSIVE report -> INCONCLUSIVE witness) & P0-03 (exact 2.4999996 mm -> 2499 um!)
    backend = _require_occt_or_skip()
    if backend is None:
        return

    # P0-03 live OCCT: 2.4999996 mm gap (0 tol) and 2.5000006 mm gap (1e-6 tol) MUST floor to 2499 um!
    for gap_val, ktol_val in ((2.4999996, "0"), (2.5000006, "0.000001")):
        b1 = backend.make_box(10, 10, 10, (0, 0, 0))
        b2 = backend.make_box(10, 10, 10, (0, 0, 10.0 + gap_val))
        sp_g = tmp_path / f"gap_{gap_val}.step"
        _export_shapes_to_step(backend, [("A", b1), ("B", b2)], sp_g)
        _, f_g = _run_json("cad_dfa_audit.py", ["--step", str(sp_g), "--export-cad-facts"])
        fp_g = tmp_path / f"facts_{gap_val}.json"
        fp_g.write_text(json.dumps(f_g), encoding="utf-8")
        rc_g, w_g = _run_json(
            "triad_contract.py",
            [
                "working-clearance-cad",
                "--clearance-id", "sub_um_test",
                "--cad-facts", str(fp_g),
                "--part-a", "A", "--part-b", "B",
                "--dg-mfg-um", "0", "--dg-asm-um", "0",
                "--g-req-um", "2500",
                "--kernel-tol-mm", ktol_val,
                "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
            ],
        )
        assert w_g["g_cad_min_um"] == 2499 and rc_g == 2 and w_g["status"] == "FAIL", (gap_val, ktol_val, w_g)

    # P0-02 live OCCT: Rev B CAD report with agent_assumption (INCONCLUSIVE) MUST NOT yield PASS witness!
    step_b = EX_DIR / "rev_b_fixed.step"
    step_b_sha = hashlib.sha256(step_b.read_bytes()).hexdigest()
    plan_assump = json.loads((EX_DIR / "assembly_plan.json").read_text(encoding="utf-8"))
    plan_assump["provenance"] = {"kernel_tol_mm": "agent_assumption"}
    p_pa = tmp_path / "plan_assump.json"
    p_pa.write_text(json.dumps(plan_assump), encoding="utf-8")
    rc_inc, rep_inc = _run_json("cad_dfa_audit.py", ["--step", str(step_b), "--plan", str(p_pa)])
    assert rc_inc == 1 and rep_inc["status"] == "INCONCLUSIVE"
    rep_inc_p = tmp_path / "rep_inc.json"
    rep_inc_p.write_text(json.dumps(rep_inc), encoding="utf-8")
    rc_w_inc, w_inc = _run_json(
        "triad_contract.py",
        [
            "working-clearance-cad",
            "--clearance-id", "from_inconclusive_cad",
            "--cad-report", str(rep_inc_p),
            "--profile-id", rep_inc["clearance_profiles"][0]["id"],
            "--dg-mfg-um", "350", "--dg-asm-um", "250",
            "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
        ],
    )
    assert rc_w_inc == 1 and w_inc["status"] == "INCONCLUSIVE" and w_inc["triad_envelope"]["open_limitations"]

    # Clean Rev B STEP direct measurement -> PASS
    rc_step, wc_step = _run_json(
        "triad_contract.py",
        [
            "working-clearance-cad",
            "--clearance-id", "shroud_to_carrier_radial",
            "--step", str(step_b),
            "--group-a", "outer_shroud", "--group-b", "cartridge_carrier",
            "--dg-mfg-um", "350", "--dg-asm-um", "250", "--g-req-um", "1000",
            "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
            "--revision", "Rev B", "--mode", "nominal_operating",
        ],
    )
    assert rc_step == 0 and wc_step["status"] == "PASS"
    assert wc_step["cad_sha256"] == step_b_sha and 2498 <= wc_step["g_cad_min_um"] <= 2500
    _assert_valid_envelope(wc_step, "working_clearance_cad")


def test_round2_blockers_duplicate_profiles_invalid_status_high_prec_floor_cad_override_and_ssot_mass_assumptions(tmp_path):
    sha_x = "f" * 64

    # 1. Duplicate profile_id in CAD report MUST fail closed (no order-dependent PASS/FAIL!)
    dup_rep = tmp_path / "dup_profiles.json"
    dup_rep.write_text(json.dumps({
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "status": "PASS",
        "step_sha256": sha_x,
        "clearance_profiles": [
            {"id": "dup_gap", "status": "PASS", "min_gap_mm": 3.0, "kernel_tol_mm": 0, "worst_station": {"collision": False}},
            {"id": "dup_gap", "status": "PASS", "min_gap_mm": 0.5, "kernel_tol_mm": 0, "worst_station": {"collision": False}},
        ],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="PASS", input_sha256=sha_x, cad_sha256=sha_x,
            checked_items=["clearance_profiles"],
        ),
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="Ambiguous duplicate profile_id"):
        tc.build_working_clearance_cad({
            "clearance_id": "c_dup", "cad_report_path": str(dup_rep), "profile_id": "dup_gap",
            "dg_mfg_um": 0, "dg_asm_um": 0,
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })

    # 2. Invalid upstream status ("APPROVED") rejected fail-closed!
    bad_st_rep = tmp_path / "approved_rep.json"
    bad_st_rep.write_text(json.dumps({
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "status": "APPROVED",
        "step_sha256": sha_x,
        "clearance_profiles": [{"id": "g1", "status": "PASS", "min_gap_mm": 3.0, "kernel_tol_mm": 0}],
        "triad_envelope": {
            "schema": "triad_envelope.v1", "tool": "mechdfx", "tool_version": "0.7.0",
            "check_type": "cad_dfa", "revision": None, "cad_sha256": sha_x, "input_sha256": sha_x,
            "modes_checked": [], "checked_items": ["clearance_profiles"], "skipped_checks": [],
            "open_limitations": [], "status": "APPROVED",
        },
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid upstream status"):
        tc.build_working_clearance_cad({
            "clearance_id": "c_app", "cad_report_path": str(bad_st_rep), "profile_id": "g1",
            "dg_mfg_um": 0, "dg_asm_um": 0,
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })

    # 3. Exact-rational floor NEVER rounds upward even beyond 28-digit Decimal precision!
    assert tc._conservative_mm_to_floor_um(Decimal("2.499999999999999999999999999999999"), 0) == 2499
    assert tc._conservative_mm_to_floor_um(Decimal("2.5"), Decimal("1e-35")) == 2499

    # 4. Smaller manual part_envelope_mm=[50, 50, 14] CANNOT override measured 14.00004 mm CAD facts!
    facts_over = tmp_path / "facts_14_00004.json"
    facts_over.write_text(json.dumps({
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "mode": "export_cad_facts",
        "status": "DIAGNOSTIC",
        "step_sha256": sha_x,
        "parts": {
            "plate": {
                "bbox_mm": [0.0, 0.0, 0.0, 50.0, 50.0, 14.00004],
                "overall_dims_mm": [50.0, 50.0, 14.00004],
                "provenance": {"bbox_mm": "measured_cad", "overall_dims_mm": "measured_cad"},
            }
        },
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="DIAGNOSTIC", input_sha256=sha_x, cad_sha256=sha_x,
            checked_items=["bounding_boxes"],
        ),
    }), encoding="utf-8")
    r_override = dfm.check_stock_allowance(
        stock_thickness_mm=15,
        part_envelope_mm=[50, 50, 14],
        cad_facts_file=str(facts_over),
        part_name="plate",
    )
    assert r_override["status"] == "FAIL" and r_override["finished_max_mm"] > 14.0

    # 5. Assumed CAD mass in cad_mass_props_sync MUST block clean PASS in SSOT!
    step_f = tmp_path / "part.step"
    step_f.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    step_sha = hashlib.sha256(step_f.read_bytes()).hexdigest()
    mp_assump = tmp_path / "mp_assump.json"
    mp_assump.write_text(json.dumps({
        "step_sha256": step_sha,
        "part_count": 1,
        "total_mass_kg": 1.0,
        "assumed_parameters": ["P1.density_kg_m3"],
        "parts": {
            "P1": {
                "solid_count": 1, "mass_kg": 1.0,
                "provenance": {"density_kg_m3": "agent_assumption", "mass_kg": "agent_assumption"},
            }
        },
    }), encoding="utf-8")
    mp_sha = hashlib.sha256(mp_assump.read_bytes()).hexdigest()
    r_ssot_mp = ssot.check_ssot_consistency({
        "document_header": {"designation": "D1", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
        "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
        "source_artifacts": {
            "cad_step": {"path": step_f.name, "sha256": step_sha},
            "cad_mass_props": {"path": mp_assump.name, "sha256": mp_sha, "cad_mass_props_sync": True},
        },
    }, base_dir=tmp_path)
    assert r_ssot_mp["status"] == "INCONCLUSIVE"
    assert any("agent_assumption" in m for m in r_ssot_mp["triad_envelope"]["open_limitations"])

    # 6. Baseline modeled qty=0 rejected fail-closed!
    with pytest.raises(ValueError, match="positive integer >= 1"):
        ssot.check_ssot_consistency(
            {
                "document_header": {"designation": "D1", "revision": "B"},
                "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
                "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
            },
            baseline={
                "document_header": {"designation": "D1", "revision": "A"},
                "cad_parts": [{"part_number": "P1", "qty": 0, "mass_each_kg": 1.0}],
                "bom_items": [{"part_number": "P1", "qty": 0, "mass_each_kg": 1.0}],
            },
        )

    # 7. Repeated CLI provenance flags fail closed (cannot overwrite agent_assumption!)
    rc_rep_p, p_rep_p = _run_json(
        "tolerance_bearing_check.py",
        ["bearing-wall", "--t-min", "2", "--provenance-json", '{"t_min_mm":"agent_assumption"}', "--provenance-json", '{"t_min_mm":"confirmed_engineer"}'],
    )
    assert rc_rep_p == 64 and p_rep_p["error_code"] == "SCHEMA_ERROR"

    rc_rep_wc, p_rep_wc = _run_json(
        "triad_contract.py",
        [
            "working-clearance-cad", "--clearance-id", "c1", "--g-cad-min-um", "2500", "--cad-sha256", sha_x,
            "--dg-mfg-um", "100", "--dg-asm-um", "100",
            "--prov-cad", "confirmed_engineer", "--prov-mfg", "agent_assumption", "--prov-mfg", "confirmed_engineer",
            "--prov-asm", "confirmed_engineer",
        ],
    )
    assert rc_rep_wc == 64 and p_rep_wc["error_code"] == "INVALID_ARGS"

    # 8. COTS checked_items uses canonical scope, never untrusted item IDs!
    r_cots_scope = cec.check_cots_envelope({
        "operating_envelope": {"V_max_V": 12},
        "items": [{
            "id": "safety_interlocks", "part_number": "R1", "verified": True,
            "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {"V_max_V": 24},
        }],
    }, allow_self_attested=True)
    assert r_cots_scope["triad_envelope"]["checked_items"] == ["cots_operating_envelope"]

    # 9. Producer-side duplicate clearance_profiles id rejected by cad_dfa_audit.validate_assembly_plan
    with pytest.raises(ValueError, match="Duplicate clearance_profiles id"):
        cda.validate_assembly_plan({
            "clearance_profiles": [
                {"id": "P", "group_a": ["a"], "group_b": ["b"], "z_min_mm": 0, "z_max_mm": 10, "step_mm": 5, "min_required_gap_mm": 0.1},
                {"id": "P", "group_a": ["a"], "group_b": ["b"], "z_min_mm": 0, "z_max_mm": 10, "step_mm": 5, "min_required_gap_mm": 0.1},
            ]
        })

    # 10. Upstream PASS carrying non-empty open_limitations (e.g. agent_assumption) cannot yield PASS witness!
    lim_rep = tmp_path / "pass_with_lim.json"
    lim_rep.write_text(json.dumps({
        "schema_version": "1.0", "check": "cad_dfa_audit", "status": "PASS", "step_sha256": sha_x,
        "clearance_profiles": [{
            "id": "g1", "group_a_parts": ["A"], "group_b_parts": ["B"],
            "status": "PASS", "min_gap_mm": 3.0, "min_required_gap_mm": 1.0, "kernel_tol_mm": 0,
            "station_count": 1, "stations_evaluated": 1,
            "worst_station": {"source": "station_slice", "collision": False, "gap_mm": 3.0, "closest_pair": ["A", "B"], "closest_points_mm": [[0.0, 0.0, 0.0], [3.0, 0.0, 0.0]]},
            "stations": [{"source": "station_slice", "collision": False, "gap_mm": 3.0, "closest_pair": ["A", "B"], "closest_points_mm": [[0.0, 0.0, 0.0], [3.0, 0.0, 0.0]]}],
            "pair_min_gaps_mm": {"A||B": 3.0},
            "pair_collisions": {"A||B": False},
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="PASS", input_sha256=sha_x, cad_sha256=sha_x,
            checked_items=["clearance_profiles"],
            open_limitations=["Unconfirmed agent_assumption on parameter 'kernel_tol_mm'"],
        ),
    }), encoding="utf-8")
    r_lim_w = tc.build_working_clearance_cad({
        "clearance_id": "lim_w", "cad_report_path": str(lim_rep), "profile_id": "g1",
        "dg_mfg_um": 0, "dg_asm_um": 0,
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    })
    assert r_lim_w["status"] == "INCONCLUSIVE" and r_lim_w["triad_envelope"]["open_limitations"]

    # 11. No double-quantization on facts: 2.5005 mm - 1e-6 mm = 2500.499 um -> exact floor 2500 um (NOT 2499!)
    facts_25005 = tmp_path / "facts_25005.json"
    facts_25005.write_text(json.dumps({
        "schema_version": "1.0", "check": "cad_dfa_audit", "mode": "export_cad_facts", "status": "DIAGNOSTIC",
        "step_sha256": sha_x,
        "pairwise_min_clearances": [{
            "parts": ["A", "B"], "min_distance_mm": 2.5005, "min_distance_um": 2500,
            "collision": False, "provenance": "measured_cad",
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="DIAGNOSTIC", input_sha256=sha_x, cad_sha256=sha_x,
            checked_items=["pairwise_min_clearances"],
        ),
    }), encoding="utf-8")
    r_25005 = tc.build_working_clearance_cad({
        "clearance_id": "exact_once", "cad_facts_path": str(facts_25005), "part_a": "A", "part_b": "B",
        "dg_mfg_um": 0, "dg_asm_um": 0, "kernel_tol_mm": Decimal("1e-6"),
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    })
    assert r_25005["g_cad_min_um"] == 2500 and r_25005["status"] == "PASS"

    # 12. Schema parity: APPROVED+human_approval:null, bare AR, 3D billet+only finished_max, manual part_envelope --require-provenance
    req_v = Draft202012Validator(json.loads((SCHEMAS / "triad_requirement.schema.json").read_text(encoding="utf-8")))
    with pytest.raises(ValidationError):
        req_v.validate({
            "schema": "triad_requirement.v1", "id": "R1", "statement": "x", "source_ref": "s", "mode": "m",
            "target_object": "t", "verification_method": "test", "owner_tool": "mechdfx",
            "criterion": {"metric": "m", "op": ">=", "limit": 1, "unit": "mm"},
            "depends_on": [], "analysis_status": "PASS", "experimental_status": "APPROVED", "human_approval": None,
        })
    ssot_v = Draft202012Validator(json.loads((SCHEMAS / "ssot_package.schema.json").read_text(encoding="utf-8")))
    with pytest.raises(ValidationError):
        ssot_v.validate({
            "cad_parts": [{"part_number": "P1", "qty": 1}],
            "bom_items": [{"part_number": "P1", "qty": 1}, {"part_number": "G1", "qty": "AR", "cad_status": "bulk_consumable"}],
        })
    dfm_v = Draft202012Validator(json.loads((SCHEMAS / "dfm_inspection.schema.json").read_text(encoding="utf-8")))
    with pytest.raises(ValidationError):
        dfm_v.validate({"checks": [{"type": "stock_allowance", "raw_stock_mm": [20, 20, 20], "finished_max_mm": 10}]})
    r_man_req = dfm.check_stock_allowance(stock_thickness_mm=40, part_envelope_mm=[200, 200, 36], require_provenance=True)
    assert r_man_req["status"] == "INCONCLUSIVE"


def test_astra_final_signoff_p0_m1_m2_x4_x5_regressions(tmp_path):
    """Direct negative regressions for every MechDfX P0 in Astra Final Sign-Off (M1, M2, X4, X5)."""
    sha = "a" * 64
    dfm_v = Draft202012Validator(json.loads((SCHEMAS / "dfm_inspection.schema.json").read_text(encoding="utf-8")))
    wc_v = Draft202012Validator(json.loads((SCHEMAS / "working_clearance_cad.schema.json").read_text(encoding="utf-8")))
    req_v = Draft202012Validator(json.loads((SCHEMAS / "triad_requirement.schema.json").read_text(encoding="utf-8")))

    # --- M1: Manual stock envelope & manual clearance MUST NOT forge measured_cad ---
    rc_m1_dfm, p_m1_dfm = _run_json(
        "dfm_inspection_check.py",
        [
            "stock-allowance",
            "--stock-thickness", "15",
            "--part-envelope", "200", "200", "14",
            "--require-provenance",
            "--cad-sha256", sha,
            "--provenance-json", '{"part_envelope_mm":"measured_cad","stock_thickness_mm":"confirmed_engineer"}',
        ],
    )
    assert rc_m1_dfm == 64 and p_m1_dfm["error_code"] == "SCHEMA_ERROR"

    # Unrelated provenance key cannot satisfy --require-provenance for stock_allowance
    rc_m1_other, p_m1_other = _run_json(
        "dfm_inspection_check.py",
        [
            "stock-allowance",
            "--stock-thickness", "15",
            "--part-envelope", "200", "200", "14",
            "--require-provenance",
            "--provenance-json", '{"other":"confirmed_engineer"}',
        ],
    )
    assert rc_m1_other == 1 and p_m1_other["status"] == "INCONCLUSIVE"

    # Schema also rejects measured_cad on stock_allowance without cad_facts_file
    with pytest.raises(ValidationError):
        dfm_v.validate({
            "checks": [{
                "type": "stock_allowance",
                "stock_thickness_mm": 15,
                "part_envelope_mm": [200, 200, 14],
                "provenance": {"part_envelope_mm": "measured_cad", "stock_thickness_mm": "confirmed_engineer"},
            }]
        })

    # Manual explicit g_cad_min_um=9999 forging measured_cad rejected in BOTH Python and JSON Schema!
    forged_wc = {
        "clearance_id": "shield_gap",
        "cad_sha256": sha,
        "group_a": ["Shield_S1"],
        "group_b": ["Vacuum_Vessel"],
        "g_cad_min_um": 9999,
        "dg_mfg_um": 300,
        "dg_asm_um": 250,
        "provenance": {
            "g_cad_min_um": "measured_cad",
            "dg_mfg_um": "extracted_drawing",
            "dg_asm_um": "confirmed_engineer",
        },
    }
    with pytest.raises(ValidationError):
        wc_v.validate(forged_wc)
    with pytest.raises(ValueError, match="measured_cad"):
        tc.build_working_clearance_cad(forged_wc)

    # Honest explicit g_cad_min_um with confirmed_engineer works without stamping measured_cad
    honest_wc = dict(forged_wc, provenance={
        "g_cad_min_um": "confirmed_engineer",
        "dg_mfg_um": "extracted_drawing",
        "dg_asm_um": "confirmed_engineer",
    })
    wc_v.validate(honest_wc)
    r_hon = tc.build_working_clearance_cad(honest_wc)
    assert r_hon["status"] == "PASS" and r_hon["measurement_source"] == "explicit"
    assert r_hon["provenance"]["g_cad_min_um"] == "confirmed_engineer"

    # --- M2: CAD report provenance (top & profile) + whitespace-padded skipped_checks ---
    base_rep = {
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "status": "PASS",
        "step_sha256": sha,
        "clearance_profiles": [{
            "id": "gap",
            "group_a_parts": ["Shield_S1"],
            "group_b_parts": ["Vacuum_Vessel"],
            "min_gap_mm": 2.5,
            "min_required_gap_mm": 1.0,
            "kernel_tol_mm": 0.001,
            "status": "PASS",
            "station_count": 1,
            "stations_evaluated": 1,
            "worst_station": {"source": "station_slice", "collision": False, "gap_mm": 2.5, "closest_pair": ["Shield_S1", "Vacuum_Vessel"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0]]},
            "stations": [{"source": "station_slice", "collision": False, "gap_mm": 2.5, "closest_pair": ["Shield_S1", "Vacuum_Vessel"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0]]}],
            "pair_min_gaps_mm": {"Shield_S1||Vacuum_Vessel": 2.5},
            "pair_collisions": {"Shield_S1||Vacuum_Vessel": False},
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="PASS", input_sha256=sha, cad_sha256=sha,
            checked_items=["clearance_profiles"], revision="Rev 1",
        ),
    }
    base_wc_spec = {
        "clearance_id": "shield_gap",
        "profile_id": "gap",
        "dg_mfg_um": 300,
        "dg_asm_um": 250,
        "revision": "Rev 1",
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    }

    # M2 top: top-level report provenance.kernel_tol_mm = agent_assumption -> INCONCLUSIVE + agent_assumption!
    rep_top = copy.deepcopy(base_rep)
    rep_top["provenance"] = {"kernel_tol_mm": "agent_assumption"}
    p_top = tmp_path / "m2_top.json"
    p_top.write_text(json.dumps(rep_top), encoding="utf-8")
    r_m2_top = tc.build_working_clearance_cad(dict(base_wc_spec, cad_report_path=str(p_top)))
    assert r_m2_top["status"] == "INCONCLUSIVE"
    assert r_m2_top["triad_envelope"]["status"] == "INCONCLUSIVE"
    assert r_m2_top["provenance"]["g_cad_min_um"] == "agent_assumption"
    assert r_m2_top["triad_envelope"]["open_limitations"]

    # M2 profile: profile provenance.min_gap_mm = agent_assumption -> INCONCLUSIVE + agent_assumption!
    rep_prof = copy.deepcopy(base_rep)
    rep_prof["clearance_profiles"][0]["provenance"] = {"min_gap_mm": "agent_assumption"}
    p_prof = tmp_path / "m2_prof.json"
    p_prof.write_text(json.dumps(rep_prof), encoding="utf-8")
    r_m2_prof = tc.build_working_clearance_cad(dict(base_wc_spec, cad_report_path=str(p_prof)))
    assert r_m2_prof["status"] == "INCONCLUSIVE"
    assert r_m2_prof["triad_envelope"]["status"] == "INCONCLUSIVE"
    assert r_m2_prof["provenance"]["g_cad_min_um"] == "agent_assumption"
    assert r_m2_prof["triad_envelope"]["open_limitations"]

    # M2 skip: whitespace-padded skipped_checks=[" clearance_profiles "] and blank ["  "] rejected fail-closed!
    for bad_skip in ([" clearance_profiles "], ["  "], ["clearance_profiles"]):
        rep_skip = copy.deepcopy(base_rep)
        rep_skip["triad_envelope"]["skipped_checks"] = bad_skip
        p_skip = tmp_path / "m2_skip.json"
        p_skip.write_text(json.dumps(rep_skip), encoding="utf-8")
        with pytest.raises(ValueError):
            tc.build_working_clearance_cad(dict(base_wc_spec, cad_report_path=str(p_skip)))

    # --- X4: triad_requirement.v1 exact 1:1 alignment with Addendum 1.0.1 §9.2 ---
    assert tc.VERIFICATION_METHODS == {
        "analysis", "inspection", "test", "analysis+test", "inspection+analysis", "demonstration"
    }
    assert tc.ANALYSIS_STATUSES == {
        "PENDING", "PASS", "FAIL", "WARN", "DIAGNOSTIC", "QUALIFIED",
        "PROVED", "INDETERMINATE", "REFUTED", "INCONCLUSIVE", "NOT_APPLICABLE",
    }
    assert tc.EXPERIMENTAL_STATUSES == {
        "PENDING_HARDWARE", "IN_PROGRESS", "PASS", "FAIL", "FAILED", "INCONCLUSIVE", "NOT_REQUIRED"
    }
    assert tc.CRITERION_OPS == {"<=", ">=", "<", ">", "==", "within"}
    triad10_units = {
        "m", "mm", "um", "N", "mN", "Pa", "kPa", "MPa",
        "W", "mW", "K", "degC", "Hz", "mHz", "kg", "g", "dimensionless",
    }
    assert triad10_units <= tc.CANONICAL_UNITS and "raw" not in tc.CANONICAL_UNITS and len(tc.CANONICAL_UNITS) == 47

    req_within_ok = {
        "schema": "triad_requirement.v1",
        "id": "H-001",
        "statement": "Heat balance parity within 10 mW",
        "source_ref": "charter.json",
        "mode": "thermal_steady",
        "load_spec": "17 W",
        "target_object": "run_1",
        "verification_method": "inspection+analysis",
        "owner_tool": "femis",
        "criterion": {"metric": "heat_net_mW", "op": "within", "limit": 0.0, "unit": "mW", "abs_tol": 10.0, "rel_tol": 0.0},
        "depends_on": ["load_case:17W"],
        "analysis_status": "NOT_APPLICABLE",
        "experimental_status": "INCONCLUSIVE",
    }
    req_v.validate(req_within_ok)
    v_within = tc.validate_triad_requirement(req_within_ok)
    assert v_within["criterion"]["op"] == "within" and v_within["criterion"]["abs_tol"] == 10.0

    # Dimensionless ratio accepted
    req_dimless = dict(
        req_within_ok,
        id="B-001",
        criterion={"metric": "buckling_factor_1", "op": ">=", "limit": 2.0, "unit": "dimensionless"},
        analysis_status="PROVED",
        experimental_status="NOT_REQUIRED",
    )
    req_v.validate(req_dimless)
    assert tc.validate_triad_requirement(req_dimless)["criterion"]["unit"] == "dimensionless"

    # Reject: raw unit, within without abs_tol/rel_tol, abs_tol on <=, APPROVED even with human_approval, legacy method
    bad_reqs = [
        dict(req_dimless, criterion={"metric": "max_temp_mK", "op": "<=", "limit": 70000, "unit": "raw"}),
        dict(req_dimless, criterion={"metric": "heat_net_mW", "op": "within", "limit": 0.0, "unit": "mW"}),
        dict(req_dimless, criterion={"metric": "temp_max_K", "op": "<=", "limit": 70.0, "unit": "K", "abs_tol": 1.0}),
        dict(req_dimless, experimental_status="APPROVED", human_approval={"approver": "Eng", "approved_at": "2026-12-26", "signature_ref": "SIG-1"}),
        dict(req_dimless, verification_method="inspection+test"),
        dict(req_dimless, criterion={"metric": "m", "op": "!=", "limit": 1.0, "unit": "mm"}),
    ]
    for br in bad_reqs:
        with pytest.raises(ValidationError):
            req_v.validate(br)
        with pytest.raises(ValueError):
            tc.validate_triad_requirement(br)

    # --- X5: Exact ROUND_HALF_UP for continuous_milli (1.0005 -> 1001, 0.0005 -> 1, <0.0005 -> INCONCLUSIVE) ---
    def _ssot_with_qty(q_val: Decimal) -> dict:
        return {
            "document_header": {"designation": "X5-001", "revision": "A"},
            "cad_parts": [{"part_number": "BODY-1", "qty": 1, "mass_each_kg": Decimal("14.70")}],
            "bom_items": [
                {"part_number": "BODY-1", "balloon": "1", "qty": 1, "mass_each_kg": Decimal("14.70"), "cad_status": "modeled"},
                {
                    "part_number": "CONS-MLI", "balloon": "2", "qty": q_val, "uom": "m2",
                    "mass_each_kg": Decimal("0.05"), "cad_status": "bulk_consumable",
                },
            ],
            "drawing_callouts": [
                {"balloon": "1", "part_number": "BODY-1", "qty": 1},
                {"balloon": "2", "part_number": "CONS-MLI", "qty": q_val, "uom": "m2"},
            ],
            "declared_total_mass_kg": Decimal("14.70") + q_val * Decimal("0.05"),
        }

    r_10005 = ssot.check_ssot_consistency(_ssot_with_qty(Decimal("1.0005")), initial_release=True)
    assert r_10005["status"] == "PASS"
    assert r_10005["bom_qty_classification"]["CONS-MLI"]["qty_milli"] == 1001

    r_0005 = ssot.check_ssot_consistency(_ssot_with_qty(Decimal("0.0005")), initial_release=True)
    assert r_0005["status"] == "PASS"
    assert r_0005["bom_qty_classification"]["CONS-MLI"]["qty_milli"] == 1

    for q_tiny in (Decimal("0.0004"), Decimal("0.0004999999999999999999999999999")):
        r_tiny = ssot.check_ssot_consistency(_ssot_with_qty(q_tiny), initial_release=True)
        assert r_tiny["status"] == "INCONCLUSIVE"
        assert r_tiny["bom_qty_classification"]["CONS-MLI"]["qty_milli"] == 0
        assert any("rounds to 0 milli" in lim for lim in r_tiny["open_limitations"])


def test_astra_reaudit_n7_exact_decimal_limit_and_n10_upstream_revision(tmp_path):
    """Direct regressions for Astra Re-Audit P0 N7 (no float64 limit truncation) and P1 N10 (CAD revision binding)."""
    sha = "b" * 64

    # --- N7 (P0): 1050.0000000000000001 um MUST NOT silently truncate to 1050.0 via float64! ---
    base_req = {
        "schema": "triad_requirement.v1",
        "id": "CLR-001",
        "statement": "Guaranteed working radial clearance >= 1050.0000000000000001 um",
        "source_ref": "Spec 3.2",
        "mode": "cold_operating",
        "load_spec": "17 W",
        "target_object": "Shield-to-Vessel",
        "verification_method": "analysis",
        "owner_tool": "engcert",
        "criterion": {"metric": "g_work_min_um", "op": ">=", "limit": "VAL", "unit": "um"},
        "depends_on": ["material:S1"],
        "analysis_status": "PASS",
        "experimental_status": "NOT_REQUIRED",
    }

    # Precision-losing JSON literal 1050.0000000000000001 rejected fail-closed (exit 64, NEVER PASS 1050.0!)
    raw_trunc = json.dumps(base_req).replace('"VAL"', "1050.0000000000000001")
    rc_t, p_t = _run_json("triad_contract.py", ["validate-requirement", "--input", "-"], stdin_text=raw_trunc)
    assert rc_t == 64 and p_t["error_code"] == "SCHEMA_ERROR" and "loses precision" in p_t["error"]

    # Also reject precision loss on abs_tol / rel_tol and silent subnormal underflow (1e-350 -> 0.0)
    for bad_crit in (
        {"metric": "g_work_min_um", "op": ">=", "limit": Decimal("1050.0000000000000001"), "unit": "um"},
        {"metric": "temp_max_K", "op": "<=", "limit": Decimal("68.000000000000000000000000001"), "unit": "K"},
        {"metric": "heat_net_mW", "op": "within", "limit": Decimal("0"), "unit": "mW", "abs_tol": Decimal("1e-350")},
        {"metric": "heat_net_mW", "op": "within", "limit": Decimal("0"), "unit": "mW", "abs_tol": Decimal("10.0000000000000001")},
    ):
        with pytest.raises(ValueError, match="loses precision"):
            tc.validate_triad_requirement(dict(base_req, criterion=bad_crit))

    # Exact float64-representable literals 1050.0001 and 1050 pass cleanly with exact value preserved!
    for tok, expected in (("1050.0001", 1050.0001), ("1050", 1050.0)):
        raw_ok = json.dumps(base_req).replace('"VAL"', tok)
        rc_ok, p_ok = _run_json("triad_contract.py", ["validate-requirement", "--input", "-"], stdin_text=raw_ok)
        assert rc_ok == 0 and p_ok["status"] == "PASS"
        assert p_ok["requirements"][0]["criterion"]["limit"] == expected

    # --- N10 (P1): CAD report / facts revision MUST be inherited and MUST NOT be overwritten on conflict! ---
    rep_old = {
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "status": "PASS",
        "step_sha256": sha,
        "clearance_profiles": [{
            "id": "gap",
            "group_a_parts": ["Shield_S1"],
            "group_b_parts": ["Vacuum_Vessel"],
            "min_gap_mm": 2.5,
            "min_required_gap_mm": 1.0,
            "kernel_tol_mm": 0.001,
            "status": "PASS",
            "station_count": 1,
            "stations_evaluated": 1,
            "worst_station": {"source": "station_slice", "collision": False, "gap_mm": 2.5, "closest_pair": ["Shield_S1", "Vacuum_Vessel"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0]]},
            "stations": [{"source": "station_slice", "collision": False, "gap_mm": 2.5, "closest_pair": ["Shield_S1", "Vacuum_Vessel"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0]]}],
            "pair_min_gaps_mm": {"Shield_S1||Vacuum_Vessel": 2.5},
            "pair_collisions": {"Shield_S1||Vacuum_Vessel": False},
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="PASS", input_sha256=sha, cad_sha256=sha,
            checked_items=["clearance_profiles"], revision="Rev OLD",
        ),
    }
    p_rep_old = tmp_path / "rep_rev_old.json"
    p_rep_old.write_text(json.dumps(rep_old), encoding="utf-8")

    # 1. Conflicting caller revision="Rev 1" vs upstream "Rev OLD" -> rejected fail-closed!
    with pytest.raises(ValueError, match="Revision mismatch"):
        tc.build_working_clearance_cad({
            "clearance_id": "shield_gap",
            "cad_report_path": str(p_rep_old),
            "profile_id": "gap",
            "dg_mfg_um": 300,
            "dg_asm_um": 250,
            "revision": "Rev 1",
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })

    # 2. Omitted caller revision -> inherits upstream "Rev OLD" into triad_envelope.revision!
    r_inherit = tc.build_working_clearance_cad({
        "clearance_id": "shield_gap",
        "cad_report_path": str(p_rep_old),
        "profile_id": "gap",
        "dg_mfg_um": 300,
        "dg_asm_um": 250,
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    })
    assert r_inherit["status"] == "PASS" and r_inherit["triad_envelope"]["revision"] == "Rev OLD"

    # 3. Matching caller revision="Rev OLD" -> passes with "Rev OLD"!
    r_match = tc.build_working_clearance_cad({
        "clearance_id": "shield_gap",
        "cad_report_path": str(p_rep_old),
        "profile_id": "gap",
        "dg_mfg_um": 300,
        "dg_asm_um": 250,
        "revision": "Rev OLD",
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    })
    assert r_match["status"] == "PASS" and r_match["triad_envelope"]["revision"] == "Rev OLD"

    # 4. Same N10 revision binding enforced on cad_facts_path too!
    facts_old = {
        "schema_version": "1.0",
        "check": "cad_dfa_audit",
        "mode": "export_cad_facts",
        "status": "DIAGNOSTIC",
        "step_sha256": sha,
        "pairwise_min_clearances": [{
            "parts": ["A", "B"], "min_distance_mm": 2.5, "min_distance_um": 2500,
            "collision": False, "provenance": "measured_cad",
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="DIAGNOSTIC", input_sha256=sha, cad_sha256=sha,
            checked_items=["pairwise_min_clearances"], revision="Rev OLD",
        ),
    }
    p_facts_old = tmp_path / "facts_rev_old.json"
    p_facts_old.write_text(json.dumps(facts_old), encoding="utf-8")
    with pytest.raises(ValueError, match="Revision mismatch"):
        tc.build_working_clearance_cad({
            "clearance_id": "shield_gap_facts",
            "cad_facts_path": str(p_facts_old),
            "part_a": "A",
            "part_b": "B",
            "dg_mfg_um": 300,
            "dg_asm_um": 250,
            "revision": "Rev 1",
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })
    r_facts_inh = tc.build_working_clearance_cad({
        "clearance_id": "shield_gap_facts",
        "cad_facts_path": str(p_facts_old),
        "part_a": "A",
        "part_b": "B",
        "dg_mfg_um": 300,
        "dg_asm_um": 250,
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    })
    assert r_facts_inh["status"] == "PASS" and r_facts_inh["triad_envelope"]["revision"] == "Rev OLD"
    assert r_facts_inh["group_a"] == ["A"] and r_facts_inh["group_b"] == ["B"]


def test_triad_1_1_part_pair_binding_and_failed_hardware_test(tmp_path):
    """Triad 1.1 §1.1 (group_a/group_b part-pair binding across all 4 modes) & §3 (experimental_status=='FAILED')."""
    sha = "d" * 64
    wc_v = Draft202012Validator(json.loads((SCHEMAS / "working_clearance_cad.schema.json").read_text(encoding="utf-8")))
    req_v = Draft202012Validator(json.loads((SCHEMAS / "triad_requirement.schema.json").read_text(encoding="utf-8")))

    # --- 1. Manual g_cad_min_um: requires explicit disjoint concrete group_a/group_b (or part_a/part_b) ---
    base_manual = {
        "clearance_id": "manual_radial",
        "cad_sha256": sha,
        "g_cad_min_um": 2500,
        "dg_mfg_um": 300,
        "dg_asm_um": 200,
        "provenance": {
            "g_cad_min_um": "confirmed_engineer",
            "dg_mfg_um": "extracted_drawing",
            "dg_asm_um": "confirmed_engineer",
        },
    }
    # Missing group_a/group_b and part_a/part_b -> rejected in BOTH JSON Schema and Python
    with pytest.raises(ValidationError):
        wc_v.validate(base_manual)
    with pytest.raises(ValueError, match="part-pair binding"):
        tc.build_working_clearance_cad(base_manual)

    # Empty, whitespace-padded, wildcard, duplicate, or overlapping groups -> rejected fail-closed!
    for bad_groups in (
        {"group_a": [], "group_b": ["Vessel"]},
        {"group_a": [" Shield "], "group_b": ["Vessel"]},
        {"group_a": ["Shield*"], "group_b": ["Vessel"]},
        {"group_a": ["Shield?"], "group_b": ["Vessel"]},
        {"group_a": ["Shield", "Shield"], "group_b": ["Vessel"]},
        {"group_a": ["Shield", "Vessel"], "group_b": ["Vessel"]},
        {"part_a": "Shield", "part_b": "Shield"},
        {"part_a": "Shield*", "part_b": "Vessel"},
    ):
        cand = dict(base_manual, **bad_groups)
        with pytest.raises(ValueError):
            tc.build_working_clearance_cad(cand)

    # Valid manual via group_a/group_b (sorted & emitted) and via part_a/part_b shorthand
    ok_manual = dict(base_manual, group_a=["Shield_B", "Shield_A"], group_b=["Vessel"])
    wc_v.validate(ok_manual)
    r_man = tc.build_working_clearance_cad(ok_manual)
    assert r_man["status"] == "PASS"
    assert r_man["group_a"] == ["Shield_A", "Shield_B"] and r_man["group_b"] == ["Vessel"]
    assert r_man["triad_envelope"]["checked_items"] == ["g_cad_min_um", "dg_mfg_um", "dg_asm_um", "part_pair_binding"]

    ok_parts = dict(base_manual, part_a="Shield_S1", part_b="Vacuum_Vessel")
    wc_v.validate(ok_parts)
    r_man_p = tc.build_working_clearance_cad(ok_parts)
    assert r_man_p["group_a"] == ["Shield_S1"] and r_man_p["group_b"] == ["Vacuum_Vessel"]

    # CLI manual --g-cad-min-um --group-a/--group-b works and emits part_pair_binding
    rc_cli_m, p_cli_m = _run_json(
        "triad_contract.py",
        [
            "working-clearance-cad", "--clearance-id", "cli_man", "--cad-sha256", sha,
            "--g-cad-min-um", "2500", "--dg-mfg-um", "300", "--dg-asm-um", "200",
            "--group-a", "Shield_S1", "--group-b", "Vacuum_Vessel",
            "--prov-cad", "confirmed_engineer", "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
        ],
    )
    assert rc_cli_m == 0 and p_cli_m["group_a"] == ["Shield_S1"] and p_cli_m["group_b"] == ["Vacuum_Vessel"]
    assert "part_pair_binding" in p_cli_m["triad_envelope"]["checked_items"]

    # --- 2. --cad-report: rejects missing/wildcard/overlapping part-pair lists fail-closed ---
    for bad_prof_patch in (
        {},
        {"group_a_parts": [], "group_b_parts": ["B"]},
        {"group_a_parts": ["A*"], "group_b_parts": ["B"]},
        {"group_a_parts": ["A", "B"], "group_b_parts": ["B"]},
        {"group_a_parts": [" A "], "group_b_parts": ["B"]},
    ):
        rep_bad = {
            "schema_version": "1.0", "check": "cad_dfa_audit", "status": "PASS", "step_sha256": sha,
            "clearance_profiles": [{
                "id": "p1", "status": "PASS", "min_gap_mm": 2.5, "kernel_tol_mm": 0.001,
                "worst_station": {"collision": False}, **bad_prof_patch,
            }],
            "triad_envelope": tc.build_triad_envelope(
                check_type="cad_dfa", status="PASS", input_sha256=sha, cad_sha256=sha,
                checked_items=["clearance_profiles"],
            ),
        }
        p_bad = tmp_path / "bad_rep_groups.json"
        p_bad.write_text(json.dumps(rep_bad), encoding="utf-8")
        with pytest.raises(ValueError):
            tc.build_working_clearance_cad({
                "clearance_id": "bad_rep", "cad_report_path": str(p_bad), "profile_id": "p1",
                "dg_mfg_um": 100, "dg_asm_um": 100,
                "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
            })

    # --- 3. --cad-facts: rejects identical, wildcard, or padded part_a/part_b ---
    facts_ok = tmp_path / "facts_ok_t11.json"
    facts_ok.write_text(json.dumps({
        "schema_version": "1.0", "check": "cad_dfa_audit", "mode": "export_cad_facts", "status": "DIAGNOSTIC",
        "step_sha256": sha,
        "pairwise_min_clearances": [{
            "parts": ["Shield_S1", "Vacuum_Vessel"], "min_distance_mm": 2.5, "min_distance_um": 2500,
            "collision": False, "provenance": "measured_cad",
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="DIAGNOSTIC", input_sha256=sha, cad_sha256=sha,
            checked_items=["pairwise_min_clearances"],
        ),
    }), encoding="utf-8")
    r_f_ok = tc.build_working_clearance_cad({
        "clearance_id": "from_facts", "cad_facts_path": str(facts_ok),
        "part_a": "Shield_S1", "part_b": "Vacuum_Vessel",
        "dg_mfg_um": 200, "dg_asm_um": 100,
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    })
    assert r_f_ok["status"] == "PASS" and r_f_ok["group_a"] == ["Shield_S1"] and r_f_ok["group_b"] == ["Vacuum_Vessel"]
    assert "part_pair_binding" in r_f_ok["triad_envelope"]["checked_items"]
    for bad_pa, bad_pb in (("Shield_S1", "Shield_S1"), (" Shield_S1 ", "Vacuum_Vessel"), ("Shield*", "Vacuum_Vessel")):
        with pytest.raises(ValueError):
            tc.build_working_clearance_cad({
                "clearance_id": "bad_facts", "cad_facts_path": str(facts_ok),
                "part_a": bad_pa, "part_b": bad_pb,
                "dg_mfg_um": 200, "dg_asm_um": 100,
                "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
            })

    # --- 4. Hole #3: experimental_status == "FAILED" forces overall FAIL (NEVER PASS or WARN!) ---
    req_pass = {
        "schema": "triad_requirement.v1",
        "id": "REQ-OK",
        "statement": "Pass control requirement",
        "source_ref": "Spec 1.0",
        "mode": "nominal",
        "load_spec": None,
        "target_object": "Assembly",
        "verification_method": "analysis",
        "owner_tool": "mechdfx",
        "criterion": {"metric": "margin_mm", "op": ">=", "limit": 1.0, "unit": "mm"},
        "depends_on": [],
        "analysis_status": "PASS",
        "experimental_status": "NOT_REQUIRED",
    }
    req_failed_hw = dict(
        req_pass,
        id="REQ-HW-FAILED",
        verification_method="analysis+test",
        analysis_status="PROVED",
        experimental_status="FAILED",
    )
    req_in_prog = dict(req_pass, id="REQ-HW-PROG", experimental_status="IN_PROGRESS")
    req_v.validate(req_failed_hw)
    req_v.validate(req_in_prog)

    rc_fhw, p_fhw = _run_json("triad_contract.py", ["validate-requirement", "--input", "-"], stdin_text=json.dumps(req_failed_hw))
    assert rc_fhw == 2 and p_fhw["status"] == "FAIL" and p_fhw["requirement_closure_status"] == "FAIL"

    bundle_mixed = {
        "schema": "triad_vcrm.v1",
        "revision": "Rev B",
        "requirements": [req_pass, req_failed_hw],
    }
    req_v.validate(bundle_mixed)
    rc_bm, p_bm = _run_json("triad_contract.py", ["validate-requirement", "--input", "-"], stdin_text=json.dumps(bundle_mixed))
    assert rc_bm == 2 and p_bm["status"] == "FAIL" and p_bm["requirement_closure_status"] == "FAIL"

    r_prog = tc.validate_triad_requirement_doc(req_in_prog)
    assert r_prog["status"] == "INCONCLUSIVE" and r_prog["requirement_closure_status"] == "INCONCLUSIVE"

    # --- 5. Live OCCT: --step wildcard expansion emits concrete sorted names, and live cad_dfa_audit emits group_a_parts/group_b_parts ---
    backend = _require_occt_or_skip()
    if backend is None:
        return
    step_b = EX_DIR / "rev_b_fixed.step"
    rc_wc_glob, p_wc_glob = _run_json(
        "triad_contract.py",
        [
            "working-clearance-cad",
            "--clearance-id", "glob_expanded_clearance",
            "--step", str(step_b),
            "--group-a", "outer_*",
            "--group-b", "cartridge_*",
            "--dg-mfg-um", "350", "--dg-asm-um", "250",
            "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
        ],
    )
    assert rc_wc_glob == 0 and p_wc_glob["status"] == "PASS"
    assert p_wc_glob["group_a"] == ["outer_shroud"]
    assert p_wc_glob["group_b"] == ["cartridge_carrier"]
    assert all("*" not in x for x in p_wc_glob["group_a"] + p_wc_glob["group_b"])
    assert "part_pair_binding" in p_wc_glob["triad_envelope"]["checked_items"]

    # Live cad_dfa_audit Rev B report records group_a_parts/group_b_parts and feeds --cad-report seamlessly
    rc_cad_b, rep_cad_b = _run_json(
        "cad_dfa_audit.py",
        ["--step", str(step_b), "--plan", str(EX_DIR / "assembly_plan.json")],
    )
    assert rc_cad_b == 0
    prof0 = rep_cad_b["clearance_profiles"][0]
    assert prof0["group_a_parts"] and prof0["group_b_parts"]
    p_rep_b = tmp_path / "rev_b_cad_report.json"
    p_rep_b.write_text(json.dumps(rep_cad_b), encoding="utf-8")
    rc_wc_rep, p_wc_rep = _run_json(
        "triad_contract.py",
        [
            "working-clearance-cad",
            "--clearance-id", "from_live_rev_b_report",
            "--cad-report", str(p_rep_b),
            "--profile-id", prof0["id"],
            "--dg-mfg-um", "350", "--dg-asm-um", "250",
            "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
        ],
    )
    assert rc_wc_rep == 0 and p_wc_rep["status"] == "PASS"
    assert p_wc_rep["group_a"] == prof0["group_a_parts"] and p_wc_rep["group_b"] == prof0["group_b_parts"]
    assert "part_pair_binding" in p_wc_rep["triad_envelope"]["checked_items"]


def test_astra_triad11_signoff_m1_profile_swap_and_m2_overlong_facts(tmp_path):
    """Direct regressions for Astra Triad 1.1 Sign-Off P0 M1 (A8 profile_swap) & P1 M2 (A3 facts_overlong)."""
    sha = "e" * 64

    # --- M2 (P1): pairwise_min_clearances with overlong/duplicate parts list [A, B, A] or [A, A] rejected fail-closed ---
    for bad_parts in (["A", "B", "A"], ["A", "A"], ["A"], [" A ", "B"], ["A*", "B"]):
        facts_bad = tmp_path / "facts_bad_parts.json"
        facts_bad.write_text(json.dumps({
            "schema_version": "1.0", "check": "cad_dfa_audit", "mode": "export_cad_facts", "status": "DIAGNOSTIC",
            "step_sha256": sha,
            "pairwise_min_clearances": [{
                "parts": bad_parts, "min_distance_mm": 2.5, "min_distance_um": 2500,
                "collision": False, "provenance": "measured_cad",
            }],
            "triad_envelope": tc.build_triad_envelope(
                check_type="cad_dfa", status="DIAGNOSTIC", input_sha256=sha, cad_sha256=sha,
                checked_items=["pairwise_min_clearances"],
            ),
        }), encoding="utf-8")
        with pytest.raises(ValueError, match="pairwise_min_clearances"):
            tc.build_working_clearance_cad({
                "clearance_id": "m2_overlong", "cad_facts_path": str(facts_bad),
                "part_a": "A", "part_b": "B",
                "dg_mfg_um": 100, "dg_asm_um": 100,
                "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
            })

    # --- M1 (P0): synthetic report checks — absent parts_loaded, mismatched worst_station.closest_pair, mismatched stations[].closest_pair ---
    clean_rep = {
        "schema_version": "1.0", "check": "cad_dfa_audit", "status": "PASS", "step_sha256": sha,
        "parts_loaded": ["cartridge_carrier", "outer_shroud", "base_flange"],
        "clearance_profiles": [{
            "id": "radial_gap",
            "group_a_parts": ["cartridge_carrier"],
            "group_b_parts": ["outer_shroud"],
            "status": "PASS", "min_gap_mm": 2.5, "min_required_gap_mm": 1.0, "kernel_tol_mm": 0.001,
            "station_count": 2,
            "stations_evaluated": 2,
            "worst_station": {"source": "station_slice", "collision": False, "gap_mm": 2.5, "closest_pair": ["outer_shroud", "cartridge_carrier"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0]]},
            "stations": [
                {"source": "station_slice", "collision": False, "gap_mm": 2.5, "closest_pair": ["cartridge_carrier", "outer_shroud"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0]]},
                {"source": "station_slice", "collision": False, "gap_mm": 2.7, "closest_pair": ["outer_shroud", "cartridge_carrier"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.7, 0.0, 0.0]]},
            ],
            "pair_min_gaps_mm": {"cartridge_carrier||outer_shroud": 2.5},
            "pair_collisions": {"cartridge_carrier||outer_shroud": False},
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="PASS", input_sha256=sha, cad_sha256=sha,
            checked_items=["clearance_profiles"],
        ),
    }
    p_clean = tmp_path / "m1_clean.json"
    p_clean.write_text(json.dumps(clean_rep), encoding="utf-8")
    r_ok = tc.build_working_clearance_cad({
        "clearance_id": "m1_ok", "cad_report_path": str(p_clean), "profile_id": "radial_gap",
        "dg_mfg_um": 350, "dg_asm_um": 250,
        "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
    })
    assert r_ok["status"] == "PASS" and r_ok["g_cad_min_um"] == 2499

    # 1. Swapped group_b_parts -> base_flange while closest_pair still says outer_shroud -> rejected!
    rep_swap = copy.deepcopy(clean_rep)
    rep_swap["clearance_profiles"][0]["group_b_parts"] = ["base_flange"]
    p_swap = tmp_path / "m1_swap.json"
    p_swap.write_text(json.dumps(rep_swap), encoding="utf-8")
    with pytest.raises(ValueError, match="anti-profile-swap"):
        tc.build_working_clearance_cad({
            "clearance_id": "m1_swap", "cad_report_path": str(p_swap), "profile_id": "radial_gap",
            "group_a": ["cartridge_carrier"], "group_b": ["base_flange"],
            "dg_mfg_um": 350, "dg_asm_um": 250,
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })

    # 2. Station 1 closest_pair contradicts declared groups -> rejected!
    rep_bad_st = copy.deepcopy(clean_rep)
    rep_bad_st["clearance_profiles"][0]["stations"][1]["closest_pair"] = ["cartridge_carrier", "base_flange"]
    p_bad_st = tmp_path / "m1_bad_station.json"
    p_bad_st.write_text(json.dumps(rep_bad_st), encoding="utf-8")
    with pytest.raises(ValueError, match="anti-profile-swap"):
        tc.build_working_clearance_cad({
            "clearance_id": "m1_bad_st", "cad_report_path": str(p_bad_st), "profile_id": "radial_gap",
            "dg_mfg_um": 350, "dg_asm_um": 250,
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })

    # 3. Part absent from parts_loaded -> rejected!
    rep_ghost = copy.deepcopy(clean_rep)
    rep_ghost["parts_loaded"] = ["cartridge_carrier", "base_flange"]
    p_ghost = tmp_path / "m1_ghost.json"
    p_ghost.write_text(json.dumps(rep_ghost), encoding="utf-8")
    with pytest.raises(ValueError, match="parts_loaded"):
        tc.build_working_clearance_cad({
            "clearance_id": "m1_ghost", "cad_report_path": str(p_ghost), "profile_id": "radial_gap",
            "dg_mfg_um": 350, "dg_asm_um": 250,
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })

    # 4. Stripping worst_station.closest_pair from an evaluated profile -> rejected!
    rep_stripped = copy.deepcopy(clean_rep)
    del rep_stripped["clearance_profiles"][0]["worst_station"]["closest_pair"]
    p_stripped = tmp_path / "m1_stripped.json"
    p_stripped.write_text(json.dumps(rep_stripped), encoding="utf-8")
    with pytest.raises(ValueError, match="closest_pair"):
        tc.build_working_clearance_cad({
            "clearance_id": "m1_stripped", "cad_report_path": str(p_stripped), "profile_id": "radial_gap",
            "dg_mfg_um": 350, "dg_asm_um": 250,
            "provenance": {"dg_mfg_um": "extracted_drawing", "dg_asm_um": "confirmed_engineer"},
        })

    # --- M1 live OCCT A8 exact reproducer on rev_b_fixed.step ---
    backend = _require_occt_or_skip()
    if backend is None:
        return
    step_b = EX_DIR / "rev_b_fixed.step"
    rc_live, live_rep = _run_json("cad_dfa_audit.py", ["--step", str(step_b), "--plan", str(EX_DIR / "assembly_plan.json")])
    assert rc_live == 0
    shifted = copy.deepcopy(live_rep)
    shifted["clearance_profiles"][0]["group_b_parts"] = ["base_flange"]
    p_shifted = tmp_path / "a8_shifted_rev_b.json"
    p_shifted.write_text(json.dumps(shifted), encoding="utf-8")
    rc_a8, p_a8 = _run_json(
        "triad_contract.py",
        [
            "working-clearance-cad",
            "--clearance-id", "A8_profile_swap",
            "--cad-report", str(p_shifted),
            "--profile-id", shifted["clearance_profiles"][0]["id"],
            "--group-a", "cartridge_carrier", "--group-b", "base_flange",
            "--dg-mfg-um", "350", "--dg-asm-um", "250",
            "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
        ],
    )
    assert rc_a8 == 64 and p_a8["error_code"] == "SCHEMA_ERROR" and "anti-profile-swap" in p_a8["error"]


def test_astra_triad11_round2_q3_q4_q5_b3_b7_regressions(tmp_path):
    """Direct regressions for Astra Triad 1.1 Round 2 P0s Q3 (B3 expanded), Q4 (B3 inflate/collision), Q5 (B7 stations)."""
    sha = "f" * 64
    base_rep = {
        "schema_version": "1.0", "check": "cad_dfa_audit", "status": "PASS", "step_sha256": sha,
        "parts_loaded": ["cartridge_carrier", "outer_shroud", "base_flange"],
        "clearance_profiles": [{
            "id": "radial_gap",
            "group_a_parts": ["cartridge_carrier"],
            "group_b_parts": ["outer_shroud"],
            "status": "PASS", "min_gap_mm": 2.5, "min_required_gap_mm": 1.0, "kernel_tol_mm": 0.001,
            "station_count": 2, "stations_evaluated": 2,
            "worst_station": {"source": "station_slice", "z_range_mm": [0.0, 5.0], "collision": False, "gap_mm": 2.5, "closest_pair": ["cartridge_carrier", "outer_shroud"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0]]},
            "stations": [
                {"source": "station_slice", "z_range_mm": [0.0, 5.0], "collision": False, "gap_mm": 2.5, "closest_pair": ["cartridge_carrier", "outer_shroud"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0]]},
                {"source": "station_slice", "z_range_mm": [5.0, 10.0], "collision": False, "gap_mm": 2.7, "closest_pair": ["cartridge_carrier", "outer_shroud"], "closest_points_mm": [[0.0, 0.0, 0.0], [2.7, 0.0, 0.0]]},
            ],
            "pair_min_gaps_mm": {"cartridge_carrier||outer_shroud": 2.5},
            "pair_collisions": {"cartridge_carrier||outer_shroud": False},
        }],
        "triad_envelope": tc.build_triad_envelope(
            check_type="cad_dfa", status="PASS", input_sha256=sha, cad_sha256=sha,
            checked_items=["clearance_profiles"],
        ),
    }

    def _run_rep(rep_obj: dict, *, dg_mfg: int = 350) -> tuple[int, dict]:
        rp = tmp_path / "r2_rep.json"
        rp.write_text(json.dumps(rep_obj), encoding="utf-8")
        return _run_json(
            "triad_contract.py",
            [
                "working-clearance-cad", "--clearance-id", "R2",
                "--cad-report", str(rp), "--profile-id", rep_obj["clearance_profiles"][0]["id"],
                "--dg-mfg-um", str(dg_mfg), "--dg-asm-um", "250",
                "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
            ],
        )

    # Synthetic Q3: missing pair_min_gaps_mm or added group_b part without pair coverage -> fail-closed!
    rep_no_pairs = copy.deepcopy(base_rep)
    del rep_no_pairs["clearance_profiles"][0]["pair_min_gaps_mm"]
    rc_np, p_np = _run_rep(rep_no_pairs)
    assert rc_np == 64 and "pair_min_gaps_mm" in p_np["error"]

    rep_exp = copy.deepcopy(base_rep)
    rep_exp["clearance_profiles"][0]["group_b_parts"].append("base_flange")
    rc_exp, p_exp = _run_rep(rep_exp)
    assert rc_exp == 64 and "anti-group-expansion" in p_exp["error"]

    # Synthetic Q4: empty stations, station_count mismatch, inflated min_gap_mm, station collision=true -> fail-closed!
    rep_empty_st = copy.deepcopy(base_rep)
    rep_empty_st["clearance_profiles"][0]["stations"] = []
    assert _run_rep(rep_empty_st)[0] == 64

    rep_bad_cnt = copy.deepcopy(base_rep)
    rep_bad_cnt["clearance_profiles"][0]["station_count"] = 3
    assert _run_rep(rep_bad_cnt)[0] == 64

    rep_inf = copy.deepcopy(base_rep)
    rep_inf["clearance_profiles"][0]["min_gap_mm"] = 7.5
    rc_inf, p_inf = _run_rep(rep_inf, dg_mfg=3000)
    assert rc_inf == 64 and "anti-inflation" in p_inf["error"]

    rep_coll = copy.deepcopy(base_rep)
    rep_coll["clearance_profiles"][0]["stations"][0].update(collision=True, gap_mm=0.0)
    rc_coll, p_coll = _run_rep(rep_coll)
    assert rc_coll == 64

    # Synthetic Q5: agent_assumption in stations[0] (sameStation) or stations[1] -> INCONCLUSIVE + agent_assumption!
    for st_idx in (0, 1):
        rep_st_p = copy.deepcopy(base_rep)
        rep_st_p["clearance_profiles"][0]["stations"][st_idx]["provenance"] = {"gap_mm": "agent_assumption"}
        rc_sp, p_sp = _run_rep(rep_st_p)
        assert rc_sp == 1 and p_sp["status"] == "INCONCLUSIVE"
        assert p_sp["provenance"]["g_cad_min_um"] == "agent_assumption"

    # Live OCCT exact B3 & B7 reproducers on rev_b_fixed.step!
    backend = _require_occt_or_skip()
    if backend is None:
        return
    step_b = EX_DIR / "rev_b_fixed.step"
    rc_live, live_rep = _run_json("cad_dfa_audit.py", ["--step", str(step_b), "--plan", str(EX_DIR / "assembly_plan.json")])
    assert rc_live == 0
    prof0 = live_rep["clearance_profiles"][0]
    assert prof0["station_count"] == len(prof0["stations"]) > 0
    assert prof0["pair_min_gaps_mm"] and prof0["pair_collisions"]

    # B3 raw (dg_mfg=3000 -> FAIL 2499), inflate (7.5 -> exit 64), expanded (+base_flange -> exit 64), collision -> exit 64
    rc_raw, p_raw = _run_rep(live_rep, dg_mfg=3000)
    assert rc_raw == 2 and p_raw["status"] == "FAIL" and 2498 <= p_raw["g_cad_min_um"] <= 2500

    live_inf = copy.deepcopy(live_rep)
    live_inf["clearance_profiles"][0]["min_gap_mm"] = 7.5
    assert _run_rep(live_inf, dg_mfg=3000)[0] == 64

    live_exp = copy.deepcopy(live_rep)
    live_exp["clearance_profiles"][0]["group_b_parts"].append("base_flange")
    assert _run_rep(live_exp)[0] == 64

    live_coll = copy.deepcopy(live_rep)
    live_coll["clearance_profiles"][0]["stations"][0].update(collision=True, gap_mm=0)
    assert _run_rep(live_coll)[0] == 64

    # B3 expandedSTEP control: direct STEP with outer_shroud + base_flange -> FAIL 0 um
    rc_es, p_es = _run_json(
        "triad_contract.py",
        [
            "working-clearance-cad", "--clearance-id", "expandedSTEP",
            "--step", str(step_b), "--group-a", "cartridge_carrier", "--group-b", "outer_shroud", "base_flange",
            "--dg-mfg-um", "350", "--dg-asm-um", "250",
            "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
        ],
    )
    assert rc_es == 2 and p_es["status"] == "FAIL" and p_es["g_cad_min_um"] == 0

    # B7 live: station, sameStation, worst, report -> ALL INCONCLUSIVE (rc 1) with provenance.g_cad_min_um == agent_assumption!
    for tag in ("station", "sameStation", "worst", "report"):
        j = copy.deepcopy(live_rep)
        p0 = j["clearance_profiles"][0]
        if tag == "station":
            target = p0["stations"][0]
        elif tag == "sameStation":
            target = next(x for x in p0["stations"] if x["z_range_mm"] == p0["worst_station"]["z_range_mm"])
        elif tag == "worst":
            target = p0["worst_station"]
        else:
            target = j
        target["provenance"] = {"gap_mm": "agent_assumption"}
        rc_b7, p_b7 = _run_rep(j)
        assert rc_b7 == 1 and p_b7["status"] == "INCONCLUSIVE", (tag, rc_b7, p_b7)
        assert p_b7["provenance"]["g_cad_min_um"] == "agent_assumption", (tag, p_b7["provenance"])


def test_astra_triad11_round3_r3_04_r3_05_c5_regressions(tmp_path):
    """Direct regressions for Astra Triad 1.1 Round 3 P0s R3-04 (C5 support_checks & closest_points_mm) & R3-05 (min_required_gap_mm)."""
    backend = _require_occt_or_skip()
    if backend is None:
        return
    step_b = EX_DIR / "rev_b_fixed.step"
    rc_live, live_rep = _run_json("cad_dfa_audit.py", ["--step", str(step_b), "--plan", str(EX_DIR / "assembly_plan.json")])
    assert rc_live == 0

    def _run_c5(rep_obj: dict) -> tuple[int, dict]:
        rp = tmp_path / "c5_probe.json"
        rp.write_text(json.dumps(rep_obj), encoding="utf-8")
        return _run_json(
            "triad_contract.py",
            [
                "working-clearance-cad", "--clearance-id", "C5",
                "--cad-report", str(rp), "--profile-id", rep_obj["clearance_profiles"][0]["id"],
                "--dg-mfg-um", "350", "--dg-asm-um", "250",
                "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
            ],
        )

    # 1. Honest control passes cleanly
    rc_h, p_h = _run_c5(live_rep)
    assert rc_h == 0 and p_h["status"] == "PASS" and 2498 <= p_h["g_cad_min_um"] <= 2500

    # 2. C5 expandedKnownContact (R3-04): add base_flange + fake 2.5 mm pair while support_checks reports min_distance_mm=0 -> REJECTED!
    rep_ekc = copy.deepcopy(live_rep)
    pr_ekc = rep_ekc["clearance_profiles"][0]
    pr_ekc["group_b_parts"].append("base_flange")
    pr_ekc["pair_min_gaps_mm"]["base_flange||cartridge_carrier"] = 2.5
    pr_ekc["pair_collisions"]["base_flange||cartridge_carrier"] = False
    rc_ekc, p_ekc = _run_c5(rep_ekc)
    assert rc_ekc == 64 and "support_checks" in p_ekc["error"]

    # 3. C5 contactControl (R3-04): pair_min_gaps_mm=0 contradicts min_gap_mm=2.5 -> REJECTED!
    rep_cc = copy.deepcopy(live_rep)
    pr_cc = rep_cc["clearance_profiles"][0]
    pr_cc["group_b_parts"].append("base_flange")
    pr_cc["pair_min_gaps_mm"]["base_flange||cartridge_carrier"] = 0.0
    pr_cc["pair_collisions"]["base_flange||cartridge_carrier"] = False
    rc_cc, p_cc = _run_c5(rep_cc)
    assert rc_cc == 64

    # 4. C5 inflatedWitness (R3-04): inflate ALL summary gaps to 7.5 while closest_points_mm stays 2.5 mm apart -> REJECTED!
    rep_iw = copy.deepcopy(live_rep)
    pr_iw = rep_iw["clearance_profiles"][0]
    pr_iw["min_gap_mm"] = pr_iw["worst_station"]["gap_mm"] = 7.5
    for item in pr_iw["stations"]:
        item["gap_mm"] = 7.5
    pr_iw["pair_min_gaps_mm"]["cartridge_carrier||outer_shroud"] = 7.5
    rc_iw, p_iw = _run_c5(rep_iw)
    assert rc_iw == 64 and "closest_points_mm" in p_iw["error"]

    # 5. Stripping closest_points_mm from live station_slice / worst_station -> REJECTED!
    rep_nopts = copy.deepcopy(live_rep)
    rep_nopts["clearance_profiles"][0]["worst_station"]["closest_points_mm"] = None
    assert _run_c5(rep_nopts)[0] == 64

    # 6. C5 upstreamReq (R3-05): raise min_required_gap_mm from 2.0 to 3.0 (> actual 2.5 mm) while status=PASS -> REJECTED!
    rep_ur = copy.deepcopy(live_rep)
    rep_ur["clearance_profiles"][0]["min_required_gap_mm"] = 3.0
    rc_ur, p_ur = _run_c5(rep_ur)
    assert rc_ur == 64 and "R3-05" in p_ur["error"]

    # 7. R3-05 uncertainty band: min_required_gap_mm == min_gap_mm with kernel_tol_mm > 0 cannot claim PASS!
    rep_ub = copy.deepcopy(live_rep)
    rep_ub["clearance_profiles"][0]["min_required_gap_mm"] = rep_ub["clearance_profiles"][0]["min_gap_mm"]
    rc_ub, p_ub = _run_c5(rep_ub)
    assert rc_ub == 64 and "R3-05" in p_ub["error"]

    # 8. R3-05 missing min_required_gap_mm -> REJECTED!
    rep_mr = copy.deepcopy(live_rep)
    del rep_mr["clearance_profiles"][0]["min_required_gap_mm"]
    assert _run_c5(rep_mr)[0] == 64

    # 9. C5 nullFlag: station collision=None -> REJECTED!
    rep_nf = copy.deepcopy(live_rep)
    rep_nf["clearance_profiles"][0]["stations"][0]["collision"] = None
    assert _run_c5(rep_nf)[0] == 64


def test_astra_triad11_round4_r4_05_r4_06_r4_07_d5_d11_regressions(tmp_path):
    """Direct regressions for Astra Triad 1.1 Round 4 P0s R4-05 (D5 no_details/sameContact), R4-06 (D5 gap_0p9um/strip), R4-07 (D5 no_tol & D11)."""
    backend = _require_occt_or_skip()
    if backend is None:
        return
    step_b = EX_DIR / "rev_b_fixed.step"
    rc_live, live_rep = _run_json("cad_dfa_audit.py", ["--step", str(step_b), "--plan", str(EX_DIR / "assembly_plan.json")])
    assert rc_live == 0

    def _run_d5(rep_obj: dict, *, g_req_um: int | None = None) -> tuple[int, dict]:
        rp = tmp_path / "d5_probe.json"
        rp.write_text(json.dumps(rep_obj), encoding="utf-8")
        extra = ["--g-req-um", str(g_req_um)] if g_req_um is not None else []
        return _run_json(
            "triad_contract.py",
            [
                "working-clearance-cad", "--clearance-id", "D5",
                "--cad-report", str(rp), "--profile-id", rep_obj["clearance_profiles"][0]["id"],
                "--dg-mfg-um", "350", "--dg-asm-um", "250",
                "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
                *extra,
            ],
        )

    # Control: honest1900 fails (2499 - 600 = 1899 < 1900)
    rc_h1900, p_h1900 = _run_d5(live_rep, g_req_um=1900)
    assert rc_h1900 == 2 and p_h1900["status"] == "FAIL" and p_h1900["g_cad_min_um"] == 2499

    # R4-05: D5 no_details (remove support_checks.details while supported_by=[base_flange], min_distance_mm=0) -> REJECTED!
    rep_nd = copy.deepcopy(live_rep)
    pr_nd = rep_nd["clearance_profiles"][0]
    pr_nd["group_b_parts"].append("base_flange")
    pr_nd["pair_min_gaps_mm"]["base_flange||cartridge_carrier"] = 2.5
    pr_nd["pair_collisions"]["base_flange||cartridge_carrier"] = False
    sup_nd = next(s for s in rep_nd["support_checks"] if s["part"] == "cartridge_carrier")
    sup_nd.pop("details")
    rc_nd, p_nd = _run_d5(rep_nd)
    assert rc_nd == 64 and "R4-05" in p_nd["error"]

    # R4-05: D5 sameContact (summary min_distance_mm=0 contradicts details[base_flange].min_distance_mm=2.5) -> REJECTED!
    rep_sc = copy.deepcopy(live_rep)
    pr_sc = rep_sc["clearance_profiles"][0]
    pr_sc["group_b_parts"].append("base_flange")
    pr_sc["pair_min_gaps_mm"]["base_flange||cartridge_carrier"] = 2.5
    pr_sc["pair_collisions"]["base_flange||cartridge_carrier"] = False
    sup_sc = next(s for s in rep_sc["support_checks"] if s["part"] == "cartridge_carrier")
    sup_sc["details"]["base_flange"]["min_distance_mm"] = 2.5
    rc_sc, p_sc = _run_d5(rep_sc)
    assert rc_sc == 64 and "R4-05" in p_sc["error"]

    # R4-05 multi-supporter non-false-positive: other supporter touches (0.0), target supporter has explicit detail 2.5 mm -> allowed!
    rep_ms = copy.deepcopy(live_rep)
    sup_ms = next(s for s in rep_ms["support_checks"] if s["part"] == "cartridge_carrier")
    sup_ms["supported_by"].append("outer_shroud")
    sup_ms["details"]["outer_shroud"] = {"min_distance_mm": 2.5, "within_contact_tol": False, "preexisting_overlap_mm3": 0.0}
    rc_ms, p_ms = _run_d5(rep_ms)
    assert rc_ms == 0 and p_ms["status"] == "PASS"

    # R4-06: D5 gap_0p9um (2.5009 mm claimed while closest_points_mm are 2.5000 mm apart) -> REJECTED!
    rep_09 = copy.deepcopy(live_rep)
    pr_09 = rep_09["clearance_profiles"][0]
    pr_09["min_required_gap_mm"] = 2.5005
    pr_09["min_gap_mm"] = pr_09["pair_min_gaps_mm"]["cartridge_carrier||outer_shroud"] = 2.5009
    for st in [pr_09["worst_station"], *pr_09["stations"]]:
        if st["gap_mm"] <= 2.5009:
            st["gap_mm"] = 2.5009
    rc_09, p_09 = _run_d5(rep_09, g_req_um=1900)
    assert rc_09 == 64 and "R4-06" in p_09["error"]

    # R4-06: D5 strip (delete BOTH closest_points_mm AND source) -> REJECTED!
    rep_st = copy.deepcopy(live_rep)
    pr_st = rep_st["clearance_profiles"][0]
    pr_st["min_gap_mm"] = pr_st["pair_min_gaps_mm"]["cartridge_carrier||outer_shroud"] = 7.5
    for st in [pr_st["worst_station"], *pr_st["stations"]]:
        st["gap_mm"] = 7.5
        st.pop("closest_points_mm", None)
        st.pop("source", None)
    rc_st, p_st = _run_d5(rep_st, g_req_um=1900)
    assert rc_st == 64 and "R4-06" in p_st["error"]

    # R4-06: D5 overflow (1e400 coordinate string) -> REJECTED!
    rep_ov = copy.deepcopy(live_rep)
    rep_ov["clearance_profiles"][0]["worst_station"]["closest_points_mm"][0][1] = "1e400"
    assert _run_d5(rep_ov)[0] == 64

    # R4-07: D5 no_tol (pop kernel_tol_mm while min_required_gap_mm=2.4999999) -> REJECTED!
    rep_nt = copy.deepcopy(live_rep)
    pr_nt = rep_nt["clearance_profiles"][0]
    pr_nt["min_required_gap_mm"] = 2.4999999
    pr_nt.pop("kernel_tol_mm")
    rc_nt, p_nt = _run_d5(rep_nt)
    assert rc_nt == 64 and "R4-07" in p_nt["error"]

    # R4-07: explicit kernel_tol_mm=0 still applies DEFAULT_CAD_KERNEL_TOL_MM (1e-6) on band check -> REJECTED!
    rep_zt = copy.deepcopy(live_rep)
    rep_zt["clearance_profiles"][0]["min_required_gap_mm"] = 2.4999999
    rep_zt["clearance_profiles"][0]["kernel_tol_mm"] = 0
    rc_zt, p_zt = _run_d5(rep_zt)
    assert rc_zt == 64 and "R4-07" in p_zt["error"]

    # D11 live controls on rev_b_fixed.step: near (2.4999999 -> WARN rc 3) and above (2.5005 -> FAIL rc 2)
    for limit_val, exp_rc, exp_st in ((2.4999999, 3, "WARN"), (2.5005, 2, "FAIL")):
        plan_d11 = json.loads((EX_DIR / "assembly_plan.json").read_text(encoding="utf-8"))
        plan_d11["clearance_profiles"][0]["min_required_gap_mm"] = limit_val
        p_plan = tmp_path / f"d11_{limit_val}.json"
        p_plan.write_text(json.dumps(plan_d11), encoding="utf-8")
        rc_d11, r_d11 = _run_json("cad_dfa_audit.py", ["--step", str(step_b), "--plan", str(p_plan)])
        assert rc_d11 == exp_rc and r_d11["clearance_profiles"][0]["status"] == exp_st


def test_astra_triad11_round5_r5_03_r5_04_e4_e7_regressions(tmp_path: Path):
    """Direct regressions for Astra Triad 1.1 Round 5 P0s R5-03 (E4 support completeness & pair witness) & R5-04 (E7 zero-slack support distance bound)."""
    backend = _require_occt_or_skip()
    if backend is None:
        return
    step_b = EX_DIR / "rev_b_fixed.step"
    rc_live, live_rep = _run_json("cad_dfa_audit.py", ["--step", str(step_b), "--plan", str(EX_DIR / "assembly_plan.json")])
    assert rc_live == 0 and live_rep["status"] == "PASS"
    # Producer emits support_graph.exempt_parts and per-pair closest_points_mm witness
    assert live_rep["support_graph"].get("exempt_parts") == []
    assert "cartridge_carrier||outer_shroud" in live_rep["clearance_profiles"][0]["pair_closest_points_mm"]

    def _run_wc(rep_obj: dict, *, dg_mfg: int = 350, dg_asm: int = 250, g_req_um: int | None = 1800, extra: list[str] | None = None) -> tuple[int, dict]:
        rp = tmp_path / f"r5_{abs(hash(json.dumps(rep_obj, sort_keys=True)))}_{g_req_um}.json"
        rp.write_text(json.dumps(rep_obj), encoding="utf-8")
        args = [
            "working-clearance-cad", "--clearance-id", "C",
            "--cad-report", str(rp), "--profile-id", rep_obj["clearance_profiles"][0]["id"],
            "--dg-mfg-um", str(dg_mfg), "--dg-asm-um", str(dg_asm),
            "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
        ]
        if g_req_um is not None:
            args += ["--g-req-um", str(g_req_um)]
        if extra:
            args += extra
        return _run_json("triad_contract.py", args)

    # --- E4 control: unmodified live report PASSES with 2499 um measured_cad ---
    rc_ctl, p_ctl = _run_wc(live_rep)
    assert rc_ctl == 0 and p_ctl["status"] == "PASS" and p_ctl["g_cad_min_um"] == 2499
    assert p_ctl["provenance"]["g_cad_min_um"] == "measured_cad"

    # --- E4 (R5-03): contact, no_details, missing, asserted, profile -> ALL REJECTED (rc 64) ---
    for case in ("contact", "no_details", "missing", "asserted", "profile"):
        j = copy.deepcopy(live_rep)
        pr = j["clearance_profiles"][0]
        sup = next(s for s in j["support_checks"] if s["part"] == "cartridge_carrier")
        pr["group_b_parts"].append("base_flange")
        pr["pair_min_gaps_mm"]["base_flange||cartridge_carrier"] = 2.5
        pr["pair_collisions"]["base_flange||cartridge_carrier"] = False
        if case == "no_details":
            sup.pop("details")
        elif case == "missing":
            j.pop("support_checks")
        elif case == "asserted":
            j["support_checks"] = []
        elif case == "profile":
            j["support_checks"].remove(sup)
        rc_e4, p_e4 = _run_wc(j)
        assert rc_e4 == 64, f"E4 {case} must fail closed with rc 64, got rc={rc_e4} payload={p_e4}"
        assert "support_checks" in p_e4["error"] or "R5-03" in p_e4["error"], (case, p_e4)

    # --- R5-03 extra: even WITHOUT expanding group_b_parts, stripping/emptying/dropping support_checks fails closed ---
    for case in ("missing_only", "empty_only", "drop_one_only"):
        j = copy.deepcopy(live_rep)
        if case == "missing_only":
            j.pop("support_checks")
        elif case == "empty_only":
            j["support_checks"] = []
        else:
            j["support_checks"] = [s for s in j["support_checks"] if s["part"] != "cartridge_carrier"]
        rc_s, p_s = _run_wc(j)
        assert rc_s == 64 and "R5-03" in p_s["error"], (case, rc_s, p_s)

    # --- R5-03 extra: even if support_checks & support_graph are completely removed, bare summary pair without 3D witness fails closed ---
    j_bare = copy.deepcopy(live_rep)
    j_bare.pop("support_checks")
    j_bare.pop("support_graph")
    j_bare["checks_evaluated"] = [c for c in j_bare["checks_evaluated"] if c != "support_checks"]
    j_bare["triad_envelope"]["checked_items"] = [c for c in j_bare["triad_envelope"]["checked_items"] if c != "support_checks"]
    j_bare["clearance_profiles"][0]["group_b_parts"].append("base_flange")
    j_bare["clearance_profiles"][0]["pair_min_gaps_mm"]["base_flange||cartridge_carrier"] = 2.5
    j_bare["clearance_profiles"][0]["pair_collisions"]["base_flange||cartridge_carrier"] = False
    rc_bare, p_bare = _run_wc(j_bare)
    assert rc_bare == 64 and "R5-03" in p_bare["error"], (rc_bare, p_bare)

    # --- E4 contactStep: direct --step measurement on expanded group yields 0 um FAIL (rc 2) ---
    rc_cs, p_cs = _run_json("triad_contract.py", [
        "working-clearance-cad", "--clearance-id", "C",
        "--step", str(step_b),
        "--group-a", "cartridge_carrier",
        "--group-b", "outer_shroud", "base_flange",
        "--dg-mfg-um", "350", "--dg-asm-um", "250", "--g-req-um", "1800",
        "--prov-mfg", "extracted_drawing", "--prov-asm", "confirmed_engineer",
    ])
    assert rc_cs == 2 and p_cs["status"] == "FAIL" and p_cs["g_cad_min_um"] == 0

    # --- E7 (R5-04): micro, microNoDetails, microOver, microZero, microOne, microOneZero -> ALL REJECTED (rc 64) ---
    e7_gaps = {
        "micro": 0.001,
        "microNoDetails": 0.001,
        "microOver": 0.00101,
        "microZero": 0.0,
        "microOne": 0.001002,
        "microOneZero": 0.001002,
    }
    for case, gap in e7_gaps.items():
        j = copy.deepcopy(live_rep)
        pr = j["clearance_profiles"][0]
        sup = next(s for s in j["support_checks"] if s["part"] == "cartridge_carrier")
        pr["group_b_parts"].append("base_flange")
        pr.update(min_gap_mm=gap, min_required_gap_mm=0.0005, kernel_tol_mm=1e-6)
        st = pr["worst_station"]
        st.update(
            closest_pair=["cartridge_carrier", "base_flange"],
            closest_points_mm=[[0, 0, 42], [gap, 0, 42]],
            gap_mm=gap,
        )
        for ii, entry in enumerate(pr["stations"]):
            if entry["z_range_mm"] == st["z_range_mm"]:
                pr["stations"][ii] = copy.deepcopy(st)
        pr["pair_min_gaps_mm"]["base_flange||cartridge_carrier"] = gap
        pr["pair_collisions"]["base_flange||cartridge_carrier"] = False
        pr["pair_closest_points_mm"]["base_flange||cartridge_carrier"] = [[0, 0, 42], [gap, 0, 42]]
        if case == "microNoDetails":
            sup.pop("details")
        if case == "microOne":
            sup["min_distance_mm"] = sup["details"]["base_flange"]["min_distance_mm"] = 0.000002
        g_req = 1 if case.startswith("microOne") else None
        rc_e7, p_e7 = _run_wc(j, dg_mfg=0, dg_asm=0, g_req_um=g_req)
        assert rc_e7 == 64, f"E7 {case} must fail closed with rc 64, got rc={rc_e7} payload={p_e7}"

    # --- R5-04 exact boundary check: consistent sup_d = gap = 0.000002 mm floors conservatively to 0 um -> FAIL against g_req_um=1 ---
    j_eq = copy.deepcopy(live_rep)
    pr_eq = j_eq["clearance_profiles"][0]
    sup_eq = next(s for s in j_eq["support_checks"] if s["part"] == "cartridge_carrier")
    sup_eq["min_distance_mm"] = sup_eq["details"]["base_flange"]["min_distance_mm"] = 0.000002
    pr_eq["group_b_parts"].append("base_flange")
    pr_eq.update(min_gap_mm=0.000002, min_required_gap_mm=0.0, kernel_tol_mm=1e-6)
    st_eq = pr_eq["worst_station"]
    st_eq.update(
        closest_pair=["cartridge_carrier", "base_flange"],
        closest_points_mm=[[0, 0, 42], [0.000002, 0, 42]],
        gap_mm=0.000002,
    )
    for ii, entry in enumerate(pr_eq["stations"]):
        if entry["z_range_mm"] == st_eq["z_range_mm"]:
            pr_eq["stations"][ii] = copy.deepcopy(st_eq)
    pr_eq["pair_min_gaps_mm"]["base_flange||cartridge_carrier"] = 0.000002
    pr_eq["pair_collisions"]["base_flange||cartridge_carrier"] = False
    pr_eq["pair_closest_points_mm"]["base_flange||cartridge_carrier"] = [[0, 0, 42], [0.000002, 0, 42]]
    rc_eq, p_eq = _run_wc(j_eq, dg_mfg=0, dg_asm=0, g_req_um=1)
    assert rc_eq == 2 and p_eq["status"] == "FAIL" and p_eq["g_cad_min_um"] == 0


def test_triad_1_2_quantity_catalog_and_dimensional_checks():
    """Triad 1.2 §2: quantity_catalog.json parity with schema + fail-closed dimensional mismatch checks."""
    cat = tc.load_quantity_catalog()
    assert cat["schema"] == "triad.quantity_catalog.v1.2"
    cat_units = {u for d in cat["dimensions"].values() for u in d["units"]}
    req_schema = json.loads((SCHEMAS / "triad_requirement.schema.json").read_text(encoding="utf-8"))
    schema_units = set(req_schema["$defs"]["canonical_unit"]["enum"])
    assert schema_units == cat_units == set(tc.CANONICAL_UNITS)
    assert "raw" not in schema_units

    Draft202012Validator.check_schema(req_schema)
    validator = Draft202012Validator(req_schema)

    def _make_req(metric: str, unit: str, limit: float = 10.0) -> dict:
        return {
            "schema": "triad_requirement.v1",
            "id": f"REQ-{metric}",
            "statement": f"Check {metric} in {unit}",
            "source_ref": "SPEC-1.2",
            "mode": "operating",
            "target_object": "housing",
            "verification_method": "analysis",
            "owner_tool": "mechdfx",
            "criterion": {"metric": metric, "op": "<=", "limit": limit, "unit": unit},
            "depends_on": [],
            "analysis_status": "PASS",
            "experimental_status": "NOT_REQUIRED",
        }

    # All new Triad 1.2 canonical units pass both schema and dimensional validation
    valid_pairs = [
        ("contact_area_mm2", "mm2"),
        ("footprint_area_m2", "m2"),
        ("stored_energy_J", "J"),
        ("pulse_energy_mJ", "mJ"),
        ("parasitic_load_uW", "uW"),
        ("dwell_time_s", "s"),
        ("response_time_ms", "ms"),
        ("joint_res_K_per_W", "K/W"),
        ("contact_res_m2K_per_W", "m2*K/W"),
        ("bus_voltage_V", "V"),
        ("coil_current_A", "A"),
        ("heater_res_Ohm", "Ohm"),
        ("temp_rise_deltaK", "deltaK"),
        ("temp_rise_deltaC", "deltaC"),
        ("contact_area_mm2", "m2"),  # same dimension (area) -> allowed
    ]
    for metric, unit in valid_pairs:
        req = _make_req(metric, unit)
        assert not list(validator.iter_errors(req)), (metric, unit)
        res = tc.validate_triad_requirement_doc(req)
        assert res["status"] == "PASS"

    # Fail-closed dimensional mismatches MUST be rejected!
    invalid_pairs = [
        ("contact_area_mm2", "mm"),
        ("contact_area", "mm"),
        ("heat_load_mW", "J"),
        ("energy_budget_J", "W"),
        ("delta_T_deltaK", "K"),
        ("max_temp_K", "deltaK"),
        ("joint_res_K_per_W", "m2*K/W"),
        ("contact_res_m2K_per_W", "K/W"),
        ("bus_voltage_V", "A"),
        ("response_time_ms", "Hz"),
    ]
    for metric, unit in invalid_pairs:
        req = _make_req(metric, unit)
        with pytest.raises(ValueError, match="dimensional mismatch"):
            tc.validate_triad_requirement_doc(req)


def test_triad_1_2_occt_timeout_guard_and_phase_profiling(tmp_path: Path):
    """Triad 1.2 §5: phase profiling + parent-guarded --timeout-s / --pair-timeout-s on real OCCT STEP."""
    # Invalid timeout args fail closed with exit 64
    for bad_args in (["--timeout-s", "0"], ["--pair-timeout-s", "-1"], ["--timeout-s", "5", "--pair-timeout-s", "10"]):
        rc_b, p_b = _run_json("cad_dfa_audit.py", [*bad_args])
        assert rc_b == 64 and p_b["error_code"] == "INVALID_ARGS"

    backend = _require_occt_or_skip()
    if backend is None:
        return
    step_b = EX_DIR / "rev_b_fixed.step"
    plan_b = EX_DIR / "assembly_plan.json"

    # 1. Generous --timeout-s + --profile-phases on rev_b_fixed.step -> zero regression PASS + flushed phase logs
    proc_ok = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "cad_dfa_audit.py"),
            "--step", str(step_b), "--plan", str(plan_b),
            "--timeout-s", "120", "--profile-phases", "--json",
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc_ok.returncode == 0, (proc_ok.returncode, proc_ok.stderr, proc_ok.stdout[:400])
    rep_ok = json.loads(proc_ok.stdout)
    assert rep_ok["status"] == "PASS"
    _assert_valid_envelope(rep_ok, "cad_dfa")
    for ph in ("import", "validity", "detached", "static_pairs", "tool_access", "support_checks", "clearance_profiles"):
        assert f"phase={ph} start" in proc_ok.stderr, proc_ok.stderr
        assert ph in rep_ok["phase_timings_s"], rep_ok["phase_timings_s"]

    # 2. Tiny --timeout-s forces clean parent termination with valid INCONCLUSIVE JSON (exit 1)
    t0 = time.monotonic()
    proc_to = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "cad_dfa_audit.py"),
            "--step", str(step_b), "--plan", str(plan_b),
            "--timeout-s", "0.05", "--json",
        ],
        capture_output=True, text=True, check=False,
    )
    dt = time.monotonic() - t0
    assert dt < 10.0, f"Timeout guard hung: {dt:.2f}s"
    assert proc_to.returncode == 1, (proc_to.returncode, proc_to.stderr, proc_to.stdout[:400])
    rep_to = json.loads(proc_to.stdout)
    assert rep_to["status"] == "INCONCLUSIVE"
    assert rep_to["timed_out"] is True
    assert rep_to["timed_out_phase"] in ("import", "validity", "detached", "static_pairs", "trajectory_sweep", "tool_access", "support_checks", "clearance_profiles")
    assert any("timed_out_phase" in lim for lim in rep_to["open_limitations"])
    env_to = _assert_valid_envelope(rep_to, "cad_dfa")
    assert env_to["cad_sha256"] == hashlib.sha256(step_b.read_bytes()).hexdigest()


def test_triad_1_2_pluggable_standards_corpus_loader(tmp_path: Path):
    """Triad 1.2 §6: format-agnostic --standards-dir / TRIAD_STANDARDS_DIR loader (JSON/YAML/MD/TXT/PDF + .standards-map.json)."""
    corpus_dir = tmp_path / "standards_corpus"
    corpus_dir.mkdir()

    # 1. JSON style A: standard/quality/complete/clauses
    ecss_doc = {
        "id": "ecss-e-st-10-04c-15nov2008",
        "standard": "ECSS-E-ST-10-04C \u2014 Space engineering \u2014 Space environment",
        "quality": "verified",
        "complete": True,
        "clauses": [{"clause": "1", "text": "Scope"}, {"clause": "4.2", "text": "Environment model"}],
    }
    ecss_p = corpus_dir / "ecss-e-st-10-04c-15nov2008.json"
    ecss_p.write_text(json.dumps(ecss_doc, ensure_ascii=False), encoding="utf-8")
    ecss_sha = hashlib.sha256(ecss_p.read_bytes()).hexdigest()

    # 2. JSON style B: different schema keys (designation/status/sections/number) + Unicode em-dash
    cyr_doc = {
        "designation": "\u0421\u0422\u0414 12172\u20142016",
        "title": "Synthetic Verified Standard",
        "status": "approved",
        "sections": [{"number": "1"}, {"number": "5.1"}],
    }
    cyr_p = corpus_dir / "std-12172-2016.json"
    cyr_p.write_text(json.dumps(cyr_doc, ensure_ascii=False), encoding="utf-8")
    cyr_sha = hashlib.sha256(cyr_p.read_bytes()).hexdigest()

    # 3. JSON style C: minimal JSON without clauses or quality -> honest reference_file_present
    min_p = corpus_dir / "asme-y14-44-2008.json"
    min_p.write_text(json.dumps({"code": "ASME Y14.44-2008", "title": "Reference Designations"}), encoding="utf-8")
    min_sha = hashlib.sha256(min_p.read_bytes()).hexdigest()

    # 4. YAML file with number/verified/items/id
    yml_p = corpus_dir / "iso-3290-2.yaml"
    yml_p.write_text(
        "number: ISO 3290-2\n"
        "title: Rolling bearings - Balls\n"
        "verified: true\n"
        "items:\n"
        "  - id: '5.2'\n"
        "    text: Grade tolerances\n",
        encoding="utf-8",
    )
    yml_sha = hashlib.sha256(yml_p.read_bytes()).hexdigest()

    # 5. Markdown file with # heading and ## 9.2.2 numbered clause heading
    md_p = corpus_dir / "iec-60204-1.md"
    md_p.write_text(
        "# IEC 60204-1 \u2014 Safety of Machinery\n\n"
        "## 9.2.2 Stop functions\n"
        "Category 0 and Category 1 stop rules.\n",
        encoding="utf-8",
    )
    md_sha = hashlib.sha256(md_p.read_bytes()).hexdigest()

    # 6. Plain-text file with numbered section
    txt_p = corpus_dir / "din-912.txt"
    txt_p.write_text("DIN 912 \u2014 Hexagon socket head cap screws\n\n3.1 Dimensions\n", encoding="utf-8")

    # 7. Binary PDF file (filename stem + SHA-256 only, no fake OCR)
    pdf_p = corpus_dir / "ISO_2768-1.pdf"
    pdf_p.write_bytes(b"%PDF-1.4\n% synthetic standard file\n%%EOF\n")
    pdf_sha = hashlib.sha256(pdf_p.read_bytes()).hexdigest()

    # 8. Partial/incomplete entry -> must yield INCONCLUSIVE (never PASS)
    part_doc = {
        "id": "iso-9999-2020",
        "standard": "ISO 9999-2020 \u2014 Draft Partial Spec",
        "quality": "partial",
        "complete": False,
        "clauses": [{"clause": "1", "text": "Scope"}],
    }
    (corpus_dir / "iso-9999-2020.json").write_text(json.dumps(part_doc), encoding="utf-8")

    # 9. Non-standard metadata file in same folder -> skipped gracefully
    (corpus_dir / "status.json").write_text(json.dumps({"generated_at": "2026-12-28", "count": 8}), encoding="utf-8")

    ssot_schema = json.loads((SCHEMAS / "ssot_package.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(ssot_schema)
    ssot_val = Draft202012Validator(ssot_schema)

    # Heterogeneous mix: JSON (3 styles) + YAML + Markdown + TXT + PDF in ONE package!
    base_pkg = {
        "document_header": {"designation": "ASSY-STD-01", "revision": "A", "designation_standard": "ASME Y14.44-2008"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
        "bom_items": [
            {
                "part_number": "P1", "qty": 1, "mass_each_kg": 1.0,
                "standard_ref": "ECSS-E-ST-10-04C", "standard_clause": "4.2",
            }
        ],
        "standard_references": [
            {"standard": "\u0421\u0422\u0414 12172-2016", "clause": "5.1", "context": "material note"},
            {"standard": "ISO 3290-2", "clause": "5.2", "context": "ball grade"},
            {"standard": "IEC 60204-1", "clause": "9.2.2", "context": "stop categories"},
            {"standard": "DIN 912", "clause": "3.1", "context": "fastener dims"},
            {"standard": "ISO 2768-1", "context": "general tolerances pdf"},
        ],
    }
    assert not list(ssot_val.iter_errors(base_pkg))
    pkg_p = tmp_path / "pkg_ok.json"
    pkg_p.write_text(json.dumps(base_pkg, ensure_ascii=False), encoding="utf-8")

    rc_ok, out_ok = _run_json("ssot_bom_check.py", ["--input", str(pkg_p), "--standards-dir", str(corpus_dir)])
    assert rc_ok == 0 and out_ok["status"] == "PASS"
    sc = out_ok["standards_corpus_checks"]
    assert sc["corpus_indexed_count"] == 8
    assert sc["verification_scope"] == "reference_existence_only"
    assert sc["format_counts"] == {"json": 4, "yaml": 1, "markdown": 1, "text": 1, "pdf": 1}
    by_code = {r["cited_standard"]: r for r in sc["references"]}
    assert by_code["ECSS-E-ST-10-04C"]["status"] == "reference_verified"
    assert by_code["ECSS-E-ST-10-04C"]["sha256"] == ecss_sha
    assert by_code["ECSS-E-ST-10-04C"]["clause_found"] is True
    assert "substantive" in by_code["ECSS-E-ST-10-04C"]["compliance_note"].lower()
    assert by_code["\u0421\u0422\u0414 12172-2016"]["status"] == "reference_verified"
    assert by_code["\u0421\u0422\u0414 12172-2016"]["sha256"] == cyr_sha
    assert by_code["ASME Y14.44-2008"]["status"] == "reference_file_present"
    assert by_code["ASME Y14.44-2008"]["sha256"] == min_sha
    assert by_code["ISO 3290-2"]["status"] == "reference_verified"
    assert by_code["ISO 3290-2"]["sha256"] == yml_sha and by_code["ISO 3290-2"]["clause_found"] is True
    assert by_code["IEC 60204-1"]["status"] == "reference_file_present"
    assert by_code["IEC 60204-1"]["sha256"] == md_sha and by_code["IEC 60204-1"]["clause_found"] is True
    assert by_code["DIN 912"]["status"] == "reference_file_present" and by_code["DIN 912"]["clause_found"] is True
    assert by_code["ISO 2768-1"]["status"] == "reference_file_present"
    assert by_code["ISO 2768-1"]["source_format"] == "pdf" and by_code["ISO 2768-1"]["sha256"] == pdf_sha
    assert "standards_corpus" in out_ok["triad_envelope"]["checked_items"]

    # Pass via TRIAD_STANDARDS_DIR env var (without --standards-dir flag)
    env_run = subprocess.run(
        [sys.executable, str(SCRIPTS / "ssot_bom_check.py"), "--input", str(pkg_p), "--json"],
        env={**os.environ, "TRIAD_STANDARDS_DIR": str(corpus_dir)},
        capture_output=True, text=True, check=False,
    )
    assert env_run.returncode == 0
    assert json.loads(env_run.stdout)["status"] == "PASS"

    # Requesting a clause on a PDF (no OCR) -> honest INCONCLUSIVE (clause_unverified, rc 1)
    pkg_pdf_cl = copy.deepcopy(base_pkg)
    pkg_pdf_cl["standard_references"] = [{"standard": "ISO 2768-1", "clause": "4.1"}]
    p_pdf_cl = tmp_path / "pkg_pdf_cl.json"
    p_pdf_cl.write_text(json.dumps(pkg_pdf_cl), encoding="utf-8")
    rc_pc, out_pc = _run_json("ssot_bom_check.py", ["--input", str(p_pdf_cl), "--standards-dir", str(corpus_dir)])
    assert rc_pc == 1 and out_pc["status"] == "INCONCLUSIVE"
    assert out_pc["standards_corpus_checks"]["references"][-1]["status"] == "clause_unverified"

    # Fake year (12172-85 vs 12172-2016) -> FAIL (rc 2)
    pkg_fake = copy.deepcopy(base_pkg)
    pkg_fake["standard_references"] = [{"standard": "\u0421\u0422\u0414 12172-85"}]
    p_fake = tmp_path / "pkg_fake.json"
    p_fake.write_text(json.dumps(pkg_fake, ensure_ascii=False), encoding="utf-8")
    rc_fk, out_fk = _run_json("ssot_bom_check.py", ["--input", str(p_fake), "--standards-dir", str(corpus_dir)])
    assert rc_fk == 2 and out_fk["status"] == "FAIL"
    assert out_fk["standards_corpus_checks"]["references"][-1]["status"] == "not_found"

    # Non-existent clause on JSON or Markdown -> FAIL (rc 2)
    pkg_bcl = copy.deepcopy(base_pkg)
    pkg_bcl["standard_references"] = [{"standard": "IEC 60204-1", "clause": "9.9.9"}]
    p_bcl = tmp_path / "pkg_bcl.json"
    p_bcl.write_text(json.dumps(pkg_bcl), encoding="utf-8")
    rc_cl, out_cl = _run_json("ssot_bom_check.py", ["--input", str(p_bcl), "--standards-dir", str(corpus_dir)])
    assert rc_cl == 2 and out_cl["status"] == "FAIL"
    assert out_cl["standards_corpus_checks"]["references"][-1]["status"] == "clause_not_found"

    # Partial / unverified corpus entry -> INCONCLUSIVE (rc 1)
    pkg_part = copy.deepcopy(base_pkg)
    pkg_part["standard_references"] = [{"standard": "ISO 9999-2020"}]
    p_part = tmp_path / "pkg_part.json"
    p_part.write_text(json.dumps(pkg_part), encoding="utf-8")
    rc_pt, out_pt = _run_json("ssot_bom_check.py", ["--input", str(p_part), "--standards-dir", str(corpus_dir)])
    assert rc_pt == 1 and out_pt["status"] == "INCONCLUSIVE"
    assert out_pt["standards_corpus_checks"]["references"][-1]["status"] == "unverified_corpus_entry"

    # Custom corporate schema via .standards-map.json!
    corp_dir = tmp_path / "corp_corpus"
    corp_dir.mkdir()
    (corp_dir / ".standards-map.json").write_text(
        json.dumps({
            "code_keys": ["corp_doc_num"],
            "title_keys": ["doc_heading"],
            "verified_keys": ["qa_state"],
            "clauses_keys": ["paragraphs"],
            "clause_id_keys": ["para_ref"],
            "verified_values": ["qa_signed"],
        }),
        encoding="utf-8",
    )
    corp_file = corp_dir / "corp_001.json"
    corp_file.write_text(
        json.dumps({
            "corp_doc_num": "ACME-STD-402",
            "doc_heading": "Corporate Flange Finish",
            "qa_state": "qa_signed",
            "paragraphs": [{"para_ref": "A.3", "body": "Ra <= 1.6 um"}],
        }),
        encoding="utf-8",
    )
    corp_pkg = {
        "document_header": {"designation": "ASSY-CORP-01", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
        "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0, "standard_ref": "ACME-STD-402", "standard_clause": "A.3"}],
    }
    p_corp = tmp_path / "pkg_corp.json"
    p_corp.write_text(json.dumps(corp_pkg), encoding="utf-8")
    rc_cp, out_cp = _run_json("ssot_bom_check.py", ["--input", str(p_corp), "--standards-dir", str(corp_dir)])
    assert rc_cp == 0 and out_cp["status"] == "PASS"
    ref_cp = out_cp["standards_corpus_checks"]["references"][0]
    assert ref_cp["status"] == "reference_verified" and ref_cp["clause_found"] is True
    assert ref_cp["sha256"] == hashlib.sha256(corp_file.read_bytes()).hexdigest()

    # Missing directory -> exit 64
    rc_miss, out_miss = _run_json(
        "ssot_bom_check.py", ["--input", str(pkg_p), "--standards-dir", str(tmp_path / "does_not_exist")]
    )
    assert rc_miss == 64 and out_miss["error_code"] == "MISSING_FILE"


def test_triad_1_2_cots_zone_matrix_generator(tmp_path: Path):
    """Triad 1.2 §3.6: compact zone_matrix -> operating_modes expansion with fail-closed coverage checks."""
    cots_schema = json.loads((SCHEMAS / "cots_envelope.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(cots_schema)
    cots_val = Draft202012Validator(cots_schema)

    spec_zm = {
        "zone_matrix": {
            "cold_chamber": {"T_min_K": 4.2, "T_max_K": 300, "environments": ["vacuum"]},
            "warm_rack": {
                "modes": [
                    {"name": "standby", "T_min_K": 273, "T_max_K": 320, "active": False, "environments": ["ambient"]},
                    {"name": "run", "T_min_K": 285, "T_max_K": 315, "V_max_V": 24, "environments": ["ambient"]},
                ]
            },
        },
        "items": [
            {
                "id": "SENS_COLD", "part_number": "DIODE-4K", "verified": True,
                "datasheet_source": "DS p.1", "source_type": "primary_datasheet",
                "zone": "cold_chamber",
                "rated": {"T_min_K": 1.4, "T_max_K": 325, "environments": ["vacuum"]},
            },
            {
                "id": "PSU_WARM", "part_number": "PSU-24V", "verified": True,
                "datasheet_source": "DS p.2", "source_type": "primary_datasheet",
                "zone": "warm_rack",
                "rated": {"T_min_K": 278, "T_max_K": 330, "V_max_V": 28, "environments": ["ambient"]},
                "rated_survival": {"T_min_K": 250, "T_max_K": 340, "environments": ["ambient"]},
            },
            {
                "id": "FEED_SPAN", "part_number": "FT-VAC", "verified": True,
                "datasheet_source": "DS p.3", "source_type": "primary_datasheet",
                "zones": ["cold_chamber", "warm_rack"],
                "rated": {"T_min_K": 2.0, "T_max_K": 350, "V_max_V": 50, "environments": ["vacuum", "ambient"]},
                "rated_survival": {"T_min_K": 2.0, "T_max_K": 360, "environments": ["vacuum", "ambient"]},
            },
        ],
    }
    assert not list(cots_val.iter_errors(spec_zm))
    p_zm = tmp_path / "zm.json"
    p_zm.write_text(json.dumps(spec_zm), encoding="utf-8")

    rc_ok, out_ok = _run_json("cots_envelope_check.py", ["--input", str(p_zm), "--allow-self-attested"])
    assert rc_ok == 0 and out_ok["status"] == "PASS"
    assert out_ok["zone_matrix_summary"] == {
        "defined_zones": ["cold_chamber", "warm_rack"],
        "used_zones": ["cold_chamber", "warm_rack"],
        "unused_zones": [],
    }
    env = _assert_valid_envelope(out_ok, "cots_envelope")
    assert "zone_matrix" in env["checked_items"]
    assert "zone:cold_chamber" in env["modes_checked"]
    assert "zone:warm_rack/run" in env["modes_checked"]

    # --expand-zones-only produces clean standard operating_modes JSON valid against schema!
    rc_exp, exp_doc = _run_json("cots_envelope_check.py", ["--input", str(p_zm), "--expand-zones-only"])
    assert rc_exp == 0 and "zone_matrix" not in exp_doc
    assert not list(cots_val.iter_errors(exp_doc))
    assert len(exp_doc["items"][2]["operating_modes"]) == 3

    # Exceeding warm_rack rating fails cleanly
    spec_fail = copy.deepcopy(spec_zm)
    spec_fail["items"][1]["rated"]["V_max_V"] = 12
    p_fl = tmp_path / "zm_fail.json"
    p_fl.write_text(json.dumps(spec_fail), encoding="utf-8")
    rc_fl, out_fl = _run_json("cots_envelope_check.py", ["--input", str(p_fl), "--allow-self-attested"])
    assert rc_fl == 2 and out_fl["status"] == "FAIL" and "PSU_WARM" in out_fl["failed_items"]

    # Fail-closed coverage errors: unassigned item, unknown zone, zone without zone_matrix, zone+zones
    bad_unassigned = copy.deepcopy(spec_zm)
    bad_unassigned["items"][0].pop("zone")
    bad_unknown = copy.deepcopy(spec_zm)
    bad_unknown["items"][0]["zone"] = "missing_zone"
    bad_no_matrix = {"items": [copy.deepcopy(spec_zm["items"][0])]}
    bad_both = copy.deepcopy(spec_zm)
    bad_both["items"][0]["zones"] = ["cold_chamber"]
    for idx, bad in enumerate((bad_unassigned, bad_unknown, bad_no_matrix, bad_both)):
        bp = tmp_path / f"zm_bad_{idx}.json"
        bp.write_text(json.dumps(bad), encoding="utf-8")
        rc_b, out_b = _run_json("cots_envelope_check.py", ["--input", str(bp), "--allow-self-attested"])
        assert rc_b == 64 and out_b["error_code"] == "SCHEMA_ERROR", (idx, rc_b, out_b)


def test_astra_triad12_signoff_x1_m1_p1_m2_m3_m4_regressions(tmp_path: Path):
    """Direct regressions for all Astra Triad 1.2 Sign-Off findings: X1, M1, P1 #1 (AR numeric), M2, M3, M4."""
    # --- X1 (Addendum 1.2.1 §A1): semantic_dimension_rules + internal conflict fail-closed ---
    cat = tc.load_quantity_catalog()
    assert isinstance(cat.get("semantic_dimension_rules"), list) and len(cat["semantic_dimension_rules"]) >= 15

    def _req(metric: str, unit: str) -> dict:
        return {
            "schema": "triad_requirement.v1",
            "id": f"X1-{metric}",
            "statement": f"Check {metric}",
            "source_ref": "ADD-1.2.1",
            "mode": "operating",
            "target_object": "housing",
            "verification_method": "analysis",
            "owner_tool": "mechdfx",
            "criterion": {"metric": metric, "op": "<=", "limit": 1.0, "unit": unit},
            "depends_on": [],
            "analysis_status": "PASS",
            "experimental_status": "NOT_REQUIRED",
        }

    # Positive controls required by Addendum 1.2.1 §A1
    for metric, unit in (
        ("heat_load", "W"),
        ("energy_total", "J"),
        ("contact_area_mm2", "mm2"),
        ("working_clearance_um", "um"),
        ("thermal_resistance", "K/W"),
        ("thermal_contact_resistance", "m2*K/W"),
        ("temp_max_K", "K"),
        ("temp_rise_deltaK", "deltaK"),
    ):
        assert tc.validate_triad_requirement_doc(_req(metric, unit))["status"] == "PASS"

    # Negative pairs required by Addendum 1.2.1 §A1 (incl. internal conflict contact_area_mm / mm!)
    for metric, unit in (
        ("heat_load", "J"),
        ("energy_total", "W"),
        ("contact_area_mm", "mm"),
        ("contact_area_mm", "mm2"),
        ("contact_area_mm2", "mm"),
        ("temp_max_K", "deltaK"),
        ("temp_rise_deltaK", "K"),
        ("thermal_resistance", "m2*K/W"),
        ("thermal_contact_resistance", "K/W"),
    ):
        with pytest.raises(ValueError, match="dimensional"):
            tc.validate_triad_requirement_doc(_req(metric, unit))

    # --- M1 (Addendum 1.2.1 §A3): quantitative consumable/bulk_consumable with mass_each_kg=null NEVER gives 0 kg PASS! ---
    for c_status in ("consumable", "bulk_consumable"):
        pkg_m1 = {
            "document_header": {"designation": "M1-01", "revision": "A"},
            "cad_parts": [{"part_number": "P", "qty": 1, "mass_each_kg": 1.0}],
            "bom_items": [
                {"part_number": "P", "qty": 1, "mass_each_kg": 1.0, "cad_status": "modeled"},
                {"part_number": "Q", "qty": 1, "mass_each_kg": None, "cad_status": c_status},
            ],
            "declared_total_mass_kg": 1.0,
        }
        p_m1 = tmp_path / f"m1_{c_status}.json"
        p_m1.write_text(json.dumps(pkg_m1), encoding="utf-8")
        rc_m1, r_m1 = _run_json("ssot_bom_check.py", ["--input", str(p_m1)])
        assert rc_m1 in (1, 2) and r_m1["status"] in ("INCONCLUSIVE", "FAIL")
        assert "bom_items:Q" in r_m1["missing_mass_items"]
        assert "mass_rollup" not in r_m1["checked_sections"]
        assert "mass_rollup" in r_m1["unchecked_sections"]
        assert r_m1["bom_total_mass_kg"] is None
        assert r_m1["bom_consumable_mass_kg"] is None
        assert r_m1["bom_known_partial_mass_kg"] == pytest.approx(1.0)

        # Without declared_total_mass_kg -> INCONCLUSIVE (rc 1), still NOT PASS!
        pkg_m1_nod = copy.deepcopy(pkg_m1)
        pkg_m1_nod.pop("declared_total_mass_kg")
        r_m1_nod = ssot.check_ssot_consistency(pkg_m1_nod)
        assert r_m1_nod["status"] == "INCONCLUSIVE"
        assert "bom_items:Q" in r_m1_nod["missing_mass_items"]
        assert "mass_rollup" not in r_m1_nod["checked_sections"]

    # --- P1 #1 (Addendum 1.2.1 §A3): 1:1 parity with EngCert for numeric AR mass allowance ---
    base_ar = {
        "document_header": {"designation": "AR-01", "revision": "A"},
        "cad_parts": [{"part_number": "P", "qty": 2, "mass_each_kg": Decimal("1.0")}],
        "bom_items": [
            {"part_number": "P", "qty": 2, "mass_each_kg": Decimal("1.0"), "cad_status": "modeled"},
            {"part_number": "G", "qty": "AR", "uom": "g", "cad_status": "consumable"},
        ],
    }
    # Case 1: AR mass=None, declared=2.0 -> PASS (excluded cleanly)
    ar1 = copy.deepcopy(base_ar)
    ar1["bom_items"][1]["mass_each_kg"] = None
    ar1["declared_total_mass_kg"] = Decimal("2.0")
    r_ar1 = ssot.check_ssot_consistency(ar1)
    assert r_ar1["status"] == "PASS" and r_ar1["unquantified_ar_items"] == ["G"] and r_ar1["missing_mass_items"] == []

    # Case 2: AR mass=0.1 kg allowance, declared=2.1 -> PASS (counted ONCE: 1 x 0.1)
    ar2 = copy.deepcopy(base_ar)
    ar2["bom_items"][1]["mass_each_kg"] = Decimal("0.1")
    ar2["declared_total_mass_kg"] = Decimal("2.1")
    r_ar2 = ssot.check_ssot_consistency(ar2)
    assert r_ar2["status"] == "PASS" and r_ar2["bom_total_mass_kg"] == pytest.approx(2.1)
    assert r_ar2["ar_mass_allowance_items"] == ["G"] and r_ar2["unquantified_ar_items"] == []

    # Case 3: AR mass=0.1 kg allowance, declared=2.0 -> FAIL (2.1 != 2.0, 1:1 with EngCert REFUTED!)
    ar3 = copy.deepcopy(base_ar)
    ar3["bom_items"][1]["mass_each_kg"] = Decimal("0.1")
    ar3["declared_total_mass_kg"] = Decimal("2.0")
    r_ar3 = ssot.check_ssot_consistency(ar3)
    assert r_ar3["status"] == "FAIL" and r_ar3["bom_total_mass_kg"] == pytest.approx(2.1)

    # --- M2: in-process overwrite of standards file (verified true -> false, code change, clause drop) MUST invalidate immediately! ---
    cdir = tmp_path / "m2_corpus"
    cdir.mkdir()
    xf = cdir / "x.json"
    xf.write_text(json.dumps({"code": "X 1", "verified": True, "clauses": [{"clause": "1.1"}]}), encoding="utf-8")
    p_row = {"part_number": "P", "qty": 1, "mass_each_kg": Decimal("1.0")}
    m2_pkg = {"cad_parts": [p_row], "bom_items": [p_row], "standard_references": [{"standard": "X 1", "clause": "1.1"}]}

    r_m2_a = ssot.check_ssot_consistency(m2_pkg, standards_dir=cdir)
    assert r_m2_a["status"] == "PASS"
    assert r_m2_a["standards_corpus_checks"]["references"][0]["status"] == "reference_verified"

    # Overwrite verified: true -> false in the SAME Python process!
    xf.write_text(json.dumps({"code": "X 1", "verified": False, "clauses": [{"clause": "1.1"}]}), encoding="utf-8")
    r_m2_b = ssot.check_ssot_consistency(m2_pkg, standards_dir=cdir)
    assert r_m2_b["status"] == "INCONCLUSIVE"
    assert r_m2_b["standards_corpus_checks"]["references"][0]["status"] == "unverified_corpus_entry"
    assert r_m2_b["standards_corpus_checks"]["references"][0]["sha256"] == hashlib.sha256(xf.read_bytes()).hexdigest()

    # Overwrite removing clause 1.1 in the SAME Python process -> FAIL!
    xf.write_text(json.dumps({"code": "X 1", "verified": True, "clauses": [{"clause": "2.0"}]}), encoding="utf-8")
    r_m2_c = ssot.check_ssot_consistency(m2_pkg, standards_dir=cdir)
    assert r_m2_c["status"] == "FAIL"
    assert r_m2_c["standards_corpus_checks"]["references"][0]["status"] == "clause_not_found"

    # Overwrite changing code X 1 -> X 2 in the SAME Python process -> FAIL (not_found)!
    xf.write_text(json.dumps({"code": "X 2", "verified": True, "clauses": [{"clause": "1.1"}]}), encoding="utf-8")
    r_m2_d = ssot.check_ssot_consistency(m2_pkg, standards_dir=cdir)
    assert r_m2_d["status"] == "FAIL"
    assert r_m2_d["standards_corpus_checks"]["references"][0]["status"] == "not_found"

    # --- M3: negative/unrecognized flags (bool, string, numeric 0/0.0/2, list, complete:0) beat status: "active"! ---
    p_m3_std = tmp_path / "m3_std.json"
    p_m3_std.write_text(json.dumps({
        "cad_parts": [{"part_number": "P", "qty": 1, "mass_each_kg": 1.0}],
        "bom_items": [{"part_number": "P", "qty": 1, "mass_each_kg": 1.0}],
        "standard_references": [{"standard": "ISO 100"}],
    }), encoding="utf-8")
    m3_dir = tmp_path / "m3_corpus"
    m3_dir.mkdir()
    for tag, doc_obj, exp_rc, exp_ref_st in (
        ("str_false", {"code": "ISO 100", "verified": "false", "status": "active"}, 1, "unverified_corpus_entry"),
        ("str_no", {"code": "ISO 100", "verified": "no", "status": "active"}, 1, "unverified_corpus_entry"),
        ("str_zero", {"code": "ISO 100", "verified": "0", "status": "active"}, 1, "unverified_corpus_entry"),
        ("str_draft", {"code": "ISO 100", "verified": "draft", "status": "active"}, 1, "unverified_corpus_entry"),
        ("str_prelim", {"code": "ISO 100", "verified": "preliminary", "status": "active"}, 1, "unverified_corpus_entry"),
        ("str_revoked", {"code": "ISO 100", "verified": "revoked", "status": "active"}, 1, "unverified_corpus_entry"),
        ("int_zero", {"code": "ISO 100", "verified": 0, "status": "active"}, 1, "unverified_corpus_entry"),
        ("float_zero", {"code": "ISO 100", "verified": 0.0, "status": "active"}, 1, "unverified_corpus_entry"),
        ("complete_zero", {"code": "ISO 100", "complete": 0, "status": "active"}, 1, "unverified_corpus_entry"),
        ("int_two", {"code": "ISO 100", "verified": 2, "status": "active"}, 1, "unverified_corpus_entry"),
        ("str_maybe", {"code": "ISO 100", "verified": "maybe", "status": "active"}, 1, "unverified_corpus_entry"),
        ("empty_list", {"code": "ISO 100", "verified": [], "status": "active"}, 1, "unverified_corpus_entry"),
        ("int_one", {"code": "ISO 100", "verified": 1, "status": "active"}, 0, "reference_verified"),
        ("bool_true", {"code": "ISO 100", "verified": True, "status": "active"}, 0, "reference_verified"),
        ("none_fallback", {"code": "ISO 100", "verified": None, "status": "active"}, 0, "reference_verified"),
    ):
        (m3_dir / "s.json").write_text(json.dumps(doc_obj), encoding="utf-8")
        rc_m3, r_m3 = _run_json("ssot_bom_check.py", ["--input", str(p_m3_std), "--standards-dir", str(m3_dir)])
        assert rc_m3 == exp_rc, (tag, rc_m3, r_m3)
        assert r_m3["standards_corpus_checks"]["references"][0]["status"] == exp_ref_st, (tag, r_m3)

    # Custom .standards-map.json numeric 0 also blocks status: "active"
    m3_custom = tmp_path / "m3_custom"
    m3_custom.mkdir()
    (m3_custom / ".standards-map.json").write_text(json.dumps({"verified_keys": ["qa_ok", "status"]}), encoding="utf-8")
    (m3_custom / "s.json").write_text(json.dumps({"code": "ISO 100", "qa_ok": 0, "status": "active"}), encoding="utf-8")
    rc_mc, r_mc = _run_json("ssot_bom_check.py", ["--input", str(p_m3_std), "--standards-dir", str(m3_custom)])
    assert rc_mc == 1 and r_mc["standards_corpus_checks"]["references"][0]["status"] == "unverified_corpus_entry"

    # --- M4: exact worker-monotonic pair duration enforces --pair-timeout-s even for sub-50ms pairs! ---
    backend = _require_occt_or_skip()
    if backend is None:
        return
    step_b = EX_DIR / "rev_b_fixed.step"
    raw_plan = json.loads((EX_DIR / "assembly_plan.json").read_text(encoding="utf-8"))
    pair_plan = {
        "vol_tol_mm3": raw_plan["vol_tol_mm3"],
        "allowed_interferences": raw_plan["allowed_interferences"],
        "ground_parts": raw_plan["ground_parts"],
        "allow_static_only": True,
        "assembly_steps": [],
    }
    pp_path = tmp_path / "m4_pairplan.json"
    pp_path.write_text(json.dumps(pair_plan), encoding="utf-8")

    # Tight 0.001s pair limit on rev_b_fixed.step MUST return INCONCLUSIVE (exit 1), NEVER PASS!
    proc_m4 = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "cad_dfa_audit.py"),
            "--step", str(step_b), "--plan", str(pp_path),
            "--timeout-s", "30", "--pair-timeout-s", "0.001", "--json",
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc_m4.returncode == 1, (proc_m4.returncode, proc_m4.stderr, proc_m4.stdout[:400])
    rep_m4 = json.loads(proc_m4.stdout)
    assert rep_m4["status"] == "INCONCLUSIVE"
    assert rep_m4["triad_envelope"]["status"] == "INCONCLUSIVE"
    assert rep_m4["timed_out"] is True
    assert rep_m4.get("timed_out_pairs") or rep_m4.get("over_budget_pairs")

    # Adequate budget (--timeout-s 60 --pair-timeout-s 10) on full assembly_plan.json stays PASS (exit 0)!
    proc_m4_ok = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "cad_dfa_audit.py"),
            "--step", str(step_b), "--plan", str(EX_DIR / "assembly_plan.json"),
            "--timeout-s", "60", "--pair-timeout-s", "10", "--json",
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc_m4_ok.returncode == 0, (proc_m4_ok.returncode, proc_m4_ok.stderr, proc_m4_ok.stdout[:400])
    rep_m4_ok = json.loads(proc_m4_ok.stdout)
    assert rep_m4_ok["status"] == "PASS" and rep_m4_ok["triad_envelope"]["status"] == "PASS"

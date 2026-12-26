"""Contract tests for all 6 Draft 2020-12 JSON Schemas and the unified CLI/JSON/stdin contract."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SCHEMAS = ROOT / "schemas"
EX_DIR = ROOT / "examples" / "flanged-housing-dfa"

sys.path.insert(0, str(SCRIPTS))
import cad_dfa_audit as cda  # noqa: E402


ALL_SCRIPTS = (
    ("tolerance_bearing_check.py", "tolerance_bearing"),
    ("ergonomics_check.py", "ergonomics"),
    ("dfm_inspection_check.py", "dfm_inspection"),
    ("cots_envelope_check.py", "cots_envelope"),
    ("ssot_bom_check.py", "ssot_bom"),
    ("cad_dfa_audit.py", "cad_dfa_audit"),
    ("triad_contract.py", "triad_contract"),
    ("run_skill_evals.py", "skill_evals"),
)


def _run(script: str, args: list[str], stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=ROOT,
        input=stdin_text,
        capture_output=True,
        text=True,
    )


def test_all_six_json_schemas_valid_draft_2020_12_and_validate_fixtures():
    expected_schemas = {
        "assembly_plan.schema.json",
        "tolerance_batch.schema.json",
        "ergonomics.schema.json",
        "cots_envelope.schema.json",
        "ssot_package.schema.json",
        "dfm_inspection.schema.json",
        "triad_requirement.schema.json",
        "working_clearance_cad.schema.json",
    }
    found = {p.name for p in SCHEMAS.glob("*.schema.json")}
    assert found == expected_schemas

    for sname in sorted(expected_schemas):
        schema = json.loads((SCHEMAS / sname).read_text(encoding="utf-8"))
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        Draft202012Validator.check_schema(schema)

    # Positive validation against all example fixtures + a representative DFM batch fixture
    positive_pairs = [
        ("assembly_plan.schema.json", json.loads((EX_DIR / "assembly_plan.json").read_text(encoding="utf-8"))),
        ("tolerance_batch.schema.json", json.loads((EX_DIR / "rev_a_tolerance.json").read_text(encoding="utf-8"))),
        ("tolerance_batch.schema.json", json.loads((EX_DIR / "rev_b_tolerance.json").read_text(encoding="utf-8"))),
        ("ergonomics.schema.json", json.loads((EX_DIR / "rev_a_ergonomics.json").read_text(encoding="utf-8"))),
        ("ergonomics.schema.json", json.loads((EX_DIR / "rev_b_ergonomics.json").read_text(encoding="utf-8"))),
        ("dfm_inspection.schema.json", json.loads((EX_DIR / "rev_a_dfm.json").read_text(encoding="utf-8"))),
        ("dfm_inspection.schema.json", json.loads((EX_DIR / "rev_b_dfm.json").read_text(encoding="utf-8"))),
        ("cots_envelope.schema.json", json.loads((EX_DIR / "rev_a_cots.json").read_text(encoding="utf-8"))),
        ("cots_envelope.schema.json", json.loads((EX_DIR / "rev_b_cots.json").read_text(encoding="utf-8"))),
        ("ssot_package.schema.json", json.loads((EX_DIR / "rev_a_ssot.json").read_text(encoding="utf-8"))),
        ("ssot_package.schema.json", json.loads((EX_DIR / "rev_b_ssot.json").read_text(encoding="utf-8"))),
        (
            "dfm_inspection.schema.json",
            {
                "checks": [
                    {"id": "bore", "type": "metrology_guardband", "lsl": 9.98, "usl": 10.02, "u_expanded": 0.005},
                    {"id": "pkt", "type": "pocket_tool", "pocket_depth_mm": 12, "corner_radius_mm": 3, "cutter_dia_mm": 4},
                    {"id": "sh", "type": "sheet_metal", "thickness_mm": 2, "bend_radius_mm": 2, "flange_length_mm": 10},
                ]
            },
        ),
    ]
    for sname, doc in positive_pairs:
        schema = json.loads((SCHEMAS / sname).read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(doc)


def test_negative_unknown_key_rejected_by_both_schema_and_script(tmp_path):
    neg_cases = [
        ("tolerance_batch.schema.json", "tolerance_bearing_check.py", {"checks": [{"type": "bearing_wall", "t_min_mm": 2}], "bogus": 1}),
        ("ergonomics.schema.json", "ergonomics_check.py", {"handling": [{"mass_kg": 1}], "bogus": 1}),
        ("dfm_inspection.schema.json", "dfm_inspection_check.py", {"checks": [{"type": "pocket_tool", "pocket_depth_mm": 10, "corner_radius_mm": 3, "cutter_dia_mm": 4}], "bogus": 1}),
        ("cots_envelope.schema.json", "cots_envelope_check.py", {"items": [{"id": "X"}], "bogus": 1}),
        ("ssot_package.schema.json", "ssot_bom_check.py", {"cad_parts": [{"part_number": "P1", "qty": 1}], "bom_items": [{"part_number": "P1", "qty": 1}], "bogus": 1}),
        ("assembly_plan.schema.json", "cad_dfa_audit.py", {"allow_static_only": True, "bogus": 1}),
    ]
    for sname, script, bad_doc in neg_cases:
        schema = json.loads((SCHEMAS / sname).read_text(encoding="utf-8"))
        with pytest.raises(ValidationError):
            Draft202012Validator(schema).validate(bad_doc)

        p = tmp_path / f"bad_{sname}"
        p.write_text(json.dumps(bad_doc), encoding="utf-8")
        if script == "cad_dfa_audit.py":
            args = ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", str(p), "--json"]
        else:
            args = ["--input", str(p), "--json"]
        proc = _run(script, args)
        assert proc.returncode == 64, (script, proc.returncode, proc.stdout, proc.stderr)
        assert not proc.stderr.strip(), (script, proc.stderr)
        payload = json.loads(proc.stdout)
        assert payload["schema_version"] == "1.0"
        assert payload["status"] == "USAGE_ERROR"
        assert payload["error_code"] == "SCHEMA_ERROR"


@pytest.mark.parametrize("script,expected_check", ALL_SCRIPTS)
def test_unified_cli_usage_error_and_json_envelope(script, expected_check, tmp_path):
    # 1. Unknown CLI flag with --json -> exit 64, clean JSON on stdout, empty stderr
    p_arg = _run(script, ["--definitely-unknown-flag", "--json"])
    assert p_arg.returncode == 64, (script, p_arg.returncode, p_arg.stdout, p_arg.stderr)
    assert not p_arg.stderr.strip(), (script, p_arg.stderr)
    d_arg = json.loads(p_arg.stdout)
    assert d_arg["schema_version"] == "1.0"
    assert d_arg["check"] == expected_check
    assert d_arg["status"] == "USAGE_ERROR"
    assert d_arg["error_code"] == "INVALID_ARGS"

    # 2. Missing file -> exit 64, MISSING_FILE
    missing = str(tmp_path / "does_not_exist.json")
    if script == "cad_dfa_audit.py":
        args_miss = ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", missing, "--json"]
    elif script == "run_skill_evals.py":
        args_miss = ["--cases", missing, "--json"]
    else:
        args_miss = ["--input", missing, "--json"]
    p_miss = _run(script, args_miss)
    assert p_miss.returncode == 64, (script, p_miss.returncode, p_miss.stdout)
    d_miss = json.loads(p_miss.stdout)
    assert d_miss["schema_version"] == "1.0"
    assert d_miss["check"] == expected_check
    assert d_miss["error_code"] == "MISSING_FILE"

    # 3. Malformed JSON -> exit 64, INVALID_JSON
    bad_json = tmp_path / "broken.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    if script == "cad_dfa_audit.py":
        args_bad = ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", str(bad_json), "--json"]
    elif script == "run_skill_evals.py":
        args_bad = ["--cases", str(bad_json), "--json"]
    else:
        args_bad = ["--input", str(bad_json), "--json"]
    p_bad = _run(script, args_bad)
    assert p_bad.returncode == 64, (script, p_bad.returncode, p_bad.stdout)
    d_bad = json.loads(p_bad.stdout)
    assert d_bad["schema_version"] == "1.0"
    assert d_bad["check"] == expected_check
    assert d_bad["error_code"] == "INVALID_JSON"


def test_stdin_input_and_plan_parity():
    # All 5 tabular scripts accept --input -
    stdin_fixtures = [
        ("tolerance_bearing_check.py", ["--input", "-", "--json"], (EX_DIR / "rev_b_tolerance.json").read_text(encoding="utf-8")),
        ("ergonomics_check.py", ["--input", "-", "--json"], (EX_DIR / "rev_b_ergonomics.json").read_text(encoding="utf-8")),
        (
            "cots_envelope_check.py",
            ["--input", "-", "--base-dir", str(EX_DIR), "--require-evidence-files", "--json"],
            (EX_DIR / "rev_b_cots.json").read_text(encoding="utf-8"),
        ),
        (
            "ssot_bom_check.py",
            ["--input", "-", "--base-dir", str(EX_DIR), "--baseline", str(EX_DIR / "rev_a_ssot.json"), "--json"],
            (EX_DIR / "rev_b_ssot.json").read_text(encoding="utf-8"),
        ),
        (
            "dfm_inspection_check.py",
            ["--input", "-", "--json"],
            json.dumps({"checks": [{"type": "metrology_guardband", "lsl": 9.98, "usl": 10.02, "u_expanded": 0.005}]}),
        ),
    ]
    for script, args, text in stdin_fixtures:
        proc = _run(script, args, stdin_text=text)
        assert proc.returncode == 0, (script, proc.returncode, proc.stdout, proc.stderr)
        payload = json.loads(proc.stdout)
        assert payload["schema_version"] == "1.0" and payload["status"] == "PASS"

    # cad_dfa_audit.py accepts --plan -
    plan_txt = (EX_DIR / "assembly_plan.json").read_text(encoding="utf-8")
    proc_cad = _run(
        "cad_dfa_audit.py",
        ["--step", str(EX_DIR / "rev_b_fixed.step"), "--plan", "-", "--json"],
        stdin_text=plan_txt,
    )
    if cda.load_occt_backend("auto") is None:
        assert proc_cad.returncode == 1
        assert json.loads(proc_cad.stdout)["error_code"] == "OCCT_UNAVAILABLE"
    else:
        assert proc_cad.returncode == 0
        payload = json.loads(proc_cad.stdout)
        assert payload["schema_version"] == "1.0" and payload["status"] == "PASS"


def test_print_schema_and_schema_code_enum_oneof_parity():
    import cots_envelope_check as cec
    import dfm_inspection_check as dfm
    import ergonomics_check as erg
    import ssot_bom_check as ssot
    import tolerance_bearing_check as tbc

    schema_scripts = (
        ("tolerance_bearing_check.py", "tolerance_batch.schema.json"),
        ("ergonomics_check.py", "ergonomics.schema.json"),
        ("dfm_inspection_check.py", "dfm_inspection.schema.json"),
        ("cots_envelope_check.py", "cots_envelope.schema.json"),
        ("ssot_bom_check.py", "ssot_package.schema.json"),
        ("cad_dfa_audit.py", "assembly_plan.schema.json"),
    )
    loaded_schemas: dict[str, dict] = {}
    for script, sname in schema_scripts:
        proc = _run(script, ["--print-schema"])
        assert proc.returncode == 0, (script, proc.returncode, proc.stderr)
        printed = json.loads(proc.stdout)
        on_disk = json.loads((SCHEMAS / sname).read_text(encoding="utf-8"))
        assert printed == on_disk, f"--print-schema drift for {script} vs {sname}"
        loaded_schemas[sname] = on_disk

    # 1:1 enum parity: tolerance_batch.schema.json <-> tolerance_bearing_check.py
    t_oneof = {branch["properties"]["type"]["const"]: branch["properties"] for branch in loaded_schemas["tolerance_batch.schema.json"]["properties"]["checks"]["items"]["oneOf"]}
    assert set(t_oneof.keys()) == {"bearing_wall", "blind_tap", "oring_groove", "bolt_torque", "fastener_and_spring_stack", "pin_locating"}
    assert set(t_oneof["oring_groove"]["gland_type"]["enum"]) == set(tbc.ORING_GLAND_TYPES)
    assert set(t_oneof["oring_groove"]["corner_count"]["enum"]) == set(tbc.ORING_CORNER_COUNTS)
    assert set(t_oneof["blind_tap"]["insert_type"]["enum"]) == set(tbc.INSERT_TYPES)
    assert set(t_oneof["blind_tap"]["tap_chamfer_form"]["oneOf"][0]["enum"]) == set(tbc.DIN_2197_CHAMFER_PITCHES) | {k.lower() for k in tbc.DIN_2197_CHAMFER_PITCHES}
    assert set(t_oneof["bolt_torque"]["iso_metric_preset"]["oneOf"][0]["enum"]) == set(tbc.ISO_METRIC_PRESETS)
    assert set(t_oneof["fastener_and_spring_stack"]["catalog_standard"]["oneOf"][0]["enum"]) == set(tbc.CATALOG_STANDARDS)
    assert set(t_oneof["fastener_and_spring_stack"]["iso_metric_size"]["oneOf"][0]["enum"]) == set(tbc.ISO_METRIC_PRESETS)
    assert set(t_oneof["fastener_and_spring_stack"]["spring_kind"]["oneOf"][0]["enum"]) == set(tbc.SPRING_KINDS)
    assert set(t_oneof["fastener_and_spring_stack"]["stack_arrangement"]["oneOf"][0]["enum"]) == set(tbc.STACK_ARRANGEMENTS)
    assert set(t_oneof["fastener_and_spring_stack"]["support_condition"]["oneOf"][0]["enum"]) == set(tbc.LEAF_SUPPORT_CONDITIONS)
    assert set(t_oneof["pin_locating"]["pin_b_kind"]["enum"]) == set(tbc.PIN_B_KINDS)

    # Verify B4 mutual-exclusion rules in tolerance_batch.schema.json (torque XOR preload, proof NAND yield)
    t_validator = Draft202012Validator(loaded_schemas["tolerance_batch.schema.json"])
    with pytest.raises(ValidationError):
        t_validator.validate({"checks": [{"type": "bolt_torque", "nominal_dia_mm": 6, "torque_nm": 5, "target_preload_n": 3000}]})
    with pytest.raises(ValidationError):
        t_validator.validate({"checks": [{"type": "bolt_torque", "nominal_dia_mm": 6, "torque_nm": 5, "proof_strength_mpa": 830, "yield_strength_mpa": 940}]})

    # 1:1 enum parity: ergonomics, dfm_inspection, cots_envelope, ssot_package, assembly_plan
    e_props = loaded_schemas["ergonomics.schema.json"]["properties"]["handling"]["items"]["properties"]
    assert set(e_props["install_orientation"]["enum"]) == set(erg.ORIENTATIONS)
    assert set(e_props["lifting_provision_type"]["oneOf"][0]["enum"]) == set(erg.LIFTING_TYPES)

    d_oneof = {b["properties"]["type"]["const"]: b["properties"] for b in loaded_schemas["dfm_inspection.schema.json"]["properties"]["checks"]["items"]["oneOf"]}
    assert set(d_oneof.keys()) == {"metrology_guardband", "pocket_tool", "sheet_metal", "stock_allowance"}
    assert set(d_oneof["metrology_guardband"]["rule"]["enum"]) == set(dfm.GUARD_RULES)

    c_props = loaded_schemas["cots_envelope.schema.json"]["properties"]
    assert set(c_props["items"]["items"]["properties"]["source_type"]["oneOf"][0]["enum"]) == (
        set(cec.AUTHORITATIVE_SOURCE_TYPES) | set(cec.NON_AUTHORITATIVE_SOURCE_TYPES)
    )
    assert set(c_props["safety_interlocks"]["items"]["properties"]["function_type"]["enum"]) == set(cec.INTERLOCK_FUNCTIONS)
    # estop must require stop_category in schema (parity with Python validator)
    c_validator = Draft202012Validator(loaded_schemas["cots_envelope.schema.json"])
    with pytest.raises(ValidationError):
        c_validator.validate({
            "items": [{"id": "X", "part_number": "P1"}],
            "safety_interlocks": [{"id": "E1", "function_type": "estop"}],
        })

    s_props = loaded_schemas["ssot_package.schema.json"]["properties"]
    assert set(s_props["document_header"]["properties"].keys()) == set(ssot.DOCUMENT_HEADER_KEYS)
    assert set(s_props["bom_items"]["items"]["properties"]["cad_status"]["enum"]) == set(ssot.CAD_STATUSES)
    assert set(s_props["bom_items"]["items"]["properties"]["definition_type"]["oneOf"][0]["enum"]) == set(ssot.DEFINITION_TYPES)
    assert set(s_props["schematic_designators"]["items"]["properties"]["scope"]["enum"]) == set(ssot.DESIGNATOR_SCOPES)
    assert set(s_props["bom_designators"]["items"]["properties"]["scope"]["enum"]) == set(ssot.DESIGNATOR_SCOPES)

    a_props = loaded_schemas["assembly_plan.schema.json"]["properties"]
    a_tool_kinds = {b["properties"]["kind"]["const"] for b in a_props["tool_checks"]["items"]["oneOf"]}
    assert a_tool_kinds == {"cylinder", "wrench_arc", "stepped_cylinder", "line_segment_cylinder", "full_revolution"}
    assert set(a_props["support_checks"]["items"]["properties"]["bearing_mechanism"]["enum"]) == set(cda.BEARING_MECHANISMS)

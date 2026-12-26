"""Comprehensive unit, CLI, and adversarial regression tests for all five mechdfx scripts."""
from __future__ import annotations

import json
import subprocess
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import cad_dfa_audit as cda  # noqa: E402
import cots_envelope_check as cec  # noqa: E402
import dfm_inspection_check as dfm  # noqa: E402
import ergonomics_check as erg  # noqa: E402
import ssot_bom_check as ssot  # noqa: E402
import tolerance_bearing_check as tbc  # noqa: E402


# ===========================================================================
# 1. tolerance_bearing_check.py (B12, B13, B14, B15, B16, B17, B21, B24)
# ===========================================================================


def test_bearing_wall_exact_rational_and_cross_multiplication():
    # Exact 0.3 - 0.1 - 0.2 == 0 -> FAIL (no float64 ghost land)
    res = tbc.check_bearing_wall(t_min_mm=0.3, chamfer_in_max_mm=0.1, chamfer_out_max_mm=0.2)
    assert res["status"] == "FAIL" and res["effective_bearing_land_mm"] == 0.0

    # B13: exact rational area 1/3 mm^2 * 3 MPa == 1 N -> PASS, while 1 + 10^-51 N -> FAIL!
    r_exact = tbc.check_bearing_wall(
        t_min_mm=1, force_n=1, bearing_mode="projected_rect",
        width_mm=Fraction(1, 3), length_mm=1, allowable_bearing_mpa=3,
    )
    assert r_exact["status"] == "PASS"

    r_tiny_over = tbc.check_bearing_wall(
        t_min_mm=1, force_n=Fraction(10**51 + 1, 10**51), bearing_mode="projected_rect",
        width_mm=1, length_mm=1, allowable_bearing_mpa=1,
    )
    assert r_tiny_over["status"] == "FAIL"


def test_bearing_wall_projected_areas_not_wetted():
    # Pin in bore: projected area = D * L = 200 mm^2 (NOT pi*D*L/2)
    res_pin = tbc.check_bearing_wall(
        t_min_mm=4.0, chamfer_in_max_mm=0.5, chamfer_out_max_mm=0.5,
        force_n=20000, bearing_mode="projected_cylinder", d_proj_mm=10, length_mm=20,
        allowable_bearing_mpa=100,
    )
    assert res_pin["status"] == "PASS"
    assert res_pin["projected_area_mm2"] == pytest.approx(200.0)

    assert tbc.check_bearing_wall(
        t_min_mm=4.0, chamfer_in_max_mm=0.5, chamfer_out_max_mm=0.5,
        force_n=20001, bearing_mode="projected_cylinder", d_proj_mm=10, length_mm=20,
        allowable_bearing_mpa=100,
    )["status"] == "FAIL"

    # B24: projected_sphere emits explicit non-conforming Hertzian caveat note
    res_sph = tbc.check_bearing_wall(
        t_min_mm=3.0, force_n=5000, bearing_mode="projected_sphere",
        d_seat_outer_mm=10, d_seat_inner_mm=6, allowable_bearing_mpa=100,
    )
    assert res_sph["status"] == "PASS"
    assert any("Hertzian" in n for n in res_sph["notes"])


def test_bearing_wall_rejects_bad_and_conflicting_inputs():
    for kwargs in (
        {"t_min_mm": True},
        {"t_min_mm": float("nan")},
        {"t_min_mm": 2.0, "nominal_wall_mm": 3.0},
        {"d_inner_mm": 10, "d_outer_mm": 14, "wall_tol_minus_mm": 0.2},
        {"t_min_mm": 2.0, "allowable_bearing_mpa": 100},
    ):
        with pytest.raises(ValueError):
            tbc.check_bearing_wall(**kwargs)


def test_blind_tap_rejects_invalid_angle_zero_runout_and_string_booleans():
    # B14: included angle >= 180 deg MUST raise ValueError (never produce negative cone!)
    with pytest.raises(ValueError):
        tbc.check_blind_tap(
            part_thickness_min_mm=12, drill_depth_max_mm=10, nominal_dia_mm=6,
            tap_drill_dia_mm=5, point_angle_deg=270,
        )
    # B15 / B08: 10 mm engagement in 10 mm cylindrical drill depth MUST FAIL;
    # runout=50 in 8 mm hole MUST FAIL; runout <= 0 raises ValueError; omitted engagement -> INCONCLUSIVE!
    r_no_runout = tbc.check_blind_tap(
        part_thickness_min_mm=25, drill_depth_max_mm=10, nominal_dia_mm=6,
        tap_drill_dia_mm=5, pitch_mm=1, thread_engagement_min_mm=10,
    )
    assert r_no_runout["status"] == "FAIL"
    assert tbc.check_blind_tap(
        part_thickness_min_mm=20, drill_depth_max_mm=8, nominal_dia_mm=6, thread_runout_mm=50, wall_only=True
    )["status"] == "FAIL"
    for bad_r in (0, -1):
        with pytest.raises(ValueError):
            tbc.check_blind_tap(
                part_thickness_min_mm=20, drill_depth_max_mm=8, nominal_dia_mm=6, thread_runout_mm=bad_r
            )
    assert tbc.check_blind_tap(
        part_thickness_min_mm=25, drill_depth_max_mm=12, nominal_dia_mm=6, tap_drill_dia_mm=5
    )["status"] == "INCONCLUSIVE"

    # B16: string "false" MUST raise ValueError (never truthy-bypass venting gate!)
    with pytest.raises(ValueError):
        tbc.check_blind_tap(
            part_thickness_min_mm=25, drill_depth_max_mm=12, nominal_dia_mm=6,
            tap_drill_dia_mm=5, sealed_or_vacuum=True, vented="false",  # type: ignore[arg-type]
        )

    # Valid vented blind tap with 3*pitch runout passes
    r_ok = tbc.check_blind_tap(
        part_thickness_min_mm=25, drill_depth_max_mm=12, nominal_dia_mm=6,
        tap_drill_dia_mm=5, pitch_mm=1, thread_engagement_min_mm=9,
        min_engagement_factor=Decimal("1.5"), sealed_or_vacuum=True, vented=True,
    )
    assert r_ok["status"] == "PASS"


def test_oring_groove_worst_case_squeeze_fill_and_corner_radius():
    r_ok = tbc.check_oring_groove(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("4.70"), groove_width_max_mm=Decimal("4.95"),
        groove_corner_radius_max_mm=Decimal("0.4"),
    )
    assert r_ok["status"] == "PASS"

    # Bottom-only 2-corner gland permits r > depth/2 as long as r <= depth_min and 2*r <= width_min
    r_2c = tbc.check_oring_groove(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("5.20"), groove_width_max_mm=Decimal("5.40"),
        groove_corner_radius_max_mm=Decimal("1.4"), corner_count=2,
    )
    assert r_2c["status"] == "PASS"

    # Extrusion gap drops squeeze below 15% -> FAIL
    assert tbc.check_oring_groove(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("4.70"), groove_width_max_mm=Decimal("4.95"),
        extrusion_gap_max_mm=Decimal("0.25"),
    )["status"] == "FAIL"


def test_bolt_torque_full_joint_fail_closed_and_exact_tool_bounds():
    # B17: missing min_required_preload_n / proof limits -> INCONCLUSIVE unless tool_range_only=True
    r_inc = tbc.check_bolt_torque(nominal_dia_mm=6, torque_nm=10, tool_min_nm=5, tool_max_nm=50)
    assert r_inc["status"] == "INCONCLUSIVE"
    assert "min_required_preload" in r_inc["unverified_checks"]

    r_tr = tbc.check_bolt_torque(
        nominal_dia_mm=6, torque_nm=10, tool_min_nm=5, tool_max_nm=50, tool_range_only=True
    )
    assert r_tr["status"] == "PASS" and r_tr["verification_scope"] == "tool_range_only"

    # Full joint PASS at exact 20% floor
    r_full = tbc.check_bolt_torque(
        nominal_dia_mm=6, torque_nm=10, nut_factor_k=Decimal("0.20"),
        k_min=Decimal("0.16"), k_max=Decimal("0.24"),
        tool_min_nm=5, tool_max_nm=50, stress_area_mm2=Decimal("20.1"),
        proof_strength_mpa=600, min_required_preload_n=6000,
    )
    assert r_full["status"] == "PASS"

    # Just below 20% -> FAIL
    assert tbc.check_bolt_torque(
        nominal_dia_mm=6, torque_nm=Decimal("9.9999999999999999"), tool_min_nm=5, tool_max_nm=50, tool_range_only=True
    )["status"] == "FAIL"


def test_tolerance_cli_strict_json_precision_and_exclusivity(tmp_path):
    # B21: --json BEFORE subcommand emits valid JSON
    p_pre = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"),
            "--json", "bearing-wall", "--t-min", "2",
        ],
        capture_output=True, text=True,
    )
    assert p_pre.returncode == 0
    assert json.loads(p_pre.stdout)["status"] == "PASS"

    # B21 / r01 B4: invalid decimal emits clean JSON USAGE_ERROR (exit 64, no traceback)
    p_bad = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"),
            "bearing-wall", "--t-min", "not-a-number", "--json",
        ],
        capture_output=True, text=True,
    )
    assert p_bad.returncode == 64
    assert json.loads(p_bad.stdout)["status"] == "USAGE_ERROR"
    assert json.loads(p_bad.stdout)["error_code"] in {"INVALID_ARGS", "SCHEMA_ERROR"}

    # B21 / r01 B4: combining --input and subcommand MUST emit USAGE_ERROR (exit 64)
    batch = tmp_path / "b.json"
    batch.write_text('{"checks":[{"type":"bearing_wall","t_min_mm":2}]}', encoding="utf-8")
    p_both = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"),
            "--input", str(batch), "bolt-torque", "--dia", "6", "--torque", "4",
            "--tool-min", "5", "--tool-max", "50", "--json",
        ],
        capture_output=True, text=True,
    )
    assert p_both.returncode == 64

    # B12: JSON CLI preserves 17-digit Decimal precision (9.9999999999999999 < 10 -> FAIL!)
    b_prec = tmp_path / "prec.json"
    b_prec.write_text(
        '{"checks":[{"type":"bolt_torque","nominal_dia_mm":6,"torque_nm":9.9999999999999999,'
        '"tool_min_nm":5,"tool_max_nm":50,"tool_range_only":true}]}',
        encoding="utf-8",
    )
    p_prec = subprocess.run(
        [sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"), "--input", str(b_prec), "--json"],
        capture_output=True, text=True,
    )
    assert p_prec.returncode == 2 and json.loads(p_prec.stdout)["status"] == "FAIL"


# ===========================================================================
# 2. ergonomics_check.py (B12, B16, B18)
# ===========================================================================


def test_ergonomics_mass_horizontal_multi_item_and_strict_booleans(tmp_path):
    # B18: horizontal 3-item stack (1.0 kg) without guide MUST FAIL
    r_h = erg.check_part_handling(
        part_id="stack", mass_kg=1, install_orientation="horizontal",
        simultaneous_items=3, has_guide_feature=False,
    )
    assert r_h["status"] == "FAIL" and r_h["third_hand_hazard"]

    # B16: string "false" for has_lifting_provision MUST raise ValueError
    with pytest.raises(ValueError):
        erg.check_part_handling(part_id="heavy", mass_kg=30, has_lifting_provision="false")  # type: ignore[arg-type]

    # B12: CLI JSON precision 10.0000000000000001 kg > 10 kg delicate limit -> FAIL
    f = tmp_path / "erg_prec.json"
    f.write_text(
        '{"handling":[{"part_id":"optic","mass_kg":10.0000000000000001,"precision_positioning":true}]}',
        encoding="utf-8",
    )
    p = subprocess.run(
        [sys.executable, str(SCRIPTS / "ergonomics_check.py"), "--input", str(f), "--json"],
        capture_output=True, text=True,
    )
    assert p.returncode == 2 and json.loads(p.stdout)["status"] == "FAIL"


def test_ergonomics_cog_per_state_polygon_and_tipping():
    poly = [[200, 200], [0, 0], [200, 0], [0, 200]]
    # CoG on edge -> FAIL
    assert erg.check_cog_stability(
        support_polygon_mm=poly,
        states=[{"name": "edge", "components": [{"name": "m", "mass_kg": 10, "cog_mm": [0, 100, 50]}]}],
    )["status"] == "FAIL"

    # Per-state outrigger polygon keeps overhanging state stable (PASS)
    r_out = erg.check_cog_stability(
        support_polygon_mm=poly,
        states=[{
            "name": "door_open_with_outriggers",
            "support_polygon_mm": [[0, 0], [350, 0], [350, 200], [0, 200]],
            "components": [{"name": "m", "mass_kg": 10, "cog_mm": [230, 100, 50]}],
        }],
    )
    assert r_out["status"] == "PASS"


def test_ergonomics_disassembly_requires_verified_jack_capacity():
    # B18: 10000 N breakaway with has_jack_screws=True but NO count/capacity -> INCONCLUSIVE (exit 1)
    r_inc = erg.check_disassembly_force(
        joint_id="j1", estimated_breakaway_force_n=10000, has_jack_screws=True
    )
    assert r_inc["status"] == "INCONCLUSIVE"

    # B16: string "false" rejected
    with pytest.raises(ValueError):
        erg.check_disassembly_force(
            joint_id="j1", estimated_breakaway_force_n=500, has_jack_screws="false"  # type: ignore[arg-type]
        )

    assert erg.check_disassembly_force(
        joint_id="j1", estimated_breakaway_force_n=500,
        has_jack_screws=True, jack_screw_count=2, jack_screw_capacity_n_each=375,
    )["status"] == "PASS"


# ===========================================================================
# 3. cots_envelope_check.py (B12, B16, B19)
# ===========================================================================


def test_cots_rejects_negative_derating_malformed_keys_and_cross_bound():
    # B19 / B10: negative or affine-temperature derating (Celsius, Fahrenheit) MUST raise ValueError!
    for unit_key, op_v, r_v in (("T_max_C", -15, -20), ("ambient_max_Celsius", 10, 40), ("ambient_max_Fahrenheit", 50, 100)):
        with pytest.raises(ValueError):
            cec.check_cots_envelope({
                "operating_envelope": {unit_key: op_v},
                "items": [{
                    "id": "S1", "verified": True, "datasheet_source": "DS",
                    "rated": {unit_key: r_v}, "derating_factor": {unit_key: Decimal("0.5")},
                }],
            })

    # B10: trailing newline in channel key MUST raise ValueError!
    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_envelope": {"V_max_V\n": 10},
            "items": [{"id": "N1", "verified": True, "datasheet_source": "DS", "rated": {"V_max_V\n": 24}}],
        })

    # B19: malformed derating key {"V_V": 0.8} MUST raise ValueError (never silently ignored!)
    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_envelope": {"V_max_V": 27},
            "items": [{
                "id": "P1", "verified": True, "datasheet_source": "DS",
                "rated": {"V_max_V": 30}, "derating_factor": {"V_V": Decimal("0.8")},
            }],
        })

    # B19: single-sided op_max=150 K against rated [200, 300] K MUST FAIL!
    r_opp = cec.check_cots_envelope({
        "operating_envelope": {"T_max_K": 150},
        "items": [{
            "id": "S2", "verified": True, "datasheet_source": "DS",
            "rated": {"T_min_K": 200, "T_max_K": 300},
        }],
    })
    assert r_opp["status"] == "FAIL"


def test_cots_cli_exact_decimal_and_unverified_exit_codes(tmp_path):
    # B12: 24.0000000000000001 V > 24 V -> FAIL (exit 2)
    f_prec = tmp_path / "v_prec.json"
    f_prec.write_text(
        '{"operating_envelope":{"V_max_V":24.0000000000000001},'
        '"items":[{"id":"V1","verified":true,"datasheet_source":"DS","rated":{"V_max_V":24}}]}',
        encoding="utf-8",
    )
    p1 = subprocess.run(
        [sys.executable, str(SCRIPTS / "cots_envelope_check.py"), "--input", str(f_prec), "--json"],
        capture_output=True, text=True,
    )
    assert p1.returncode == 2 and json.loads(p1.stdout)["status"] == "FAIL"

    # Unverified -> INCONCLUSIVE (exit 1)
    f_u = tmp_path / "unver.json"
    f_u.write_text(
        '{"operating_envelope":{"T_min_K":273},'
        '"items":[{"id":"X","verified":false,"datasheet_source":"","rated":{"T_min_K":200}}]}',
        encoding="utf-8",
    )
    p2 = subprocess.run(
        [sys.executable, str(SCRIPTS / "cots_envelope_check.py"), "--input", str(f_u), "--json"],
        capture_output=True, text=True,
    )
    assert p2.returncode == 1 and json.loads(p2.stdout)["status"] == "INCONCLUSIVE"


# ===========================================================================
# 4. ssot_bom_check.py (B12, B16, B20)
# ===========================================================================


def test_ssot_symmetric_presence_bidirectional_torques_and_strict_bools(tmp_path):
    base = {
        "cad_parts": [
            {"part_number": "P1", "qty": 2, "mass_each_kg": 1, "material": "SS 304", "length_mm": 40},
            {"part_number": "B1", "qty": 4, "mass_each_kg": Decimal("0.01"), "length_mm": 20},
        ],
        "bom_items": [
            {"part_number": "P1", "balloon": "1", "qty": 2, "mass_each_kg": 1, "material": "ss 304", "length_mm": 40},
            {"part_number": "B1", "balloon": "2", "qty": 4, "mass_each_kg": Decimal("0.01"), "length_mm": 20, "torque_nm": 5},
        ],
        "drawing_callouts": [
            {"balloon": "1", "part_number": "P1", "qty": 2, "length_mm": 40},
            {"balloon": "2", "part_number": "B1", "qty": 4, "length_mm": 20, "torque_nm": 5},
        ],
        "assembly_torques": [{"part_number": "B1", "qty": 4, "torque_nm": 5}],
        "declared_total_mass_kg": Decimal("2.04"),
    }
    assert ssot.check_ssot_consistency(base)["status"] == "PASS"

    # B20: asymmetric material omission (CAD has it, BOM omits it) -> FAIL!
    d_mat = json.loads(json.dumps(base, default=float), parse_float=Decimal)
    del d_mat["bom_items"][0]["material"]
    assert ssot.check_ssot_consistency(d_mat)["status"] == "FAIL"

    # B20 / B09: empty, null, OR omitted assembly_torques on torque-controlled BOM MUST FAIL!
    for bad_at in ([], None, "__DELETE__"):
        d_tq = json.loads(json.dumps(base, default=float), parse_float=Decimal)
        if bad_at == "__DELETE__":
            del d_tq["assembly_torques"]
        else:
            d_tq["assembly_torques"] = bad_at
        assert ssot.check_ssot_consistency(d_tq)["status"] == "FAIL"

    # B20: missing mass on both sides -> INCONCLUSIVE (never silent PASS!)
    d_mass = json.loads(json.dumps(base, default=float), parse_float=Decimal)
    del d_mass["declared_total_mass_kg"]
    del d_mass["cad_parts"][0]["mass_each_kg"]
    del d_mass["bom_items"][0]["mass_each_kg"]
    assert ssot.check_ssot_consistency(d_mass)["status"] == "INCONCLUSIVE"

    # B16: non_cad_consumable="false" raises ValueError
    d_str = json.loads(json.dumps(base, default=float), parse_float=Decimal)
    d_str["bom_items"].append({"part_number": "G1", "balloon": "3", "qty": 1, "non_cad_consumable": "false"})
    with pytest.raises(ValueError):
        ssot.check_ssot_consistency(d_str)

    # B12: CLI JSON exact length 20 vs 20.0000000000000001 -> FAIL
    f_len = tmp_path / "ssot_len.json"
    f_len.write_text(
        '{"cad_parts":[{"part_number":"B1","qty":1,"mass_each_kg":0.01,"length_mm":20}],'
        '"bom_items":[{"part_number":"B1","qty":1,"mass_each_kg":0.01,"length_mm":20.0000000000000001}]}',
        encoding="utf-8",
    )
    p = subprocess.run(
        [sys.executable, str(SCRIPTS / "ssot_bom_check.py"), "--input", str(f_len), "--json"],
        capture_output=True, text=True,
    )
    assert p.returncode == 2 and json.loads(p.stdout)["status"] == "FAIL"


# ===========================================================================
# 5. cad_dfa_audit.py (B01, B02, B03, B04, B06, B08, B09, B10, B11)
# ===========================================================================


def test_cad_plan_validation_strict_keys_and_large_vectors():
    # B10: unknown key typo 'distance_mmm' MUST raise ValueError!
    with pytest.raises(ValueError):
        cda.validate_assembly_plan({"assembly_steps": [{"part": "a", "distance_mmm": 50}]})
    with pytest.raises(ValueError):
        cda.validate_assembly_plan({"min_substep_mm": 0})
    with pytest.raises(ValueError):
        cda.validate_assembly_plan({"unknown_top_key": 1})
    # B10: huge finite vector (1e200, 0, 0) normalizes cleanly via math.hypot without overflow
    u = cda._unit_vec3((1e200, 0.0, 0.0), "v")
    assert u == (1.0, 0.0, 0.0)


def test_cad_occt_kernel_error_fails_closed_not_pass():
    # B08: OCCT failure MUST raise OCCTKernelError -> never converted to 0.0 overlap / PASS
    class FailingBackend:
        name = "mock_fail"

        def bbox(self, shape):
            return (0.0, 0.0, 0.0, 10.0, 10.0, 10.0)

        def common_volume(self, a, b):
            raise cda.OCCTKernelError("simulated OCCT boolean failure")

    with pytest.raises(cda.OCCTKernelError):
        cda.audit_assembly({"a": object(), "b": object()}, {"allow_static_only": True}, FailingBackend())


def _require_occt():
    be = cda.load_occt_backend("auto")
    if be is None:
        pytest.skip("No OCCT kernel installed in this Python interpreter")
    return be


def test_cad_b01_b02_true_anti_tunneling_and_unresolved_inconclusive():
    be = _require_occt()
    # B02: coarse stations s = 10, 20, 30, 40, 50 put 2 mm slider (z=5..7) at
    # z=15..17, 25..27, 35..37, 45..47, 55..57 — ZERO overlap with lip at z=32..32.8!
    base = be.make_box(40, 40, 5, (0, 0, 0))
    post = be.make_box(5, 40, 40, (0, 0, 5))
    thin_lip = be.make_box(25, 40, 0.8, (0, 0, 32.0))
    frame = be.fuse(be.fuse(base, post), thin_lip)
    slider = be.make_box(10, 10, 2.0, (12, 15, 5.0))

    # Explicitly prove every coarse station is collision-free!
    for s_coarse in (0.0, 10.0, 20.0, 30.0, 40.0, 50.0):
        assert be.common_volume(be.translate(slider, 0, 0, s_coarse), frame) <= 1e-6

    # Adaptive Lipschitz bisection MUST still catch the collision between s=20 and s=30!
    res = cda.audit_assembly(
        {"frame": frame, "slider": slider},
        {
            "assembly_steps": [
                {"part": "frame", "distance_mm": 0.0},
                {"part": "slider", "approach_vector": [0, 0, 1], "distance_mm": 50.0, "step_mm": 10.0},
            ]
        },
        be,
    )
    assert res["trajectory_sweep"][1]["status"] == "FAIL"

    # B01: 0.00008 mm micro-plate at z=0.00015 AND connected floor+post+lip at z=0.10/0.34 -> FAIL!
    p_micro = be.make_box(10, 10, 0.00008, (0, 0, 0))
    o_micro = be.make_box(10, 10, 0.00008, (0, 0, 0.00015))
    r_micro = cda.audit_assembly(
        {"o_micro": o_micro, "p_micro": p_micro},
        {
            "min_substep_mm": 0.25,
            "assembly_steps": [
                {"part": "o_micro", "distance_mm": 0.0},
                {"part": "p_micro", "approach_vector": [0, 0, 1], "distance_mm": 1.0, "step_mm": 0.5},
            ],
        },
        be,
    )
    assert r_micro["trajectory_sweep"][1]["status"] == "FAIL"

    for z_obs in (0.10, 0.34):
        plate = be.make_box(10, 10, 0.04, (5, 5, 0))
        conn = be.fuse(
            be.fuse(be.make_box(20, 20, 5, (0, 0, -5)), be.make_box(2, 20, 6, (0, 0, -5))),
            be.make_box(15, 20, 0.04, (0, 0, z_obs)),
        )
        r_conn = cda.audit_assembly(
            {"conn": conn, "plate": plate},
            {
                "min_substep_mm": 0.25,
                "assembly_steps": [
                    {"part": "conn", "distance_mm": 0.0},
                    {"part": "plate", "approach_vector": [0, 0, 1], "distance_mm": 1.0, "step_mm": 0.5},
                ],
            },
            be,
        )
        assert r_conn["trajectory_sweep"][1]["status"] == "FAIL"

    # B01 curved non-planar face unresolved at min_substep=0.25 -> fail-closed INCONCLUSIVE!
    tilt = be.make_cylinder((0, 0, 0), (1, 0, 0), 0.02, 10.0)
    o_c = be.make_box(4, 4, 0.04, (3, -2, 0.10))
    r_curved = cda.audit_assembly(
        {"o_c": o_c, "tilt": tilt},
        {
            "min_substep_mm": 0.25,
            "assembly_steps": [
                {"part": "o_c", "distance_mm": 0.0},
                {"part": "tilt", "approach_vector": [0, 0, 1], "distance_mm": 1.0, "step_mm": 0.5},
            ],
        },
        be,
    )
    assert r_curved["trajectory_sweep"][1]["status"] == "INCONCLUSIVE"

    # B02: ground_part omitted from assembly_steps MUST remain an installed sweep obstacle!
    g0 = be.make_box(10, 10, 1, (0, 0, 0))
    a0 = be.make_box(10, 10, 1, (0, 0, 1))
    o0 = be.make_box(10, 10, 1, (0, 0, 4))
    r_g = cda.audit_assembly(
        {"g": g0, "a": a0, "o": o0},
        {
            "ground_parts": ["g", "o"],
            "assembly_steps": [
                {"part": "g", "distance_mm": 0.0},
                {"part": "a", "approach_vector": [0, 0, 1], "distance_mm": 6.0, "step_mm": 2.0},
            ],
        },
        be,
    )
    assert r_g["trajectory_sweep"][1]["status"] == "FAIL"


def test_cad_b03_b04_grounded_support_graph_cycles_and_thin_plates():
    be = _require_occt()
    # B03: self-support and mutual floating cycle A <-> B MUST FAIL!
    g = be.make_box(40, 40, 5, (0, 0, 0))
    a = be.make_box(10, 10, 10, (10, 10, 20))
    b = be.make_box(10, 10, 10, (10, 10, 30))
    r_cyc = cda.audit_assembly(
        {"ground": g, "a": a, "b": b},
        {
            "ground_parts": ["ground"],
            "support_checks": [
                {"part": "a", "supported_by": ["b"], "drop_axis": [0, 0, -1]},
                {"part": "b", "supported_by": ["a"], "drop_axis": [0, 0, -1]},
            ],
        },
        be,
    )
    assert r_cyc["status"] == "FAIL"
    assert set(r_cyc["support_graph"]["ungrounded_parts"]) == {"a", "b"}

    # Exclusive self-support must emit strict JSON (min_distance_mm=None, never inf!)
    r_self = cda.audit_assembly(
        {"ground": g, "a": a},
        {"ground_parts": ["ground"], "support_checks": [{"part": "a", "supported_by": ["a"], "drop_axis": [0, 0, -1]}]},
        be,
    )
    json.dumps(r_self, allow_nan=False)
    assert r_self["status"] == "FAIL" and r_self["support_checks"][0]["min_distance_mm"] is None

    # B04: 0.05 mm plate on 0.05 mm base PASSES; part 1.0 mm above floor with side wall 0.01 mm away FAILS!
    t1 = be.make_box(10, 10, 0.05, (0, 0, 0))
    t2 = be.make_box(10, 10, 0.05, (0, 0, 0.05))
    assert cda.audit_assembly(
        {"t1": t1, "t2": t2},
        {"ground_parts": ["t1"], "support_checks": [{"part": "t2", "supported_by": ["t1"], "drop_axis": [0, 0, -1]}]},
        be,
    )["status"] == "PASS"

    frame = be.fuse(be.make_box(40, 40, 5, (0, 0, 0)), be.make_box(5, 40, 20, (0, 0, 5)))
    floater = be.make_box(10, 10, 10, (5.01, 10, 6.0))
    assert cda.audit_assembly(
        {"frame": frame, "floater": floater},
        {"ground_parts": ["frame"], "support_checks": [{"part": "floater", "supported_by": ["frame"], "drop_axis": [0, 0, -1]}]},
        be,
    )["status"] == "FAIL"


def test_cad_b06_b10_b11_step_invariant_gap_empty_plan_and_finite_wrench():
    be = _require_occt()
    # B10: empty plan MUST fail closed (INCONCLUSIVE), never PASS!
    b1 = be.make_box(10, 10, 10, (0, 0, 0))
    assert cda.audit_assembly({"b1": b1}, {}, be)["status"] == "INCONCLUSIVE"

    # B06: step-invariant 0.1 mm axial gap fails identically for step=1.0 and step=2.0
    a1 = be.make_box(20, 20, 1.0, (0, 0, 0))
    a2 = be.make_box(20, 20, 1.0, (0, 0, 1.1))
    b_far = be.make_box(20, 20, 1.0, (25, 0, 0))
    for st in (1.0, 2.0):
        r = cda.audit_assembly(
            {"a1": a1, "a2": a2, "b_far": b_far},
            {
                "clearance_profiles": [{
                    "id": "ax", "group_a": ["a1"], "group_b": ["a2", "b_far"],
                    "axis": "z", "z_min_mm": 0.0, "z_max_mm": 3.0, "step_mm": st, "min_required_gap_mm": 1.0,
                }]
            },
            be,
        )
        assert r["clearance_profiles"][0]["status"] == "FAIL"
        assert abs(r["clearance_profiles"][0]["min_gap_mm"] - 0.1) < 1e-4

    # B04: globally unique label allocation never overwrites real '__2' labels
    alloc = cda._allocate_unique_labels([("bolt", 1), ("bolt", 2), ("bolt__2", 3)])
    assert len(alloc) == 3 and set(alloc.values()) == {1, 2, 3}

    # B11 / B05: finite-width wrench catches end-cap flank AND intermediate outer corner on 0..60, 30..60, 0..360!
    obs = be.make_box(10, 4, 10, (20, -5, -5))
    rw = cda.audit_assembly(
        {"obs": obs},
        {
            "tool_checks": [{
                "id": "w_hw", "kind": "wrench_arc", "pivot_mm": [0, 0, 0], "axis": [0, 0, 1],
                "ref_dir": [1, 0, 0], "inner_radius_mm": 6, "outer_radius_mm": 40,
                "thickness_mm": 6, "handle_width_mm": 12, "start_angle_deg": 0, "arc_deg": 60,
            }]
        },
        be,
    )
    assert rw["tool_checks"][0]["status"] == "FAIL"

    obs_corner = be.make_box(0.1, 0.1, 1.0, (31.604414, 24.922947, -0.5))
    for st_deg, sw_deg in ((0, 60), (30, 30), (0, 360)):
        rwc = cda.audit_assembly(
            {"obs_corner": obs_corner},
            {
                "tool_checks": [{
                    "id": "w_c", "kind": "wrench_arc", "pivot_mm": [0, 0, 0], "axis": [0, 0, 1],
                    "ref_dir": [1, 0, 0], "inner_radius_mm": 6, "outer_radius_mm": 40,
                    "thickness_mm": 6, "handle_width_mm": 12, "start_angle_deg": st_deg, "arc_deg": sw_deg,
                }]
            },
            be,
        )
        assert rwc["tool_checks"][0]["status"] == "FAIL", (st_deg, sw_deg)


def test_cad_b09_nested_step_world_placement_preserved(tmp_path):
    be = _require_occt()
    step_p = tmp_path / "nested.step"
    if be.name == "freecad":
        FC, Part, Import = be.FreeCAD, be.Part, be.Import
        doc = FC.newDocument("nested_reg")
        try:
            grp = doc.addObject("App::Part", "sub_asm")
            grp.Placement = FC.Placement(FC.Vector(30, 0, 0), FC.Rotation())
            b1 = doc.addObject("Part::Feature", "box_moved")
            b1.Label = "box_moved"
            b1.Shape = Part.makeBox(10, 10, 10)
            grp.addObject(b1)
            b2 = doc.addObject("Part::Feature", "box_fixed")
            b2.Label = "box_fixed"
            b2.Shape = Part.makeBox(10, 10, 10, FC.Vector(30, 0, 0))
            doc.recompute()
            Import.export([grp, b2], str(step_p))
        finally:
            FC.closeDocument(doc.Name)
    else:
        import build123d as b3d

        b1 = b3d.Solid.make_box(10, 10, 10)
        b1.label = "box_moved"
        sub = b3d.Compound(label="sub_asm", children=[b1])
        sub.move(b3d.Location((30, 0, 0)))
        b2 = b3d.Solid.make_box(10, 10, 10).move(b3d.Location((30, 0, 0)))
        b2.label = "box_fixed"
        top = b3d.Compound(label="top", children=[sub, b2])
        b3d.export_step(top, str(step_p))

    loaded = be.load_step(step_p)
    res = cda.audit_assembly(loaded, {"allow_static_only": True}, be)
    assert res["static_collisions"]["status"] == "FAIL"


# ===========================================================================
# 6. v0.2.0 standards-verified regressions (r03..r10)
# ===========================================================================


def test_bearing_wall_projected_cylinder_tearout_and_aisc_j311():
    # e/D < 1.2 -> FAIL; 1.2 <= e/D < 1.5 -> WARN; AISC 360-22 J3.11 tear-out capacity check
    r_fail = tbc.check_bearing_wall(
        t_min_mm=10, force_n=5000, bearing_mode="projected_cylinder",
        d_proj_mm=10, length_mm=10, allowable_bearing_mpa=200, edge_dist_mm=11,
    )
    assert r_fail["status"] == "FAIL"

    r_warn = tbc.check_bearing_wall(
        t_min_mm=10, force_n=5000, bearing_mode="projected_cylinder",
        d_proj_mm=10, length_mm=10, allowable_bearing_mpa=200, edge_dist_mm=13,
    )
    assert r_warn["status"] == "WARN"

    # e/D = 2.0 (L_c = 15 mm), t = 10, F_u = 300 -> R_n = min(1.2*15*10*300=54000, 2.4*10*10*300=72000) = 54000 N
    # With Omega = 2.0 -> allowable = 27000 N -> 27000 PASS, 27001 FAIL
    assert tbc.check_bearing_wall(
        t_min_mm=10, force_n=27000, bearing_mode="projected_cylinder",
        d_proj_mm=10, length_mm=10, allowable_bearing_mpa=300,
        edge_dist_mm=20, f_u_mpa=300, tearout_safety_factor=2,
    )["status"] == "PASS"
    assert tbc.check_bearing_wall(
        t_min_mm=10, force_n=27001, bearing_mode="projected_cylinder",
        d_proj_mm=10, length_mm=10, allowable_bearing_mpa=300,
        edge_dist_mm=20, f_u_mpa=300, tearout_safety_factor=2,
    )["status"] == "FAIL"

    # Tear-out params outside projected_cylinder raise ValueError
    with pytest.raises(ValueError):
        tbc.check_bearing_wall(t_min_mm=4, bearing_mode="annular", edge_dist_mm=15)


def test_blind_tap_din2197_chamfer_forms_chip_clearance_and_cli():
    # M6x1, drill=12, engagement=9: Form C (3P) passes, Form B (5.5P) fails, Form C + 1 mm chip clearance fails
    r_c = tbc.check_blind_tap(
        part_thickness_min_mm=25, drill_depth_max_mm=12, nominal_dia_mm=6,
        tap_drill_dia_mm=5, pitch_mm=1, tap_chamfer_form="C", thread_engagement_min_mm=9,
    )
    assert r_c["status"] == "PASS"
    assert r_c["remaining_wall_basis"] == "baseline_heuristic_max_1.5mm_0.5D"

    assert tbc.check_blind_tap(
        part_thickness_min_mm=25, drill_depth_max_mm=12, nominal_dia_mm=6,
        tap_drill_dia_mm=5, pitch_mm=1, tap_chamfer_form="B", thread_engagement_min_mm=9,
    )["status"] == "FAIL"

    assert tbc.check_blind_tap(
        part_thickness_min_mm=25, drill_depth_max_mm=12, nominal_dia_mm=6,
        tap_drill_dia_mm=5, pitch_mm=1, tap_chamfer_form="C", chip_clearance_mm=1,
        thread_engagement_min_mm=9,
    )["status"] == "FAIL"

    # Conflicting tap_chamfer_form + thread_runout_mm raises ValueError
    with pytest.raises(ValueError):
        tbc.check_blind_tap(
            part_thickness_min_mm=25, drill_depth_max_mm=12, nominal_dia_mm=6,
            pitch_mm=1, tap_chamfer_form="C", thread_runout_mm=3, thread_engagement_min_mm=8,
        )

    # CLI flags --tap-chamfer-form, --min-runout-pitches, --chip-clearance work
    p = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"),
            "blind-tap", "--thickness", "25", "--drill-depth", "12", "--nominal-dia", "6",
            "--tap-drill", "5", "--pitch", "1", "--tap-chamfer-form", "C",
            "--chip-clearance", "1", "--engagement", "8", "--json",
        ],
        capture_output=True, text=True,
    )
    assert p.returncode == 0 and json.loads(p.stdout)["status"] == "PASS"


def test_oring_groove_stretch_thermal_swell_top_edge_and_pressure_extrusion():
    base = dict(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("4.70"), groove_width_max_mm=Decimal("4.95"),
        groove_corner_radius_max_mm=Decimal("0.4"),
    )
    # 5% ID stretch drops a borderline gland (depth_max=2.90 -> 15.45% unstretched) below 15% -> FAIL
    r_unstretched = tbc.check_oring_groove(**{**base, "groove_depth_max_mm": Decimal("2.90")})
    assert r_unstretched["status"] == "PASS"
    r_stretched = tbc.check_oring_groove(**{**base, "groove_depth_max_mm": Decimal("2.90"), "id_stretch_pct": 5})
    assert r_stretched["status"] == "FAIL"

    # Thermal expansion + fluid swell pushes fill above 85% -> FAIL
    assert tbc.check_oring_groove(**base, thermal_vol_change_pct=6, fluid_swell_pct=10)["status"] == "FAIL"

    # Cold shrinkage reduces squeeze_min_pct
    r_cold = tbc.check_oring_groove(**base, thermal_vol_change_pct=-10)
    assert r_cold["squeeze_min_pct"] < tbc.check_oring_groove(**base)["squeeze_min_pct"]

    # Top edge radius > 0.25 emits WARN and never reduces minimum groove area (identical fill_max_pct)
    r_top = tbc.check_oring_groove(**base, top_edge_radius_max_mm=Decimal("0.30"))
    assert r_top["status"] == "WARN"
    assert r_top["fill_max_pct"] == tbc.check_oring_groove(**base)["fill_max_pct"]

    # Pressure extrusion gate: fail-closed INCONCLUSIVE when limit omitted, FAIL when exceeded,
    # WARN if backup ring declared without explicit gap limit, PASS with explicit limit
    assert tbc.check_oring_groove(**base, extrusion_gap_max_mm=Decimal("0.08"), pressure_mpa=10)["status"] == "INCONCLUSIVE"
    assert tbc.check_oring_groove(
        **base, extrusion_gap_max_mm=Decimal("0.08"), pressure_mpa=10, max_allowable_extrusion_gap_mm=Decimal("0.05"),
    )["status"] == "FAIL"
    assert tbc.check_oring_groove(
        **base, extrusion_gap_max_mm=Decimal("0.08"), pressure_mpa=10, has_backup_ring=True,
    )["status"] == "WARN"
    assert tbc.check_oring_groove(
        **base, extrusion_gap_max_mm=Decimal("0.08"), pressure_mpa=10,
        has_backup_ring=True, max_allowable_extrusion_gap_mm=Decimal("0.20"),
    )["status"] == "PASS"


def test_bolt_torque_iso6789_error_tprev_floss_and_vdi2230_combined_stress():
    # ISO 6789-1 default error: 6% for <= 10 N*m, 4% for > 10 N*m
    r_small = tbc.check_bolt_torque(nominal_dia_mm=6, torque_nm=5, tool_min_nm=2, tool_max_nm=10, tool_range_only=True)
    r_big = tbc.check_bolt_torque(nominal_dia_mm=6, torque_nm=15, tool_min_nm=5, tool_max_nm=50, tool_range_only=True)
    assert r_small["tool_error_pct"] == 6.0 and r_big["tool_error_pct"] == 4.0

    # Locknut T_prev reduces clamp below 6000 N -> FAIL; excessive T_prev -> t_eff_min <= 0 -> FAIL cleanly
    r_lock = tbc.check_bolt_torque(
        nominal_dia_mm=6, torque_nm=10, nut_factor_k=Decimal("0.20"), k_min=Decimal("0.16"), k_max=Decimal("0.24"),
        tool_min_nm=5, tool_max_nm=50, stress_area_mm2=Decimal("20.1"), proof_strength_mpa=600,
        min_required_preload_n=6000, prevailing_torque_min_nm=1, prevailing_torque_max_nm=3,
    )
    assert r_lock["status"] == "FAIL" and r_lock["preload_min_n"] < 6000
    r_zero_eff = tbc.check_bolt_torque(
        nominal_dia_mm=6, torque_nm=10, nut_factor_k=Decimal("0.20"), k_min=Decimal("0.16"), k_max=Decimal("0.24"),
        tool_min_nm=5, tool_max_nm=50, stress_area_mm2=Decimal("20.1"), proof_strength_mpa=600,
        min_required_preload_n=6000, prevailing_torque_min_nm=1, prevailing_torque_max_nm=10,
    )
    assert (
        r_zero_eff["status"] == "FAIL"
        and r_zero_eff["preload_min_assembly_n"] == 0.0
        and r_zero_eff["preload_min_n"] == 0.0
        and r_zero_eff["alpha_a"] is None
    )

    # Preload loss drives residual preload below minimum while alpha_a = F_max / F_min_assembly
    r_loss = tbc.check_bolt_torque(
        nominal_dia_mm=6, torque_nm=10, nut_factor_k=Decimal("0.20"), k_min=Decimal("0.16"), k_max=Decimal("0.24"),
        tool_min_nm=5, tool_max_nm=50, stress_area_mm2=Decimal("20.1"), proof_strength_mpa=600,
        min_required_preload_n=6000, preload_loss_n=1000,
    )
    assert r_loss["status"] == "FAIL" and r_loss["alpha_a"] is not None

    # VDI 2230-1:2015 separated-friction combined axial+torsional von Mises catches dry-thread torsion yield
    # At T=12.5 N*m: axial utilization is ~80% (< 90% proof), yet combined von Mises utilization exceeds 90% -> FAIL!
    r_vdi = tbc.check_bolt_torque(
        nominal_dia_mm=6, torque_nm=Decimal("12.5"), tool_min_nm=2, tool_max_nm=20, tool_error_pct=0,
        mu_thread_min=Decimal("0.18"), mu_thread_max=Decimal("0.25"),
        mu_head_min=Decimal("0.12"), mu_head_max=Decimal("0.18"),
        pitch_mm=1, d2_mm=Decimal("5.35"), d0_mm=Decimal("5.06"), d_km_mm=Decimal("8.3"),
        proof_strength_mpa=640, min_required_preload_n=3000,
    )
    assert r_vdi["status"] == "FAIL" and r_vdi["combined_utilization_max"] > 0.90

    # Adversarial corner: (mu_g_max, mu_k_min) governs combined stress on waisted/flange bolt!
    r_corner = tbc.check_bolt_torque(
        nominal_dia_mm=6, torque_nm=10, tool_min_nm=2, tool_max_nm=20, tool_error_pct=0,
        mu_thread_min=Decimal("0.18"), mu_thread_max=Decimal("0.35"),
        mu_head_min=Decimal("0.25"), mu_head_max=Decimal("0.35"),
        pitch_mm=1, d2_mm=Decimal("5.35"), d0_mm=Decimal("4.20"), d_km_mm=Decimal("10.5"),
        proof_strength_mpa=640, min_required_preload_n=1000,
    )
    assert r_corner["governing_friction_corner"] == "mu_g_max_mu_k_min"

    # Partial VDI parameter set raises ValueError
    with pytest.raises(ValueError):
        tbc.check_bolt_torque(
            nominal_dia_mm=6, torque_nm=10, tool_min_nm=2, tool_max_nm=20,
            mu_thread_min=Decimal("0.12"), mu_thread_max=Decimal("0.18"),
        )


def test_ergonomics_lifting_wll_sling_angle_and_scope_gates():
    # Unrated hoist claim -> INCONCLUSIVE
    assert erg.check_part_handling(part_id="x", mass_kg=500, has_lifting_provision=True)["status"] == "INCONCLUSIVE"
    # Two-person handle over 34 kg -> FAIL
    assert erg.check_part_handling(
        part_id="x", mass_kg=500, has_lifting_provision=True, lifting_provision_type="two_person_handle"
    )["status"] == "FAIL"
    # Fixed eyebolt ISO 3266: single inclined -> FAIL; >45 deg -> FAIL; paired 1.4x WLL boundary
    assert erg.check_part_handling(
        part_id="e1", mass_kg=50, has_lifting_provision=True,
        lifting_provision_type="eyebolt_fixed", lifting_wll_kg=100, lifting_point_count=1, sling_angle_deg=15,
    )["status"] == "FAIL"
    assert erg.check_part_handling(
        part_id="e2", mass_kg=50, has_lifting_provision=True,
        lifting_provision_type="eyebolt_fixed", lifting_wll_kg=100, lifting_point_count=2, sling_angle_deg=50,
    )["status"] == "FAIL"
    assert erg.check_part_handling(
        part_id="e3", mass_kg=141, has_lifting_provision=True,
        lifting_provision_type="eyebolt_fixed", lifting_wll_kg=100, lifting_point_count=2, sling_angle_deg=30,
    )["status"] == "FAIL"
    assert erg.check_part_handling(
        part_id="e4", mass_kg=140, has_lifting_provision=True,
        lifting_provision_type="eyebolt_fixed", lifting_wll_kg=100, lifting_point_count=2, sling_angle_deg=30,
    )["status"] == "PASS"
    # Swivel hoist ring ASME B30.26: 200*cos(45)=141.42 -> 141 PASS, 142 FAIL
    assert erg.check_part_handling(
        part_id="s1", mass_kg=141, has_lifting_provision=True,
        lifting_provision_type="swivel_hoist_ring", lifting_wll_kg=100, lifting_point_count=2, sling_angle_deg=45,
    )["status"] == "PASS"
    assert erg.check_part_handling(
        part_id="s2", mass_kg=142, has_lifting_provision=True,
        lifting_provision_type="swivel_hoist_ring", lifting_wll_kg=100, lifting_point_count=2, sling_angle_deg=45,
    )["status"] == "FAIL"
    # One-handed > 2 kg escalates INCONCLUSIVE (even with unrated has_lifting_provision=True!)
    assert erg.check_part_handling(part_id="oh", mass_kg=5, one_handed=True)["status"] == "INCONCLUSIVE"
    assert erg.check_part_handling(
        part_id="oh_unrated", mass_kg=5, one_handed=True, has_lifting_provision=True
    )["status"] == "INCONCLUSIVE"


def test_ergonomics_cog_tilt_angle_strict_keys_and_mandatory_load_height():
    poly = [[0, 0], [200, 0], [200, 200], [0, 200]]
    # Tall rack (d_edge=100, cog_z=1000 -> 5.71 deg) fails 10 deg default tilt
    r_tall = erg.check_cog_stability(
        support_polygon_mm=poly,
        states=[{"name": "tall", "components": [{"name": "r", "mass_kg": 50, "cog_mm": [100, 100, 1000]}]}],
    )
    assert r_tall["status"] == "FAIL" and r_tall["states"][0]["max_tilt_angle_deg"] < 6.0

    # d_edge=100, cog_z=500 -> 11.31 deg passes 10 deg, fails 15 deg
    assert erg.check_cog_stability(
        support_polygon_mm=poly, min_tilt_angle_deg=10,
        states=[{"name": "mid", "components": [{"name": "r", "mass_kg": 50, "cog_mm": [100, 100, 500]}]}],
    )["status"] == "PASS"
    assert erg.check_cog_stability(
        support_polygon_mm=poly, min_tilt_angle_deg=15,
        states=[{"name": "mid", "components": [{"name": "r", "mass_kg": 50, "cog_mm": [100, 100, 500]}]}],
    )["status"] == "FAIL"

    # cog_z <= support_plane_z_mm raises ValueError when tilt active
    with pytest.raises(ValueError):
        erg.check_cog_stability(
            support_polygon_mm=poly,
            states=[{"name": "low", "components": [{"name": "r", "mass_kg": 10, "cog_mm": [100, 100, 0]}]}],
        )
    # horizontal_load_n > 0 without explicit load_height_mm raises ValueError
    with pytest.raises(ValueError):
        erg.check_cog_stability(
            support_polygon_mm=poly,
            states=[{"name": "push", "horizontal_load_n": 50, "components": [{"name": "r", "mass_kg": 10, "cog_mm": [100, 100, 100]}]}],
        )
    # Unknown state key typo raises ValueError
    with pytest.raises(ValueError):
        erg.check_cog_stability(
            support_polygon_mm=poly,
            states=[{"name": "typo", "load_height": 100, "components": [{"name": "r", "mass_kg": 10, "cog_mm": [100, 100, 100]}]}],
        )
    # Per-state outrigger hull echoed in output
    r_hull = erg.check_cog_stability(
        support_polygon_mm=poly,
        states=[{
            "name": "outrigger",
            "support_polygon_mm": [[0, 0], [350, 0], [350, 200], [0, 200]],
            "components": [{"name": "m", "mass_kg": 10, "cog_mm": [230, 100, 50]}],
        }],
    )
    assert len(r_hull["states"][0]["hull_vertices_mm"]) == 4


def test_ergonomics_disassembly_symmetric_jacks_no_bypass_and_sealing_land():
    # Single jack fails by default, passes only with allow_single_jack=True
    assert erg.check_disassembly_force(
        joint_id="j", estimated_breakaway_force_n=400, has_jack_screws=True,
        jack_screw_count=1, jack_screw_capacity_n_each=800,
    )["status"] == "FAIL"
    assert erg.check_disassembly_force(
        joint_id="j", estimated_breakaway_force_n=400, has_jack_screws=True,
        jack_screw_count=1, jack_screw_capacity_n_each=800, allow_single_jack=True,
    )["status"] == "PASS"
    # No verification bypass when has_pry_slots=True alongside unverified has_jack_screws=True
    assert erg.check_disassembly_force(
        joint_id="j", estimated_breakaway_force_n=1000, has_jack_screws=True, has_pry_slots=True,
    )["status"] == "INCONCLUSIVE"
    # Unverified pry slots alone -> INCONCLUSIVE; sealing_land_protected=False -> FAIL
    assert erg.check_disassembly_force(
        joint_id="j", estimated_breakaway_force_n=1000, has_pry_slots=True,
    )["status"] == "INCONCLUSIVE"
    assert erg.check_disassembly_force(
        joint_id="j", estimated_breakaway_force_n=1000, has_pry_slots=True,
        aid_capacity_n=2000, sealing_land_protected=False,
    )["status"] == "FAIL"
    # Puller threads with rated aid_capacity_n at exact SF=1.5 boundary
    assert erg.check_disassembly_force(
        joint_id="j", estimated_breakaway_force_n=1000, has_puller_threads=True, aid_capacity_n=1500,
    )["status"] == "PASS"
    assert erg.check_disassembly_force(
        joint_id="j", estimated_breakaway_force_n=1001, has_puller_threads=True, aid_capacity_n=1500,
    )["status"] == "FAIL"


def test_dfm_inspection_metrology_guardband_pocket_tool_and_sheet_metal():
    import dfm_inspection_check as dfm

    # Metrology guardband: missing U -> INCONCLUSIVE; collapsed caliper -> FAIL; TUR 3.999.. WARN vs 4.0 PASS
    assert dfm.check_metrology_guardband(lsl=Decimal("9.98"), usl=Decimal("10.02"))["status"] == "INCONCLUSIVE"
    assert dfm.check_metrology_guardband(
        lsl=Decimal("9.98"), usl=Decimal("10.02"), u_expanded=Decimal("0.02"), rule="conservative_U"
    )["status"] == "FAIL"
    r_399 = dfm.check_metrology_guardband(
        lsl=Decimal("9.98"), usl=Decimal("10.02"), u_expanded=Decimal("0.0050000001"), rule="iso14253_95"
    )
    assert r_399["status"] == "WARN"
    r_400 = dfm.check_metrology_guardband(
        lsl=Decimal("9.98"), usl=Decimal("10.02"), u_expanded=Decimal("0.005"), rule="iso14253_95"
    )
    assert r_400["status"] == "PASS" and r_400["guard_band"] == pytest.approx(0.004125)
    # iso14253_95 (1.65*u_c = 0.004125) vs conservative_U (U = 0.005)
    r_cons = dfm.check_metrology_guardband(
        lsl=Decimal("9.98"), usl=Decimal("10.02"), u_expanded=Decimal("0.005"),
        rule="conservative_U", measured_value=Decimal("10.0155"),
    )
    assert r_cons["status"] == "INCONCLUSIVE"  # inside uncertainty zone [10.015, 10.025]
    r_iso = dfm.check_metrology_guardband(
        lsl=Decimal("9.98"), usl=Decimal("10.02"), u_expanded=Decimal("0.005"),
        rule="iso14253_95", measured_value=Decimal("10.0155"),
    )
    assert r_iso["status"] == "PASS"  # inside [9.984125, 10.015875]

    # Pocket tool: R_corner == R_cutter -> FAIL; halving D at fixed L gives exact 16x deflection
    assert dfm.check_pocket_tool(pocket_depth_mm=10, corner_radius_mm=3, cutter_dia_mm=6)["status"] == "FAIL"
    r_pt = dfm.check_pocket_tool(
        pocket_depth_mm=12, corner_radius_mm=3, cutter_dia_mm=4,
        ref_overhang_mm=12, ref_cutter_dia_mm=8,
    )
    assert r_pt["cantilever_deflection_ratio"] == 16.0 and r_pt["status"] == "PASS"

    # Sheet metal: PEM edge violation -> FAIL; bool/NaN rejected
    assert dfm.check_sheet_metal(thickness_mm=2, bend_radius_mm=2, pem_edge_mm=4, pem_min_edge_mm=Decimal("5.6"))["status"] == "FAIL"
    with pytest.raises(ValueError):
        dfm.check_sheet_metal(thickness_mm=True, bend_radius_mm=2)


def test_cots_environments_union_override_source_type_derating_curve_and_warn(tmp_path):
    # Global + item environments unioned by default; oil_mist cannot disappear!
    r_union = cec.check_cots_envelope({
        "operating_envelope": {"environments": ["vacuum", "oil_mist"]},
        "items": [{
            "id": "S1", "part_number": "PN-S1", "verified": True, "datasheet_source": "DS",
            "operating": {"environments": ["vibration"]},
            "rated": {"environments": ["vacuum", "vibration"], "prohibited_environments": ["oil_mist"]},
        }],
    })
    assert r_union["status"] == "FAIL"

    # override_environments=True allows intentional replacement; default self_attested emits WARN unless opted in
    r_ovr_warn = cec.check_cots_envelope({
        "operating_envelope": {"environments": ["vacuum", "oil_mist"]},
        "items": [{
            "id": "S1", "part_number": "PN-S1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet",
            "override_environments": True,
            "operating": {"environments": ["vibration"]},
            "rated": {"environments": ["vibration"]},
        }],
    })
    assert r_ovr_warn["status"] == "WARN" and r_ovr_warn["numeric_status"] == "PASS"
    assert r_ovr_warn["items"][0]["evidence_status"] == "self_attested"

    r_ovr = cec.check_cots_envelope({
        "operating_envelope": {"environments": ["vacuum", "oil_mist"]},
        "items": [{
            "id": "S1", "part_number": "PN-S1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet",
            "override_environments": True,
            "operating": {"environments": ["vibration"]},
            "rated": {"environments": ["vibration"]},
        }],
    }, allow_self_attested=True)
    assert r_ovr["status"] == "PASS" and r_ovr["numeric_status"] == "PASS"

    # Missing source_type fails closed (INCONCLUSIVE) while explicitly preserving numeric_status == PASS!
    r_nost = cec.check_cots_envelope({
        "operating_envelope": {"V_max_V": 12},
        "items": [{"id": "NS1", "part_number": "PN-NS1", "verified": True, "datasheet_source": "DS", "rated": {"V_max_V": 24}}],
    })
    assert r_nost["status"] == "INCONCLUSIVE" and r_nost["numeric_status"] == "PASS"
    assert r_nost["provenance_status"] == "INCONCLUSIVE"
    assert r_nost["evidence_summary"]["unverified"] == ["NS1"]

    # Local evidence_file + SHA-256 verification (artifact_hashed vs hash_mismatch vs --require-evidence-files)
    import hashlib as _hl
    ds_file = tmp_path / "rtd_datasheet.txt"
    ds_file.write_text("Manufacturer RTD Datasheet Rev 4: 200 K .. 450 K\n", encoding="utf-8")
    ds_sha = _hl.sha256(ds_file.read_bytes()).hexdigest()
    ev_spec = {
        "operating_envelope": {"V_max_V": 12},
        "items": [{
            "id": "EV1", "part_number": "RTD-4", "verified": True, "datasheet_source": "DS Rev 4", "source_type": "primary_datasheet",
            "evidence_file": ds_file.name, "evidence_sha256": ds_sha,
            "rated": {"V_max_V": 24},
        }],
    }
    r_ev = cec.check_cots_envelope(ev_spec, base_dir=tmp_path, require_evidence_files=True)
    assert r_ev["status"] == "PASS" and r_ev["evidence_summary"]["artifact_hashed"] == ["EV1"]
    ev_bad = json.loads(json.dumps(ev_spec))
    ev_bad["items"][0]["evidence_sha256"] = "0" * 64
    r_bad_sha = cec.check_cots_envelope(ev_bad, base_dir=tmp_path)
    assert r_bad_sha["status"] == "FAIL" and r_bad_sha["numeric_status"] == "PASS"
    assert r_bad_sha["evidence_summary"]["hash_mismatch"] == ["EV1"]

    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_envelope": {"environments": ["vacuum"]},
            "items": [{"id": "S1", "part_number": "PN-S1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "override_environments": "true", "rated": {"environments": ["vacuum"]}}],
        })
    # Misplaced prohibited_environments in operating_envelope raises ValueError
    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_envelope": {"prohibited_environments": ["water"]},
            "items": [{"id": "S1", "part_number": "PN-S1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {}}],
        })

    # source_type: distributor_summary -> INCONCLUSIVE; primary_datasheet -> PASS (with allow_self_attested); blog_post -> ValueError
    assert cec.check_cots_envelope({
        "operating_envelope": {"V_max_V": 12},
        "items": [{"id": "C1", "part_number": "PN-C1", "verified": True, "datasheet_source": "Dist", "source_type": "distributor_summary", "rated": {"V_max_V": 24}}],
    })["status"] == "INCONCLUSIVE"
    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_envelope": {"V_max_V": 12},
            "items": [{"id": "C1", "part_number": "PN-C1", "verified": True, "datasheet_source": "B", "source_type": "blog_post", "rated": {"V_max_V": 24}}],
        })

    # Exact piecewise derating_curve: T=97.5 on [[25,1],[70,1],[125,0]] -> f=0.5; >125 FAIL; <25 INCONCLUSIVE
    curve = {"P_max_W": {"x_param": "T_max_C", "points": [[25, 1], [70, 1], [125, 0]]}}
    assert cec.check_cots_envelope({
        "operating_envelope": {"T_max_C": Decimal("97.5"), "P_max_W": 50},
        "items": [{"id": "R1", "part_number": "RES-100", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {"T_max_C": 125, "P_max_W": 100}, "derating_curve": curve}],
    }, allow_self_attested=True)["status"] == "PASS"
    assert cec.check_cots_envelope({
        "operating_envelope": {"T_max_C": Decimal("97.5"), "P_max_W": Decimal("50.0000000000000001")},
        "items": [{"id": "R1", "part_number": "RES-100", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {"T_max_C": 125, "P_max_W": 100}, "derating_curve": curve}],
    }, allow_self_attested=True)["status"] == "FAIL"
    assert cec.check_cots_envelope({
        "operating_envelope": {"T_max_C": 130, "P_max_W": 10},
        "items": [{"id": "R1", "part_number": "RES-100", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {"T_max_C": 150, "P_max_W": 100}, "derating_curve": curve}],
    }, allow_self_attested=True)["status"] == "FAIL"
    assert cec.check_cots_envelope({
        "operating_envelope": {"T_max_C": 10, "P_max_W": 10},
        "items": [{"id": "R1", "part_number": "RES-100", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {"T_max_C": 125, "P_max_W": 100}, "derating_curve": curve}],
    }, allow_self_attested=True)["status"] == "INCONCLUSIVE"

    # warn_headroom -> exit 3 (WARN) + warn_items populated
    f_warn = tmp_path / "cots_warn.json"
    f_warn.write_text(json.dumps({
        "operating_envelope": {"T_max_K": 396},
        "items": [{
            "id": "W1", "part_number": "PN-W1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet",
            "rated": {"T_max_K": 400}, "warn_headroom": {"T_K": 10},
        }],
    }), encoding="utf-8")
    p_w = subprocess.run([sys.executable, str(SCRIPTS / "cots_envelope_check.py"), "--input", str(f_warn), "--allow-self-attested", "--json"], capture_output=True, text=True)
    assert p_w.returncode == 3 and json.loads(p_w.stdout)["warn_items"] == ["W1"]


def test_ssot_tight_mass_cad_status_ar_drawing_material_designator_and_baseline_fff(tmp_path):
    # Tight defaults catch 8.138 g vs 3.2 g bolt, 2 g vs 0 g washer, and 200 vs 201.5 kg rollup (0.75% > 0.5%)
    assert ssot.check_ssot_consistency({
        "cad_parts": [{"part_number": "B1", "qty": 1, "mass_each_kg": Decimal("0.008138")}],
        "bom_items": [{"part_number": "B1", "qty": 1, "mass_each_kg": Decimal("0.0032")}],
    })["status"] == "FAIL"
    assert ssot.check_ssot_consistency({
        "cad_parts": [{"part_number": "W1", "qty": 1, "mass_each_kg": Decimal("0.002")}],
        "bom_items": [{"part_number": "W1", "qty": 1, "mass_each_kg": 0}],
    })["status"] == "FAIL"
    assert ssot.check_ssot_consistency({
        "cad_parts": [{"part_number": "H1", "qty": 1, "mass_each_kg": 200}],
        "bom_items": [{"part_number": "H1", "qty": 1, "mass_each_kg": Decimal("201.5")}],
    })["status"] == "FAIL"

    # cad_status + "AR" consumable + requires_designator + lube_or_locker_pn + in-CAD contradiction
    pkg = {
        "document_header": {"doc_id": "D-1", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 2, "mass_each_kg": 1, "material": "SS 304"}],
        "bom_items": [
            {"part_number": "P1", "balloon": "1", "qty": 2, "mass_each_kg": 1, "material": "SS 304", "torque_nm": 5},
            {"part_number": "S1", "balloon": "2", "qty": 1, "mass_each_kg": Decimal("0.02"), "material": "Pt100", "cad_status": "unmodeled_discrete", "requires_designator": True},
            {"part_number": "L1", "balloon": "3", "qty": "AR", "uom": "mL", "material": "Loctite", "cad_status": "bulk_consumable"},
        ],
        "drawing_callouts": [
            {"balloon": "1", "part_number": "P1", "qty": 2, "material": "SS 304", "torque_nm": 5},
            {"balloon": "2", "part_number": "S1", "qty": 1, "material": "Pt100"},
            {"balloon": "3", "part_number": "L1", "qty": "AR", "uom": "mL", "material": "Loctite"},
        ],
        "schematic_designators": [{"designator": "RT1", "part_number": "S1"}],
        "bom_designators": [{"designator": "RT1", "part_number": "S1"}],
        "assembly_torques": [{"part_number": "P1", "qty": 2, "torque_nm": 5, "lube_or_locker_pn": "L1"}],
        "declared_total_mass_kg": Decimal("2.02"),
    }
    r_ok = ssot.check_ssot_consistency(pkg)
    assert r_ok["status"] == "PASS" and r_ok["unquantified_ar_items"] == ["L1"]

    # Reject "AR" on modeled part
    bad_ar = json.loads(json.dumps(pkg, default=float), parse_float=Decimal)
    bad_ar["bom_items"][0]["qty"] = "AR"
    with pytest.raises(ValueError):
        ssot.check_ssot_consistency(bad_ar)

    # In-CAD contradiction (part in cad_parts AND marked unmodeled_discrete) -> FAIL
    bad_cad = json.loads(json.dumps(pkg, default=float), parse_float=Decimal)
    bad_cad["bom_items"][0]["cad_status"] = "unmodeled_discrete"
    assert ssot.check_ssot_consistency(bad_cad)["status"] == "FAIL"

    # Missing lube_or_locker_pn in BOM -> FAIL
    bad_lube = json.loads(json.dumps(pkg, default=float), parse_float=Decimal)
    bad_lube["assembly_torques"][0]["lube_or_locker_pn"] = "MISSING-LUBE"
    assert ssot.check_ssot_consistency(bad_lube)["status"] == "FAIL"

    # FFF baseline delta: same-rev self-baseline fails closed; next-rev mutated mass under same P/N -> FAIL;
    # waiver without rationale -> FAIL; waiver + rationale -> PASS
    mut = json.loads(json.dumps(pkg, default=float), parse_float=Decimal)
    mut["cad_parts"][0]["mass_each_kg"] = Decimal("1.2")
    mut["bom_items"][0]["mass_each_kg"] = Decimal("1.2")
    mut["declared_total_mass_kg"] = Decimal("2.42")
    assert ssot.check_ssot_consistency(mut, baseline=pkg)["status"] == "FAIL"
    mut["document_header"]["revision"] = "B"
    assert ssot.check_ssot_consistency(mut, baseline=pkg)["status"] == "FAIL"
    mut["bom_items"][0]["fff_interchangeable"] = True
    assert ssot.check_ssot_consistency(mut, baseline=pkg)["status"] == "FAIL"
    mut["bom_items"][0]["fff_rationale"] = "Internal pocket lightening; all interfaces and CG budget unchanged"
    r_waived = ssot.check_ssot_consistency(mut, baseline=pkg)
    assert r_waived["status"] == "PASS" and len(r_waived["fff_interchangeability_signoffs"]) == 1

    # Unconditional strict-bool validation of fff_interchangeable even on unchanged rows
    bad_fff_bool = json.loads(json.dumps(pkg, default=float), parse_float=Decimal)
    bad_fff_bool["bom_items"][0]["fff_interchangeable"] = "true"
    with pytest.raises(ValueError):
        ssot.check_ssot_consistency(bad_fff_bool)

    # Separated tabular_consistency_status vs source_artifacts SHA-256 provenance
    assert r_ok["tabular_consistency_status"] == "PASS" and r_ok["provenance_status"] == "unpinned_json_only"
    r_req = ssot.check_ssot_consistency(pkg, require_source_artifacts=True)
    assert r_req["status"] == "INCONCLUSIVE" and r_req["tabular_consistency_status"] == "PASS"

    import hashlib as _hl
    drw = tmp_path / "drw.pdf"
    drw.write_bytes(b"%PDF-1.4 mock drawing")
    drw_sha = _hl.sha256(drw.read_bytes()).hexdigest()
    pinned = json.loads(json.dumps(pkg, default=float), parse_float=Decimal)
    pinned["source_artifacts"] = {"drawing_pdf": {"path": drw.name, "sha256": drw_sha}}
    r_pin = ssot.check_ssot_consistency(pinned, base_dir=tmp_path, require_source_artifacts=True)
    assert r_pin["status"] == "PASS" and r_pin["provenance_status"] == "artifact_hashed"

    pinned_bad = json.loads(json.dumps(pinned, default=float), parse_float=Decimal)
    pinned_bad["source_artifacts"]["drawing_pdf"]["sha256"] = "f" * 64
    r_bad_pin = ssot.check_ssot_consistency(pinned_bad, base_dir=tmp_path)
    assert r_bad_pin["status"] == "FAIL" and r_bad_pin["tabular_consistency_status"] == "PASS"
    assert r_bad_pin["provenance_status"] == "hash_mismatch"


def test_cad_v020_swept_union_fuse_multi_face_sphere_and_bop_validation():
    be = _require_occt()
    # B1a: seam-split obstacle (0.6e-6 + 0.6e-6 = 1.2e-6 > 1e-6) MUST FAIL;
    # B1b: overlapping-piece obstacle (0.6e-6 in both P_bot & P_left, fused union = 0.6e-6 <= 1e-6) MUST PASS!
    stepped = be.fuse(be.make_box(5, 10, 0.05, (0, 0, 0)), be.make_box(5, 10, 0.06, (5, 0, 0)))
    obs_seam = be.make_box(0.012, 0.01, 0.01, (4.994, 5.0, 0.21))
    ov_seam = be.exact_swept_common_volume(stepped, obs_seam, (0.0, 0.0, 1.0), 0.20, 1e-6)
    assert ov_seam is not None and ov_seam > 1e-6

    obs_double = be.make_box(0.01, 0.01, 0.006, (2.0, 5.0, 0.10))
    ov_double = be.exact_swept_common_volume(stepped, obs_double, (0.0, 0.0, 1.0), 0.20, 1e-6)
    assert ov_double is not None and ov_double <= 1e-6

    # B1c: two-hemisphere fused full sphere certifies cleanly (PASS when clear, FAIL when hit)
    sph = be.make_sphere(5.0, (0, 0, 0))
    top_h = be.common_shape(sph, be.make_box(20, 20, 20, (-10, -10, 0)), 1e-12)
    bot_h = be.common_shape(sph, be.make_box(20, 20, 20, (-10, -10, -20)), 1e-12)
    assert top_h is not None and bot_h is not None
    two_hemi = be.fuse(top_h, bot_h)
    obs_clear = be.make_box(5, 5, 5, (20, 20, 0))
    obs_hit = be.make_box(2, 2, 2, (-1, -1, 10))
    assert be.exact_swept_common_volume(two_hemi, obs_clear, (0.0, 0.0, 1.0), 20.0, 1e-6) == 0.0
    ov_sph_hit = be.exact_swept_common_volume(two_hemi, obs_hit, (0.0, 0.0, 1.0), 20.0, 1e-6)
    assert ov_sph_hit is not None and ov_sph_hit > 1e-6


def test_cad_v020_lipschitz_tolerance_scaling_gap_three_band_and_budget_isolation():
    be = _require_occt()
    # B3: elevated kernel_tol_mm=0.5 prevents false Lipschitz cert when d_lo + d_hi = 0.80 > ds=0.60,
    # forcing subdivision/exact-sweep (tilted cylinder moving perpendicular to its axis is uncertifiable
    # -> INCONCLUSIVE at coarse min_substep=0.6, whereas kernel_tol=0.0 certifies via Lipschitz in 1 step!).
    tilt_cyl = be.make_cylinder((0, 0, 0), (1, 0, 0), 0.5, 10.0)
    obs_lip = be.make_box(12, 4, 2, (-1, -2, 0.90))
    r_zero = cda.audit_assembly(
        {"obs": obs_lip, "cyl": tilt_cyl},
        {
            "kernel_tol_mm": 0.0, "min_substep_mm": 0.6,
            "assembly_steps": [
                {"part": "obs", "distance_mm": 0.0},
                {"part": "cyl", "approach_vector": [0, 1, 0], "distance_mm": 0.6, "step_mm": 0.6},
            ],
        },
        be,
    )
    r_high = cda.audit_assembly(
        {"obs": obs_lip, "cyl": tilt_cyl},
        {
            "kernel_tol_mm": 0.5, "min_substep_mm": 0.6,
            "assembly_steps": [
                {"part": "obs", "distance_mm": 0.0},
                {"part": "cyl", "approach_vector": [0, 1, 0], "distance_mm": 0.6, "step_mm": 0.6},
            ],
        },
        be,
    )
    assert r_zero["trajectory_sweep"][1]["status"] == "PASS"
    assert r_high["trajectory_sweep"][1]["status"] == "INCONCLUSIVE"

    # B6: 3-band gap(z) threshold with req=1.0, kernel_tol=1e-3: 0.9995 FAIL, 1.0000 WARN, 1.0020 PASS
    a = be.make_box(10, 10, 10, (0, 0, 0))
    for gap_val, expected_status in ((0.9995, "FAIL"), (1.0000, "WARN"), (1.0020, "PASS")):
        b = be.make_box(10, 10, 10, (10.0 + gap_val, 0, 0))
        rg = cda.audit_assembly(
            {"a": a, "b": b},
            {
                "kernel_tol_mm": 1e-3,
                "clearance_profiles": [{
                    "id": "g", "group_a": ["a"], "group_b": ["b"],
                    "axis": "z", "z_min_mm": 0.0, "z_max_mm": 10.0, "step_mm": 5.0, "min_required_gap_mm": 1.0,
                }],
            },
            be,
        )
        cp = rg["clearance_profiles"][0]
        assert cp["status"] == expected_status
        assert len(cp["stations"]) == cp["stations_evaluated"] == 2

    # B7: per-obstacle sweep budget isolation (in-AABB curved obstacle) + swept-AABB culling (far curved obstacle)
    slider = be.fuse(be.make_box(30, 5, 5, (0, 0, 0)), be.make_box(5, 25, 5, (0, 0, 0)))
    tight_wall = be.make_box(10, 5, 200, (30.05, 0, 0))  # 0.05 mm sliding clearance -> heavy subdivision
    in_box_curved = be.make_cylinder((18, 18, 10), (1, 0, 0), 2.0, 6.0)  # INSIDE full_swept_bb, clearly avoids L-slider
    far_curved = be.make_cylinder((100, 100, 0), (1, 0, 0), 2.0, 10.0)   # OUTSIDE full_swept_bb -> broad-phase culled
    r_iso = cda.audit_assembly(
        {"tight_wall": tight_wall, "in_box_curved": in_box_curved, "far_curved": far_curved, "slider": slider},
        {
            "assembly_steps": [
                {"part": "tight_wall", "distance_mm": 0.0},
                {"part": "in_box_curved", "distance_mm": 0.0},
                {"part": "far_curved", "distance_mm": 0.0},
                {"part": "slider", "approach_vector": [0, 0, 1], "distance_mm": 50.0, "step_mm": 10.0},
            ]
        },
        be,
    )
    assert r_iso["trajectory_sweep"][3]["status"] == "PASS"


def test_cad_v020_freecad_app_link_and_ocp_non_mm_xcaf_step_loading(tmp_path):
    be = _require_occt()
    if be.name == "freecad":
        FC, Part, Import = be.FreeCAD, be.Part, be.Import
        step_p = tmp_path / "links.step"
        doc = FC.newDocument("link_export")
        try:
            proto = doc.addObject("Part::Feature", "proto_box")
            proto.Label = "proto_box"
            proto.Shape = Part.makeBox(10, 10, 10)
            lnk1 = doc.addObject("App::Link", "inst_1")
            lnk1.LinkedObject = proto
            lnk1.Placement = FC.Placement(FC.Vector(50, 0, 0), FC.Rotation())
            lnk2 = doc.addObject("App::Link", "inst_2")
            lnk2.LinkedObject = proto
            lnk2.Placement = FC.Placement(FC.Vector(100, 0, 0), FC.Rotation())
            doc.recompute()
            Import.export([lnk1, lnk2], str(step_p))
        finally:
            FC.closeDocument(doc.Name)

        param = FC.ParamGet("User parameter:BaseApp/Preferences/Mod/Import")
        orig = param.GetBool("UseLinkGroup", False)
        try:
            for use_lg in (False, True):
                param.SetBool("UseLinkGroup", use_lg)
                loaded = be.load_step(step_p)
                assert len(loaded) == 2, (use_lg, list(loaded.keys()))
                xmins = sorted(round(be.bbox(sh)[0], 2) for sh in loaded.values())
                assert xmins == [50.0, 100.0], (use_lg, xmins)
        finally:
            param.SetBool("UseLinkGroup", orig)
    else:
        import build123d as b3d

        p_mm = tmp_path / "box_mm.step"
        b3d.export_step(b3d.Solid.make_box(10, 10, 10), str(p_mm))
        txt = p_mm.read_text(encoding="utf-8")
        assert "SI_UNIT(.MILLI.,.METRE.)" in txt
        p_m = tmp_path / "box_m.step"
        p_m.write_text(txt.replace("SI_UNIT(.MILLI.,.METRE.)", "SI_UNIT($,.METRE.)"), encoding="utf-8")

        loaded = be.load_step(p_m)
        sh = next(iter(loaded.values()))
        bb = be.bbox(sh)
        assert abs((bb[3] - bb[0]) - 10000.0) < 1e-3
        sh_single = be.load_single_step_shape(p_m)
        bb_s = be.bbox(sh_single)
        assert abs((bb_s[3] - bb_s[0]) - 10000.0) < 1e-3


# ===========================================================================
# 7. v0.4.0 upgrades: B1..B7, U1..U5, anti-tautology, multi-mode, overhead P0
# ===========================================================================


def test_v040_tolerance_oring_glands_blind_tap_sti_stack_and_iso_presets(tmp_path):
    # B1/B2: rectangular gland_types pass cleanly; dovetail fails closed as INCONCLUSIVE
    for gtype in ("face", "radial", "piston", "rod", "dovetail"):
        r = tbc.check_oring_groove(
            cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
            groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
            groove_width_min_mm=Decimal("4.70"), groove_width_max_mm=Decimal("4.95"),
            gland_type=gtype, corner_count=0,
        )
        expected = "INCONCLUSIVE" if gtype == "dovetail" else "PASS"
        assert r["status"] == expected, (gtype, r)

    # B3/U3: blind-tap STI wire insert (EG M4 -> 4.2 mm tap drill > 4.0 nominal) + boss OD check
    r_sti_ok = tbc.check_blind_tap(
        part_thickness_min_mm=16, drill_depth_max_mm=11, nominal_dia_mm=4,
        tap_drill_dia_mm=Decimal("4.2"), pitch_mm=Decimal("0.7"),
        insert_type="wire_sti", insert_outer_major_dia_mm=Decimal("4.91"),
        boss_od_mm=Decimal("8.5"), tap_chamfer_form="C", thread_engagement_min_mm=6,
    )
    assert r_sti_ok["status"] == "PASS", r_sti_ok
    r_sti_boss_fail = tbc.check_blind_tap(
        part_thickness_min_mm=16, drill_depth_max_mm=11, nominal_dia_mm=4,
        tap_drill_dia_mm=Decimal("4.2"), pitch_mm=Decimal("0.7"),
        insert_type="wire_sti", insert_outer_major_dia_mm=Decimal("4.91"),
        boss_od_mm=Decimal("7.0"), tap_chamfer_form="C", thread_engagement_min_mm=6,
    )
    assert r_sti_boss_fail["status"] == "FAIL"

    # Bolted stack bottoming in runout + radial edge / fillet clash + through-tap backside clash
    r_bottom = tbc.check_blind_tap(
        part_thickness_min_mm=20, drill_depth_min_mm=Decimal("10.0"), drill_depth_max_mm=Decimal("10.5"),
        nominal_dia_mm=6, tap_drill_dia_mm=5, pitch_mm=1, tap_chamfer_form="C",
        bolt_length_min_mm=Decimal("19.8"), bolt_length_max_mm=Decimal("20.2"),
        clamped_stack_min_mm=Decimal("11.0"), clamped_stack_max_mm=Decimal("11.4"),
    )
    assert r_bottom["status"] == "FAIL"  # 20.2 - 11.0 = 9.2 mm protrusion > 10.0 - 3.0 = 7.0 usable depth!
    r_rad_clash = tbc.check_blind_tap(
        part_thickness_min_mm=20, drill_depth_max_mm=12, nominal_dia_mm=6, tap_drill_dia_mm=5,
        pitch_mm=1, tap_chamfer_form="C", thread_engagement_min_mm=8,
        radial_center_to_edge_min_mm=Decimal("6.5"), counterbore_or_washer_od_max_mm=Decimal("12.0"),
        adjacent_fillet_or_weld_leg_mm=Decimal("2.0"),
    )
    assert r_rad_clash["status"] == "FAIL"
    r_thru_clash = tbc.check_blind_tap(
        part_thickness_min_mm=10, nominal_dia_mm=6, tap_drill_dia_mm=5, pitch_mm=1,
        through_tap=True, bolt_length_min_mm=Decimal("24.8"), bolt_length_max_mm=Decimal("25.2"),
        clamped_stack_min_mm=Decimal("10.0"), clamped_stack_max_mm=Decimal("10.2"),
        backside_clearance_to_obstacle_mm=Decimal("3.0"),
    )
    assert r_thru_clash["status"] == "FAIL"  # 25.2 - 10.0 - 10.0 = 5.2 mm stickout > 3.0 mm clearance!

    # B4/B5/U2/U3: ISO metric preset + max_allowed_preload_n + under-head bearing + difflib key error
    r_preset = tbc.check_bolt_torque(
        iso_metric_preset="M6", torque_nm=Decimal("8.0"), tool_min_nm=2, tool_max_nm=20,
        k_min=Decimal("0.16"), k_max=Decimal("0.24"), proof_strength_mpa=830,
        min_required_preload_n=4000, max_allowed_preload_n=7000,
        head_bearing_od_mm=10, hole_or_spring_id_mm=Decimal("6.6"), allowable_surface_pressure_mpa=250,
    )
    assert r_preset["status"] == "FAIL"  # max preload ~8667 N > 7000 N cap

    f_typo = tmp_path / "typo_tol.json"
    f_typo.write_text(json.dumps({"checks": [{"type": "bolt_torque", "dia_mm": 6, "torque_nm": 5, "tool_min_nm": 2, "tool_max_nm": 10}]}), encoding="utf-8")
    p_typo = subprocess.run([sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"), "--input", str(f_typo), "--json"], capture_output=True, text=True)
    assert p_typo.returncode == 64
    d_typo = json.loads(p_typo.stdout)
    assert "checks[0]" in d_typo["error"] and "dia_mm" in d_typo["error"] and "nominal_dia_mm" in d_typo["error"]


def test_v040_fastener_spring_stack_and_pin_locating():
    # U1: ISO 4762 catalog length & CAD head-height anti-cheat; DIN 2093 rejects A6.3
    r_bad_len = tbc.check_fastener_and_spring_stack(catalog_standard="ISO_4762", iso_metric_size="M3", bolt_length_mm=7)
    assert r_bad_len["status"] == "FAIL"
    r_cheat_hd = tbc.check_fastener_and_spring_stack(
        catalog_standard="ISO_4762", iso_metric_size="M3", bolt_length_mm=10, cad_head_height_mm=Decimal("1.6"),
    )
    assert r_cheat_hd["status"] == "FAIL"
    r_bad_din = tbc.check_fastener_and_spring_stack(
        catalog_standard="DIN_2093", din_2093_series="A", spring_od_mm=Decimal("6.3"),
    )
    assert r_bad_din["status"] == "FAIL"

    # U2: DIN 2092 Almen-Laszlo A8 (8 x 4.2 x 0.4, l0=0.60 -> h0=0.20)
    r_disc_ok = tbc.check_fastener_and_spring_stack(
        catalog_standard="DIN_2093", din_2093_series="A", spring_kind="disc_din2092",
        spring_od_mm=8, spring_id_mm=Decimal("4.2"), spring_thickness_mm=Decimal("0.4"),
        spring_free_height_mm=Decimal("0.60"), work_deflection_mm=Decimal("0.15"),
    )
    assert r_disc_ok["status"] == "PASS"
    assert abs(r_disc_ok["spring"]["f_at_75pct_stack_n"] - 209.6) < 2.0
    assert abs(r_disc_ok["spring"]["f_flat_stack_n"] - 268.9) < 2.0

    # Overload (> 0.75 h0) and unguided multi-disc series stack -> FAIL
    assert tbc.check_fastener_and_spring_stack(
        spring_kind="disc_din2092", spring_od_mm=8, spring_id_mm=Decimal("4.2"),
        spring_thickness_mm=Decimal("0.4"), spring_free_height_mm=Decimal("0.60"),
        work_deflection_mm=Decimal("0.18"),
    )["status"] == "FAIL"
    assert tbc.check_fastener_and_spring_stack(
        spring_kind="disc_din2092", spring_od_mm=8, spring_id_mm=Decimal("4.2"),
        spring_thickness_mm=Decimal("0.4"), spring_free_height_mm=Decimal("0.60"),
        work_deflection_mm=Decimal("0.40"), n_series=4, has_guide_element=False,
    )["status"] == "FAIL"

    # Helical solid-length bind -> FAIL; leaf beam clamped_clamped 4x stiffer than simply_supported
    assert tbc.check_fastener_and_spring_stack(
        spring_kind="helical", solid_length_mm=Decimal("10.0"), compressed_length_min_mm=Decimal("10.2"),
        clash_allowance_mm=Decimal("0.5"),
    )["status"] == "FAIL"
    r_ss = tbc.check_fastener_and_spring_stack(
        spring_kind="leaf_beam", support_condition="simply_supported",
        clear_span_mm=40, beam_width_mm=10, beam_thickness_mm=1, applied_force_max_n=10,
    )
    r_cc = tbc.check_fastener_and_spring_stack(
        spring_kind="leaf_beam", support_condition="clamped_clamped",
        clear_span_mm=40, beam_width_mm=10, beam_thickness_mm=1, applied_force_max_n=10,
    )
    assert abs(r_ss["spring"]["deflection_mm"] / r_cc["spring"]["deflection_mm"] - 4.0) < 1e-6

    # Stack radial overlap: head drops into spring ID when washer omitted -> FAIL
    r_pull = tbc.check_fastener_and_spring_stack(
        head_od_mm=Decimal("5.5"), spring_id_mm=Decimal("6.4"), hole_dia_mm=Decimal("3.4"),
        bolt_dia_mm=3, stack_arrangement="head_on_spring",
    )
    assert r_pull["status"] == "FAIL"

    # U5: 2-pin locating — ban press fit on removable_side, catch 2-round-pin binding, pass diamond pin
    r_press = tbc.check_pin_locating(
        pin_a_dia_min_mm=Decimal("6.004"), pin_a_dia_max_mm=Decimal("6.012"),
        hole_a_dia_min_mm=Decimal("6.000"), hole_a_dia_max_mm=Decimal("6.012"),
        pin_b_dia_min_mm=Decimal("6.004"), pin_b_dia_max_mm=Decimal("6.012"),
        hole_b_dia_min_mm=Decimal("6.000"), hole_b_dia_max_mm=Decimal("6.012"),
        center_distance_mm=100, combined_pos_mismatch_mm=Decimal("0.05"),
        removable_side=True, pin_b_kind="diamond", diamond_land_width_mm=Decimal("1.5"),
    )
    assert r_press["status"] == "FAIL"

    r_round_bind = tbc.check_pin_locating(
        pin_a_dia_min_mm=Decimal("9.985"), pin_a_dia_max_mm=Decimal("9.995"),
        hole_a_dia_min_mm=Decimal("10.000"), hole_a_dia_max_mm=Decimal("10.015"),
        pin_b_dia_min_mm=Decimal("9.985"), pin_b_dia_max_mm=Decimal("9.995"),
        hole_b_dia_min_mm=Decimal("10.000"), hole_b_dia_max_mm=Decimal("10.015"),
        center_distance_mm=180, combined_pos_mismatch_mm=Decimal("0.05"),
        removable_side=True, pin_b_kind="round", delta_alpha_per_k=Decimal("1e-5"), delta_t_k=100,
    )
    assert r_round_bind["status"] == "FAIL"

    r_diamond_ok = tbc.check_pin_locating(
        pin_a_dia_min_mm=Decimal("9.985"), pin_a_dia_max_mm=Decimal("9.995"),
        hole_a_dia_min_mm=Decimal("10.000"), hole_a_dia_max_mm=Decimal("10.015"),
        pin_b_dia_min_mm=Decimal("9.880"), pin_b_dia_max_mm=Decimal("9.900"),
        hole_b_dia_min_mm=Decimal("10.000"), hole_b_dia_max_mm=Decimal("10.015"),
        center_distance_mm=180, combined_pos_mismatch_mm=Decimal("0.05"),
        removable_side=True, pin_b_kind="diamond", diamond_land_width_mm=Decimal("1.5"),
        delta_alpha_per_k=Decimal("1e-5"), delta_t_k=100,
    )
    assert r_diamond_ok["status"] == "PASS" and r_diamond_ok["angular_repeatability_mrad"] > 0


def test_v040_dfm_stock_allowance_and_onesided_lsl():
    # U4: 16 mm raw bar minus 0.8 mm tol cannot clean up to 16.1 mm finished thickness on 2 sides
    r_fail = dfm.check_stock_allowance(
        raw_stock_nom_mm=16, stock_minus_tol_mm=Decimal("0.8"), finished_max_mm=Decimal("16.1"),
        machined_sides=2, min_skim_per_side_mm=Decimal("0.5"),
    )
    assert r_fail["status"] == "FAIL"
    r_pass = dfm.check_stock_allowance(
        raw_stock_nom_mm=20, stock_minus_tol_mm=Decimal("0.8"), finished_max_mm=Decimal("16.1"),
        machined_sides=2, min_skim_per_side_mm=Decimal("0.5"),
    )
    assert r_pass["status"] == "PASS"

    # CLI stock-allowance round-trip
    p = subprocess.run(
        [sys.executable, str(SCRIPTS / "dfm_inspection_check.py"), "stock-allowance",
         "--raw-stock-nom", "16", "--stock-minus-tol", "0.8", "--finished-max", "16.1", "--json"],
        capture_output=True, text=True,
    )
    assert p.returncode == 2 and json.loads(p.stdout)["status"] == "FAIL"

    # One-sided lower specification limit (lsl with one_sided=True; g = 0.83*0.2 = 0.166 -> nonconformity < 9.834)
    assert dfm.check_metrology_guardband(
        lsl=Decimal("10.0"), u_expanded=Decimal("0.2"), one_sided=True, measured_value=Decimal("10.4"),
    )["status"] == "PASS"
    assert dfm.check_metrology_guardband(
        lsl=Decimal("10.0"), u_expanded=Decimal("0.2"), one_sided=True, measured_value=Decimal("9.9"),
    )["status"] == "INCONCLUSIVE"
    assert dfm.check_metrology_guardband(
        lsl=Decimal("10.0"), u_expanded=Decimal("0.2"), one_sided=True, measured_value=Decimal("9.8"),
    )["status"] == "FAIL"


def test_v040_ergonomics_overhead_mass_guides_tethers_and_component_library():
    # P0 overhead loophole closed: 13.84 kg overhead with guide feature but no lift MUST FAIL!
    r_ovh_fail = erg.check_part_handling(
        part_id="heavy_overhead_cap", mass_kg=Decimal("13.84"), install_orientation="overhead",
        has_guide_feature=True, has_lifting_provision=False,
    )
    assert r_ovh_fail["status"] == "FAIL"
    r_ovh_warn = erg.check_part_handling(
        part_id="mid_overhead_cap", mass_kg=Decimal("6.5"), install_orientation="overhead",
        has_guide_feature=True, has_lifting_provision=False,
    )
    assert r_ovh_warn["status"] == "WARN"
    r_ovh_ok = erg.check_part_handling(
        part_id="lifted_overhead_cap", mass_kg=Decimal("13.84"), install_orientation="overhead",
        has_guide_feature=True, guide_engagement_mm=60, critical_guided_stroke_mm=50,
        has_lifting_provision=True, lifting_provision_type="fixture_or_stand", lifting_wll_kg=50,
        lift_point_z_mm=150, cog_z_mm=100,
    )
    assert r_ovh_ok["status"] == "PASS"

    # Quantitative guide engagement, missing guide length, withdrawal stroke, attached tethers, lift Z <= CoG Z
    assert erg.check_part_handling(
        mass_kg=3, install_orientation="overhead", has_guide_feature=True,
        guide_engagement_mm=20, critical_guided_stroke_mm=45,
    )["status"] == "FAIL"
    assert erg.check_part_handling(
        mass_kg=3, install_orientation="overhead", has_guide_feature=True,
        critical_guided_stroke_mm=45,
    )["status"] == "INCONCLUSIVE"
    assert erg.check_part_handling(
        mass_kg=3, withdrawal_stroke_mm=120, available_clearance_mm=95,
    )["status"] == "FAIL"
    assert erg.check_part_handling(
        mass_kg=3, withdrawal_stroke_mm=120, available_clearance_mm=150,
        attached_tethers=[{"id": "sensor_lead", "slack_mm": 40, "unmated_before_move": False, "min_service_margin_mm": 25}],
    )["status"] == "FAIL"
    assert erg.check_part_handling(
        mass_kg=3, withdrawal_stroke_mm=120, available_clearance_mm=150,
        attached_tethers=[{"id": "sensor_lead", "slack_mm": 40, "unmated_before_move": True}],
    )["status"] == "PASS"
    assert erg.check_part_handling(
        mass_kg=25, has_lifting_provision=True, lifting_provision_type="swivel_hoist_ring",
        lifting_wll_kg=100, lifting_point_count=2, lift_point_z_mm=80, cog_z_mm=100,
    )["status"] == "FAIL"

    # component_library + deduplicated hull_vertices_mm
    r_cog = erg.check_cog_stability(
        support_polygon_mm=[[-100, -100], [100, -100], [100, 100], [-100, 100]],
        component_library={
            "base": {"mass_kg": 10, "cog_mm": [0, 0, 20]},
            "cover": {"mass_kg": 2, "cog_mm": [0, 0, 80]},
        },
        states=[
            {"name": "assembled", "components": ["base", {"ref": "cover"}]},
            {"name": "tilted_stand", "support_polygon_mm": [[-80, -80], [80, -80], [80, 80], [-80, 80]], "components": ["base"]},
        ],
    )
    assert r_cog["status"] == "PASS"
    assert r_cog["states"][0]["uses_default_hull"] is True and "hull_vertices_mm" not in r_cog["states"][0]
    assert r_cog["states"][1]["uses_default_hull"] is False and "hull_vertices_mm" in r_cog["states"][1]


def test_v040_cots_multimode_asymmetric_margin_self_attested_warn_and_interlocks(tmp_path):
    # B6: asymmetric margin_required applies ONLY to T_max_K, never shifts T_min_K
    r_asym = cec.check_cots_envelope({
        "operating_envelope": {"T_min_K": 200, "T_max_K": 340},
        "items": [{
            "id": "S1", "part_number": "PN-1", "verified": True, "source_type": "primary_datasheet",
            "datasheet_source": "DS", "rated": {"T_min_K": 200, "T_max_K": 350},
            "margin_required": {"T_max_K": 10},
        }],
    }, allow_self_attested=True)
    assert r_asym["status"] == "PASS"

    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_envelope": {"T_max_K": 300},
            "items": [{
                "id": "S1", "part_number": "PN-1", "verified": True, "source_type": "primary_datasheet",
                "datasheet_source": "DS", "rated": {"T_max_K": 350},
                "margin_required": {"T_K": 5, "T_max_K": 10},
            }],
        })

    # Multi-mode operating_modes + rated_survival vs active rated
    mode_spec = {
        "operating_modes": [
            {"name": "run", "T_max_K": 330},
            {"name": "bakeout", "T_max_K": 395, "inactive_items": ["S_PASSIVE"]},
        ],
        "items": [{
            "id": "S_PASSIVE", "part_number": "PN-2", "verified": True, "source_type": "primary_datasheet",
            "datasheet_source": "DS", "rated": {"T_max_K": 350}, "rated_survival": {"T_max_K": 400},
        }],
    }
    assert cec.check_cots_envelope(mode_spec, allow_self_attested=True)["status"] == "PASS"
    mode_spec_fail = json.loads(json.dumps(mode_spec))
    mode_spec_fail["operating_modes"][1]["T_max_K"] = 410
    assert cec.check_cots_envelope(mode_spec_fail, allow_self_attested=True)["status"] == "FAIL"

    # Strict part_number + evidence_quote match vs mismatch
    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_envelope": {"V_max_V": 12},
            "items": [{"id": "X", "part_number": None, "verified": True, "source_type": "primary_datasheet", "datasheet_source": "DS", "rated": {"V_max_V": 24}}],
        })
    assert cec.check_cots_envelope({
        "operating_envelope": {"V_max_V": 12},
        "items": [{"id": "X", "verified": True, "source_type": "primary_datasheet", "datasheet_source": "DS", "rated": {"V_max_V": 24}}],
    })["status"] == "INCONCLUSIVE"

    import hashlib as _hl
    ds_p = tmp_path / "ds.txt"
    ds_p.write_text("Rated Supply Voltage: 24 V DC max\n", encoding="utf-8")
    ds_sha = _hl.sha256(ds_p.read_bytes()).hexdigest()
    q_spec = {
        "operating_envelope": {"V_max_V": 12},
        "items": [{
            "id": "Q1", "part_number": "PN-Q1", "verified": True, "source_type": "primary_datasheet",
            "datasheet_source": "DS", "evidence_file": ds_p.name, "evidence_sha256": ds_sha,
            "evidence_quote": "24 V DC max", "rated": {"V_max_V": 24},
        }],
    }
    assert cec.check_cots_envelope(q_spec, base_dir=tmp_path)["status"] == "PASS"
    q_bad = json.loads(json.dumps(q_spec))
    q_bad["items"][0]["evidence_quote"] = "48 V DC max"
    assert cec.check_cots_envelope(q_bad, base_dir=tmp_path)["status"] == "FAIL"

    # Tabular IEC 60204-1 safety_interlocks validation
    base_il = {
        "operating_envelope": {"V_max_V": 12},
        "items": [{
            "id": "K1", "part_number": "PN-K1", "verified": True, "source_type": "primary_datasheet",
            "datasheet_source": "DS", "evidence_file": ds_p.name, "evidence_sha256": ds_sha, "rated": {"V_max_V": 24},
        }],
        "safety_interlocks": [
            {"id": "ES1", "function_type": "estop", "stop_category": 1, "reset_initiates_restart": False, "physical_actuator_id": "KM1"},
            {"id": "NS1", "function_type": "normal_stop", "stop_category": 2, "separate_from_estop": True, "physical_actuator_id": "VFD1"},
            {"id": "LF1", "function_type": "operating_trip", "modes_armed": ["startup", "run"], "narrow_band": True, "startup_permissive": "pump_running_aux", "physical_actuator_id": "KM2"},
        ],
    }
    assert cec.check_cots_envelope(base_il, base_dir=tmp_path)["status"] == "PASS"
    il_cat2 = json.loads(json.dumps(base_il))
    il_cat2["safety_interlocks"][0]["stop_category"] = 2
    assert cec.check_cots_envelope(il_cat2, base_dir=tmp_path)["status"] == "FAIL"
    il_deadlock = json.loads(json.dumps(base_il))
    del il_deadlock["safety_interlocks"][2]["startup_permissive"]
    assert cec.check_cots_envelope(il_deadlock, base_dir=tmp_path)["status"] == "FAIL"


def test_v040_ssot_antitautology_hierarchy_ledger_ranges_and_registry(tmp_path):
    import hashlib as _hl
    step_f = tmp_path / "asm.step"
    step_f.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    step_sha = _hl.sha256(step_f.read_bytes()).hexdigest()

    meta_f = tmp_path / "build_meta.json"
    meta_f.write_text(json.dumps({"step_sha256": step_sha, "summary": {"part_count": 2}}), encoding="utf-8")
    meta_sha = _hl.sha256(meta_f.read_bytes()).hexdigest()

    mp_f = tmp_path / "mass_props.json"
    mp_f.write_text(json.dumps({
        "step_sha256": step_sha, "total_mass_kg": 1.0, "total_solid_count": 1,
        "parts": {"P1": {"mass_kg": 1.0, "solid_count": 1}},
    }), encoding="utf-8")
    mp_sha = _hl.sha256(mp_f.read_bytes()).hexdigest()

    bom_csv = tmp_path / "bom.csv"
    bom_csv.write_text("part_number,qty,material\nP1,1,Al 6061-T6\nR1,4,Pt100\n", encoding="utf-8")

    reg = {
        "standards": {
            "STD-MOCK-100:2005": {"status": "withdrawn", "superseded_by": "STD-MOCK-100:2022"},
            "STD-MOCK-200:2022": {"status": "active", "min_size_mm": 6, "max_size_mm": 24, "allowed_materials": ["Al 6061-T6", "SS 304"]},
        }
    }

    pkg = {
        "document_header": {"doc_id": "D-1", "revision": "A", "owner": "Test"},
        "source_artifacts": {
            "cad_step": {"path": step_f.name, "sha256": step_sha},
            "build_meta": {
                "path": meta_f.name, "sha256": meta_sha,
                "upstream_step_sha256_path": "step_sha256",
                "extract_checks": [{"json_path": "summary.part_count", "expected": 2}],
            },
            "mass_props": {"path": mp_f.name, "sha256": mp_sha, "cad_mass_props_sync": True},
        },
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1, "material": "Al 6061-T6"}],
        "bom_items": [
            {
                "part_number": "P1", "balloon": "1", "drawing_id": "DWG-1", "qty": 1,
                "mass_each_kg": 1, "material": "Al 6061-T6", "cad_status": "modeled",
                "definition_type": "detail_drawing", "standard_ref": "STD-MOCK-200:2022", "governing_size_mm": 10,
            },
            {
                "part_number": "R1", "balloon": "2", "drawing_id": "DWG-1", "qty": 4,
                "mass_each_kg": Decimal("0.01"), "material": "Pt100", "cad_status": "unmodeled_discrete",
                "requires_designator": True, "definition_type": "cots_or_standard",
            },
        ],
        "drawing_callouts": [
            {"drawing_id": "DWG-1", "balloon": "1", "part_number": "P1", "qty": 1, "material": "Al 6061-T6"},
            {"drawing_id": "DWG-1", "balloon": "2", "part_number": "R1", "qty": 4, "material": "Pt100"},
        ],
        "assembly_drawings": ["DWG-1"],
        "schematic_designators": [
            {"designator": "EK4.1–EK4.4", "part_number": "R1", "scope": "product"},
            {"designator": "PSU1", "part_number": "EXT-PSU", "scope": "external_support"},
        ],
        "bom_designators": [{"designator": "EK4.1-EK4.4", "part_number": "R1", "scope": "product"}],
        "mass_ledger": {"unmodeled_discrete_kg": Decimal("0.04"), "title_block_mass_kg": Decimal("1.04")},
        "declared_total_mass_kg": Decimal("1.04"),
    }
    r_ok = ssot.check_ssot_consistency(pkg, base_dir=tmp_path, require_source_artifacts=True, bom_csv_path=bom_csv, standards_registry=reg)
    assert r_ok["status"] == "PASS", r_ok

    # 1) External BOM CSV drift -> FAIL
    bom_csv_bad = tmp_path / "bom_bad.csv"
    bom_csv_bad.write_text("part_number,qty,material\nP1,2,Al 6061-T6\nR1,4,Pt100\n", encoding="utf-8")
    assert ssot.check_ssot_consistency(pkg, base_dir=tmp_path, bom_csv_path=bom_csv_bad)["status"] == "FAIL"

    # 2) Stale upstream STEP hash & cad_mass_props_sync drift -> FAIL
    import copy as _copy
    meta_stale = tmp_path / "build_meta_stale.json"
    meta_stale.write_text(json.dumps({"step_sha256": "f" * 64, "summary": {"part_count": 2}}), encoding="utf-8")
    pkg_stale = _copy.deepcopy(pkg)
    pkg_stale["source_artifacts"]["build_meta"]["path"] = meta_stale.name
    pkg_stale["source_artifacts"]["build_meta"]["sha256"] = _hl.sha256(meta_stale.read_bytes()).hexdigest()
    assert ssot.check_ssot_consistency(pkg_stale, base_dir=tmp_path)["status"] == "FAIL"

    # 3) Non-initial revision without --baseline -> INCONCLUSIVE; with initial_release=True -> PASS
    pkg_rev2 = _copy.deepcopy(pkg)
    pkg_rev2["document_header"]["revision"] = "2"
    assert ssot.check_ssot_consistency(pkg_rev2, base_dir=tmp_path)["status"] == "INCONCLUSIVE"
    assert ssot.check_ssot_consistency(pkg_rev2, base_dir=tmp_path, initial_release=True)["status"] == "PASS"

    # 4) Empty assembly_drawings sheet, inline_bom_dimensions missing dims, mass_ledger drift, port/route, withdrawn std -> FAIL
    pkg_empty_dwg = _copy.deepcopy(pkg)
    pkg_empty_dwg["assembly_drawings"].append("DWG-BLANK")
    assert ssot.check_ssot_consistency(pkg_empty_dwg, base_dir=tmp_path)["status"] == "FAIL"

    pkg_inline = _copy.deepcopy(pkg)
    pkg_inline["bom_items"][0]["definition_type"] = "inline_bom_dimensions"
    assert ssot.check_ssot_consistency(pkg_inline, base_dir=tmp_path)["status"] == "FAIL"

    pkg_std = _copy.deepcopy(pkg)
    pkg_std["bom_items"][0]["standard_ref"] = "STD-MOCK-100:2005"
    assert ssot.check_ssot_consistency(pkg_std, base_dir=tmp_path, standards_registry=reg)["status"] == "FAIL"

    pkg_ports = _copy.deepcopy(pkg)
    pkg_ports["bom_items"].append({
        "part_number": "CBL-1", "balloon": "3", "drawing_id": "DWG-1", "qty": 2, "uom": "m",
        "material": "PTFE Wire", "cad_status": "bulk_consumable", "definition_type": "cots_or_standard",
    })
    pkg_ports["drawing_callouts"].append({
        "drawing_id": "DWG-1", "balloon": "3", "part_number": "CBL-1", "qty": 2, "uom": "m", "material": "PTFE Wire",
    })
    pkg_ports["port_connections"] = [{"manifold_or_connector_id": "J1", "port_capacity": 2, "connected_ids": ["A", "B", "C"]}]
    pkg_ports["routed_lengths"] = [{"part_number": "CBL-1", "routed_length_m": 3, "min_slack_factor": Decimal("1.1")}]
    r_pr = ssot.check_ssot_consistency(pkg_ports, base_dir=tmp_path)
    assert r_pr["status"] == "FAIL" and len(r_pr["discrepancies"]["ports_and_routing"]) == 2


def test_v040_cad_disconnected_solids_globs_group_sweep_probes_and_mass_props():
    be = _require_occt()

    # 1) Automatic disconnected_solids gate + allow_multisolid_parts glob exemption
    split_part = be.fuse(be.make_box(10, 10, 10, (0, 0, 0)), be.make_box(10, 10, 10, (30, 0, 0)))
    r_disc = cda.audit_assembly({"split_bracket": split_part}, {"allow_static_only": True}, be)
    assert r_disc["status"] == "FAIL" and r_disc["disconnected_solids"]["status"] == "FAIL"
    r_disc_ok = cda.audit_assembly(
        {"split_bracket": split_part},
        {"allow_static_only": True, "allow_multisolid_parts": ["split_*"]},
        be,
    )
    assert r_disc_ok["status"] == "PASS" and r_disc_ok["disconnected_solids"]["status"] == "PASS"

    # 2) Glob masks + group subassembly sweep + new 3D tool probes (stepped_cylinder, line_segment_cylinder, full_revolution)
    base = be.make_box(80, 80, 10, (0, 0, 0))
    bolt_1 = be.make_cylinder((20, 20, 10), (0, 0, 1), 3.0, 10.0)
    bolt_2 = be.make_cylinder((60, 20, 10), (0, 0, 1), 3.0, 10.0)
    wall = be.make_box(10, 30, 35, (32, 5, 10))  # clears bolt_1 shank, hits wide stepped chuck & full-rev arm!
    shapes = {"base": base, "bolt_1": bolt_1, "bolt_2": bolt_2, "wall": wall}

    r_probes = cda.audit_assembly(
        shapes,
        {
            "ground_parts": ["base"],
            "assembly_steps": [
                {"part": "base", "distance_mm": 0.0},
                {"part": "wall", "distance_mm": 0.0},
                {"id": "bolt_pair", "parts": ["bolt_*"], "approach_vector": [0, 0, 1], "distance_mm": 30.0, "step_mm": 10.0},
            ],
            "tool_checks": [
                {
                    "id": "stepped_driver",
                    "kind": "stepped_cylinder",
                    "origin_mm": [20, 20, 20],
                    "axis": [0, 0, 1],
                    "segments": [
                        {"length_mm": 10.0, "radius_mm": 4.0},
                        {"length_mm": 20.0, "radius_mm": 16.0},
                    ],
                    "ignore_parts": ["bolt_*"],
                },
                {
                    "id": "diag_probe",
                    "kind": "line_segment_cylinder",
                    "start_mm": [20, 20, 25],
                    "end_mm": [50, 20, 25],
                    "radius_mm": 3.0,
                    "ignore_parts": ["bolt_*"],
                },
                {
                    "id": "spin_360",
                    "kind": "full_revolution",
                    "pivot_mm": [20, 20, 25],
                    "axis": [0, 0, 1],
                    "inner_radius_mm": 4.0,
                    "outer_radius_mm": 20.0,
                    "thickness_mm": 6.0,
                    "axial_travel_mm": 4.0,
                    "ignore_parts": ["bolt_*"],
                },
            ],
        },
        be,
    )
    assert r_probes["trajectory_sweep"][2]["status"] == "PASS"
    assert [tc["status"] for tc in r_probes["tool_checks"]] == ["FAIL", "FAIL", "FAIL"]

    # Zero-match glob fails closed
    with pytest.raises(ValueError):
        cda.audit_assembly(shapes, {"allow_static_only": True, "ground_parts": ["nonexistent_*"]}, be)

    # 3) export_mass_properties exact B-Rep CoG on L-shaped solid (differs from bbox midpoint!)
    l_shape = be.fuse(be.make_box(40, 10, 10, (0, 0, 0)), be.make_box(10, 40, 10, (0, 0, 0)))
    mp = cda.export_mass_properties({"L_bracket": l_shape}, be, densities_kg_m3={"L_bracket": 2700.0})
    part_mp = mp["parts"]["L_bracket"]
    # Volume = 40*10*10 + 10*30*10 = 7000 mm^3; true centroid X = (4000*20 + 3000*5)/7000 = 13.571 mm (bbox mid = 20.0!)
    assert abs(part_mp["volume_mm3"] - 7000.0) < 1e-2
    assert abs(part_mp["cog_mm"][0] - (95.0 / 7.0)) < 1e-2
    assert abs(part_mp["cog_mm"][0] - 20.0) > 5.0
    assert part_mp["solid_count"] == 1
    assert "L_bracket" in mp["ergonomics_component_library"]


def test_v040_cad_freecad_duplicate_labels_no_isok201_mutation(tmp_path):
    be = _require_occt()
    step_p = tmp_path / "isok_dup.step"
    if be.name == "freecad":
        FC, Part, Import = be.FreeCAD, be.Part, be.Import
        doc = FC.newDocument("isok_export")
        p_doc = FC.ParamGet("User parameter:BaseApp/Preferences/Document")
        orig = p_doc.GetBool("DuplicateLabels", False)
        try:
            p_doc.SetBool("DuplicateLabels", True)
            o1 = doc.addObject("Part::Feature", "a")
            o1.Label = "ISOK200"
            o1.Shape = Part.makeBox(10, 10, 10, FC.Vector(0, 0, 0))
            o2 = doc.addObject("Part::Feature", "b")
            o2.Label = "ISOK200"
            o2.Shape = Part.makeBox(10, 10, 10, FC.Vector(30, 0, 0))
            doc.recompute()
            Import.export([o1, o2], str(step_p))
        finally:
            p_doc.SetBool("DuplicateLabels", orig)
            FC.closeDocument(doc.Name)
    else:
        import build123d as b3d

        b1 = b3d.Solid.make_box(10, 10, 10)
        b1.label = "ISOK200"
        b2 = b3d.Solid.make_box(10, 10, 10).locate(b3d.Location((30, 0, 0)))
        b2.label = "ISOK200"
        asm = b3d.Compound(children=[b1, b2])
        b3d.export_step(asm, str(step_p))

    loaded = be.load_step(step_p)
    assert sorted(loaded.keys()) == ["ISOK200", "ISOK200__2"], loaded.keys()
    assert "ISOK201" not in loaded


# ===========================================================================
# 8. v0.4.1 P0/P1 regression tests (Astra 6.3 review hardening)
# ===========================================================================


def test_v041_cad_group_stage_trivial_sweep_overlap_support_thin_plate_and_full_rev(tmp_path):
    be = _require_occt()

    # G1: stage_after_part on member 0 of a simultaneous group step MUST still include member 1!
    base = be.make_box(60, 60, 10, (0, 0, 0))
    bolt_a = be.make_cylinder((15, 15, 10), (0, 0, 1), 3.0, 10.0)
    blocker_b = be.make_box(12, 12, 20, (10, 10, 22))  # directly blocks tool above bolt_a!
    r_g1 = cda.audit_assembly(
        {"base": base, "bolt_a": bolt_a, "blocker_b": blocker_b},
        {
            "ground_parts": ["base"],
            "assembly_steps": [
                {"part": "base", "distance_mm": 0.0},
                {"id": "pair", "parts": ["bolt_a", "blocker_b"], "approach_vector": [0, 0, 1], "distance_mm": 30.0, "step_mm": 10.0},
            ],
            "tool_checks": [{
                "id": "sock_a", "kind": "cylinder",
                "origin_mm": [15, 15, 20], "axis": [0, 0, 1], "radius_mm": 4.0, "length_mm": 25.0,
                "stage_after_part": "bolt_a", "ignore_parts": ["bolt_a"],
            }],
        },
        be,
    )
    assert r_g1["tool_checks"][0]["status"] == "FAIL"
    assert r_g1["status"] == "FAIL"

    # G2: trivial distance_mm=0 / whole-assembly '*' / all-ground / omitted-ground bypasses MUST fail closed!
    r_g2 = cda.audit_assembly(
        {"base": base, "bolt_a": bolt_a},
        {
            "ground_parts": ["base"],
            "assembly_steps": [{"id": "cheat", "parts": ["*"], "distance_mm": 0.0}],
        },
        be,
    )
    assert r_g2["status"] == "INCONCLUSIVE" and r_g2["partial_audit"] is True
    # B2-1: ground_parts=["*"] with 0-distance sweep on multi-part assembly -> INCONCLUSIVE
    r_g2_allg = cda.audit_assembly(
        {"base": base, "bolt_a": bolt_a},
        {"ground_parts": ["*"], "assembly_steps": [{"parts": ["*"], "distance_mm": 0.0}]},
        be,
    )
    assert r_g2_allg["status"] == "INCONCLUSIVE" and r_g2_allg["partial_audit"] is True
    # B2-2: omitted ground_parts + multiple 0-distance steps + 1 clean positive step -> INCONCLUSIVE (not PASS!)
    bolt_c = be.make_cylinder((45, 45, 10), (0, 0, 1), 3.0, 10.0)
    r_g2_nog = cda.audit_assembly(
        {"base": base, "blocker_b": blocker_b, "bolt_c": bolt_c},
        {
            "assembly_steps": [
                {"part": "base", "distance_mm": 0.0},
                {"part": "blocker_b", "distance_mm": 0.0},
                {"part": "bolt_c", "approach_vector": [0, 0, 1], "distance_mm": 20.0},
            ]
        },
        be,
    )
    assert r_g2_nog["status"] == "INCONCLUSIVE" and r_g2_nog["partial_audit"] is True
    # B2-3: omitted ground_parts + single "*" group with distance_mm=10 -> INCONCLUSIVE
    r_g2_star = cda.audit_assembly(
        {"base": base, "bolt_a": bolt_a},
        {"assembly_steps": [{"parts": ["*"], "approach_vector": [0, 0, 1], "distance_mm": 10.0}]},
        be,
    )
    assert r_g2_star["status"] == "INCONCLUSIVE" and r_g2_star["partial_audit"] is True

    # G3: pre-existing allowed static overlap MUST NOT prove geometric contact support without explicit bearing_mechanism
    plug = be.make_cylinder((30, 30, 5), (0, 0, 1), 3.0, 10.0)  # overlaps base Z=0..10 by 5 mm
    r_g3_no_mech = cda.audit_assembly(
        {"base": base, "plug": plug},
        {
            "ground_parts": ["base"],
            "allowed_interferences": [{"parts": ["base", "plug"], "reason": "schematic thread overlap", "allow_during_sweep": True}],
            "assembly_steps": [
                {"part": "base", "distance_mm": 0.0},
                {"part": "plug", "approach_vector": [0, 0, 1], "distance_mm": 20.0, "step_mm": 10.0},
            ],
            "support_checks": [{"part": "plug", "supported_by": ["base"], "drop_axis": [0, 0, -1]}],
        },
        be,
    )
    assert r_g3_no_mech["support_checks"][0]["status"] == "FAIL"
    assert r_g3_no_mech["status"] == "FAIL"

    r_g3_with_mech = cda.audit_assembly(
        {"base": base, "plug": plug},
        {
            "ground_parts": ["base"],
            "allowed_interferences": [{"parts": ["base", "plug"], "reason": "schematic thread overlap", "allow_during_sweep": True}],
            "assembly_steps": [
                {"part": "base", "distance_mm": 0.0},
                {"part": "plug", "approach_vector": [0, 0, 1], "distance_mm": 20.0, "step_mm": 10.0},
            ],
            "support_checks": [{
                "part": "plug", "supported_by": ["base"], "drop_axis": [0, 0, -1],
                "bearing_mechanism": "threaded_fastener", "verification_ref": "tol.json#m6_tap",
            }],
        },
        be,
    )
    assert r_g3_with_mech["support_checks"][0]["status"] == "PASS"

    # G4: thin 0.02 mm shim supporting a block (gap 0.005 mm) MUST NOT be skipped by settling probes!
    shim = be.make_box(40, 40, 0.02, (0, 0, 0))
    block = be.make_box(10, 10, 10, (15, 15, 0.025))
    r_g4 = cda.audit_assembly(
        {"shim": shim, "block": block},
        {
            "ground_parts": ["shim"],
            "assembly_steps": [
                {"part": "shim", "distance_mm": 0.0},
                {"part": "block", "approach_vector": [0, 0, 1], "distance_mm": 10.0, "step_mm": 5.0},
            ],
            "support_checks": [{
                "part": "block", "supported_by": ["shim"], "drop_axis": [0, 0, -1], "max_settling_mm": 0.1,
            }],
        },
        be,
    )
    assert r_g4["support_checks"][0]["status"] == "PASS" and r_g4["support_checks"][0]["drop_blocked"] is True

    # P1-5a: full_revolution sweeps axial_travel_mm strictly along +axis (pivot at Z=20, thickness=6, travel=10 -> Z=[17, 33])
    # Obstacle at Z=[10, 16] (-axis side, missed!) vs obstacle at Z=[29, 32] (+axis side, HIT!)
    obs_neg = be.make_box(10, 10, 6, (25, 0, 10))
    obs_pos = be.make_box(10, 10, 3, (25, 0, 29))
    r_p15a = cda.audit_assembly(
        {"base": base, "obs_neg": obs_neg, "obs_pos": obs_pos},
        {
            "allow_static_only": True,
            "tool_checks": [
                {
                    "id": "rev_neg_clear", "kind": "full_revolution",
                    "pivot_mm": [20, 5, 20], "axis": [0, 0, 1],
                    "inner_radius_mm": 4.0, "outer_radius_mm": 20.0,
                    "thickness_mm": 6.0, "axial_travel_mm": 10.0,
                    "ignore_parts": ["base", "obs_pos"],
                },
                {
                    "id": "rev_pos_hit", "kind": "full_revolution",
                    "pivot_mm": [20, 5, 20], "axis": [0, 0, 1],
                    "inner_radius_mm": 4.0, "outer_radius_mm": 20.0,
                    "thickness_mm": 6.0, "axial_travel_mm": 10.0,
                    "ignore_parts": ["base", "obs_neg"],
                },
            ],
        },
        be,
    )
    assert r_p15a["tool_checks"][0]["status"] == "PASS"
    assert r_p15a["tool_checks"][1]["status"] == "FAIL"

    # G5 / B1: corrupt STEP over subprocess pipe MUST emit strictly valid JSON on stdout (no C++ ANSI bleed!)
    bad_step = tmp_path / "corrupt.step"
    bad_step.write_text("NOT STEP AT ALL\n", encoding="utf-8")
    p_corrupt = subprocess.run(
        [sys.executable, str(SCRIPTS / "cad_dfa_audit.py"), "--step", str(bad_step), "--export-mass-props", "--json"],
        capture_output=True, text=True,
    )
    assert p_corrupt.returncode in (1, 64)
    corrupt_json = json.loads(p_corrupt.stdout)
    assert corrupt_json["schema_version"] == "1.0" and corrupt_json["status"] in ("INCONCLUSIVE", "USAGE_ERROR")

    # O1: thin 0.01 mm stepped ledge next to a closer lateral guide wall caught via continuous drop-prism fallback
    stepped_sup = be.fuse(be.make_box(10, 10, 0.01, (0, 0, 0)), be.make_box(2, 10, 15, (10.005, 0, 0)))
    drop_blk = be.make_box(10, 10, 10, (0, 0, 0.048))  # dz=0.038 to shim, dx=0.005 to lateral wall!
    r_o1 = cda.audit_assembly(
        {"sup": stepped_sup, "blk": drop_blk},
        {
            "ground_parts": ["sup"],
            "assembly_steps": [
                {"part": "sup", "distance_mm": 0.0},
                {"part": "blk", "approach_vector": [0, 0, 1], "distance_mm": 10.0, "step_mm": 5.0},
            ],
            "support_checks": [{
                "part": "blk", "supported_by": ["sup"], "drop_axis": [0, 0, -1], "max_settling_mm": 1.0,
            }],
        },
        be,
    )
    assert r_o1["support_checks"][0]["status"] == "PASS" and r_o1["support_checks"][0]["drop_blocked"] is True

    # G5: literal bracket part name "Part[1]" matches literally (not as glob!); overlapping clearance_profiles rejected
    r_g5_lit = cda.audit_assembly(
        {"Part[1]": base},
        {"allow_static_only": True, "ground_parts": ["Part[1]"]},
        be,
    )
    assert r_g5_lit["status"] == "PASS"
    with pytest.raises(ValueError):
        cda.audit_assembly(
            {"base": base},
            {"clearance_profiles": [{
                "id": "bad", "group_a": ["base"], "group_b": ["base"],
                "axis": "z", "z_min_mm": 0, "z_max_mm": 10, "step_mm": 5, "min_required_gap_mm": 1.0,
            }]},
            be,
        )


def test_v041_tolerance_p0_p1_regressions_and_new_cli_subcommands():
    # T1: blind-tap rejects optimistic manual thread_engagement_min_mm when bolted stack yields only 2 mm < 6 mm
    r_t1 = tbc.check_blind_tap(
        part_thickness_min_mm=20, drill_depth_min_mm=12, drill_depth_max_mm=12,
        nominal_dia_mm=6, tap_drill_dia_mm=5, pitch_mm=1, tap_chamfer_form="C",
        bolt_length_min_mm=12, bolt_length_max_mm=12,
        clamped_stack_min_mm=10, clamped_stack_max_mm=10,
        thread_engagement_min_mm=8,
    )
    assert r_t1["status"] == "FAIL"

    # T2: contradictory clear_dist_lc_mm > edge_dist - d/2 raises ValueError; force_n without allowable -> INCONCLUSIVE
    with pytest.raises(ValueError):
        tbc.check_bearing_wall(
            t_min_mm=5, bearing_mode="projected_cylinder", d_proj_mm=10,
            edge_dist_mm=15, clear_dist_lc_mm=Decimal("12.0"), force_n=32000, f_u_mpa=300,
        )
    r_t2_inc = tbc.check_bearing_wall(t_min_mm=5, d_inner_mm=20, force_n=5000, bearing_mode="annular")
    assert r_t2_inc["status"] == "INCONCLUSIVE"

    # T3: O-ring draft angle tapers effective bottom width (can push fill > 85% -> FAIL)
    r_no_draft = tbc.check_oring_groove(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("4.60"), groove_width_max_mm=Decimal("4.95"),
        groove_corner_radius_max_mm=Decimal("0.4"),
    )
    r_draft = tbc.check_oring_groove(
        cs_nom_mm=Decimal("3.53"), cs_tol_mm=Decimal("0.10"),
        groove_depth_min_mm=Decimal("2.65"), groove_depth_max_mm=Decimal("2.75"),
        groove_width_min_mm=Decimal("4.60"), groove_width_max_mm=Decimal("4.95"),
        groove_corner_radius_max_mm=Decimal("0.4"), draft_deg=Decimal("10.0"),
    )
    assert r_draft["fill_max_pct"] > r_no_draft["fill_max_pct"]

    # T4: check_bolt_torque preset_info reflects overridden effective dimensions
    r_t4 = tbc.check_bolt_torque(
        iso_metric_preset="M6", pitch_mm=Decimal("0.75"), d_km_mm=Decimal("9.5"),
        torque_nm=6, tool_min_nm=2, tool_max_nm=10,
        mu_thread_min=Decimal("0.12"), mu_thread_max=Decimal("0.16"),
        mu_head_min=Decimal("0.12"), mu_head_max=Decimal("0.16"),
        proof_strength_mpa=830,
    )
    assert r_t4["iso_metric_preset"]["pitch_mm"] == 0.75 and r_t4["iso_metric_preset"]["d_km_mm"] == 9.5

    # T5 / P0-G3: typo in stack_arrangement rejected with ValueError
    with pytest.raises(ValueError, match="stack_arrangement"):
        tbc.check_fastener_and_spring_stack(
            spring_kind="disc_din2092", spring_od_mm=8, spring_id_mm=Decimal("4.2"),
            spring_thickness_mm=Decimal("0.4"), spring_free_height_mm=Decimal("0.6"),
            work_deflection_mm=Decimal("0.1"), stack_arrangement="<<>> ",
        )

    # P1-5c: DIN 2093 OD outside built-in subset returns INCONCLUSIVE (never PASS!)
    r_p15c = tbc.check_fastener_and_spring_stack(
        catalog_standard="DIN_2093", din_2093_series="A", spring_od_mm=125, spring_thickness_mm=Decimal("0.001"),
    )
    assert r_p15c["status"] == "INCONCLUSIVE"

    # T5 / B6 DIN 2092 force consistency: A8 at s=0.15 mm computes ~209.6 N (claiming 10 N -> FAIL),
    # and s=0 mm computes 0 N (claiming 150 N -> FAIL)!
    r_force_mis = tbc.check_fastener_and_spring_stack(
        spring_kind="disc_din2092", spring_od_mm=8, spring_id_mm=Decimal("4.2"),
        spring_thickness_mm=Decimal("0.4"), spring_free_height_mm=Decimal("0.6"),
        work_deflection_mm=Decimal("0.15"), applied_force_max_n=10,
    )
    assert r_force_mis["status"] == "FAIL"
    r_force_zero = tbc.check_fastener_and_spring_stack(
        spring_kind="disc_din2092", spring_od_mm=8, spring_id_mm=Decimal("4.2"),
        spring_thickness_mm=Decimal("0.4"), spring_free_height_mm=Decimal("0.6"),
        work_deflection_mm=0, applied_force_max_n=150,
    )
    assert r_force_zero["status"] == "FAIL"

    # T6: interference pin fits never produce negative angular play
    r_t6 = tbc.check_pin_locating(
        pin_a_dia_min_mm=Decimal("6.010"), pin_a_dia_max_mm=Decimal("6.020"),
        hole_a_dia_min_mm=Decimal("5.990"), hole_a_dia_max_mm=Decimal("6.000"),
        pin_b_dia_min_mm=Decimal("6.010"), pin_b_dia_max_mm=Decimal("6.020"),
        hole_b_dia_min_mm=Decimal("5.990"), hole_b_dia_max_mm=Decimal("6.000"),
        center_distance_mm=100, combined_pos_mismatch_mm=0, removable_side=False, pin_b_kind="round",
    )
    assert r_t6["status"] == "PASS" and r_t6["angular_repeatability_mrad"] == 0.0

    # P2 CLI: fastener-spring-stack and pin-locating subcommands work directly
    p_fs = subprocess.run(
        [sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"), "fastener-spring-stack",
         "--catalog-standard", "ISO_4762", "--iso-metric-size", "M6", "--bolt-length", "20", "--json"],
        capture_output=True, text=True,
    )
    assert p_fs.returncode == 0 and json.loads(p_fs.stdout)["status"] == "PASS"
    p_pl = subprocess.run(
        [sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"), "pin-locating",
         "--pin-a-min", "9.985", "--pin-a-max", "9.995",
         "--hole-a-min", "10.000", "--hole-a-max", "10.015",
         "--pin-b-min", "9.985", "--pin-b-max", "9.995",
         "--hole-b-min", "10.000", "--hole-b-max", "10.015",
         "--center-distance", "100", "--pin-b-kind", "diamond", "--diamond-land-width", "2.5",
         "--combined-pos-mismatch", "0.01", "--json"],
        capture_output=True, text=True,
    )
    assert p_pl.returncode == 0 and json.loads(p_pl.stdout)["status"] == "PASS"


def test_v041_ergonomics_dfm_cots_and_ssot_p0_p1_regressions(tmp_path):
    # E1: bare has_lifting_provision=True without WLL on 16 kg carry or 6 kg guided overhead MUST be INCONCLUSIVE (not PASS!)
    assert erg.check_part_handling(part_id="P1", mass_kg=16, has_lifting_provision=True)["status"] == "INCONCLUSIVE"
    assert erg.check_part_handling(
        part_id="P2", mass_kg=6, install_orientation="overhead",
        has_guide_feature=True, guide_engagement_mm=15, critical_guided_stroke_mm=10,
        has_lifting_provision=True,
    )["status"] == "INCONCLUSIVE"
    # Fixed eyebolt >45 deg still FAILs even without WLL
    assert erg.check_part_handling(
        part_id="P3", mass_kg=25, has_lifting_provision=True, lifting_provision_type="eyebolt_fixed",
        lifting_point_count=2, sling_angle_deg=60,
    )["status"] == "FAIL"

    # E2: min_tip_sf < 1 and required_jack_sf < 1 rejected
    with pytest.raises(ValueError):
        erg.check_cog_stability(
            support_polygon_mm=[(0, 0), (100, 0), (100, 100), (0, 100)],
            states=[{"name": "s", "components": [{"name": "m", "mass_kg": 10, "cog_mm": [50, 50, 50]}]}],
            min_tip_sf=Decimal("0.5"),
        )
    with pytest.raises(ValueError):
        erg.check_disassembly_force(estimated_breakaway_force_n=200, required_jack_sf=Decimal("0.5"))

    # E3: sealing_land_protected=False with pry slots fails even when breakaway <= manual_pull_limit
    assert erg.check_disassembly_force(
        estimated_breakaway_force_n=100, has_pry_slots=True, sealing_land_protected=False,
    )["status"] == "FAIL"

    # D1 / P1-5b / O2: pocket_depth=100, tool_overhang=10 without holder_clearance_verified -> INCONCLUSIVE; False -> FAIL
    r_d1_inc = dfm.check_pocket_tool(pocket_depth_mm=100, corner_radius_mm=4, cutter_dia_mm=6, tool_overhang_mm=10)
    assert r_d1_inc["status"] == "INCONCLUSIVE"
    r_d1_fail = dfm.check_pocket_tool(
        pocket_depth_mm=100, corner_radius_mm=4, cutter_dia_mm=6, tool_overhang_mm=10, holder_clearance_verified=False,
    )
    assert r_d1_fail["status"] == "FAIL"
    r_d1_ok = dfm.check_pocket_tool(
        pocket_depth_mm=100, corner_radius_mm=4, cutter_dia_mm=6, tool_overhang_mm=10, holder_clearance_verified=True,
    )
    assert r_d1_ok["status"] == "PASS"
    p_d1_cli = subprocess.run(
        [sys.executable, str(SCRIPTS / "dfm_inspection_check.py"), "pocket-tool",
         "--pocket-depth", "100", "--corner-radius", "4", "--cutter-dia", "6", "--tool-overhang", "10",
         "--holder-clearance-verified", "true", "--json"],
        capture_output=True, text=True,
    )
    assert p_d1_cli.returncode == 0 and json.loads(p_d1_cli.stdout)["status"] == "PASS"

    # D2 & D3 / O2: one-sided LSL does not invent fake lsl/U TUR; collapsed acceptance_zone is None
    r_d2 = dfm.check_metrology_guardband(lsl=1000, one_sided=True, u_expanded=10, fail_on_low_tur=False)
    assert r_d2["tur"] is None and r_d2["tur_status"] == "not_defined"
    p_d2_cli = subprocess.run(
        [sys.executable, str(SCRIPTS / "dfm_inspection_check.py"), "metrology-guardband",
         "--lsl", "101", "--one-sided", "--u-expanded", "0.5", "--reference-span", "4", "--json"],
        capture_output=True, text=True,
    )
    assert p_d2_cli.returncode == 0 and json.loads(p_d2_cli.stdout)["tur"] == 8.0
    r_d3 = dfm.check_metrology_guardband(lsl=10, usl=Decimal("10.02"), u_expanded=Decimal("0.05"))
    assert r_d3["status"] == "FAIL" and r_d3["acceptance_zone"] is None

    # C1 / P0-G1 / B3: per-item fields CANNOT mask, weaken, or contradict global top-level operating_modes!
    r_c1 = cec.check_cots_envelope({
        "operating_modes": [
            {"name": "bakeout", "T_max_K": 500, "active_items": ["V1"]},
            {"name": "normal", "T_max_K": 300},
        ],
        "items": [{
            "id": "V1", "part_number": "VALVE-1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet",
            "operating": {"T_max_K": 300},
            "operating_modes": [{"name": "normal", "T_max_K": 300}],
            "rated": {"T_max_K": 450}, "rated_survival": {"T_max_K": 600},
        }],
    }, allow_self_attested=True)
    assert r_c1["status"] == "FAIL" and "V1" in r_c1["failed_items"]
    # Relaxing global bakeout T_max_K (500 -> 300) via item.operating_modes raises ValueError
    with pytest.raises(ValueError, match="cannot relax global mode demand"):
        cec.check_cots_envelope({
            "operating_modes": [{"name": "bakeout", "T_max_K": 500}],
            "items": [{
                "id": "V1", "part_number": "VALVE-1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet",
                "operating_modes": [{"name": "bakeout", "T_max_K": 300}],
                "rated": {"T_max_K": 450},
            }],
        }, allow_self_attested=True)
    # Contradicting active_items via inactive_in_modes raises ValueError
    with pytest.raises(ValueError, match="contradicting"):
        cec.check_cots_envelope({
            "operating_modes": [{"name": "bakeout", "T_max_K": 500, "active_items": ["V1"]}],
            "items": [{
                "id": "V1", "part_number": "VALVE-1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet",
                "inactive_in_modes": ["bakeout"],
                "rated": {"T_max_K": 450}, "rated_survival": {"T_max_K": 600},
            }],
        }, allow_self_attested=True)

    # C2 & C3: string active_items rejected; empty override_environments rejected
    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_modes": [{"name": "m1", "active_items": "V1", "T_max_K": 300}],
            "items": [{"id": "V1", "part_number": "P1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {"T_max_K": 400}}],
        }, allow_self_attested=True)
    with pytest.raises(ValueError):
        cec.check_cots_envelope({
            "operating_envelope": {"environments": ["vacuum"]},
            "items": [{"id": "V1", "part_number": "P1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "override_environments": True, "rated": {"environments": ["air"]}}],
        }, allow_self_attested=True)

    # C4: op_min (90 W) > derated rated_max (100 * 0.8 = 80 W) -> FAIL (both with and without rated P_min_W!)
    for rated_blk in ({"P_min_W": 0, "P_max_W": 100}, {"P_max_W": 100}):
        r_c4 = cec.check_cots_envelope({
            "operating_envelope": {"P_min_W": 90},
            "items": [{
                "id": "H1", "part_number": "HTR-1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet",
                "rated": rated_blk, "derating_factor": {"P_max_W": Decimal("0.8")},
            }],
        }, allow_self_attested=True)
        assert r_c4["status"] == "FAIL"

    # C5: derating_curve checks entire [T_min_C, T_max_C] interval (not only T_max_C!)
    r_c5 = cec.check_cots_envelope({
        "operating_envelope": {"T_min_C": 10, "T_max_C": 50, "P_max_W": 50},
        "items": [{
            "id": "R1", "part_number": "RES-1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet",
            "rated": {"T_min_C": 0, "T_max_C": 100, "P_max_W": 100},
            "derating_curve": {"P_max_W": {"x_param": "T_max_C", "points": [[20, 1], [100, 0]]}},
        }],
    }, allow_self_attested=True)
    assert r_c5["status"] == "INCONCLUSIVE"  # T_min_C=10 < curve knot 20!

    # C6: empty modes_armed=[] fails AND text CLI output prints interlock failure
    f_c6 = tmp_path / "c6.json"
    f_c6.write_text(json.dumps({
        "operating_envelope": {"T_max_K": 300},
        "items": [{"id": "V1", "part_number": "P1", "verified": True, "datasheet_source": "DS", "source_type": "primary_datasheet", "rated": {"T_max_K": 400}}],
        "safety_interlocks": [{"id": "TR-1", "function_type": "limit_trip", "modes_armed": []}],
    }), encoding="utf-8")
    p_c6 = subprocess.run([sys.executable, str(SCRIPTS / "cots_envelope_check.py"), "--input", str(f_c6), "--allow-self-attested"], capture_output=True, text=True)
    assert p_c6.returncode == 2 and "SAFETY_INTERLOCKS: FAIL" in p_c6.stdout and "TR-1" in p_c6.stdout

    # S2: typo key "revison" in document_header rejected; empty baseline rejected
    with pytest.raises(ValueError):
        ssot.check_ssot_consistency({
            "document_header": {"doc_id": "D1", "revison": "B"},
            "cad_parts": [{"part_number": "P1", "qty": 1}],
            "bom_items": [{"part_number": "P1", "qty": 1}],
        })
    with pytest.raises(ValueError):
        ssot.check_ssot_consistency(
            {"document_header": {"doc_id": "D1", "revision": "B"}, "cad_parts": [{"part_number": "P1", "qty": 1}], "bom_items": [{"part_number": "P1", "qty": 1}]},
            baseline={"document_header": {"doc_id": "D1", "revision": "A"}, "cad_parts": [], "bom_items": []},
        )

    # P0-G2: mass_ledger.unmodeled_discrete_kg=0 CANNOT hide 10 kg of unmodeled BOM mass!
    r_g2_ssot = ssot.check_ssot_consistency({
        "document_header": {"doc_id": "D1", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1}],
        "bom_items": [
            {"part_number": "P1", "qty": 1, "mass_each_kg": 1},
            {"part_number": "S1", "qty": 1, "mass_each_kg": 10, "cad_status": "unmodeled_discrete"},
        ],
        "mass_ledger": {"unmodeled_discrete_kg": 0, "title_block_mass_kg": 1},
    })
    assert r_g2_ssot["status"] == "FAIL"

    # S4: routed_lengths normalizes uom (500 mm < 10 m -> FAIL; missing uom -> INCONCLUSIVE)
    r_s4 = ssot.check_ssot_consistency({
        "document_header": {"doc_id": "D1", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1}],
        "bom_items": [
            {"part_number": "P1", "qty": 1},
            {"part_number": "CBL-1", "qty": 500, "uom": "mm", "cad_status": "bulk_consumable"},
        ],
        "routed_lengths": [{"part_number": "CBL-1", "routed_length_m": 10}],
    })
    assert r_s4["status"] == "FAIL"

    # P1-6: baseline catches uom & standard_ref changes on unchanged PN
    b_base = {
        "document_header": {"doc_id": "D1", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1}],
        "bom_items": [
            {"part_number": "P1", "qty": 1, "standard_ref": "ISO 4762:2004"},
            {"part_number": "W1", "qty": 2, "uom": "mm", "cad_status": "bulk_consumable"},
        ],
    }
    b_next = {
        "document_header": {"doc_id": "D1", "revision": "B"},
        "cad_parts": [{"part_number": "P1", "qty": 1}],
        "bom_items": [
            {"part_number": "P1", "qty": 1, "standard_ref": "ISO 4762:2022"},
            {"part_number": "W1", "qty": 2, "uom": "m", "cad_status": "bulk_consumable"},
        ],
    }
    r_p16 = ssot.check_ssot_consistency(b_next, baseline=b_base)
    assert r_p16["status"] == "FAIL" and len(r_p16["discrepancies"]["fff_baseline_delta"]) == 2

    # S6: standards registry rejects unknown keys and enforces allowed_materials + min/max size aliases
    with pytest.raises(ValueError):
        ssot.check_ssot_consistency(b_base, standards_registry={"standards": {"ISO 4762:2004": {"bogus_key": 1}}})
    r_s6 = ssot.check_ssot_consistency(
        {
            "document_header": {"doc_id": "D1", "revision": "A"},
            "cad_parts": [{"part_number": "P1", "qty": 1, "material": "Al 6061"}],
            "bom_items": [{"part_number": "P1", "qty": 1, "material": "Al 6061", "standard_ref": "DIN 2093", "governing_size_mm": 125}],
        },
        standards_registry={"standards": {"DIN 2093": {"status": "active", "allowed_materials": ["51CrV4"], "max_size_mm": 100}}},
    )
    assert r_s6["status"] == "FAIL" and len(r_s6["discrepancies"]["standards_registry"]) == 2

    # S1 & S2 / B4: cad_mass_props_sync requires cad_step + step_sha256 + non-null total_mass_kg;
    # baseline requires non-empty doc_id & revision on both packages (document_header=None fails!).
    step_f = tmp_path / "same.step"
    step_f.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    step_sha = __import__("hashlib").sha256(step_f.read_bytes()).hexdigest()

    mp_null = tmp_path / "mp_null.json"
    mp_null.write_text(json.dumps({"step_sha256": step_sha, "total_mass_kg": None, "parts": {"P1": {"solid_count": 1}}}), encoding="utf-8")
    r_s1_null = ssot.check_ssot_consistency({
        "document_header": {"doc_id": "D1", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1}],
        "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1}],
        "source_artifacts": {
            "cad_step": {"path": step_f.name, "sha256": step_sha},
            "cad_mass_props": {"path": mp_null.name, "sha256": __import__("hashlib").sha256(mp_null.read_bytes()).hexdigest(), "cad_mass_props_sync": True},
        },
    }, base_dir=tmp_path)
    assert r_s1_null["status"] == "INCONCLUSIVE"

    # B4-S1: cad_mass_props_sync without source_artifacts.cad_step fails closed INCONCLUSIVE
    mp_nocad = tmp_path / "mp_ok.json"
    mp_nocad.write_text(json.dumps({"step_sha256": step_sha, "total_mass_kg": 1.0, "parts": {"P1": {"solid_count": 1}}}), encoding="utf-8")
    r_s1_nocad = ssot.check_ssot_consistency({
        "document_header": {"doc_id": "D1", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1}],
        "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1}],
        "source_artifacts": {
            "cad_mass_props": {"path": mp_nocad.name, "sha256": __import__("hashlib").sha256(mp_nocad.read_bytes()).hexdigest(), "cad_mass_props_sync": True},
        },
    }, base_dir=tmp_path)
    assert r_s1_nocad["status"] == "INCONCLUSIVE"

    # B4-S2: baseline with document_header=None fails closed (cannot bypass cross-doc or self-baseline!)
    r_s2_null_hdr = ssot.check_ssot_consistency(
        {
            "document_header": {"doc_id": "D1", "revision": "B"},
            "cad_parts": [{"part_number": "P1", "qty": 1}],
            "bom_items": [{"part_number": "P1", "qty": 1}],
        },
        baseline={"document_header": None, "cad_parts": [], "bom_items": [{"part_number": "UNRELATED", "qty": 1}]},
    )
    assert r_s2_null_hdr["status"] == "FAIL"

    r_s1_stale = ssot.check_ssot_consistency(
        {
            "document_header": {"doc_id": "D1", "revision": "B"},
            "cad_parts": [{"part_number": "P2", "qty": 1, "mass_each_kg": 2}],
            "bom_items": [{"part_number": "P2", "qty": 1, "mass_each_kg": 2}],
            "source_artifacts": {"cad_step": {"path": step_f.name, "sha256": step_sha}},
        },
        baseline={
            "document_header": {"doc_id": "D1", "revision": "A"},
            "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1}],
            "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1}],
            "source_artifacts": {"cad_step": {"path": step_f.name, "sha256": step_sha}},
        },
        base_dir=tmp_path,
    )
    assert r_s1_stale["status"] == "FAIL"

    # S7: malformed CSV decimal -> clean exit 64 JSON SCHEMA_ERROR (zero Python traceback)
    bad_csv = tmp_path / "bad_bom.csv"
    bad_csv.write_text("part_number,qty,mass_each_kg\nP1,1,not_a_number\n", encoding="utf-8")
    ok_pkg = tmp_path / "ok_pkg.json"
    ok_pkg.write_text(json.dumps({
        "document_header": {"doc_id": "D1", "revision": "A"},
        "cad_parts": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
        "bom_items": [{"part_number": "P1", "qty": 1, "mass_each_kg": 1.0}],
    }), encoding="utf-8")
    p_s7 = subprocess.run(
        [sys.executable, str(SCRIPTS / "ssot_bom_check.py"), "--input", str(ok_pkg), "--bom-csv", str(bad_csv), "--json"],
        capture_output=True, text=True,
    )
    assert p_s7.returncode == 64 and not p_s7.stderr.strip()
    d_s7 = json.loads(p_s7.stdout)
    assert d_s7["error_code"] == "SCHEMA_ERROR" and "mass_each_kg" in d_s7["error"]




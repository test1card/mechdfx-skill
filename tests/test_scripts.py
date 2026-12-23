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

    # B21: invalid decimal emits clean JSON error (no traceback)
    p_bad = subprocess.run(
        [
            sys.executable, str(SCRIPTS / "tolerance_bearing_check.py"),
            "bearing-wall", "--t-min", "not-a-number", "--json",
        ],
        capture_output=True, text=True,
    )
    assert p_bad.returncode == 2
    assert json.loads(p_bad.stdout)["status"] == "FAIL"

    # B21: combining --input and subcommand MUST FAIL (exit 2)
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
    assert p_both.returncode == 2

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

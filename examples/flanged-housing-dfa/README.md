# Bolted Modular Flanged Housing — Rev A (Defective) vs Rev B (Fixed)

An NDA-free, domain-neutral parametric mechanical assembly (`generate_example.py`) demonstrating
why **static 0-collision CAD is insufficient** for shop-floor release.

- **Directly derived from the 12 modeled 3D STEP solids:** all part masses (`shape.Volume × ρ`), 3D
  centers of gravity (`shape.CenterOfMass`), part and fastener counts (`6` true ISO 4762 `SHCS-M6x20`
  bolts with `20.0 mm` under-head shanks engaging `8.0 mm` into `12.0 mm` blind M6 tap holes in
  `bottom_service_cover`), machined static face O-ring groove (`4.80 × 2.70 mm`), Rev B physically
  chamfered asymmetric guide studs (`1.0 × 45°` tips + cover clearance holes), and Rev B `2×` M6
  jack-screw through-tapped holes.
- **Explicit drawing tolerances & load inputs:** `base_flange` bore `Ø28.0 ± 0.25 mm` (`R_max = 14.25 mm`)
  and `seat_ring` OD (`Rev A Ø32.2 ± 0.25 mm → t_min = 1.60 mm`; `Rev B Ø35.0 ± 0.25 mm → t_min = 3.00 mm`),
  axial thrust load `3000 N`, bolt torque `4.5 N·m`, seal breakaway force `320 N`, and COTS RTD ratings.

## Seeded defects in Rev A (`CONCEPT / DRAFT`) vs fixes in Rev B (`RELEASE-CANDIDATE`)

| Gate | Seeded Rev A defect (static CAD has `0` undeclared collisions) | Caught by | Rev B fix |
|---|---|---|---|
| **1. DFA Trajectory** | Internal lip on `outer_shroud` (`R_in = 28 mm`) blocks `+Z` insertion of `cartridge_carrier` | `scripts/cad_dfa_audit.py` (`sweep[4] FAIL`) | Open straight bore `R_in = 36 mm` (`sweep PASS`, `0` unresolved) |
| **2. Tool Access** | Guard wall on `base_flange` clears bolt head statically, blocks 60° finite-width wrench swing | `scripts/cad_dfa_audit.py` (`clamp_bolt_1_wrench_60deg FAIL`) | Remove obstructive guard wall (`tool PASS`) |
| **2. Torque Tool Range** | M6 torque `4.5 N·m` on `5–50 N·m` wrench (`9%` FS < `20%` policy floor & `< 5 N·m` min) | `scripts/tolerance_bearing_check.py` (`clamp_bolt_m6 FAIL`) | Calibrated `2–10 N·m` driver (`45%` FS, verified proof & `>= 2500 N` min clamp) |
| **3. Third-Hand & Jack Screws** | Overhead `~2.5 kg` `bottom_service_cover` + gasket lacks guide studs; `320 N` seal breakaway lacks jack screws | `scripts/ergonomics_check.py` (`FAIL`) | Modeled chamfered asymmetric guide studs + `2×` M6 jack-screw tapped holes (`2× 500 N` rated, `PASS`) |
| **4. Grounded Support Graph** | `alignment_ball` (`R=9`) drops through oversized `seat_ring` bore (`R=10`); all 12 solids audited with `0` exemptions | `scripts/cad_dfa_audit.py` (`drop_blocked=False FAIL`) | `seat_ring` bore `R=6.5` retains ball; `bottom_service_cover → clamp_bolt_1..6 → base_flange` and `alignment_ball → seat_ring → base_flange` all physically grounded (`PASS`) |
| **4. Chamfer-Eaten Thrust Land** | `seat_ring` shoulder `t_min = 1.60 mm` with `0.8 + 0.8` chamfers leaves `w_eff = 0.0 mm` | `scripts/tolerance_bearing_check.py` (`seat_ring_to_base_thrust_land FAIL`) | Widen `seat_ring` OD to `Ø35.0 ± 0.25 mm` (`t_min = 3.00 mm`, `0.5` chamfers → `w_eff = 2.00 mm` flat annular land, `PASS`; blind-tap & O-ring checks also `PASS`) |
| **4. Local `gap(z)` Pinch** | Nominal radial gap `6.0 mm`, mid-height collar pinches local gap to `0.70 mm` (`< 2.0 mm`) | `scripts/cad_dfa_audit.py` (`gap(z) FAIL`) | Trim collar to `R = 33.5 mm` → step-invariant `min_gap(z) = 2.50 mm` (`PASS`) |
| **6. COTS Envelope** | `RTD-STD-100` rated `T_min = 253.15 K` used at `233.15 K` operating floor | `scripts/cots_envelope_check.py` (`SENS-T1 FAIL`) | Substitute `RTD-WIDE-100` rated `200–450 K` (`PASS`) |
| **7. SSOT Consistency** | CAD/BOM list `6` modeled `SHCS-M6x20` bolts; drawing balloon calls out `8` | `scripts/ssot_bom_check.py` (`bom_vs_drawing FAIL`) | Reconcile drawing balloon to `qty = 6` matching CAD, BOM, and `assembly_torques` (`PASS`) |

## Reproduce all 5 deterministic gates

```bash
# Rev A — all 5 scripts fail closed (exit 2), holding status at CONCEPT / DRAFT
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_a_tolerance.json
python3 scripts/ergonomics_check.py        --input examples/flanged-housing-dfa/rev_a_ergonomics.json
python3 scripts/cots_envelope_check.py     --input examples/flanged-housing-dfa/rev_a_cots.json
python3 scripts/ssot_bom_check.py          --input examples/flanged-housing-dfa/rev_a_ssot.json
python3 scripts/cad_dfa_audit.py --step examples/flanged-housing-dfa/rev_a_defective.step \
                                 --plan examples/flanged-housing-dfa/assembly_plan.json

# Rev B — all 5 scripts exit 0 (PASS), technically ready for RELEASE-CANDIDATE
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_b_tolerance.json
python3 scripts/ergonomics_check.py        --input examples/flanged-housing-dfa/rev_b_ergonomics.json
python3 scripts/cots_envelope_check.py     --input examples/flanged-housing-dfa/rev_b_cots.json
python3 scripts/ssot_bom_check.py          --input examples/flanged-housing-dfa/rev_b_ssot.json
python3 scripts/cad_dfa_audit.py --step examples/flanged-housing-dfa/rev_b_fixed.step \
                                 --plan examples/flanged-housing-dfa/assembly_plan.json
```

To regenerate both STEP assemblies and all JSON files (requires FreeCAD):

```bash
python3 examples/flanged-housing-dfa/generate_example.py
```

## Release-maturity boundary

Passing all 5 deterministic scripts satisfies the automated bar for **`RELEASE-CANDIDATE`**
(technically ready for responsible engineer prototype sign-off — **never** *"Production Approved"*).
Before CNC machining or procurement, a human engineer must close **Gate 0** (verify delivered OEM
interfaces), verify local ball-to-bore contact edge radius via nonlinear FEA/Hertz analysis, review
test/cost plans, and record formal fabrication sign-off.

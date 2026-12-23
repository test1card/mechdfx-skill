# Bolted Modular Flanged Housing — Rev A (Defective) vs Rev B (Fixed)

An NDA-free, domain-neutral, **single-source parametric** mechanical assembly (`generate_example.py`)
demonstrating why **static 0-collision CAD is insufficient** for shop-floor release. Every part mass,
3D center of gravity, fastener count (all 6 M6×20 bolts), bottom service cover, asymmetric guide stud
pair, and annular bearing shoulder dimension in the JSON files is computed directly from the 3D OCCT
solids and material densities — guaranteeing true 1:1 cross-artifact consistency.

## Seeded defects in Rev A (`CONCEPT / DRAFT`) vs fixes in Rev B (`RELEASE-CANDIDATE`)

| Gate | Seeded Rev A defect (static CAD still has `0` collisions) | Caught by | Rev B fix |
|---|---|---|---|
| **1. DFA Trajectory** | Internal lip on `outer_shroud` sits above seated `cartridge_carrier`, blocking `+Z` insertion | `scripts/cad_dfa_audit.py` (`sweep[4] FAIL`) | Straight open bore on `outer_shroud` (`sweep PASS`) |
| **2. Tool Access** | Guard wall on `base_flange` clears bolt head statically, but blocks 60° wrench swing (with `10 mm` handle width) | `scripts/cad_dfa_audit.py` (`clamp_bolt_1_wrench_60deg FAIL`) | Remove obstructive guard wall (`tool PASS`) |
| **2. Torque Tool Range** | M6 torque `4.5 N·m` on `5–50 N·m` wrench (`9%` FS < `20%` policy floor & `< 5 N·m` tool min) | `scripts/tolerance_bearing_check.py` (`clamp_bolt_m6 FAIL`) | Specify calibrated `2–10 N·m` driver (`45%` FS, verified proof & `>= 2500 N` min clamp) |
| **3. Third-Hand & Jack Screws** | Overhead `~2.49 kg` `bottom_service_cover` + gasket lacks guide studs; `320 N` seal breakaway lacks jack screws | `scripts/ergonomics_check.py` (`FAIL`) | Modeled 2 asymmetric guide studs + cover clearance holes + `2× 500 N` verified jack screws (`PASS`) |
| **4. Grounded Support Graph** | `alignment_ball` (`R=9 mm`) sits over oversized `seat_ring` bore (`R=10 mm`) and drops through | `scripts/cad_dfa_audit.py` (`drop_blocked=False FAIL`) | Reduce bore to `R=6.5 mm`; full grounded chain `alignment_ball → seat_ring → base_flange` (`PASS`, with local ball-edge Hertzian contact noted for separate FEA/Hertz check) |
| **4. Chamfer-Eaten Thrust Land** | `seat_ring` flat thrust shoulder on `base_flange` (`R_bore=14`, `R_out=15.6` → `t_min=1.6 mm`, chamfers `0.8 + 0.8`) leaves `w_eff = 0.0 mm` | `scripts/tolerance_bearing_check.py` (`seat_ring_to_base_thrust_land FAIL`) | Widen `seat_ring` to `R_out=17.5 mm` (`t_min=3.0 mm`, `0.5` chamfers → `w_eff=2.0 mm` flat annular land, `PASS`) |
| **4. Local `gap(z)` Pinch** | Nominal radial gap `6.0 mm`, but mid-height collar pinches local gap to `0.70 mm` (`< 2.0 mm`) | `scripts/cad_dfa_audit.py` (`gap(z) FAIL`) | Trim collar to `R=33.5 mm` → step-invariant `min_gap(z) = 2.50 mm` (`PASS`) |
| **6. COTS Envelope** | `RTD-STD-100` rated `T_min = 253.15 K` used at `233.15 K` operating floor | `scripts/cots_envelope_check.py` (`SENS-T1 FAIL`) | Substitute `RTD-WIDE-100` rated `200–450 K` (`PASS`) |
| **7. SSOT Consistency** | CAD/BOM list `6` modeled `SHCS-M6x20` bolts; drawing balloon calls out `8` | `scripts/ssot_bom_check.py` (`bom_vs_drawing FAIL`) | Reconcile drawing balloon to `qty = 6` matching CAD, BOM, and `assembly_torques` (`PASS`) |

## Reproduce all 5 deterministic gates

From the repository root:

```bash
# Rev A — all 5 scripts fail closed (exit 2), holding status at CONCEPT / DRAFT
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_a_tolerance.json
python3 scripts/ergonomics_check.py        --input examples/flanged-housing-dfa/rev_a_ergonomics.json
python3 scripts/cots_envelope_check.py     --input examples/flanged-housing-dfa/rev_a_cots.json
python3 scripts/ssot_bom_check.py          --input examples/flanged-housing-dfa/rev_a_ssot.json
# Optional (requires FreeCAD Part or OCP/build123d; fails closed with exit 1 if absent):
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

To regenerate both STEP assemblies and all JSON files from single-source CAD parameters (requires FreeCAD):

```bash
python3 examples/flanged-housing-dfa/generate_example.py
```

## Release-maturity boundary

Passing all 5 deterministic scripts satisfies the automated bar for **`RELEASE-CANDIDATE`**
(technically ready for responsible engineer prototype sign-off — **never** *"Production Approved"*).
Before CNC machining or procurement, a human engineer must still close **Gate 0** (verify delivered
OEM hardware interfaces), review local non-conforming ball-on-edge contact stress, review test/cost
plans, and record formal fabrication sign-off.

# Bolted Modular Flanged Housing — Rev A (Defective) vs Rev B (Fixed)

An NDA-free, domain-neutral parametric mechanical assembly (`generate_example.py`) demonstrating
why **static 0-collision CAD is insufficient** for shop-floor release.

![Rev A vs Rev B 3D DfX Gate Audit](../../assets/rev_a_vs_rev_b_demo.gif)

- **Directly derived from the 12 modeled 3D STEP solids:** all part masses (`shape.Volume × ρ`), 3D
  centers of gravity (`shape.CenterOfMass`), part and fastener counts (`6` true ISO 4762 `SHCS-M6x20`
  bolts with `20.0 mm` under-head shanks engaging `8.0 mm` nominal / `7.6 mm` worst-case min into
  `13.0 mm` blind M6 tap holes in `bottom_service_cover`), machined static face O-ring groove
  (`4.80 × 2.70 mm`, `R = 36.0..40.80 mm`), Rev B physically chamfered asymmetric guide studs
  (`R_circle = 47.0 mm`, `R_hole = 3.4 mm` → `+2.80 mm` unbroken outer O-ring groove wall, `1.0 × 45°`
  tips + cover clearance holes), and Rev B `2×` M6 jack-screw through-tapped holes.
- **Explicit drawing tolerances, FFF P/Ns & load inputs:** `base_flange` bore `Ø28.0 ± 0.25 mm`
  (diametral tolerance → radial `±0.125 mm`, `R_max = 14.125 mm`) and `seat_ring` OD
  (`Rev A Ø31.7 ± 0.25 mm → R_out_min = 15.725 mm → t_min = 1.60 mm`; `Rev B Ø34.5 ± 0.25 mm → R_out_min = 17.125 mm → t_min = 3.00 mm`),
  axial thrust load `3000 N`, bolt torque `4.5 N·m`, seal breakaway force `320 N`, DFM metrology TUR &
  raw-stock cleanup (`rev_a_dfm.json` / `rev_b_dfm.json`), COTS RTD ratings (`rtd_wide_100_datasheet.txt`
  is explicitly labeled as a synthetic example fixture for offline SHA-256 pinning tests), `ORING-AS568-234`
  in BOM & drawings, and FFF-compliant Rev B part numbers (`FLG-BASE-02`, `COV-BOT-02`, `SHD-OUT-02`,
  `CAR-INN-02`, `SEAT-RNG-02` for non-interchangeable geometry changes; unchanged `BALL-D18`, `SHCS-M6x20`,
  and `ORING-AS568-234` retain their P/Ns).
- **SSOT classification, SHA-256 artifact pinning & reference-designation convention:** the package
  declares `designation_standard: "ASME Y14.44"` (`RT1` for the `unmodeled_discrete` RTD; projects
  governed by `IEC 81346-2:2026` would use `-BT1` consistently across schematic and BOM). Threadlocker
  `TLK-MED-243` is tracked separately as a `bulk_consumable` (`qty: "AR"`, `uom: "mL"`) linked from
  `assembly_torques[0].lube_or_locker_pn`. Both `rev_a_ssot.json` and `rev_b_ssot.json` embed the
  computed SHA-256 digest of their companion `.step` file under `source_artifacts.cad_step`
  (verifiable via `--require-source-artifacts`), and `rev_b_cots.json` pins the local datasheet
  excerpt `rtd_wide_100_datasheet.txt` via SHA-256 + `evidence_quote` (verifiable via `--require-evidence-files`).
  Running `ssot_bom_check.py` on non-initial `rev_b_ssot.json` without `--baseline rev_a_ssot.json`
  intentionally fails closed (`INCONCLUSIVE`, `exit 1`).

## Seeded defects in Rev A (`CONCEPT / DRAFT`) vs fixes in Rev B (`RELEASE-CANDIDATE`)

| Gate | Seeded Rev A defect (static CAD has `0` undeclared collisions) | Caught by | Rev B fix |
|---|---|---|---|
| **1. DFA Trajectory** | Internal lip on `outer_shroud` (`R_in = 28 mm`) blocks `+Z` insertion of `cartridge_carrier` | `scripts/cad_dfa_audit.py` (`sweep[4] FAIL`) | Open straight bore `R_in = 36 mm` (`SHD-OUT-02`, `sweep PASS`, `0` unresolved) |
| **2. Tool Access** | Guard wall on `base_flange` clears bolt head statically, blocks 60° finite-width wrench swing | `scripts/cad_dfa_audit.py` (`clamp_bolt_1_wrench_60deg FAIL`) | Remove obstructive guard wall (`FLG-BASE-02`, `tool PASS`) |
| **2. Torque Tool Range** | M6 torque `4.5 N·m` on `5–50 N·m` wrench (`9%` FS < `20%` policy floor & `< 5 N·m` min) | `scripts/tolerance_bearing_check.py` (`clamp_bolt_m6 FAIL`) | Calibrated `2–10 N·m` driver (`45%` FS, `±6%` ISO 6789-1 error accounted, verified proof & `>= 2500 N` min clamp) |
| **3. Third-Hand & Jack Screws** | Overhead `~2.5 kg` `bottom_service_cover` + gasket lacks guide studs; `320 N` seal breakaway lacks jack screws | `scripts/ergonomics_check.py` (`FAIL`) | Modeled chamfered asymmetric guide studs (`FLG-BASE-02`) + `2×` M6 jack-screw tapped holes (`COV-BOT-02`, `2× 500 N` rated, `PASS`) |
| **4. Grounded Support Graph** | `alignment_ball` (`R=9`) drops through oversized `seat_ring` bore (`R=10`); all 12 solids audited with `0` exemptions | `scripts/cad_dfa_audit.py` (`drop_blocked=False FAIL`) | `seat_ring` bore `R=6.5` (`SEAT-RNG-02`) retains ball; all 12 solids physically grounded (`PASS`) |
| **4. Chamfer-Eaten Thrust Land** | `seat_ring` shoulder `t_min = 1.60 mm` with `0.8 + 0.8` chamfers leaves `w_eff = 0.0 mm` | `scripts/tolerance_bearing_check.py` (`seat_ring_to_base_thrust_land FAIL`) | Widen `seat_ring` OD to `Ø34.5 ± 0.25 mm` (`t_min = 3.00 mm`, `0.5` chamfers → `w_eff = 2.00 mm` flat land; DIN 2197-1 Form C `13.0 mm` blind-tap + `1 mm` chip clearance + bolted-stack & O-ring checks `PASS`) |
| **4. Local `gap(z)` Pinch** | Nominal radial gap `6.0 mm`, mid-height collar pinches local gap to `0.70 mm` (`< 2.0 mm`) | `scripts/cad_dfa_audit.py` (`gap(z) FAIL`) | Trim collar to `R = 33.5 mm` (`CAR-INN-02`) → step-invariant `min_gap(z) = 2.50 mm` (`PASS`) |
| **5. DFM Metrology & Stock** | Bore `Ø28.0 ± 0.25` inspected with `U = 0.10 mm` (`TUR = 2.5 < 4`); `12.0 mm` plate stock leaves `< 0` cleanup | `scripts/dfm_inspection_check.py` (`rev_a_dfm.json FAIL`) | Calibrated `U = 0.025 mm` (`TUR = 10.0`) + `15.0 mm` raw plate stock (`rev_b_dfm.json PASS`) |
| **6. COTS Envelope** | `RTD-STD-100` rated `T_min = 253.15 K` used at `233.15 K` operating floor | `scripts/cots_envelope_check.py` (`SENS-T1 FAIL`) | Substitute `RTD-WIDE-100` (`primary_datasheet`, rated `200–450 K`, `PASS`) |
| **7. SSOT & FFF Consistency** | CAD/BOM list `6` modeled `SHCS-M6x20` bolts; drawing balloon calls out `8` | `scripts/ssot_bom_check.py` (`bom_vs_drawing FAIL`) | Reconcile drawing balloon to `qty = 6`, assign `-02` FFF P/Ns to 5 changed parts, include `ORING-AS568-234` & `TLK-MED-243` (`AR`), verify `--baseline rev_a_ssot.json` (`PASS`) |

## Reproduce all 6 deterministic gates

```bash
# Rev A — all 6 scripts fail closed (exit 2), holding status at CONCEPT / DRAFT
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_a_tolerance.json
python3 scripts/ergonomics_check.py        --input examples/flanged-housing-dfa/rev_a_ergonomics.json
python3 scripts/dfm_inspection_check.py    --input examples/flanged-housing-dfa/rev_a_dfm.json
python3 scripts/cots_envelope_check.py     --input examples/flanged-housing-dfa/rev_a_cots.json
python3 scripts/ssot_bom_check.py          --input examples/flanged-housing-dfa/rev_a_ssot.json
python3 scripts/cad_dfa_audit.py --step examples/flanged-housing-dfa/rev_a_defective.step \
                                 --plan examples/flanged-housing-dfa/assembly_plan.json

# Rev B — all 6 scripts exit 0 (PASS), including DFM/TUR and ECO FFF baseline check against Rev A
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_b_tolerance.json
python3 scripts/ergonomics_check.py        --input examples/flanged-housing-dfa/rev_b_ergonomics.json
python3 scripts/dfm_inspection_check.py    --input examples/flanged-housing-dfa/rev_b_dfm.json
python3 scripts/cots_envelope_check.py     --input examples/flanged-housing-dfa/rev_b_cots.json --require-evidence-files
python3 scripts/ssot_bom_check.py          --input examples/flanged-housing-dfa/rev_b_ssot.json \
                                           --baseline examples/flanged-housing-dfa/rev_a_ssot.json \
                                           --require-source-artifacts
python3 scripts/cad_dfa_audit.py --step examples/flanged-housing-dfa/rev_b_fixed.step \
                                 --plan examples/flanged-housing-dfa/assembly_plan.json
```

To regenerate both STEP assemblies and all JSON files (requires FreeCAD), or re-render the 3D demo
GIF (requires FreeCAD, ParaView `pvpython`, Pillow, and `ffmpeg`):

```bash
python3 examples/flanged-housing-dfa/generate_example.py
python3 examples/flanged-housing-dfa/render_demo_gif.py
```

## Release-maturity boundary

Passing all 6 deterministic scripts satisfies the automated bar for **`RELEASE-CANDIDATE`**
(technically ready for responsible engineer prototype sign-off — **never** *"Production Approved"*).
Before CNC machining or procurement, a human engineer must close **Gate 0** (verify delivered OEM
interfaces), verify local ball-to-bore contact edge radius via nonlinear FEA/Hertz analysis, review
test/cost plans, and record formal fabrication sign-off.

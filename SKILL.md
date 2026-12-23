---
name: mechdfx
description: >-
  Use when designing, reviewing, or releasing mechanical hardware, CAD/STEP
  (.step/.stp) assemblies, engineering drawings, BOMs, or shop-floor packages.
  Audits ordered assembly trajectories, 3D socket/wrench access, worst-case
  bearing lands/chamfers, blind taps, O-ring grooves, bolt torque/preload,
  ergonomics/CoG tilt stability, DFM/metrology guard bands and TUR, COTS
  operating envelopes/derating curves, safety stop-category state machines,
  and CAD-BOM-drawing-schematic SSOT/FFF consistency using fail-closed Python
  and OCCT scripts. Do NOT use for FEA/CFD solver setup, meshing, or mesh
  convergence (use FEMis), PCB layout, or pure software engineering.
license: Apache-2.0
compatibility: >-
  Python 3.10+ stdlib; optional FreeCAD Part or build123d/OCP for 3D STEP
  audits; runs offline.
metadata:
  version: "0.3.0"
---

# Mechanical Design & DfX — practical engineering playbook

> **Domain-neutral DfX router + deterministic geometry/tabular gates for engineers and AI coding agents.**
> Orthogonal companion to `FEMis`: **`FEMis` owns physics and simulation** ("is the FEA/CFD solved right?");
> **`mechdfx` owns hardware reality** ("can a shop make and inspect it, can a human assemble and service it
> with real tools without dropping, crushing, or binding anything, do COTS limits and safety states hold across
> every mode, and are CAD, BOM, schematics, and drawings 1:1 consistent?"). **This file is the router** — load
> a file from `references/` only when its gate is in play.

## Start here (pick the situation)

| Situation | First action |
|---|---|
| **New mechanism / assembly CAD** | Lock datum scheme (3-2-1), assembly sequence, serviceability boundaries, and **Gate 0** OEM interface list before detailing fasteners, grooves, or tolerances. |
| **Design revision / ECO** | State only **what changed**, re-run every deterministic gate touched by the delta (sweep, tool envelope, `gap(z)`, stack-up, DFM/TUR, COTS, SSOT `--baseline`), and verify FFF part-number rules. |
| **Pre-release / shop-floor review** | Run all applicable deterministic scripts in `scripts/` fail-closed, audit all 7 gates below, and separate automated passes from open **Human & Shop-Floor Gates**. |

## Two-layer architecture: code gates vs human gates

Static "0-collision in final state" checks and prose checklists routinely ship unbuildable hardware. Separate:

1. **Deterministic geometric & tabular gates (code-checked, fail-closed):**
   Run the bundled scripts with `--json` (JSON input contracts in `schemas/*.schema.json`; `--input -` / `--plan -` accept stdin). Only exit `0` (`PASS`) clears a gate (`1` = `INCONCLUSIVE`, `2` = `FAIL`, `3` = `WARN`, `64` = `USAGE_ERROR`):
   - `scripts/cad_dfa_audit.py` — static interference (`1e-6 mm³`), ordered linear trajectory sweep `T_i(s)` with tolerance-scaled Lipschitz + selective-fuse swept certification, 3D socket/wrench envelopes, grounded support graph + drop-through, and step-invariant `gap(z)` with `stations`.
   - `scripts/tolerance_bearing_check.py` — exact-rational worst-case wall/chamfer bearing land, conforming projected bearing + lug tear-out (`e/D`, AISC §J3.11), DIN 2197-1 blind-tap wall/runout/venting, O-ring squeeze/fill/stretch/swell/pressure-extrusion gate, and bolt torque (`ISO 6789-1` error, `T_prev`, `F_loss`, VDI 2230 separated-friction von Mises).
   - `scripts/ergonomics_check.py` — mass/lift + rated WLL/sling-angle verification, overhead/horizontal third-hand gate, bench CoG tilt (`10°`) & overturning stability, and symmetric jack-screw / rated aid disassembly check.
   - `scripts/dfm_inspection_check.py` — `ISO 14253-1:2017` (`1.65·u_c`) vs conservative `U` metrology guard banding + `TUR`, pocket corner clearance & `L³/D⁴` cantilever deflection, and sheet-metal bend/flange/hole/PEM edge rules.
   - `scripts/cots_envelope_check.py` — separates `numeric_status` from `provenance_status`/`evidence_status` (`artifact_hashed`/`self_attested`/`unverified`/`hash_mismatch`), requires authoritative `source_type`, verifies optional SHA-256 `evidence_file` pinning (`--require-evidence-files`), enforces unioned environments, exact-`Fraction` piecewise `derating_curve`, and `warn_headroom` (`exit 3`).
   - `scripts/ssot_bom_check.py` — 1:1 CAD↔BOM↔drawing↔schematic↔torque reconciliation separating `tabular_consistency_status` from `provenance_status` via optional SHA-256 `source_artifacts` pinning (`--require-source-artifacts`), `cad_status` (`modeled`/`unmodeled_discrete`/`bulk_consumable` `"AR"`), tight mass rollups, `lube_or_locker_pn`, and `--baseline` FFF ECO delta checks.
   - `scripts/run_skill_evals.py` — validates `evals/prompts.json` and `evals/trigger_prompts.json`, emits prompts, and runs stdlib offline paired scoring (`--score`, `--compare`, `--score-triggers`).
2. **Human & shop-floor engineering gates (explicitly escalated — never auto-closed by an agent):**
   - **Load, safety & regulatory basis:** governing load cases, safety factors, Hertzian/non-conforming contact checks (`FEMis`), hazard-specific risk assessment, and applicable codes.
   - **Gate 0 — OEM interface verification:** verify bolt patterns, shaft/flange datums, connector keying, and envelope clearances against the **actual delivered unit's** certified drawing or physical measurement *before* cutting metal.
   - **Physical mockup, ergonomic & test-plan sign-off:** full task-specific ergonomic review (reach, posture, frequency), dry-fit mockup, test-plan/cost-sheet alignment, and formal fabrication/production authorization.

## Two-state status model (aligned with FEMis)

| Status | Meaning | Mandatory bar | Never |
|---|---|---|---|
| **`CONCEPT / DRAFT`** | Exploratory CAD, any failing/warn/inconclusive deterministic gate, or unresolved SSOT/spec conflict | List every open blocker, affected part/gate, and exact next verification step | Release for CNC machining, welding, or long-lead procurement |
| **`RELEASE-CANDIDATE`** | Prototype package technically ready for **responsible engineer sign-off** (fabrication still requires human approval & Gate 0 closure) | All applicable deterministic scripts exit `0`; every open **Gate 0** OEM interface is explicitly held before CNC machining; compact design review note recorded | Cut metal before Gate 0 & human sign-off, or stamp post-test maturity ("Production Approved", "Rev O / O1", "Type Certified") before physical build and test evidence exist |

- **Compact design review note** (keep beside every reviewed package):
  ```text
  Package: <id / rev> | Status: CONCEPT / DRAFT | RELEASE-CANDIDATE
  Scope & changes: <assembly/part scope, delta since last rev>
  Deterministic gates: cad_dfa=<...>, tol_bearing=<...>, ergo=<...>, dfm=<...>, cots=<...>, ssot=<...>
  Open Gate 0 / human items: <OEM drawings held pre-CNC, task ergonomics/mockup, engineer sign-off>
  Independent review: <reviewer model & shared inputs, or "none performed">
  ```
- **Independent read-only review:** recommended for every `RELEASE-CANDIDATE` package and mandatory for safety-critical or high-cost builds — use a fresh read-only reviewer (preferring another model family) seeing only requirements, STEP/CAD, BOM/drawings/schematics, and raw script outputs (never the author's rationale). Any unresolved blocker returns the package to `CONCEPT / DRAFT`. If unavailable, record `"none performed"` honestly — never role-play a reviewer in the same context.

## The 7 universal mechanical design gates (router)

Load a reference file on demand when its gate is active.

| # | Gate | Non-negotiable invariant | Reference & Script |
|---|---|---|---|
| **1** | **DFA — Assembly & Serviceability Kinematics** | Ordered trajectory sweep `T_i(s)` clears already-installed parts; wear items replaceable without disturbing primary datums; 3-2-1 locating (separate diamond-pin chord float vs slot), Whitney wedging/jamming screen, and radial virtual-condition poka-yoke. | `references/dfa-kinematics-service.md`, `scripts/cad_dfa_audit.py` |
| **2** | **Tool, Hand & Fastener Access** | 3D socket + finite-width wrench swing arc and ISO 15534 / gloved-hand access; calibrated torque window (`20–100%` FS default, ISO 6789-1 error, `T_prev`, `F_loss`) with proof/clamp or VDI 2230 combined von Mises check; DIN 2197-1 blind taps, inserts, venting. | `references/tool-and-fastener-access.md`, `scripts/cad_dfa_audit.py`, `scripts/tolerance_bearing_check.py` |
| **3** | **Ergonomics, Weight & Third-Hand Handling** | Overhead/horizontal installs (`> 2 kg` or `>= 2` items) need guides/studs/fixtures; configurable mass + verified WLL/sling-angle screening; bench CoG passes `10°` tilt & overturning in every state; `>= 2` symmetric jack screws / rated aids protecting sealing lands. | `references/ergonomics-handling.md`, `scripts/ergonomics_check.py` |
| **4** | **Load Path, Support Graph & Stack-Up** | Grounded 3D support graph (`distance <= tol`, directional bearing, zero floating cycles); `t_min - c_in - c_out > 0`; projected bearing & lug tear-out (`e/D`); full-axis `gap(z)`; ASME Rule #1 vs ISO 8015 declaration; O-ring squeeze/fill/stretch/extrusion. | `references/load-path-gdt-stackup.md`, `scripts/tolerance_bearing_check.py`, `scripts/cad_dfa_audit.py` |
| **5** | **DFM, Cost & Inspection** | Pocket corner radii + `L³/D⁴` tool deflection; turning reliefs (`DIN 509`/`DIN 76-1`); alloy-matched welding (`ISO 5817` vs `ISO 10042` Al, `ISO 13920`); explicit `ISO 21920-1` / `ASME B46.1` roughness; `ISO 14253-1` guard band + `TUR >= 4:1`; **Gate 0** OEM hold. | `references/dfm-cost-inspection.md`, `scripts/dfm_inspection_check.py` |
| **6** | **Routing, COTS Envelopes & Safety States** | Harness/hose inside-curve `R_min`, EMC `90°` crossings, whip restraint; verified `primary_datasheet` COTS ratings + piecewise `derating_curve` + dual-marked IP/altitude limits; 6-mode safety state table (E-stop Cat 0/1 only, never Cat 2; reset != restart). | `references/routing-cots-safety.md`, `scripts/cots_envelope_check.py` |
| **7** | **SSOT & Release-Maturity Governance** | 1:1 CAD↔BOM↔drawing↔schematic↔torque reconciliation (`cad_status`, `"AR"`, consistent `ASME Y14.44` or `IEC 81346-2` designators); FFF new-P/N discipline on non-interchangeable ECOs (`--baseline`); VCRM (`I/A/D/T`) & honest `RELEASE-CANDIDATE` cap. | `references/ssot-release-governance.md`, `scripts/ssot_bom_check.py` |

## Universal hard quantitative guardrails

- **Bearing land, tear-out & O-rings:** verify `w_eff = t_min - c_in_max - c_out_max > 0`, projected stress `F / A_proj`, lug `e/D >= 1.2` (`< 1.5` warn) + AISC §J3.11 tear-out, and O-ring worst-case squeeze/fill including stretch, thermal/swell, and fail-closed pressure extrusion limits.
- **Bolts & blind taps:** verify torque inside calibrated tool window with ISO 6789-1 error, `T_prev`, and `F_loss` against both proof/VDI 2230 combined yield and minimum clamp; blind taps include drill-point cone + DIN 2197-1 chamfer + chip clearance, wall `>= max(1.5 mm, 0.5·D)`, and venting in sealed cavities.
- **Handling, stability & metrology:** verify hoist WLL/sling angles (`eyebolt_fixed` axial/45° rules), `>= 10°` bench tilt in every service state, `>= 2` symmetric jack screws, and `ISO 14253-1:2017` guard bands + `TUR >= 4:1` (never inspect `<= ±0.02 mm` with calipers).
- **COTS, safety & SSOT:** missing or non-authoritative COTS `source_type` fails closed (`exit 1`); calculators verify arithmetic/tabular consistency and optional SHA-256 file digests, while humans verify source PDF/drawing transcription; E-stop is Stop Category 0 or 1 only (never 2); non-interchangeable post-release geometry changes require new part numbers (`--baseline`).

## Failure triage (symptom → cause → decisive check → fix)

| Symptom | Likely cause | Decisive check | Fix |
|---|---|---|---|
| Static CAD shows 0 collisions, shop cannot assemble | Blocked insertion path or missing thread/dowel travel | Ordered `T_i(s)` sweep (`scripts/cad_dfa_audit.py`) | Split/re-order assembly, add clearance slot, shorten stud or use removable pin |
| Fastener cannot be tightened or strips/loosens | Missing 3D tool arc, bad tool window, `T_prev`, or dry torsion | `cad_dfa_audit.py` + `tolerance_bearing_check.py bolt-torque` | Relocate bolt, pick calibrated driver, check `T_prev`/VDI 2230 combined stress |
| Ball/bushing/lug fails or radial passage pinches | Chamfer-eaten land, low `e/D`, ungrounded bore, local collar | `bearing-wall` + grounded `support_checks` + `gap(z)` | Widen shoulder/edge distance, retain bore, trim collar at worst `gap(z)` station |
| Tight bore passes caliper but fails assembly | Metrology `TUR < 4:1` / guard band collapses acceptance zone | `scripts/dfm_inspection_check.py metrology-guardband` | Upgrade gauge (`U <= tol/4`), specify `ISO 14253-1` decision rule & `ISO 21920-1` |
| Cover dropped, rack tips, or stuck flange damaged | Missing overhead guides, tall CoG `< 10°` tilt, 1 jack screw | `scripts/ergonomics_check.py` (handling/WLL, CoG, disassembly) | Add 2 asymmetric guide studs, widen base/outriggers, add `>= 2` jack screws |
| Bought-in part fails or interlock deadlocks startup | Missing thermal `derating_curve`, wrong mode/E-stop Cat 2 | `scripts/cots_envelope_check.py` + 6-mode state table | Apply primary datasheet + `derating_curve`; use E-stop Cat 0/1 & startup permissives |
| Shop builds wrong rev/count or ships untested CAD | CAD/BOM/drawing drift, reused FFF P/N, premature release stamp | `scripts/ssot_bom_check.py --baseline` + `RELEASE-CANDIDATE` cap | Reconcile SSOT, issue new FFF P/Ns, hold at `RELEASE-CANDIDATE` for Gate 0 & test |

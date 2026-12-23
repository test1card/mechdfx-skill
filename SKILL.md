---
name: mechdfx
description: >-
  Standalone, domain-neutral mechanical design, CAD authoring, DfX auditing, and
  shop-floor release-readiness playbook for engineers and AI coding agents:
  assembly kinematics, tool and hand access, ergonomics, load-path/support graph
  and worst-case tolerance stack-up, DFM/inspection, COTS operating envelopes,
  mode/safety state machines, and CAD-BOM-drawing-schematic SSOT reconciliation
  backed by deterministic Python and OCCT scripts. Companion to FEMis.
license: Apache-2.0
metadata:
  version: "0.1.0"
---

# Mechanical Design & DfX — practical engineering playbook

> **Domain-neutral DfX router + deterministic geometry/tabular gates for engineers and AI coding agents.**
> Orthogonal companion to `FEMis`: **`FEMis` owns physics and simulation** ("is the FEA/CFD solved right?");
> **`mechdfx` owns hardware reality** ("can a shop make it, can a human assemble and service it with real
> tools without dropping, crushing, or binding anything, do COTS limits and safety states hold across every
> mode, and are CAD, BOM, schematics, and drawings 1:1 consistent?"). **This file is the router** — load a
> file from `references/` only when its gate is in play.

## Start here (pick the situation)

| Situation | First action |
|---|---|
| **New mechanism / assembly CAD** | Lock datum scheme (3-2-1), assembly sequence, serviceability boundaries, and **Gate 0** OEM interface list before detailing fasteners, grooves, or tolerances. |
| **Design revision / ECO** | State only **what changed**, re-run every deterministic gate touched by the delta (sweep, tool envelope, `gap(z)`, stack-up, COTS, SSOT), and flag invalidated drawings/BOM rows. |
| **Pre-release / shop-floor review** | Run all applicable deterministic scripts in `scripts/` fail-closed, audit all 7 gates below, and separate automated passes from open **Human & Shop-Floor Gates**. |

## Two-layer architecture: code gates vs human gates

Static "0-collision in final state" checks and prose checklists routinely ship unbuildable hardware. Separate:

1. **Deterministic geometric & tabular gates (code-checked, fail-closed):**
   Run the bundled scripts with `--json`; only exit code `0` (`PASS`) clears a gate (`1` = `INCONCLUSIVE/UNVERIFIED`, `2` = `FAIL/REJECT`, `3` = `WARN/MARGINAL`):
   - `scripts/cad_dfa_audit.py` — static interference (`1e-6 mm³`), ordered linear trajectory sweep `T_i(s)` with Lipschitz certification (unresolved intervals exit `1`), 3D socket/wrench (incl. handle width) envelopes, grounded support graph + directional drop-through, and step-invariant `gap(z)` clearance profile.
   - `scripts/tolerance_bearing_check.py` — exact-rational worst-case wall/chamfer bearing land (`t_min - c_in - c_out > 0`), conforming projected bearing stress (`F / A_proj`), blind-tap remaining wall + thread runout + venting, O-ring worst-case squeeze & fill, bolt `T = K·F·d` + proof/clamp bounds + calibrated tool range.
   - `scripts/ergonomics_check.py` — configurable mass/lift screening, overhead/horizontal third-hand gate, bench partial-disassembly CoG tip-over, and breakaway / verified jack-screw force check.
   - `scripts/cots_envelope_check.py` — verifies every bought-in item's rated `[T, P, V, I, W, environment]` against operating envelope (inclusive after margins/derating); fails closed on unverified or out-of-range items.
   - `scripts/ssot_bom_check.py` — 1:1 automated reconciliation across CAD metadata, BOM, drawing balloons, schematic designators, mass rollups, lengths, and bidirectional assembly torques.
   - `scripts/run_skill_evals.py` — validates the paired decision rubric in `evals/prompts.json`.
2. **Human & shop-floor engineering gates (explicitly escalated — never auto-closed by an agent):**
   - **Load, safety & regulatory basis:** governing load cases, safety factors, Hertzian/non-conforming contact checks, hazard-specific risk assessment, and applicable codes.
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
  Deterministic gates: cad_dfa=<...>, tol_bearing=<...>, ergo=<...>, cots=<...>, ssot=<...>
  Open Gate 0 / human items: <OEM drawings held pre-CNC, task ergonomics/mockup, engineer sign-off>
  Independent review: <reviewer model & shared inputs, or "none performed">
  ```
- **Independent read-only review:** recommended for every `RELEASE-CANDIDATE` package and mandatory for
  safety-critical or high-cost builds — use a fresh read-only reviewer (preferring another model family)
  seeing only requirements, STEP/CAD, BOM/drawings/schematics, and raw script outputs (never the author's
  rationale). Any unresolved blocker returns the package to `CONCEPT / DRAFT`. If unavailable, record
  `"none performed"` honestly — never role-play a reviewer in the same context.

## The 7 universal mechanical design gates (router)

Load a reference file on demand when its gate is active.

| # | Gate | Non-negotiable invariant | Reference & Script |
|---|---|---|---|
| **1** | **DFA — Assembly & Serviceability Kinematics** | Ordered trajectory sweep `T_i(s)` clears already-installed parts (incl. thread/dowel lead-in & harnesses; non-linear paths verified separately); wear items replaceable without tearing down primary datums or cutting harnesses; deterministic 3-2-1 locating + poka-yoke symmetry breaking. | `references/dfa-kinematics-service.md`, `scripts/cad_dfa_audit.py` |
| **2** | **Tool, Hand & Fastener Access** | 3D tool envelope (socket + radial clearance, wrench swing arc `>= 30°/60°` incl. handle width, driver length) and gloved-hand clearance; tightening torque within calibrated tool range (default `20–100%` FS policy) with both proof-load and min-clamp verification; anti-galling, soft-alloy inserts, vented blind holes. | `references/tool-and-fastener-access.md`, `scripts/cad_dfa_audit.py`, `scripts/tolerance_bearing_check.py` |
| **3** | **Ergonomics, Weight & Third-Hand Handling** | Overhead/inverted/horizontal installs (`> 2 kg` or `>= 2` simultaneous items) have guide pins, lips, studs, or fixtures; configurable mass screening (`<= 10 kg` delicate, `<= 15–20 kg` carry; full task-specific ergonomic review for awkward postures); bench CoG stable in every service state; verified jack screws / pry slots / pullers for stuck joints. | `references/ergonomics-handling.md`, `scripts/ergonomics_check.py` |
| **4** | **Load Path, Support Graph & Stack-Up** | Grounded 3D support graph (`distance <= tol`, immediate load-direction bearing contact, zero floating cycles or bore drop-through); worst-case flat land `t_min - c_in - c_out > 0`; conforming projected stress `F / A_proj` (non-conforming Hertzian edges verified separately); full-axis `gap(z)`; O-ring worst-case squeeze/fill, blind-tap wall + runout, CTE/brittle isolation. | `references/load-path-gdt-stackup.md`, `scripts/tolerance_bearing_check.py`, `scripts/cad_dfa_audit.py` |
| **5** | **DFM, Cost & Inspection** | Internal corner radii match tool `L/D` and pocket depth; minimize setups and thin-wall chatter; prefer stock/catalog profiles over billet hogging; verify weld torch access, distortion/HAZ, and bend relief; every tight tolerance has explicit datums and physical gauge/CMM access; flag single-source/mixed threads; enforce **Gate 0** OEM hold before CNC. | `references/dfm-cost-inspection.md` |
| **6** | **Routing, COTS Envelopes & Safety States** | Real harness/tubing cross-section + min bend radius + anti-chafe/anti-pinch + bulkhead sealing/shielding; every COTS item's `[T, P, V, I, W, env]` verified within datasheet limits (inclusive after required margins/derating); mode state-machine table verifies hazard-specific safe states, proven permissives, physical disconnect traceability, and zero ambient false trips. | `references/routing-cots-safety.md`, `scripts/cots_envelope_check.py` |
| **7** | **SSOT & Release-Maturity Governance** | 1:1 automated reconciliation across CAD, BOM, drawing balloons, schematic designators, mass rollups, lengths, and bidirectional assembly torques (plus human check of test plans & cost sheets); every critical joint, channel, and interlock maps to a verification test; honest pre-prototype maturity status. | `references/ssot-release-governance.md`, `scripts/ssot_bom_check.py` |

## Universal hard quantitative guardrails

- **Bearing land & stress:** verify `w_eff = t_min - c_in_max - c_out_max > 0` at worst-case tolerance corners; compute conforming projected bearing stress `F / A_proj` (annulus flat land, pin `D·L`, conforming seat projection) — never wetted curved area; route sharp-edge / ball point contacts to Hertzian / FEA verification.
- **O-ring & seal grooves:** check worst-case minimum squeeze (largest groove + extrusion gap + smallest cord) and worst-case maximum squeeze & groove fill (`<= 85%` typical static screening cap; account for stretch, swell, and temperature).
- **Tightening torque & preload:** `T = K · F · d`; required torque must sit inside the calibrated tool window (conservative `20–100%` FS default alongside manufacturer `tool_min`), with `[K_min, K_max]` checked against BOTH bolt proof load (`<= 0.9·F_proof` screening) AND minimum required clamp force.
- **Blind tapped holes:** account for positive drill-point cone (`point_angle_deg in (0, 180)`) plus tap chamfer/chip runout (`~2–5` pitches below full thread depth); maintain remaining wall `>= max(1.5 mm, 0.5·D)` baseline and vent blind holes in sealed/vacuum cavities.
- **Handling & stability:** `10 / 15 / 20 kg` and `150 N` pull are configurable screening defaults (not full task-specific ergonomic assessments); overhead/horizontal multi-item or `> 2 kg` installs need passive guides/studs/fixture; CoG must stay inside the active support polygon in every service state.
- **COTS & safety states:** an unverified COTS rating is a hard gate failure; safety state-machine checks must verify hazard-specific safe states (de-energized OFF or controlled safe action per risk assessment), proven process permissives, zero ambient false trips, and physical disconnect traceability.

## Failure triage (symptom → cause → decisive check → fix)

| Symptom | Likely cause | Decisive check | Fix |
|---|---|---|---|
| Static CAD shows 0 collisions, shop cannot assemble | Blocked insertion path or missing thread/dowel travel | Ordered `T_i(s)` sweep (`scripts/cad_dfa_audit.py`) | Split/re-order assembly, add clearance slot, shorten stud or use removable pin |
| Fastener cannot be tightened on bench | Missing socket OD, hex L-leg, or finite-width wrench swing arc | 3D cylinder + `wrench_arc` (`handle_width_mm`) check | Relocate fastener, switch head drive, add access cutout, widen flange |
| Torque wrench clicks immediately or cannot reach spec | Torque outside calibrated tool window or missing clamp/proof check | `scripts/tolerance_bearing_check.py bolt-torque` | Specify calibrated driver in range, verify `[K_min, K_max]`, or use spring/shim preload |
| Ball/bushing/ring slips or crushes on assembly | Chamfers consume bearing land or ungrounded/oversized bore | `bearing-wall` + grounded `support_checks` audit | Add real supporting shoulder, widen flat land, reduce chamfer, check Hertz contact |
| Nominal radial gap looks safe, hardware collides | Flange OD, bolt head, boss, collar, or gland narrows local passage | Step-invariant `gap(z)` profile (`scripts/cad_dfa_audit.py`) | Re-envelope at worst station; counterbore/clock interfering features |
| Technician drops heavy cover or pinches gasket | Overhead/horizontal install without third-hand retention | `scripts/ergonomics_check.py` (third-hand & CoG stability) | Add 2 asymmetric guide studs, lip/bayonet ledge, lifting eyes, or bench stand |
| Bought-in sensor, seal, or cable fails in service | Operating `[T, P, V, I, env]` outside datasheet limits or unverified | `scripts/cots_envelope_check.py` (fail-closed) | Replace with rated COTS item or isolate component into valid envelope |
| Interlock trips at startup or cutoff does nothing | Missing mode gating, unproven permissive, or unwired cutoff | 6-mode safety state table + schematic disconnect trace | Gate by proven process permissives; wire physical hazard-specific safe-state actuator |
| Shop orders wrong hardware or wrong bolt count | Drift across CAD, BOM, drawing balloons, schematics, or torques | `scripts/ssot_bom_check.py` 1:1 symmetric diff | Regenerate from single master source; block release until zero diffs |
| Premature "Production Approved" on untested CAD | Conflating CAD pass with physical qualification | Release-maturity gate (`RELEASE-CANDIDATE` cap) | Hold at `RELEASE-CANDIDATE` until human sign-off, Gate 0, build, and functional tests pass |

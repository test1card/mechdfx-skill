# mechdfx — Mechanical Design, DfX & Shop-Floor Release Playbook

> Standalone, domain-neutral Agent Skill for **mechanical design, CAD authoring, DfX auditing, and
> shop-floor release readiness** — designed as an orthogonal companion to **`FEMis`**.
>
> - **`FEMis` owns physics & simulation:** *"Are the FEA/CFD physics and numerics solved right?"*
> - **`mechdfx` owns hardware reality:** *"Can a real shop machine and inspect this part, can a real
>   human assemble and service it with real tools without dropping, crushing, or binding anything, do
>   all COTS limits and safety states hold across every mode, and are CAD, BOM, schematics, and
>   drawings 1:1 consistent?"*

![Rev A vs Rev B 3D DfX Gate Audit — static 0-collision CAD vs +Z assembly sweep, gap(z), and 60 deg finite-width wrench arc](assets/rev_a_vs_rev_b_demo.gif)

*Reproducible 3D demo rendered directly from the shipped STEP assemblies (`rev_a_defective.step` vs
`rev_b_fixed.step`) via [`examples/flanged-housing-dfa/render_demo_gif.py`](examples/flanged-housing-dfa/render_demo_gif.py):
both revisions pass static 0-collision checks, yet Rev A traps the cartridge behind an internal lip
(`gap(z) = 0.70 mm`) and blocks the 60° wrench swing with a flange guard wall.*

---

## Starting with a brief

Use the [mechanical design workflow](references/design-workflow.md) to decide what to check first.
Define acceptance conditions, trace functions and interfaces, compare concepts on a common basis,
then test the assumption that could change the preferred design. Move into layout, detail and
verification as the evidence allows. The seven DfX gates can be used at any step.

The guide includes a short decision record, a worked flanged housing example and a way to
identify which results need to be repeated after a change. For a focused audit, start at the
relevant gate below.

## Why code gates instead of prose checklists

LLMs routinely pass static *"0-collision in final CAD state"* checks while approving hardware that
cannot be physically assembled, tightened, or operated. `mechdfx` separates:

1. **Deterministic geometric & tabular gates (code-checked, fail-closed):** exact-Decimal / exact-rational
   Python scripts (`scripts/`), Draft 2020-12 input contracts (`schemas/*.schema.json`), and OpenCASCADE
   3D STEP audits (`FreeCAD Part` or `OCP`/`nanocct`/`build123d`) supporting `--input -` / `--plan -`
   stdin and unified `--json` exit codes (`0` = `PASS`, `1` = `INCONCLUSIVE/UNVERIFIED`, `2` = `FAIL`,
   `3` = `WARN`, `64` = `USAGE_ERROR`). COTS and SSOT checkers explicitly separate **arithmetic/tabular
   compliance** (`numeric_status` / `tabular_consistency_status`) from **evidence provenance**
   (`provenance_status`, optional local SHA-256 file pinning via `--require-evidence-files` /
   `--require-source-artifacts`).
2. **Human & shop-floor engineering gates (explicitly escalated):** load/safety basis, non-conforming
   Hertzian contact checks (`FEMis`), full task-specific ergonomic review, **source transcription
   verification** (confirming JSON/BOM numbers match primary PDF datasheets and controlled drawings),
   **Gate 0** OEM interface verification against the actual delivered unit's drawing *before* CNC
   machining, test-plan/cost-sheet alignment, and formal fabrication/release authority.

Every reviewed package carries one consistent two-state status aligned with `FEMis`:
- **`CONCEPT / DRAFT`** — exploratory CAD, any failing/warn/inconclusive deterministic gate, or unresolved
  SSOT/spec conflict. **Do not machine or procure.**
- **`RELEASE-CANDIDATE`** — prototype package **technically ready for responsible engineer sign-off**
  (all applicable deterministic scripts exit `0`, every open **Gate 0** OEM interface is explicitly held
  pre-CNC, and a compact design review note is recorded). Fabrication still requires human engineer
  sign-off and Gate 0 closure; **never** stamp post-test maturity (*"Production Approved"*, *"Rev O1"*,
  *"Type Certified"*) before physical fabrication and test evidence exist.

---

## The 7 universal mechanical design gates

| # | Gate | Reference & Deterministic Script |
|---|---|---|
| **1** | **DFA — Assembly & Serviceability Kinematics** (ordered `T_i(s)` linear sweep with tolerance-scaled Lipschitz & selective-fuse certification, serviceability, 3-2-1 locating & diamond-pin float, Whitney wedging/jamming, radial poka-yoke) | [`references/dfa-kinematics-service.md`](references/dfa-kinematics-service.md), [`scripts/cad_dfa_audit.py`](scripts/cad_dfa_audit.py) |
| **2** | **Tool, Hand & Fastener Access** (3D socket + finite-width wrench arc, ISO 15534 / gloved-hand access, calibrated torque window + ISO 6789-1 error + `T_prev`/`F_loss` + VDI 2230 combined von Mises, DIN 2197-1 blind taps, inserts, venting) | [`references/tool-and-fastener-access.md`](references/tool-and-fastener-access.md), [`scripts/cad_dfa_audit.py`](scripts/cad_dfa_audit.py), [`scripts/tolerance_bearing_check.py`](scripts/tolerance_bearing_check.py) |
| **3** | **Ergonomics, Weight & Third-Hand Handling** (configurable mass + rated WLL/sling-angle verification, overhead/horizontal third-hand guides, `10°` per-state CoG tilt & overturning stability, symmetric jack screws & rated aids) | [`references/ergonomics-handling.md`](references/ergonomics-handling.md), [`scripts/ergonomics_check.py`](scripts/ergonomics_check.py) |
| **4** | **Load Path, Support Graph & Worst-Case Stack-Up** (grounded 3D support graph, `t_min - c_in - c_out > 0`, conforming projected `F / A_proj` & lug tear-out `e/D` / AISC §J3.11, step-invariant `gap(z)` with `stations`, ASME Rule #1 vs ISO 8015, O-ring squeeze/fill/stretch/extrusion) | [`references/load-path-gdt-stackup.md`](references/load-path-gdt-stackup.md), [`scripts/tolerance_bearing_check.py`](scripts/tolerance_bearing_check.py), [`scripts/cad_dfa_audit.py`](scripts/cad_dfa_audit.py) |
| **5** | **DFM, Cost & Inspection** (`ISO 14253-1:2017` guard bands + `TUR >= 4:1`, `ISO 21920-1` roughness, pocket `L/D` & `L³/D⁴` deflection, turning reliefs, alloy-matched welding `ISO 5817`/`ISO 10042`/`ISO 13920`, sheet-metal/PEM, **Gate 0** OEM hold) | [`references/dfm-cost-inspection.md`](references/dfm-cost-inspection.md), [`scripts/dfm_inspection_check.py`](scripts/dfm_inspection_check.py) |
| **6** | **Routing, COTS Envelopes & Safety State Machine** (inside-curve `R_min`, EMC `90°` crossings, whip restraint, mandatory `source_type` + separated `numeric_status`/`provenance_status` + SHA-256 `evidence_file` pinning + piecewise `derating_curve` + `warn_headroom`, 6-mode safety state table with E-stop Cat 0/1 only) | [`references/routing-cots-safety.md`](references/routing-cots-safety.md), [`scripts/cots_envelope_check.py`](scripts/cots_envelope_check.py) |
| **7** | **SSOT & Release-Maturity Governance** (1:1 symmetric CAD↔BOM↔drawing↔schematic↔torque reconciliation, separated `tabular_consistency_status`/`provenance_status` + SHA-256 `source_artifacts` pinning, `cad_status`/`"AR"`, `--baseline` FFF ECO checks, VCRM `I/A/D/T`, honest pre-prototype `RELEASE-CANDIDATE` cap) | [`references/ssot-release-governance.md`](references/ssot-release-governance.md), [`scripts/ssot_bom_check.py`](scripts/ssot_bom_check.py) |

---

## Try the deterministic scripts (Python 3.10+ stdlib; optional OCCT for 3D STEP)

```bash
# Built-in self-tests for all 7 scripts
python3 scripts/tolerance_bearing_check.py
python3 scripts/ergonomics_check.py
python3 scripts/dfm_inspection_check.py
python3 scripts/cots_envelope_check.py
python3 scripts/ssot_bom_check.py
python3 scripts/cad_dfa_audit.py
python3 scripts/run_skill_evals.py

# Worked example: Rev A (0 static collisions, yet fails all 6 DfX gates) vs Rev B (0 failures + FFF baseline)
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_a_tolerance.json --json
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_b_tolerance.json --json
python3 scripts/dfm_inspection_check.py    --input examples/flanged-housing-dfa/rev_b_dfm.json --json
python3 scripts/ssot_bom_check.py --input examples/flanged-housing-dfa/rev_b_ssot.json \
                                  --baseline examples/flanged-housing-dfa/rev_a_ssot.json --json

# Optional 3D STEP audit (requires FreeCAD Part or OCP/build123d; fails closed with exit 1 if absent)
python3 scripts/cad_dfa_audit.py --step examples/flanged-housing-dfa/rev_a_defective.step \
                                 --plan examples/flanged-housing-dfa/assembly_plan.json
python3 scripts/cad_dfa_audit.py --step examples/flanged-housing-dfa/rev_b_fixed.step \
                                 --plan examples/flanged-housing-dfa/assembly_plan.json
```

See [`examples/flanged-housing-dfa/README.md`](examples/flanged-housing-dfa/README.md) for the full
single-source parametric walkthrough comparing Rev A and Rev B.

---

## Triad End-to-End Demo (CAD → FEM → Lean 4)

`mechdfx` (`v0.7.0`) stays 100% standalone with **zero Lean dependency**, and composes cleanly with
[**`FEMis` (`v1.6.0`)**](https://github.com/test1card/femis-skill) and
[**`EngCert` (`v4.5.0`)**](https://github.com/test1card/eng-cert-lean) through the frozen Triad 1.2
exchange contracts (`triad_envelope.v1`, `quantity_catalog.json`, `triad_requirement.v1`, and
`working_clearance_cad.v1` with concrete disjoint `group_a`/`group_b` part-pair binding):

```bash
# Inside eng-cert-lean (with mechdfx-skill, femis-skill, OCCT, CalculiX ccx, and Lean 4 available)
python3 examples/triad_cryo_shield_demo/run_demo.py
```

| Revision / Scenario | CAD (`MechDfX v0.7.0`) | FEM (`FEMis v1.6.0`) | Formal Kernel (`EngCert v4.5.0`) |
|---|---|---|---|
| **Rev A (defective / spoofed)** | Live OCCT STEP gap + `group_a`/`group_b` binding | CalculiX solve / mismatched part-pair or modal run | **`NO-GO / REFUTED`** (exact Lean diagnosis) |
| **Rev B (valid release)** | Live OCCT STEP `working_clearance_cad.v1` (`PASS`, `part_pair_binding`) | Live CalculiX thermo-mechanical `.dat` + converged GCI (`QUALIFIED`) | **`GO / PROVED`** (`kernel_verified=true`, `0 sorryAx`, `0 ofReduceBool`) |

---

## Quick install

Copy or clone this repository into your project's skill directory, keeping `SKILL.md`, `references/`,
`schemas/`, `scripts/`, and `examples/` together:

```bash
# Codex-style hosts (invoke with $mechdfx)
git clone https://github.com/test1card/mechdfx-skill.git .agents/skills/mechdfx

# Claude Code (invoke with /mechdfx)
git clone https://github.com/test1card/mechdfx-skill.git .claude/skills/mechdfx
```

---

## What's inside

| Component | Purpose |
|---|---|
| [`SKILL.md`](SKILL.md) | Lean domain-neutral router (`<= 125` lines; hard cap `<= 230`): entry situations, code-vs-human gates, two-state status model, 7 universal gates, quantitative guardrails, failure triage. |
| `references/` ([`references_index.json`](references_index.json)) | A design workflow and **7** standards-grounded DfX references (`ISO 286-2`, `ISO 5459:2024`, `ASME Y14.5-2018`, `ISO 8015`, `ISO 22081`, `ISO 3601-2:2025`, `VDI 2230-1:2015`, `ISO 6789-1/-2:2017`, `DIN 2197-1`, `ISO 14253-1:2017`, `ISO 21920-1:2021`, `ISO 5817`/`ISO 10042`, `NIOSH RNLE / ISO 11228-1/-3`, `IEC 60204-1 / ISO 13849-1:2023`, `ASME Y14.35-2025 / IEC 81346-2:2026`). |
| `schemas/` | **6** closed-key Draft 2020-12 JSON Schemas (`additionalProperties: false`) matching every script's `--input`/`--plan` contract (validated in CI; `scripts/` stay 100% stdlib-only). |
| `scripts/` | **5** stdlib exact-rational calculators (`tolerance_bearing_check.py`, `ergonomics_check.py`, `dfm_inspection_check.py`, `cots_envelope_check.py`, `ssot_bom_check.py` with `--print-schema`, `difflib` schema error hints, DIN 2092/2093 + ISO 4762 spring/fastener stacks, 2-pin locating, stock allowance, multi-mode COTS + IEC 60204-1 interlocks, and anti-tautology SSOT), **1** optional OCCT 3D STEP auditor (`cad_dfa_audit.py` with `disconnected_solids`, globs, group sweeps, 5 3D tool probes, `--list-parts`, `--export-mass-props`), and `run_skill_evals.py` — covered by **43** calculator test functions in `tests/test_scripts.py` (CI on Python 3.10–3.13 + live OCCT geometry job). |
| [`examples/`](examples/README.md) | NDA-free single-source parametric bolted flanged housing (`flanged-housing-dfa`) with 12 modeled STEP solids, FFF Rev B part numbers, `unmodeled_discrete` RTD with SHA-256-pinned synthetic datasheet fixture + `evidence_quote`, `ORING-AS568-234` seal, and `AR` bulk threadlocker: defective Rev A caught by all 6 scripts (including DFM/TUR & stock cleanup) and fixed Rev B passing with `0` failures (incl. `--baseline`, `--require-evidence-files`, and unbroken O-ring groove wall witness probe). |
| [`evals/prompts.json`](evals/prompts.json) & [`evals/trigger_prompts.json`](evals/trigger_prompts.json) | **36** offline smoke/regression decision cases (**16** matched single-variable A/B pairs, `44.4%` clean `accept` controls) + **24** balanced implicit/negative trigger cases + stdlib paired statistical scorer (`scripts/run_skill_evals.py`). |
| Manifests & CI | `.claude-plugin/plugin.json`, `skills_index.json`, `references_index.json`, `agents/openai.yaml`, `.github/workflows/ci.yml`. |

See [`EVIDENCE.md`](EVIDENCE.md) for exact verification boundaries and what is not yet proven.

---

## License

Apache-2.0 — see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). Reference values are general
engineering screening baselines; verify against your governing codes, material datasheets, and shop capability.

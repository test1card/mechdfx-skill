# mechdfx — Mechanical Design, DfX & Shop-Floor Release Playbook

> Standalone, domain-neutral Agent Skill for **mechanical design, CAD authoring, DfX auditing, and
> shop-floor release readiness** — designed as an orthogonal companion to **`FEMis`**.
>
> - **`FEMis` owns physics & simulation:** *"Are the FEA/CFD physics and numerics solved right?"*
> - **`mechdfx` owns hardware reality:** *"Can a real shop machine and inspect this part, can a real
>   human assemble and service it with real tools without dropping, crushing, or binding anything, do
>   all COTS limits and safety states hold across every mode, and are CAD, BOM, schematics, and
>   drawings 1:1 consistent?"*

---

## Why code gates instead of prose checklists

LLMs routinely pass static *"0-collision in final CAD state"* checks while approving hardware that
cannot be physically assembled, tightened, or operated. `mechdfx` separates:

1. **Deterministic geometric & tabular gates (code-checked, fail-closed):** exact-Decimal / exact-rational
   Python scripts (`scripts/`) and OpenCASCADE 3D STEP audits (`FreeCAD Part` or `OCP`/`build123d`) that
   exit `0` only on a clean `PASS` (`1` = `INCONCLUSIVE/UNVERIFIED`, `2` = `FAIL`, `3` = `WARN`).
2. **Human & shop-floor engineering gates (explicitly escalated):** load/safety basis, non-conforming
   Hertzian contact checks, full task-specific ergonomic review, **Gate 0** OEM interface verification
   against the actual delivered unit's drawing *before* CNC machining, test-plan/cost-sheet alignment,
   and formal fabrication/release authority.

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
| **1** | **DFA — Assembly & Serviceability Kinematics** (ordered `T_i(s)` linear sweep with Lipschitz certification, serviceability, 3-2-1 locating, poka-yoke) | [`references/dfa-kinematics-service.md`](references/dfa-kinematics-service.md), [`scripts/cad_dfa_audit.py`](scripts/cad_dfa_audit.py) |
| **2** | **Tool, Hand & Fastener Access** (3D socket + finite-width wrench swing arc, gloved hand, calibrated torque range + proof/clamp bounds, galling/inserts/venting) | [`references/tool-and-fastener-access.md`](references/tool-and-fastener-access.md), [`scripts/cad_dfa_audit.py`](scripts/cad_dfa_audit.py), [`scripts/tolerance_bearing_check.py`](scripts/tolerance_bearing_check.py) |
| **3** | **Ergonomics, Weight & Third-Hand Handling** (configurable `10 / 15 / 20 kg` mass screening, overhead/horizontal third-hand guides, per-state CoG stability, verified jack screws) | [`references/ergonomics-handling.md`](references/ergonomics-handling.md), [`scripts/ergonomics_check.py`](scripts/ergonomics_check.py) |
| **4** | **Load Path, Support Graph & Worst-Case Stack-Up** (grounded 3D support graph + immediate directional contact, `t_min - c_in - c_out > 0`, conforming projected `F / A_proj`, step-invariant `gap(z)`, O-ring squeeze/fill, blind-tap wall + runout, CTE/brittle isolation) | [`references/load-path-gdt-stackup.md`](references/load-path-gdt-stackup.md), [`scripts/tolerance_bearing_check.py`](scripts/tolerance_bearing_check.py), [`scripts/cad_dfa_audit.py`](scripts/cad_dfa_audit.py) |
| **5** | **DFM, Cost & Inspection** (pocket corner `L/D`, setups, thin walls, stock vs billet, weld/sheet-metal access, measurable tolerances, **Gate 0** OEM hold) | [`references/dfm-cost-inspection.md`](references/dfm-cost-inspection.md) |
| **6** | **Routing, COTS Envelopes & Safety State Machine** (real cable/tube bend radii & anti-pinch, fail-closed COTS ratings, risk-assessed 6-mode safety state table with proven permissives & physical disconnect trace) | [`references/routing-cots-safety.md`](references/routing-cots-safety.md), [`scripts/cots_envelope_check.py`](scripts/cots_envelope_check.py) |
| **7** | **SSOT & Release-Maturity Governance** (1:1 symmetric CAD↔BOM↔drawing↔schematic↔torque reconciliation + human test/cost review, verification matrix, honest pre-prototype status) | [`references/ssot-release-governance.md`](references/ssot-release-governance.md), [`scripts/ssot_bom_check.py`](scripts/ssot_bom_check.py) |

---

## Try the deterministic scripts (Python 3.10+ stdlib; optional OCCT for 3D STEP)

```bash
# Built-in self-tests for all scripts
python3 scripts/tolerance_bearing_check.py
python3 scripts/ergonomics_check.py
python3 scripts/cots_envelope_check.py
python3 scripts/ssot_bom_check.py
python3 scripts/cad_dfa_audit.py
python3 scripts/run_skill_evals.py

# Worked example: Rev A (0 static collisions, yet fails all 5 DfX gates) vs Rev B (0 failures)
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_a_tolerance.json --json
python3 scripts/tolerance_bearing_check.py --input examples/flanged-housing-dfa/rev_b_tolerance.json --json

# Optional 3D STEP audit (requires FreeCAD Part or OCP/build123d; fails closed with exit 1 if absent)
python3 scripts/cad_dfa_audit.py --step examples/flanged-housing-dfa/rev_a_defective.step \
                                 --plan examples/flanged-housing-dfa/assembly_plan.json
python3 scripts/cad_dfa_audit.py --step examples/flanged-housing-dfa/rev_b_fixed.step \
                                 --plan examples/flanged-housing-dfa/assembly_plan.json
```

See [`examples/flanged-housing-dfa/README.md`](examples/flanged-housing-dfa/README.md) for the full
single-source parametric walkthrough comparing Rev A and Rev B.

---

## Quick install

Copy or clone this repository into your project's skill directory, keeping `SKILL.md`, `references/`,
`scripts/`, and `examples/` together:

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
| [`SKILL.md`](SKILL.md) | Lean domain-neutral router (`<= 230` lines): entry situations, code-vs-human gates, two-state status model, 7 universal gates, quantitative guardrails, failure triage. |
| `references/` ([`references_index.json`](references_index.json)) | **7** concise, standards-grounded DfX reference files (`ISO 286`, `ASME Y14.5`, `ISO 22081`, `ISO 3601-2`, `VDI 2230`, `ISO 6789-1`, `Boothroyd–Dewhurst DFA`, `NIOSH RNLE / ISO 11228-1`, `IEC 60204-1 / ISO 13849-1`). |
| `scripts/` | **4** stdlib exact-rational calculators (`tolerance_bearing_check.py`, `ergonomics_check.py`, `cots_envelope_check.py`, `ssot_bom_check.py`), **1** optional OCCT 3D STEP auditor (`cad_dfa_audit.py`), and `run_skill_evals.py` — covered by **19** calculator test functions in `tests/test_scripts.py` (CI on Python 3.10–3.13 + live OCCT geometry job). |
| [`examples/`](examples/README.md) | NDA-free single-source parametric bolted flanged housing (`flanged-housing-dfa`) with 12 modeled STEP solids: defective Rev A caught by all 5 scripts and fixed Rev B passing with `0` failures. |
| [`evals/prompts.json`](evals/prompts.json) | **20** offline decision cases including **8** matched single-variable A/B pairs (`40%` clean `accept` controls, balanced context across arms) and neutral exact-Decimal JSON scorer (`scripts/run_skill_evals.py`). |
| Manifests & CI | `.claude-plugin/plugin.json`, `skills_index.json`, `references_index.json`, `agents/openai.yaml`, `.github/workflows/ci.yml`. |

See [`EVIDENCE.md`](EVIDENCE.md) for exact verification boundaries and what is not yet proven.

---

## License

Apache-2.0 — see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). Reference values are general
engineering screening baselines; verify against your governing codes, material datasheets, and shop capability.

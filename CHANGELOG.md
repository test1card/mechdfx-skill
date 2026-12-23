# Changelog

## [0.1.0] - 2026-12-23

Initial standalone public release of `mechdfx` — a domain-neutral mechanical design, CAD authoring,
DfX auditing, and shop-floor release-readiness Agent Skill designed as an orthogonal companion to `FEMis`.

- **Playbook router & governance (`SKILL.md`, `references/`):**
  - Lean domain-neutral router (`<= 230` lines) defining the orthogonal boundary with `FEMis`, the
    separation between deterministic code gates and human/shop-floor gates (including **Gate 0** OEM
    interface verification before CNC machining), one unified two-state status model (`CONCEPT / DRAFT`
    vs `RELEASE-CANDIDATE`), compact review note, and independent read-only review discipline.
  - Seven concise, standards-grounded universal reference files covering DFA kinematics & 3-2-1/poka-yoke,
    tool/hand access & calibrated torque screening (`ISO 6789-1`, `VDI 2230` scope), configurable
    ergonomics screening (`NIOSH RNLE` / `ISO 11228-1` scope) & third-hand/CoG stability, grounded
    support graph / worst-case stack-up / conforming projected bearing / `ISO 3601-2` O-ring grooves /
    `gap(z)`, DFM/inspection (`ISO 22081`, `ASME Y14.5`, `ISO 286`, Gate 0), routing / COTS operating
    envelopes / risk-assessed 6-mode safety state machines (`IEC 60204-1` / `ISO 13849-1` context),
    and SSOT / release governance.
- **Deterministic fail-closed scripts (`scripts/`):**
  - Four stdlib-only calculators (`tolerance_bearing_check.py`, `ergonomics_check.py`,
    `cots_envelope_check.py`, `ssot_bom_check.py`) with exact `Decimal` JSON ingestion
    (`parse_float=Decimal`), exact `Fraction` / rigorous rational-interval arithmetic (isolated
    `localcontext()`), strict JSON boolean validation, independent blind-tap runout and engagement
    checks, strict ratio-scale COTS derating allowlist, symmetric SSOT field checks, mandatory
    bidirectional assembly torque checks, fail-closed `INCONCLUSIVE` (`exit 1`) on missing limits,
    and strict `--json`.
  - Optional OpenCASCADE 3D STEP auditor (`cad_dfa_audit.py`, supporting `FreeCAD Part` and
    `OCP`/`nanocct`/`build123d`, failing closed with `exit 1` when no kernel is available or on any
    OCCT kernel error) implementing static collisions, linear trajectory sweep `T_i(s)` over
    `[0, distance_mm]` against all installed parts (including omitted `ground_parts`) with Lipschitz
    + exact swept-volume certification (planar/axial-cylinder face prisms & sphere capsules;
    uncertifiable curved faces exit `1`), 3D cylinder & exact finite-width wrench corner-arc
    envelopes, grounded directed support graph + immediate load-direction bearing checks,
    world-space STEP placements, globally unique duplicate-label allocation, and step-invariant
    full-window `gap(z)`.
- **Worked example, paired evals & CI (`examples/`, `evals/`, `tests/`, `.github/workflows/ci.yml`):**
  - Single-source parametric bolted flanged housing (`examples/flanged-housing-dfa/`, 12 modeled STEP
    solids including ISO 4762 `M6×20` bolts engaging `bottom_service_cover`, machined `4.80 × 2.70 mm`
    O-ring groove, Rev B chamfered guide studs and M6 jack-screw tapped holes, with all CAD/BOM/
    ergonomics masses, CoGs, and shoulder dimensions computed directly from OCCT solids) comparing
    defective Rev A (`FAIL` across all 5 scripts despite `0` static collisions) against fixed Rev B
    (`0` failures, zero support exemptions).
  - Paired A/B eval rubric (`evals/prompts.json`: 20 cases, 8 matched single-variable `accept`/`withhold`
    pairs with balanced phrasing/context, 40% clean `accept` controls) + exact-rational (`Fraction`)
    neutral JSON scorer (`scripts/run_skill_evals.py`).
  - CI on Python 3.10–3.13 + dedicated live OCCT (`--backend ocp`) geometry job, manifest/index/
    OpenAI `interface:`/anti-overfitting/privacy gates, and `claude plugin validate`.

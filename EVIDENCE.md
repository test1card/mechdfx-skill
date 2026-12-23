# Evidence and limits

`mechdfx` guides an agent designing or auditing mechanical hardware packages. The evidence below
covers deterministic scripts, worked STEP/JSON fixtures, packaging hygiene, and a paired offline
decision rubric. A qualified human engineer owns governing loads, non-conforming contact checks,
task-specific ergonomic assessments, Gate 0 OEM interface checks, and hardware release authority.

## Offline checks

With Python 3.10+, `pytest`, and `PyYAML`, run from the repository root:

```bash
python3 -m pytest tests/ -q
python3 scripts/run_skill_evals.py
```

| Area | What is checked | Limit |
|---|---|---|
| **Stdlib calculators** (`scripts/tolerance_bearing_check.py`, `ergonomics_check.py`, `cots_envelope_check.py`, `ssot_bom_check.py`) | Exact `Decimal` JSON ingestion (`parse_float=Decimal`), exact `Fraction` / rigorous rational-interval arithmetic (isolated `localcontext()`), strict JSON booleans, independent blind-tap runout/engagement checks, explicit ratio-scale COTS derating allowlist, symmetric SSOT fields and mandatory bidirectional torques, fail-closed `INCONCLUSIVE` on missing limits, strict `--json`, and exit codes (`0`/`1`/`2`/`3`). | Screening calculators enforce universal geometric/tabular invariants only — they do not replace full VDI 2230 joint analysis, nonlinear contact FEA / Hertzian contact mechanics, NIOSH RNLE / ISO 11228-1 task assessments, or governing-code certification. |
| **3D STEP audit** (`scripts/cad_dfa_audit.py`) | Static collisions (`1e-6 mm³`), linear trajectory sweep `T_i(s)` over `[0, distance_mm]` against all installed parts (including omitted `ground_parts`) using Lipschitz + exact swept-volume certification (planar/axial-cylinder face prisms & sphere capsules; uncertifiable curved faces exit `1`), 3D cylinders & exact finite-width wrench corner arcs, grounded directed support graph + immediate load-direction bearing engagement, world-space STEP placements (FreeCAD & `build123d`), globally unique duplicate-label allocation, and step-invariant `gap(z)`. | Certifies linear translation trajectories only (rotational/helical/multi-segment paths require CAD kinematics or mockup). Requires local OCCT (`FreeCAD Part` or `OCP`/`nanocct`/`build123d`); fails closed (`exit 1`) when absent or on any OCCT kernel error. |
| **Worked example** (`examples/flanged-housing-dfa/`) | Parametric generator builds 12-solid Rev A & Rev B STEP assemblies (true ISO 4762 `M6×20` bolts engaging `bottom_service_cover`, machined `4.80 × 2.70 mm` O-ring groove, Rev B chamfered guide studs and M6 jack-screw tapped holes), derives masses/CoGs/counts directly from OCCT solids, and documents explicit drawing tolerances and loads. All 5 scripts reproduce Rev A `FAIL` (`exit 2`) and Rev B `PASS` (`exit 0`, zero support exemptions) on both FreeCAD and `build123d`/OCP. | Demonstrates the 7 gates on a parametric housing fixture, not complex multi-branch cable harnesses or full 5-axis toolpaths. |
| **Packaging & anti-overfitting** | YAML frontmatter, `SKILL.md <= 230` lines, version sync across manifests, OpenAI `interface:` metadata, index/line-count/pair-count sync, internal links, privacy/anonymity scan (including `.step`/`NOTICE`/`LICENSE`), and P0 anti-overfitting gate. | Host discovery and plugin directory listing depend on the target runtime. |
| **Paired eval rubric** (`evals/prompts.json`) | 20 frozen cases including 8 matched single-variable `accept` / `withhold` A/B pairs (`40%` clean `accept` controls, balanced phrasing across arms) and exact-rational (`Fraction`) numeric scoring. | Automated scorer checks behavior, status, and numeric tolerances; `expect_refs`, `expect_scripts`, and `must_mention` guide manual review. Live end-to-end uplift across frontier models on real CAD tasks has not yet been benchmarked. |

## Independent pre-release audits & what is not yet proven

- Before tagging `v0.1.0`, two independent cross-model read-only audits (`OpenAI Codex / gpt-6.3-astra`,
  read-only sandbox) exercised the scripts, STEP fixtures, references, evals, and CI adversarially
  and surfaced concrete geometry, numerical, example-retention, and eval-leakage findings. Every
  reproduced blocking finding from both passes was resolved with dedicated local regression tests
  verified on both FreeCAD and `build123d`/`nanocct` backends before tagging.
- **Not yet proven:** live end-to-end error reduction of `mechdfx` prose vs baseline frontier models
  across an external benchmark of real industrial CAD assemblies.

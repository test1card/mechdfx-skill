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
| **Stdlib calculators** (`scripts/tolerance_bearing_check.py`, `ergonomics_check.py`, `cots_envelope_check.py`, `ssot_bom_check.py`) | Exact `Decimal` JSON ingestion (`parse_float=Decimal`), exact `Fraction` / rigorous interval arithmetic (isolated `localcontext()`), strict JSON booleans, symmetric SSOT presence, bidirectional torques, fail-closed `INCONCLUSIVE` on missing joint/jack-screw/COTS limits, strict `--json`, and exit codes (`0`/`1`/`2`/`3`). | Screening calculators enforce universal geometric/tabular invariants only — they do not replace full VDI 2230 joint analysis, Hertzian contact mechanics, NIOSH RNLE task assessment, or governing-code certification. |
| **3D STEP audit** (`scripts/cad_dfa_audit.py`) | Static collisions (`1e-6 mm³`), linear trajectory sweep `T_i(s)` over `[0, distance_mm]` with per-obstacle Lipschitz certification (unresolved intervals exit `1`, never `PASS`), 3D cylinder & finite-width wrench swing envelopes, grounded directed support graph + immediate load-direction bearing engagement, world-space STEP placements, and step-invariant full-window `gap(z)` with `kernel_tol_mm`. | Certifies linear translation trajectories only (rotational/helical/multi-segment paths require CAD kinematics or mockup). Requires local OCCT (`FreeCAD Part` or `OCP`/`build123d`); fails closed (`exit 1`) when absent or on any OCCT kernel error. |
| **Worked example** (`examples/flanged-housing-dfa/`) | Single-source parametric generator builds 12-solid Rev A & Rev B STEP assemblies and derives all CAD/BOM/ergonomics masses, CoGs, bolt counts, and bearing shoulder dimensions directly from OCCT solids. All 4 stdlib scripts and `cad_dfa_audit.py` reproduce Rev A `FAIL` (`exit 2`) and Rev B `PASS` (`exit 0`). | Demonstrates the 7 gates on a parametric housing fixture, not complex multi-branch cable harnesses or full 5-axis toolpaths. |
| **Packaging & anti-overfitting** | YAML frontmatter, `SKILL.md <= 230` lines, version sync across manifests, OpenAI `interface:` metadata, index/line-count/pair-count sync, internal links, privacy/anonymity scan (including `.step`/`NOTICE`/`LICENSE`), and P0 anti-overfitting gate. | Host discovery and plugin directory listing depend on the target runtime. |
| **Paired eval rubric** (`evals/prompts.json`) | 20 frozen cases including 8 matched single-variable `accept` / `withhold` A/B pairs (`40%` clean `accept` controls, balanced context to prevent lexical shortcuts) and exact-Decimal numeric scoring. | Automated scorer evaluates behavior, status, and numeric tolerances; `expect_refs`, `expect_scripts`, and `must_mention` are structural/manual rubric fields. Live end-to-end uplift across frontier models on real CAD tasks has not yet been benchmarked. |

## Independent pre-release review & what is not yet proven

- Before tagging `v0.1.0`, an independent cross-model read-only audit (`OpenAI Codex / gpt-6.3-astra`,
  read-only sandbox) surfaced 31 concrete blocking findings across trajectory tunneling, support-graph
  grounding, Rev B's unretained seat ring, cross-artifact example drift, float64 JSON parsing loss,
  boolean truthiness, COTS negative derating, OCP 8.x bounding-box API, eval lexical leakage, and
  standards wording. Every blocking finding was resolved with dedicated regression tests before tagging.
- **Not yet proven:** live end-to-end error reduction of `mechdfx` prose vs baseline frontier models
  across an external benchmark of real industrial CAD assemblies.

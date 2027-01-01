# Evidence and limits

`mechdfx` guides an agent designing or auditing mechanical hardware packages. This document separates
three distinct categories of evidence so automated offline checks are never conflated with proven
end-to-end model uplift:

1. **Verified offline deterministic code gates** (scripts, JSON Schemas, STEP fixtures, CI hygiene).
2. **Offline smoke / trigger rubric & statistical infrastructure** (decision rubric, trigger suite,
   and exact paired statistics — offline tooling, not live model runs).
3. **Not yet proven** (live multi-trial paired uplift across frontier models on external execution-based
   CAD benchmarks).

A qualified human engineer always owns governing loads, non-conforming contact analysis (`FEMis`),
task-specific ergonomic assessments, Gate 0 OEM interface checks, and hardware release authority.

## 1. Verified offline deterministic checks

With Python 3.10+, `pytest`, `PyYAML`, and `jsonschema`, run from the repository root:

```bash
python3 -m pytest tests/ -q
python3 scripts/run_skill_evals.py
```

| Area | What is verified offline | Limit |
|---|---|---|
| **Stdlib calculators** (`scripts/tolerance_bearing_check.py`, `ergonomics_check.py`, `dfm_inspection_check.py`, `cots_envelope_check.py`, `ssot_bom_check.py`) | Exact `Decimal` JSON ingestion (`parse_float=Decimal`), exact `Fraction` / 60-digit rational-interval arithmetic (isolated `localcontext()`), strict JSON booleans, `--print-schema` + `difflib` key-error hints, DIN 2197-1 blind/through taps (STI/key-locking inserts, bolted-stack bottoming, radial/fillet walls), lug tear-out (`e/D`, AISC §J3.11), O-ring 5-gland stretch/swell/pressure-extrusion gate, ISO 261 presets + ISO 6789-1 bolt-torque error + `T_prev` + `F_loss` + VDI 2230 von Mises + under-head bearing, `fastener-spring-stack` (ISO 4762, DIN 2093/2092 Almen–Laszlo, helical, leaf-beam, radial overlap), `pin-locating`, rated WLL/sling-angle lifts + overhead `>5/>10 kg` & quantitative guide/tether checks + `component_library` `10°` bench CoG tilt, ISO 14253-1:2017 two-sided & one-sided USL/LSL guard bands + `TUR` + `stock-allowance`, multi-mode COTS (`rated` vs `rated_survival`, asymmetric margins, default `self_attested` `WARN`, SHA-256 `evidence_file` + `evidence_quote`, tabular `IEC 60204-1` `safety_interlocks`), anti-tautology SSOT (`--bom-csv`, `extract_checks`, `upstream_step_sha256_path`, `cad_mass_props_sync`, non-initial revision `--baseline` guard, `parent_assembly`, `mass_ledger`, designator ranges, `--standards-registry`), unified CLI exit codes (`0`/`1`/`2`/`3`/`64`), `--input -` stdin, and strict `--json` envelopes. | Screening calculators verify arithmetic/tabular invariants, declarative JSON extracts, and optional local SHA-256 artifact digests only — they do **not** verify that JSON inputs were accurately transcribed from primary manufacturer PDFs or controlled 2D drawings (`human_transcription_check_required`; 2D sheets require `>= 200 dpi` visual review), nor do they replace full VDI 2230 compliance-cone/fatigue solvers, nonlinear contact FEA (`FEMis`), full NIOSH RNLE / ISO 11228-1 task assessments, or governing-code certification. |
| **3D STEP audit** (`scripts/cad_dfa_audit.py`) | Automatic `disconnected_solids` gate, static collisions (`1e-6 mm³`), `fnmatch` glob expansion, single-part & group subassembly linear trajectory sweeps `T_i(s)` with tolerance-scaled Lipschitz margins, per-obstacle eval isolation, swept-AABB broad-phase culling, union-bound + selective Boolean fuse swept-volume certification (planar/axial-cylinder prisms & multi-face full spheres), non-destructive validated OCCT booleans (`HasErrors`/`isValid`), single-`Perform` `BRepExtrema`, OCP-first `--backend auto` + FreeCAD `DuplicateLabels` protection (`ISOK200` no suffix mutation) + `App::Link`/`App::LinkGroup` world-space loading, OCP/nanocct mm unit locking + direct `STEPCAFControl_Reader` XCAF loading, 5 3D tool probes (`cylinder`, `stepped_cylinder`, `line_segment_cylinder`, `wrench_arc`, `full_revolution`), grounded directed support graph + drop-through, step-invariant `gap(z)` with `stations`, `--list-parts`, and `--export-mass-props` (B-Rep volume & CoG). | Certifies linear translation trajectories only (rotational/helical/multi-segment paths require CAD kinematics or mockup). Requires local OCCT (`FreeCAD Part` or `OCP`/`nanocct`/`build123d`); fails closed (`exit 1`) when absent or on any OCCT kernel error. |
| **Input JSON Schemas** (`schemas/*.schema.json`) | 6 Draft 2020-12 closed-key schemas (`additionalProperties: false`) validated in CI via `Draft202012Validator.check_schema`, automated 1:1 `enum`/`oneOf` schema↔code parity + `--print-schema` tests, positive validation of all example JSONs, and negative unknown-key rejection synchronized with script exit `64` (`USAGE_ERROR`). `scripts/*.py` remain 100% stdlib-only. | Schemas enforce structural/range/mutual-exclusion contracts; cross-field engineering invariants remain enforced inside each script. |
| **Worked example** (`examples/flanged-housing-dfa/`) | Single-source parametric generator builds 12-solid Rev A & Rev B STEP assemblies, derives masses/CoGs/counts directly from OCCT solids, enforces Rev B FFF part numbers (`-02` on 5 changed parts), classifies RTDs as `unmodeled_discrete` + `requires_designator: true`, links `AR` bulk threadlocker `TLK-MED-243` to `assembly_torques`, and reproduces Rev A `FAIL` (`exit 2`) and Rev B `PASS` (`exit 0`, including `--baseline rev_a_ssot.json`) across both FreeCAD and `build123d`/OCP. | Demonstrates the 7 gates on a bolted flanged housing, not press-brake sheet-metal bend collisions, hinged doors, or multi-branch flexible harnesses. |
| **Packaging & anti-overfitting** | AgentSkills.io frontmatter (`description` with imperative + negative triggers, `compatibility <= 500`, `SKILL.md <= 230` lines), `.claude-plugin/plugin.json` (`homepage`/`repository` + `claude plugin validate`), strict OpenAI Codex `agents/openai.yaml` (`interface`/`policy` only, `25 <= short_description <= 64`, `$mechdfx`), index/line-count/schema/test-count sync, privacy scan, and P0 anti-overfitting deny-list. | Host discovery and plugin marketplace indexing depend on the target runtime. |

## 2. Offline smoke / trigger rubric & statistical infrastructure

- **Paired decision smoke rubric (`evals/prompts.json`):** 36 frozen cases including **16** matched
  single-variable `accept`/`withhold` A/B pairs (`16/36 = 44.4%` clean `accept` controls) plus 4
  escalation/advisory cases, guarded by automated anti-leakage tests (zero pre-computed numeric
  answers, zero inline policy-floor or schema-key hints, `±15%` per-pair length balance, and
  leave-one-pair-out bag-of-words AUC `<= 0.65`).
  - **Statistical power scope (explicit):** `evals/prompts.json` is a **prose-only offline regression
    and smoke suite**, **not** a powered live benchmark. Per Connor (1987), detecting a paired
    improvement of `Δp = 0.20` at discordant rate `p_disc = 0.30` (`α = 0.05`, `80%` power) requires
    `N ≈ 57` independent task clusters (and even `5 vs 0` discordant wins gives exact McNemar
    `p = 0.0625`, mid-p `0.03125`). With only `16` matched pairs (`20` total clusters), the suite is
    intentionally **underpowered** for statistically significant uplift claims; `--compare` explicitly
    sets `underpowered_warning: true` whenever `n_clusters < 30` or `b + c < 10`.
- **Trigger routing suite (`evals/trigger_prompts.json`):** 24 balanced implicit-trigger cases
  (`12` `should_trigger: true` covering early design and all 7 gates without naming `mechdfx`/`DfX`, `12` hard
  near-miss `should_trigger: false` testing the `FEMis` FEA/CFD/GCI boundary, PCB layout, software,
  and non-engineering tasks), validated structurally offline and scorable via `--score-triggers`.
- **Stdlib paired inference (`scripts/run_skill_evals.py`):** Offline JSONL `--score` / `--compare`
  / `--score-triggers` tooling implementing Wilson 95% CIs, exact & mid-p McNemar (Fagerland et al.,
  2013, including exact `b == c > 0` branch), Newcombe Method 10 paired difference CIs (with
  continuity correction), Holm-Bonferroni adjustment, cluster-level (`pair_id`) SEs (Miller, 2024),
  FAR/FWR safety asymmetry, and multi-trial `pass@k`/`pass^k`. All formulas are unit-tested offline;
  no live model runs have been executed or claimed here.

## 3. Independent pre-release audits & what is not yet proven

- **Independent pre-release audits:**
  - `v0.1.0` underwent two independent cross-model read-only adversarial audits before tagging.
  - `v0.2.0` underwent 10 independent standards-verified logical-part reviews across skill architecture,
    evals/statistics, OCCT geometry, DFA kinematics, fasteners/tools, GD&T/stack-up/seals, ergonomics/handling,
    DFM/metrology, routing/COTS/safety, and SSOT/examples, with every blocking finding verified by
    regression tests across both FreeCAD and `build123d`/OCP backends before tagging.
  - `v0.4.1` underwent two independent adversarial full-codebase and STEP-geometry audits plus a
    follow-up read-only verification review, closing a real `-0.20 mm` O-ring groove wall breach in
    the `flanged-housing-dfa` Rev B example, correcting diametral-to-radial tolerance derivation, and
    eliminating 30+ false-`PASS` loopholes across all 7 deterministic scripts.
- **Not yet proven:** live multi-trial paired uplift (`pass@k`, `pass^k`, FAR/FWR, token/latency
  overhead, and sycophancy resistance) of `mechdfx` vs baseline frontier models on external
  execution-based mechanical CAD benchmarks (such as `WatchYourSTEP` or `CADAgentBench`) remains
  unmeasured until live paired runs are executed and published.

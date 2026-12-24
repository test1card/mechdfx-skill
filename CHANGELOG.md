# Changelog

## [0.4.0] - 2026-12-24

Major field-hardened, domain-neutral engineering upgrade closing 7 schema/code bugs, 4 false-`PASS`
loopholes, and 7 universal hardware DfX gates surfaced by a real multi-hundred-solid assembly audit
and independent architectural review — with automated 1:1 schema↔code parity enforcement and `--print-schema`
across all 6 schema-backed scripts.

- **Schema↔code parity & developer ergonomics (all 6 scripts + schemas):**
  - Added `--print-schema` and structured `difflib` close-match unknown-key diagnostics across all 6
    scripts (`tolerance_bearing_check.py`, `ergonomics_check.py`, `dfm_inspection_check.py`,
    `cots_envelope_check.py`, `ssot_bom_check.py`, `cad_dfa_audit.py`).
  - Added automated 1:1 `enum`/`oneOf` schema↔code parity tests in `tests/test_cli_and_schemas.py`
    (fixing prior `oring_groove` `gland_type`/`corner_count=0` drift and enforcing `torque_nm` XOR
    `target_preload_n` & `proof_strength_mpa` NAND `yield_strength_mpa` in `tolerance_batch.schema.json`).
- **Fasteners, springs, blind/through taps & 2-pin locating (`scripts/tolerance_bearing_check.py`):**
  - `blind-tap`: added STI wire (`wire_sti`) & key-locking (`key_locking`) insert support
    (`insert_outer_major_dia_mm > nominal_dia_mm`, `boss_od_mm`), full bolted-stack extreme checks
    (preventing bolt bottoming in blind runout before clamping), radial wall / counterbore / adjacent
    fillet-or-weld clearance, and `through_tap` + `backside_clearance_to_obstacle_mm`.
  - `bolt-torque`: added built-in `ISO_METRIC_PRESETS` (`M1.6..M24`, exact ISO 724 geometry),
    `max_allowed_preload_n`, and direct under-head bearing stress checking (`head_bearing_od_mm`,
    `hole_or_spring_id_mm`, `allowable_surface_pressure_mpa`).
  - New `fastener-spring-stack` check: verifies real `ISO 4762` catalog lengths + CAD head-height/diameter
    anti-cheat, real `DIN 2093` disc-spring catalog (`D_e >= 8 mm`), exact 60-digit `Decimal` `DIN 2092`
    Almen–Laszlo disc-spring force & `0.75·h_0`/`0.80·F_flat` overload + multi-disc `has_guide_element`,
    helical solid-length clash, leaf-beam boundary-condition stiffness (`simply_supported`, `clamped_clamped`,
    `cantilever`), and `head <-> washer <-> spring <-> hole` radial bearing overlap.
  - New `pin-locating` check: bans press/transition fits on `removable_side`, checks 2-pin positional +
    thermal overconstraint (`round` vs `diamond` `DIN 6321 Form C` exact chord-corner float vs `slotted`),
    and reports angular repeatability.
- **DFM stock cleanup & one-sided lower limits (`scripts/dfm_inspection_check.py`):**
  - Added `stock-allowance` subcommand & batch check verifying raw-stock minus tolerance and warp
    allowance against finished dimension + `machined_sides × min_skim_per_side`.
  - Extended `metrology-guardband` to support one-sided lower specification limits (`lsl` + `one_sided=True`).
- **Closed overhead handling loophole & added quantitative guide/tether checks (`scripts/ergonomics_check.py`):**
  - **Breaking tightening:** `overhead`/`inverted` installs without a rated lifting provision now emit
    `WARN` above `5 kg` and `FAIL` above `10 kg` (`overhead_warn_limit_kg`/`overhead_fail_limit_kg`) —
    guide studs alone no longer clear unsupported heavy overhead lifts.
  - Added quantitative `guide_engagement_mm >= critical_guided_stroke_mm` (missing engagement fails
    closed `INCONCLUSIVE`), `withdrawal_stroke_mm <= available_clearance_mm`, `attached_tethers`
    (`slack_mm`, `unmated_before_move`), `lift_point_z_mm > cog_z_mm`, `component_library` refs, and
    deduplicated `hull_vertices_mm` output.
- **3D OCCT STEP auditing (`scripts/cad_dfa_audit.py`):**
  - Fixed FreeCAD numeric-suffix label corruption (`ISOK200 -> ISOK201`) by enabling `DuplicateLabels=True`
    during `Import.insert` (restored cleanly in `finally:`) and prioritized `ocp` before `freecad` in
    `--backend auto`.
  - Added automatic fail-closed `disconnected_solids` gate (`allow_multisolid_parts` globs), `fnmatch`
    glob expansion across all part lists, multi-part group subassembly sweeps (`assembly_steps[i].parts`),
    3 new 3D tool probes (`stepped_cylinder`, `line_segment_cylinder`, `full_revolution`), and `--list-parts`
    / `--export-mass-props` (exact B-Rep volume, CoG, bbox, `solid_count`, `ergonomics_component_library`).
- **Multi-mode COTS, strict provenance & tabular safety interlocks (`scripts/cots_envelope_check.py`):**
  - **Breaking tightening:** `part_number` is now required (`null`/blank raises `SCHEMA_ERROR`, omitted
    fails closed `INCONCLUSIVE`); unpinned `self_attested` items now emit **`WARN` (`exit 3`) by default**
    unless `--allow-self-attested` is explicitly passed.
  - Added `operating_modes` (`active_items`/`inactive_items`) + `rated_survival` vs active `rated`,
    asymmetric `<qty>_min/max_<unit>` in `margin_required` and `warn_headroom`, `evidence_quote`
    substring verification inside pinned text sidecars, and tabular `IEC 60204-1` `safety_interlocks`
    validation (banning E-stop Cat 2, `reset == restart`, shared normal/E-stop, and un-gated startup trips).
- **Anti-tautology SSOT & native source checks (`scripts/ssot_bom_check.py`):**
  - **Breaking tightening:** non-initial `document_header.revision` (anything outside `A/0/1/DRAFT/WIP/...`)
    without `--baseline` or `--initial-release` now fails closed as `INCONCLUSIVE` (`exit 1`).
  - Added external `--bom-csv` tabular reconciliation, declarative JSON dot-path `extract_checks`,
    `upstream_step_sha256_path` staleness guard vs `cad_step`, `cad_mass_props_sync` vs `cad_dfa_audit
    --export-mass-props`, non-empty `assembly_drawings` guard, `parent_assembly` hierarchy + cycle checks,
    `(drawing_id, balloon)` scoping, `definition_type` (`inline_bom_dimensions`), `mass_ledger`,
    designator range expansion (`EK4.1–EK4.4`) + `external_support` scope, `port_connections` /
    `routed_lengths`, and pluggable external `--standards-registry`.
- **Examples, evals & governance (`examples/`, `evals/`, `SKILL.md`, `references/`):**
  - Pinned local `rtd_wide_100_datasheet.txt` SHA-256 + `evidence_quote` into `examples/flanged-housing-dfa/rev_b_cots.json`.
  - Expanded `evals/prompts.json` to **36** cases / **16** leak-free matched A/B pairs (`pair-13`..`pair-16`)
    and `tests/test_scripts.py` to **40** calculator/CAD test functions.
  - Added anti-cheat invariants and mandatory `>= 200 dpi` visual 2D drawing sheet inspection rule to `SKILL.md` (`105` lines).

## [0.3.0] - 2026-12-24

Separated arithmetic/tabular compliance from evidence provenance in COTS and SSOT checkers, added
optional local SHA-256 artifact pinning, closed the omitted-`source_type` COTS loophole, and shipped
a reproducible side-by-side 3D Rev A vs Rev B demo GIF.

- **Separated numeric vs provenance status & SHA-256 pinning (`scripts/cots_envelope_check.py`, `schemas/cots_envelope.schema.json`):**
  - **Breaking tightening:** omitting `source_type` on a COTS item now fails closed as `INCONCLUSIVE`
    (`exit 1`, `evidence_status: "unverified"`) instead of passing silently; an authoritative
    `source_type` (`primary_datasheet`, `oem_drawing`, `manufacturer_certificate`, `test_report`) is
    required alongside `verified: true` and `datasheet_source`.
  - Separated top-level and per-item `numeric_status` (arithmetic limit compliance) from
    `provenance_status` / `evidence_status` (`artifact_hashed`, `self_attested`, `unverified`,
    `hash_mismatch`), plus `evidence_summary`, `verification_boundary`, and
    `human_transcription_check_required: true`.
  - Added optional `evidence_file` + `evidence_sha256` local SHA-256 verification with `--base-dir`
    and `--require-evidence-files` (fails closed on missing file or SHA-256 mismatch).
- **Separated tabular consistency vs source provenance (`scripts/ssot_bom_check.py`, `schemas/ssot_package.schema.json`):**
  - Separated `tabular_consistency_status` (1:1 agreement across JSON tables) from
    `provenance_status` (`artifact_hashed`, `unpinned_json_only`, `missing_artifact`, `hash_mismatch`)
    plus `verification_boundary` and `human_transcription_check_required: true`.
  - Added optional `source_artifacts` (`role -> {path, sha256}`) local SHA-256 verification with
    `--base-dir`, `--require-source-artifacts`, `verified_source_artifacts`, and
    `diffs["source_artifacts"]`.
  - Updated `examples/flanged-housing-dfa/generate_example.py` to embed real SHA-256 digests of
    `rev_a_defective.step` and `rev_b_fixed.step` in `rev_a_ssot.json` / `rev_b_ssot.json`.
- **Visual Rev A → Rev B 3D demo (`assets/rev_a_vs_rev_b_demo.gif`, `examples/flanged-housing-dfa/render_demo_gif.py`):**
  - Added a reproducible 3D cutaway animation (FreeCAD + `pvpython` + Pillow + `ffmpeg`, `332 KiB`)
    embedded in `README.md` and `examples/flanged-housing-dfa/README.md` showing static 0-collision
    CAD failing both the `+Z` insertion sweep (`R=28 mm` internal lip, `gap(z) = 0.70 mm`) and the
    60° finite-width wrench swing (`base_flange` guard wall) in Rev A vs passing cleanly in Rev B.
- **Documentation & verification boundary (`SKILL.md`, `references/routing-cots-safety.md`, `references/ssot-release-governance.md`, `EVIDENCE.md`):**
  - Explicitly documented that calculators verify arithmetic/tabular consistency and optional SHA-256
    file digests, while human verification of source PDF/drawing transcription remains mandatory.

## [0.2.1] - 2026-12-24

Post-review parity polish closing all remaining non-blocking observations from the 10-part `v0.2.0` audit:

- **`scripts/ergonomics_check.py`:** Require verified `lifting_wll_kg` (`wll_val is not None`) before clearing `one_handed`/`awkward_posture` escalations via `has_lifting_provision=True`.
- **`scripts/ssot_bom_check.py`:** Enforce strict boolean validation on `fff_interchangeable` unconditionally across all `bom_items` rows (not only when baseline deltas exist).
- **`scripts/tolerance_bearing_check.py`:** Omit empty `tearout: {}` key when `clear_dist_lc_mm` is supplied without `edge_dist_mm` or `f_u_mpa`; add explicit `t_eff_min <= 0` regression assertions.
- **`schemas/*.schema.json`:** Align schema bounds 1:1 with script validation (`dfm_inspection.schema.json`: `corner_radius_mm >= 0`, `min_bend_radius_factor > 0`; `tolerance_batch.schema.json`: `0 < tool_usable_min_pct < 100`, `max_proof_utilization <= 1`; `ssot_package.schema.json`: allow `null` on optional `drawing_callouts` / `schematic_designators` / `bom_designators`).
- **`references/routing-cots-safety.md`:** Explicitly note `SRP/CS` subsystems under `ISO 13849-1:2023` Cl. 5 SRS.

## [0.2.0] - 2026-12-24

Standards-verified engineering, geometry, CLI-contract, schema, and evaluation upgrade across all
7 universal DfX gates (backward-compatible Python APIs; deliberate CLI exit-code separation `2 -> 64`
for usage/schema errors).

- **Packaging, CLI contract & Draft 2020-12 JSON Schemas:**
  - Rewrote `SKILL.md` frontmatter `description` with imperative activation cues, `.step`/`.stp`/BOM
    cues, and explicit negative triggers (`FEMis` FEA/CFD boundary, PCB, pure software); added
    `compatibility` field (`<= 500` chars).
  - Added `homepage` and `repository` to `.claude-plugin/plugin.json` and brought `agents/openai.yaml`
    into strict OpenAI Codex `openai.yaml` schema conformance (`interface` + `policy` only,
    `25 <= short_description <= 64`, `$mechdfx` in `default_prompt`).
  - **Breaking CLI exit-code refinement (`2 -> 64`):** separated CLI/usage/schema/missing-file errors
    (`exit 64`, `EX_USAGE`, `status: "USAGE_ERROR"`, structured `error_code`) from genuine engineering
    gate rejections (`exit 2`, `status: "FAIL"`) across all 7 scripts; standardized `--json` envelopes
    (`schema_version: "1.0"`, `check`, `error_code`, suppressed stderr noise) and added `--input -` /
    `--plan -` stdin support.
  - Shipped 6 closed-key Draft 2020-12 input schemas in `schemas/*.schema.json` validated in CI
    (keeping `scripts/*.py` 100% stdlib-only).
- **New Gate 5 deterministic checker (`scripts/dfm_inspection_check.py`):**
  - Exact-rational stdlib validator with 3 narrow subcommands: `metrology-guardband` (`ISO 14253-1:2017`
    95% default `1.65·u_c` vs conservative `U`, two-sided & one-sided `TUR`, collapsed-zone &
    uncertainty-zone detection), `pocket-tool` (corner clearance, `L/D`, and true `(L/L_ref)³·(D_ref/D)⁴`
    deflection ratio), and `sheet-metal` (bend radius, flange, hole-to-bend, bend relief, PEM edge).
- **OCCT 3D STEP auditor hardening (`scripts/cad_dfa_audit.py`):**
  - Closed non-additive piecewise `vol_tol` seam-split loophole via union bound + selective Boolean fuse
    without double-counting false failures; added multi-face full sphere certification.
  - Hardened both backends (`SetNonDestructive(True)`, `HasErrors()`, `BRepCheck_Analyzer`/`isValid()`,
    single-`Perform()` `BRepExtrema` with `Extrema_ExtFlag_MIN`, non-fatal `bop_warning_count`).
  - Scaled Lipschitz sweep margins & AABB pads by `kernel_tol` + B-Rep `max_tolerance`; cached optimal
    AABBs (`AddOptimal` / `optimalBoundingBox`) with $O(1)$ translation; added swept-AABB broad-phase
    culling and per-obstacle sweep eval isolation.
  - Fixed FreeCAD `App::Link` / `App::LinkGroup` recursive world-space STEP loading (`UseLinkGroup=True/False`)
    and OCP/nanocct millimeter unit locking (`xstep.cascade.unit=MM`, `SetSystemLengthUnit`,
    `XCAFDoc_DocumentTool.SetLengthUnit`) + direct `STEPCAFControl_Reader` XCAF assembly loader.
  - Emitted per-station `stations` in `gap(z)` output with conservative 3-band threshold semantics and
    AABB slab pre-filtering.
- **Deterministic tabular calculator upgrades:**
  - `tolerance_bearing_check.py`: lug/clevis shear tear-out (`e/D`, AISC 360-22 §J3.11) on
    `projected_cylinder`; DIN 2197-1:2015 tap chamfer forms A–F + `chip_clearance_mm` + CLI
    `--min-runout-pitches` + `remaining_wall_basis` on `blind-tap`; concave bottom fillets vs convex
    `top_edge_radius_max_mm`, `draft_deg`, `gland_type`, ID stretch, thermal/fluid swell, and
    fail-closed pressure extrusion gate on `oring-groove`; ISO 6789-1:2017 tool error (`±6%/±4%`),
    prevailing torque `T_prev`, `preload_loss_n`, `alpha_a`, and optional VDI 2230-1:2015
    separated-friction combined axial+torsional von Mises check (both `(μ_G,min, μ_K,min)` and
    `(μ_G,max, μ_K,min)` corners) on `bolt-torque`.
  - `ergonomics_check.py`: rated lifting WLL & ASME B30.26 / ISO 3266 sling-angle checks, one-handed /
    awkward-posture escalation, exact `10°` tilt-angle stability gate + mandatory explicit
    `load_height_mm` + strict state/component key validation + per-state `hull_vertices_mm`, symmetric
    `>= 2` jack-screw anti-binding gate, no verification bypass, and `aid_capacity_n` /
    `sealing_land_protected` checks.
  - `cots_envelope_check.py`: unioned `operating_envelope` + item `environments` (with explicit
    `override_environments`), rejection of misplaced `prohibited_environments` in operating blocks,
    `source_type` provenance classification, exact-`Fraction` piecewise-linear `derating_curve`
    (fail-closed out-of-domain), and live `warn_headroom` (`exit 3`) + `warn_items`.
  - `ssot_bom_check.py`: tightened mass tolerances (`0.2 g` / `1%` per-part, `0.5%` rollup) + separated
    modeled/unmodeled/consumable/`unquantified_ar_items` rollups, `cad_status` + `"AR"` + `uom` +
    in-CAD contradiction check, drawing `material` symmetry, `requires_designator`, `lube_or_locker_pn`,
    `document_header`, and `--baseline` FFF ECO delta verification.
- **Standards-verified reference upgrades (`references/*.md`) & worked example (`examples/flanged-housing-dfa/`):**
  - Updated all 7 reference documents to current verified editions (`ISO 5459:2024`, `ISO 286-2:2010`,
    `ISO 8735`, `IEC 60300-3-10:2025`, `ISO 15534-2/-3`, `ISO 6789-1/-2:2017`, `VDI 2230-1:2015`,
    `DIN 2197-1:2015`, `ISO 11228-1:2021/-3:2026`, `ISO 13854:2017`, `ISO 13732-1/-3`, `ASME B30.26`,
    `ISO 3266`, `ASME PCC-1-2022`, `ASME Y14.5-2018` Rule #1 vs `ISO 8015:2011`, `ISO 22081:2021`,
    `ISO 2768:2026`, `ISO 3601-2:2025`, `AISC 360-22 §J3.11`, `ISO 14253-1:2017`, `ISO 21920-1:2021`,
    `ISO 5817:2023` vs `ISO 10042:2018`, `ISO 13920:2023`, `ISO/ASTM 52910/52911`, `IPC/WHMA-A-620F`,
    `IEC 60664-1:2020`, `IEC 60529`, `ISO 13849-1:2023`, `ASME Y14.35-2025`, `IEC 81346-2:2026`,
    `ISO 10303-242:2025`).
  - Upgraded `examples/flanged-housing-dfa/` with FFF Rev B part numbers (`-02` for 5 changed parts),
    `unmodeled_discrete` RTD with `requires_designator: true`, `bulk_consumable` `"AR"` threadlocker
    linked to `assembly_torques`, drawing `material` column, `primary_datasheet` `source_type`, and
    `--baseline` verification.
- **Eval rubric & offline paired inference (`evals/`, `scripts/run_skill_evals.py`, `EVIDENCE.md`):**
  - Eliminated prompt leakage in `pair-2`, `pair-4`, `pair-5`, and `pair-7`; added 4 leak-free matched
    pairs (`pair-9-diamond-pin`, `pair-10-metrology-tur`, `pair-11-surface-weld-spec`,
    `pair-12-estop-stop-cat` → 28 cases, 12 pairs, 42.9% accept); added `evals/trigger_prompts.json`
    (22 balanced implicit/negative routing cases).
  - Hardened `run_skill_evals.py` with strict `argparse`, DoS-safe numeric exponent guard, `--emit-prompts`,
    `--score`, `--compare`, `--score-triggers`, Wilson CI, exact/mid-p McNemar (Fagerland 2013),
    Newcombe Method 10 paired CI, Holm-Bonferroni, and cluster-aware SE / `underpowered_warning`.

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

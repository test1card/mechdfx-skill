# Changelog

## Unreleased

- Added a route from a mechanical brief to concept selection, layout, verification and prototype feedback. Included a decision record, a flanged housing example and guidance on rechecking design changes.
- Added two routing prompts for early design work and a solver-only request. The seven DfX gates and release criteria are unchanged.

## [0.7.0] - 2026-12-28

Triad 1.2 release adding parent-guarded OCCT timeout/phase profiling, shared `quantity_catalog.json`
dimensional validation, a generic pluggable external standards corpus loader, and a compact
multi-zone COTS `zone_matrix` generator — with zero Lean dependency and zero domain/private-repo lock-in.

- **OCCT timeout guard & phase profiling (`scripts/cad_dfa_audit.py`):**
  - Instrumented all audit phases (`import`, `validity`, `detached`, `static_pairs`, `trajectory_sweep`,
    `tool_access`, `support_checks`, `clearance_profiles`) with `--profile-phases` flushed stderr logs
    and `phase_timings_s` in JSON output.
  - Added parent-process `--timeout-s` and `--pair-timeout-s` guards using job/chunk subprocess
    isolation: on timeout, always emits valid `INCONCLUSIVE` (`exit 1`) JSON with all defects already
    found, `timed_out_phase`, `unchecked_pairs`, and `triad_envelope.v1`.
- **Shared quantity & unit catalog (`schemas/quantity_catalog.json`, `schemas/triad_requirement.schema.json`, `scripts/triad_contract.py`):**
  - Bundled the frozen Triad 1.2 `triad.quantity_catalog.v1.2` catalog (`mm2`, `m2`, `J`, `mJ`, `uW`,
    `s`, `ms`, `K/W`, `m2*K/W`, `V`, `A`, `Ohm`, `deltaK`, `deltaC`, etc.).
  - Enforced fail-closed dimensional validation in `validate_triad_requirement`: metric suffixes/prefixes
    mismatched against `criterion.unit` (e.g. `contact_area_mm2` with `"mm"` or `delta_T_deltaK` with `"K"`)
    fail closed with `ValueError` / `SCHEMA_ERROR`.
- **Format-agnostic pluggable external standards corpus loader (`scripts/ssot_bom_check.py`, `schemas/ssot_package.schema.json`):**
  - Added `--standards-dir <dir>` (and `TRIAD_STANDARDS_DIR` env fallback) supporting any mix of
    JSON/YAML (flexible key aliases: `code`/`designation`/`standard`/`number`/`id`, optional
    `verified`/`status`/`quality`/`complete`, optional `clauses`/`sections`/`items`), Markdown/TXT
    (frontmatter/`#` heading/filename + numbered section headings), PDF (filename + SHA-256,
    `reference_file_present` with no fake OCR), and optional `.standards-map.json` field overrides.
  - Emits honest `reference_verified` / `reference_file_present` status with pinned SHA-256
    (`verification_scope: "reference_existence_only"`, never claiming automatic substantive compliance).
- **Multi-zone COTS generator (`scripts/cots_envelope_check.py`, `schemas/cots_envelope.schema.json`):**
  - Added top-level `zone_matrix` + per-item `zone` / `zones` (plus `--expand-zones-only` and
    `expand_zone_matrix()`), expanding compact zone tables into `item.operating_modes` with fail-closed
    zone-coverage checks while keeping 100% backward compatibility with `operating_modes`.

## [0.6.0] - 2026-12-26

Triad 1.1 cross-tool hardening release closing part-pair swap and failed hardware-test gaps across
`working_clearance_cad.v1` and `triad_requirement.v1`, with zero Lean dependency.

- **Canonical part-pair binding in `working_clearance_cad.v1` (`scripts/triad_contract.py`, `scripts/cad_dfa_audit.py`, `schemas/working_clearance_cad.schema.json`):**
  - Every `working_clearance_cad.v1` witness now emits top-level `group_a` and `group_b` (sorted,
    deduplicated, trimmed, wildcard-free, strictly disjoint concrete CAD part names) across all four
    modes (`--step` expanded OCCT solids, `--cad-facts`, `--cad-report`, and explicit `g_cad_min_um`)
    and records `"part_pair_binding"` in `triad_envelope.checked_items`.
  - `cad_dfa_audit.py` now records concrete sorted `group_a_parts` and `group_b_parts` on every
    `clearance_profiles[]` result.
- **Failed hardware test enforcement (`scripts/triad_contract.py`, `schemas/triad_requirement.schema.json`):**
  - Aligned `EXPERIMENTAL_STATUSES` 1:1 with Triad 1.1 (`PENDING_HARDWARE`, `IN_PROGRESS`, `PASS`,
    `FAIL`, `FAILED`, `INCONCLUSIVE`, `NOT_REQUIRED`).
  - Any requirement with `experimental_status == "FAILED"` (or `"FAIL"`) forces `validate_triad_requirement_doc`
    to return `"FAIL"` (never `"PASS"` or `"WARN"`).
- **Documentation (`README.md`):**
  - Added the **Triad End-to-End Demo (CAD -> FEM -> Lean 4)** section linking `FEMis v1.5.0`,
    `MechDfX v0.6.0`, and `EngCert v4.4.0`.

## [0.5.0] - 2026-12-26

Triad 1.0 cross-tool contract integration (`triad_envelope.v1`, provenance gating, CAD facts extraction
+ 36 mm vs 15 mm plate stock regression, RKD/SSOT alignment, VCRM ↔ Charter `triad_requirement.v1`,
and `working_clearance_cad.v1` witness) with zero Lean dependency.

- **Unified Triad envelope & provenance gates (`scripts/triad_contract.py` + all 6 calculators):**
  - Attached canonical `triad_envelope.v1` to all 6 deterministic scripts preserving existing JSON keys
    and exit codes (`0/1/2/3/64`).
  - Enforced the 6-value provenance enum (`measured_cad`, `extracted_drawing`, `catalog_datasheet`,
    `computed_solver`, `confirmed_engineer`, `agent_assumption`): `agent_assumption` blocks clean `PASS`,
    and manual/explicit dimensions or clearances cannot forge `measured_cad`.
- **CAD facts extraction & 3D stock-allowance gate (`scripts/cad_dfa_audit.py`, `scripts/dfm_inspection_check.py`):**
  - Added `--export-cad-facts` (`overall_dims_mm`, `bbox_mm`, `volume_mm3`, `cog_mm`, `pairwise_min_clearances`)
    and 3D CAD envelope stock checks in `dfm_inspection_check.py` (mandatory 36 mm flange vs 15 mm plate → `FAIL`).
- **RKD/SSOT alignment (`scripts/ssot_bom_check.py`, `schemas/ssot_package.schema.json`):**
  - Added canonical `document_header.designation` alias with fail-closed conflict vs `doc_id`/`document_id`,
    `bom_qty_classification` (`discrete`, `continuous_milli`, `as_required`), and exact `ROUND_HALF_UP`
    for `continuous_milli` with fail-closed `INCONCLUSIVE` when positive quantities round to `0 milli`.
- **VCRM ↔ Charter & working clearance (`scripts/triad_contract.py`, `schemas/triad_requirement.schema.json`, `schemas/working_clearance_cad.schema.json`):**
  - Aligned `triad_requirement.v1` 1:1 with Triad Addendum 1.0.1 (`verification_method`, `analysis_status`,
    `experimental_status`, `criterion.op` incl. `within` with `abs_tol`/`rel_tol`, and §4.4 units + `dimensionless`).
  - Added `working_clearance_cad.v1` integer-micrometer witness with exact rational floor and strict upstream CAD validation.

## [0.4.1] - 2026-12-26

Adversarial security & physics hardening release closing a real O-ring groove wall breach in the
`flanged-housing-dfa` Rev B fixture and 30+ false-`PASS` loopholes across all 7 deterministic
scripts discovered by two independent read-only audits.

- **Worked example geometry & completeness (`examples/flanged-housing-dfa/`):**
  - Fixed the `-0.20 mm` radial breach where Rev B guide-stud holes (`R_circle = 44.0`, `r = 3.4` →
    `R_inner = 40.60 mm`) broke into the machined static face O-ring groove (`R_out = 40.80 mm`):
    moved `GUIDE_STUD_CIRCLE_R` to `47.0 mm` (`+2.80 mm` unbroken outer groove wall, verified by a
    dedicated OCCT solid-volume witness probe in `tests/test_examples.py`).
  - Corrected diametral-to-radial tolerance math (`Ø28.0 ± 0.25 mm → R_max = 14.125 mm`; Rev A
    `seat_ring` `Ø31.7 ± 0.25 → t_min = 1.60 mm`, Rev B `Ø34.5 ± 0.25 → t_min = 3.00 mm`).
  - Increased blind M6 tap drill depth to `13.0 ± 0.2 mm` with explicit bolted-stack verification,
    added `ORING-AS568-234` to BOM & drawings, added `rev_a_dfm.json` / `rev_b_dfm.json`, added all 6
    bolt socket probes + explicit `bearing_mechanism: "threaded_fastener"` + `verification_ref` to
    `assembly_plan.json`, added `support_plane_z_mm` & `component_library` to ergonomics, and marked
    `rtd_wide_100_datasheet.txt` explicitly as a synthetic example fixture.
- **3D OCCT STEP auditing (`scripts/cad_dfa_audit.py`, `schemas/assembly_plan.schema.json`):**
  - Fixed `stage_after_part` on simultaneous group steps so sibling parts installed in the same step
    are always included in tool-collision checks.
  - Closed the trivial zero-distance `"*"` group sweep loophole (`INCONCLUSIVE` + `partial_audit=True`
    unless explicitly marked `preassembled: true` with `preassembled_ref`).
  - Pre-existing allowed static overlap (`v0 > vol_tol`) no longer proves geometric contact support
    unless `bearing_mechanism` (`threaded_fastener` / `interference_fit`) and `verification_ref` are
    declared.
  - Anchored settling probes around the exact initial clearance gap so thin supporting plates/shims
    (`0.02 mm`) are never skipped.
  - Fixed `full_revolution` `axial_travel_mm` sweep direction strictly along `+axis` (not symmetric),
    matched literal bracketed part names (e.g. `Part[1]`) before `fnmatch` globs, rejected overlapping
    `clearance_profiles` `group_a & group_b`, suppressed C++/OCCT stdout noise during `--json`, and
    embedded `step_sha256` into `--export-mass-props` and audit CLI outputs.
- **Fasteners, springs, seals & locating pins (`scripts/tolerance_bearing_check.py`, `schemas/tolerance_batch.schema.json`):**
  - `blind-tap`: manual `thread_engagement_min_mm` can no longer override a smaller bolted-stack
    engagement (flags `FAIL` on optimistic contradiction and uses `min(manual, stack)`).
  - `bearing-wall`: rejects contradictory `clear_dist_lc_mm > edge_dist - d/2` and fails closed
    (`INCONCLUSIVE`) if `force_n > 0` without an allowable stress limit.
  - `oring-groove`: accounts for tapered groove width from `draft_deg > 0`, fails closed (`INCONCLUSIVE`)
    on undercut `gland_type: "dovetail"`, and enforces explicit `max_allowable_extrusion_gap_mm` even
    when `has_backup_ring=true` (`WARN` if omitted).
  - `bolt-torque`: `iso_metric_preset` output now reports effective overridden dimensions.
  - `fastener-spring-stack` & `pin-locating`: closed `STACK_ARRANGEMENTS` enum in Python & schema,
    `DIN 2093` out-of-subset sizes now fail closed (`INCONCLUSIVE`), `DIN 2092` cross-checks
    `applied_force_max_n` against Almen–Laszlo `F(work_deflection_mm)`, interference pin fits clamp
    play at `>= 0` (no negative angular play), and added direct `fastener-spring-stack` & `pin-locating`
    CLI subcommands.
- **Ergonomics, DFM, COTS & SSOT (`scripts/ergonomics_check.py`, `dfm_inspection_check.py`, `cots_envelope_check.py`, `ssot_bom_check.py`, `run_skill_evals.py`):**
  - `ergonomics`: bare `has_lifting_provision=true` without WLL no longer clears carry/overhead warnings,
    fixed eyebolt angle limits run even without WLL, rejects `min_tip_sf < 1` / `required_jack_sf < 1`,
    and unconditionally fails `sealing_land_protected=false` whenever pry/puller aids are used.
  - `dfm-inspection`: `pocket-tool` requires `holder_clearance_verified: true` whenever
    `tool_overhang_mm < pocket_depth_mm` (`INCONCLUSIVE` if omitted, `FAIL` if `false`), stops inventing
    origin-dependent `lsl / U` TUR on one-sided lower limits, and sets collapsed `acceptance_zone` to `None`.
  - `cots-envelope`: merges per-item `operating_modes` with global top-level modes (can no longer hide
    extreme global modes), validates strict `list[str]` on `active_items`/`inactive_items`, requires
    non-empty local `environments` with `override_environments=true`, compares opposite-bound `op_min`
    against effective derated upper limits (even if `rated.<qty>_min` is omitted), evaluates
    `derating_curve` over the full `[x_min, x_max]` interval, fails empty `modes_armed: []`, prints
    interlock failures in text CLI output, and enforces `estop -> stop_category` in `cots_envelope.schema.json`.
  - `ssot-bom`: `cad_mass_props_sync` fails closed on `total_mass_kg=null` and verifies `step_sha256`
    plus stale unchanged `cad_step.sha256` across changed CAD parts; closes `DOCUMENT_HEADER_KEYS` in
    Python & schema; blocks empty/self/cross-doc baselines; prevents `mass_ledger` from masking unmodeled
    BOM mass; normalizes `routed_lengths` units (`mm/cm/m/in/ft`) strictly to meters; tracks `uom` and
    `standard_ref` changes in `--baseline` FFF deltas; enforces strict standards-registry keys/aliases;
    and maps malformed CSV decimals to clean exit `64` JSON `SCHEMA_ERROR`.
  - `run_skill_evals.py`, `evals/prompts.json`, `references/`: fails closed (`INCONCLUSIVE`) on
    incomplete eval subsets (unless `--allow-subset`), zero parsed responses (`far=None`,
    `raw_unparsed_accept_count`), or mismatched pair trial keys; rejects duplicate `(id, trial)` and
    mutually exclusive CLI flags; aligned RNLE `HM`, slot-length, and `ISO 21920` supersession notes.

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

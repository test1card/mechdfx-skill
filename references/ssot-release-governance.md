# Gate 7 — SSOT, Configuration Control & Release Governance

> **Core invariant:** Even a flawless 3D model fails on the shop floor if the BOM orders 6 bolts while
> the drawing calls out 8, a released part number silently changes form/fit, a schematic mixes reference
> designation standards, or an agent stamps untested CAD as "Production Approved".

## 1. Single Source of Truth (SSOT) 1:1 reconciliation

Run `scripts/ssot_bom_check.py --input ssot.json --json` before every design freeze and ECO (with
`--baseline <prev_ssot.json>` on revisions). All artifacts reconcile 1:1 from one master baseline:

| Artifact pair | Automated by `ssot_bom_check.py`? | Fields reconciled 1:1 |
|---|---|---|
| **CAD ↔ BOM** | **Yes** (symmetric presence) | Part numbers, quantities, per-part mass (`0.2 g` / `1%` default), modeled vs total mass rollups (`0.5%` default), alloy/material, lengths; rejects parts appearing in both `cad_parts` and non-CAD status |
| **BOM ↔ Assembly Drawings** | **Yes** (`ISO 6433:2012` + `ISO 128-2:2022`) | Balloon numbers, P/Ns, quantities (incl. `"AR"`), `uom`, lengths, torques, and `material` (matched whenever present on drawing, column-symmetric when any drawing row or `require_drawing_material` uses it) |
| **Schematics / P&ID ↔ BOM** | **Yes** | Reference designators, exact P/Ns, aggregate designator count == BOM qty; items with `requires_designator: true` cannot be silently skipped |
| **Assembly Manual ↔ BOM** | **Yes** (bidirectional) | Every torque-controlled BOM item matches `assembly_torques` (qty, torque, optional `lube_or_locker_pn` present in BOM, friction condition / `K`) and vice versa |
| **Baseline ↔ Current ECO** | **Yes** (`--baseline`) | Non-initial `document_header.revision` fails closed (`INCONCLUSIVE`, `exit 1`) without `--baseline` or `--initial-release`; flags material, length, mass, status, or torque deltas under an unchanged P/N unless waived with `fff_interchangeable: true` + `fff_rationale` |
| **Native Source Anti-Tautology** | **Yes** (`--bom-csv`, `source_artifacts`, `--standards-registry`) | Verifies SHA-256 digests (`--require-source-artifacts`), external `--bom-csv` reconciliation, JSON dot-path `extract_checks`, `upstream_step_sha256_path` staleness vs `cad_step`, `cad_mass_props_sync` vs `cad_dfa_audit --export-mass-props`, non-empty `assembly_drawings`, `parent_assembly` hierarchy, `mass_ledger`, designator ranges (`EK4.1–EK4.4`) + `external_support` scope, `port_connections`/`routed_lengths`, and pluggable `--standards-registry` |
| **2D Sheet Visual & Test-Plan Review** | **Human / Vision Gate 7** | Render & visually inspect every 2D drawing sheet at **`>= 200 dpi`** (title block, overlap, balloons, notes; text-only agents MUST flag as open Human Gate); confirm test channels, safety setpoints, and faithful PDF transcription |

- **Part classification & bulk consumables (`ISO 7573:2008` Cl. 5; `ASME Y14.34-2013 R2024`):** classify
  every BOM item via `cad_status`:
  - `"modeled"` — 3D solid in CAD (integer `qty >= 1`, required `mass_each_kg`).
  - `"unmodeled_discrete"` — discrete bought-in part omitted from 3D STEP (e.g., loose sensor/probe,
    cable assembly; integer `qty >= 1`, separate mass rollup).
  - `"bulk_consumable"` — adhesives, threadlockers, greases, solder, tape, wire spools. Allows
    **`qty: "AR"`** (*As Required* per `ISO 7573:2008` Cl. 5, optional `uom`, excluded from numeric mass
    without triggering false `INCONCLUSIVE`) or numeric quantity with mandatory `uom` (`mL`, `g`, `m`).
  - Keep **EBOM** (engineering product definition) conceptually distinct from shop-floor process supplies
    and fixtures (MBOM/tooling); if a threadlocker/grease affects mechanical preload or sealing, list it
    explicitly in the BOM and link via `lube_or_locker_pn`.
- **Tabular consistency vs source provenance boundary:** `ssot_bom_check.py` explicitly separates
  **`tabular_consistency_status`** (internal 1:1 agreement across JSON tables) from
  **`provenance_status`** (`artifact_hashed`, `unpinned_json_only`, `missing_artifact`, `hash_mismatch`).
  Consistent JSON tables alone (`unpinned_json_only`) do **not** guarantee faithfulness to the underlying
  drawing or STEP file — pin local files via `source_artifacts` (`path` + `sha256`, enforced with
  `--require-source-artifacts`) and verify drawing/schematic transcription manually at release review.
- **Document header metadata (`ISO 7200:2004` Table 1):** optional `document_header` records identification
  metadata. Under `ISO 7200:2004` Table 1, **Legal owner**, **Identification number**, **Date of issue**,
  and **Sheet/segment number** are mandatory, while **Revision index** is optional (8 mandatory fields total
  across all ISO 7200 tables).
- **Reference designations — declare ONE standard per package:** do **not** mix **`ASME Y14.44-2008 (R2024)` /
  `IEEE 315`** (e.g., `RT1` = RTD/thermistor, `BT1` = battery) with **`IEC 81346-2:2026`** Ed. 3 (where
  `R` = restricting object and a temperature sensor is **`-BT1` / `-BTA1`**). Declare `designation_standard`
  in `document_header`.

## 2. FFF interchangeability, ECO governance & digital definition (MBE/PMI)

- **Form, Fit, Function (FFF) rule (`ASME Y14.100-2017`, `ASME Y14.35-2025`, `ISO 10007:2017`, `SAE EIA-649C`):**
  applies identically across global metric and regional documentation systems without regional lock-in.
  - **Pre-release WIP drafts** may evolve freely.
  - Once a baseline is **released**, any change that breaks **two-way physical or functional
    interchangeability** (mating bores/ODs, bolt patterns, added locating studs, incompatible material/
    performance) **MUST assign a new Part Number (PIN)** — NEVER hide it under a revision bump.
  - Strictly interchangeable changes advance the revision identifier (alphabetic ASME Y14.35-2025 letters
    omit `I, O, Q, S, X, Z`; ISO documentation also permits numeric revisions).
- **6-item ECO impact checklist** (for every post-release change): (1) FFF interchangeability & new-PIN vs
  rev decision, (2) affected CAD/BOM/drawing/schematic/manual artifacts, (3) tool/fixture/workholding
  impact, (4) stock/WIP disposition (use-as-is / rework / scrap), (5) re-run of affected deterministic
  scripts (`--baseline`), and (6) scope of targeted First Article / incoming re-verification.
- **Digital definition & MBE/PMI boundary (`ISO 10303-242:2025` STEP AP242 Ed. 4; `NIST MBE PMI`):**
  plain B-rep STEP geometry does **not** guarantee machine-readable semantic GD&T, surface finish, thread
  class, or torque notes. Until semantic PMI is explicitly validated end-to-end, controlled 2D drawings
  (or certified PMI-checked datasets) remain mandatory SSOT.

## 3. Verification Cross-Reference Matrix (VCRM — `I / A / D / T`)

Map every critical requirement, joint, tolerance, and interlock to a traceable VCRM entry (following
`I/A/D/T` systems-engineering verification discipline, e.g., `NASA/SP-2016-6105 Rev 2` Ch. 5.3 / App. D):

```json
{"req_id": "REQ-001", "requirement": "Cover withstands 1.5x breakaway without face damage",
 "method": "A|I|D|T", "level": "part|assembly|system", "phase": "pre_cnc|incoming|prototype|acceptance",
 "acceptance_criterion": "2 symmetric M6 jacks >= 750 N total, non-sealing pad",
 "status": "verified|pending_hardware|failed", "evidence_ref": "rev_b_ergonomics.json#disassembly"}
```

- **Methods:** **`I`** (Inspection: gauge/CMM/certs/Gate 0 measurement), **`A`** (Analysis: deterministic
  `mechdfx` scripts / `FEMis` FEA), **`D`** (Demonstration: dry-fit assembly, manual tool access, mode
  transitions), **`T`** (Test: two-sided safety trip injection, leak/proof/thermal-cycle test).
- **Pre-CNC integrity rule:** at `RELEASE-CANDIDATE`, every pre-CNC `A` and design-`I` item MUST have a
  real `evidence_ref`, while physical `D`, `T`, and hardware-`I` items MUST remain honestly marked
  `pending_hardware` (never fabricated).

## 4. Authoritative two-state pre-production model & post-RC ladder

`SKILL.md` enforces exactly **two pre-production statuses** (`CONCEPT / DRAFT` vs `RELEASE-CANDIDATE`):
- **`CONCEPT / DRAFT`:** exploratory CAD, any failing/warn/inconclusive script, or unresolved SSOT conflict
  → **do not machine or procure**.
- **`RELEASE-CANDIDATE`:** all applicable deterministic scripts exit `0`, every open **Gate 0** OEM
  interface is logged as a pre-CNC hold, and the compact design review note is recorded → **technically
  ready for responsible engineer sign-off** (never stamp post-test maturity before physical build & test).

### Human-evidenced post-RC progression (outside agent authority)

| Post-RC stage | Gate owner | Mandatory physical evidence before advancing |
|---|---|---|
| **1. Fabrication Release** | Responsible engineer | Human sign-off + Gate 0 OEM interface closure on OEM-mating parts |
| **2. Prototype Build & Verification** | Manufacturing / QA / Test | Incoming certs, First Article characteristic verification, dry-fit log, physical `D`/`T` VCRM closure |
| **3. Production Release** | Configuration / Release Authority | Formal Configuration Audit (`ISO 10007:2017` / `EIA-649C` FCA/PCA), closed ECOs, qualified process capability |

- **Independent read-only review:** recommended for every `RELEASE-CANDIDATE` package and mandatory for
  safety-critical/high-cost builds (fresh read-only reviewer seeing only requirements, CAD/BOM/drawings,
  and raw script outputs; unresolved blockers revert to `CONCEPT / DRAFT`; record `"none performed"` if
  skipped — never role-play).

## 5. Gate 7 sign-off checklist

- [ ] `scripts/ssot_bom_check.py` exits `0` (tiered mass rollups, `cad_status`/`"AR"`, drawing materials, `requires_designator`, bidirectional torques + `lube_or_locker_pn`, and `--baseline` FFF check on ECOs).
- [ ] Single reference-designation standard declared (`IEC 81346-2:2026` vs `ASME Y14.44`); controlled 2D drawings or validated semantic PMI cover all GD&T/notes.
- [ ] VCRM (`I/A/D/T`) links every critical requirement/joint/interlock; pre-CNC `A`/`I` verified, physical `D`/`T` honestly `pending_hardware`.
- [ ] Two-state pre-production status enforced (`CONCEPT / DRAFT` vs `RELEASE-CANDIDATE`); compact review note logs Gate 0 holds and independent review status.

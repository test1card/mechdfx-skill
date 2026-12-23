# Gate 7 — SSOT & Release-Maturity Governance

> **Core invariant:** Even a flawless 3D model fails on the shop floor if the BOM orders 6 bolts while
> the drawing calls out 8, the schematic calls out connector `J3` absent from purchasing, or an agent
> stamps untested CAD as "Production Approved".

## 1. Single Source of Truth (SSOT) 1:1 reconciliation

Run `scripts/ssot_bom_check.py --input ssot.json --json` before every design freeze and ECO. All
engineering artifacts must reconcile 1:1 from one master baseline:

| Artifact pair | Automated by `ssot_bom_check.py`? | Fields reconciled 1:1 |
|---|---|---|
| **CAD ↔ BOM** | **Yes** (symmetric field presence) | Part numbers, quantities, per-part & total mass rollup, alloy/material grade, lengths (neither side may silently omit an attribute present on the other) |
| **BOM ↔ Assembly Drawings** | **Yes** (symmetric field presence) | Balloon numbers, part numbers, quantities, fastener lengths, tightening torques |
| **Schematics / P&ID ↔ BOM** | **Yes** | Reference designators (`J1`, `S1`, `K1`, `V1`), exact P/Ns, aggregate designator count == BOM qty |
| **Assembly Manual ↔ BOM** | **Yes** (bidirectional) | Every torque-controlled BOM item appears in `assembly_torques` with matching qty & torque and vice versa |
| **Test Plan & Cost Sheet ↔ BOM** | **Human Gate 7 review** | Every test channel, safety setpoint, and purchased/long-lead line item matches the frozen rev |

- **Non-CAD consumables policy:** items not modeled as 3D solids (adhesives, greases, solder, zip
  ties, wire spools, labels, unmodeled loose COTS probes) must carry explicit JSON boolean
  `non_cad_consumable: true` so genuine missing mechanical parts are never masked.
- **No manual copy-paste drift:** generate BOMs, mass tables, and balloon tables from CAD/PDM exports
  or a single version-controlled parametric source, then verify with `scripts/ssot_bom_check.py` (`exit 0`).

## 2. Verification & test matrix (every requirement closes to a test)

Before `RELEASE-CANDIDATE`, every critical requirement must map to a concrete verification method:

| Verification stage | What it catches | Concrete evidence required |
|---|---|---|
| **Incoming inspection & Gate 0** | Wrong OEM bolt pattern, out-of-spec alloy/temper, missing COTS cert, thread-gauge fail | Certs of conformance, Go/No-Go thread & pin gauge log, measured OEM interface sheet |
| **Bench mockup / dry-fit** | Hidden tool interference, cable routing pinch, third-hand awkwardness, blind fastener drops | Dry-fit assembly log in exact manual order using the actual specified calibrated tools |
| **Two-sided interlock / safety trip test** | Interlock wiring inversions, stuck relays, ambient false trips, dead cutoffs | Inject simulated normal (must NOT trip) and fault/wire-break signals (MUST drive hardware to risk-assessed safe state) across all modes + verify manual reset |
| **Functional / prototype acceptance** | Seal leak under pressure/vacuum, thermal/CTE preload shift, vibration loosening, drift | Leak test log, witness-mark torque check after thermal/vibration cycling, full channel log |

## 3. Authoritative two-state status model & release governance

Aligned with `FEMis`'s strict claim governance (`DIAGNOSTIC` / `QUALIFIED`), `mechdfx` defines
exactly **two pre-production statuses** with one consistent transition rule across all artifacts:

| Status | Meaning | Required bar to hold this status | What still requires separate human action |
|---|---|---|---|
| **`CONCEPT / DRAFT`** | Exploratory CAD, any failing/warn/inconclusive deterministic script, or unresolved SSOT/spec conflict | List every open blocker, affected part/gate, and next check | No machining release or long-lead procurement |
| **`RELEASE-CANDIDATE`** | Prototype package **technically ready for responsible engineer sign-off** | (1) All applicable deterministic scripts exit `0`; (2) every open **Gate 0** OEM interface is explicitly logged as a mandatory pre-CNC hold; (3) compact design review note recorded | **Fabrication / CNC machining** still requires human engineer sign-off AND Gate 0 closure on OEM-mating parts; **post-test production release** (*"Production Approved"*, *"Rev O / O1"*, *"Type Certified"*) requires physical prototype fabrication and test evidence |

### Independent read-only review policy
- **Recommended** for every `RELEASE-CANDIDATE` package and **mandatory** for safety-critical or
  high-cost hardware builds: launch a fresh read-only reviewer (preferring another model family)
  seeing only requirements, STEP/CAD, BOM/drawings/schematics, and raw script outputs — never the
  author's chat justification.
- Any unresolved blocking finding reverts status to **`CONCEPT / DRAFT`**.
- If no separate reviewer is run (e.g., low-risk internal fixture), record `"none performed"` honestly
  in the compact review note — **never** role-play an independent reviewer in the same context.

## 4. Gate 7 sign-off checklist

- [ ] `scripts/ssot_bom_check.py` exits `0` (`0` discrepancies; mass rollup & bidirectional torques verified).
- [ ] Test plan and cost sheet checked by human review against the frozen BOM rev; every critical joint, channel, and interlock maps to a verification test.
- [ ] Status follows the authoritative two-state rule (`CONCEPT / DRAFT` vs `RELEASE-CANDIDATE`; no premature post-test maturity stamp).
- [ ] Compact design review note records script verdicts, explicit Gate 0 pre-CNC holds, and independent review status.

# Mechanical design workflow from requirements to prototype evidence

Use this sequence to decide **what to do next and what evidence could change the decision**.
The seven DfX gates apply throughout the work. Their numbers identify disciplines.
Use the project's review plan and authority where defined. Combine steps for a simple part.

## Choose where to start

- **Brief only.** Start at 1. Work on reversible sketches and bounds while a missing input is open.
- **Existing concept or CAD.** Identify the current revision, decision and supporting evidence. Resume at the first unsupported dependency of that decision. For a narrow audit, run the relevant check directly and limit the conclusion to its scope.
- **Change or failed test.** Start with the impact analysis below. Preserve unaffected evidence with its rationale.

## Order decisions by dependency

| Step | Do the work | Record the result before relying on it |
|---|---|---|
| 1. Define success | Describe who uses, installs and services the product, operating modes, transitions, faults, environment and interfaces. Separate binding requirements, preferences, assumptions and proposed deviations. | Start the [verification cross-reference matrix](ssot-release-governance.md) (VCRM). For each critical limit give source, units, mode, measurement locations, acceptance rule, method (I/A/D/T), level and phase. Keep unresolved limits visible. |
| 2. Model the functions | Sketch how loads, motion and energy enter, pass through and leave the assembly in each relevant state. Mark supports, free degrees of freedom, service paths and supplier interfaces. | Allocate system limits to parts and interfaces. Name shared inputs, signs, allowances and remaining margins. Check dimensions, equilibrium and limiting cases. Start supplier evidence requests and test planning in parallel. |
| 3. Compare concepts | Keep a baseline. Where the architecture is open, compare distinct working principles under the same operating cases, interfaces, scope and fidelity. Bound each with a sketch or simple calculation. | Show feasibility first, then trade-offs among feasible options. Keep options requiring a waiver separate. Record rejected alternatives, the reason to prefer one and a condition that would reverse the choice. If none pass, revisit the allocation or propose an explicit requirement change. |
| 4. Resolve the decisive uncertainty | Identify the assumption most likely to change feasibility or ranking. Run the cheapest discriminating check available, such as a section cut, a coupon, a fit mockup or a focused analysis. | State the threshold and action on either side **before** the check. If evidence is pending, keep a conditional choice, fallback and next check. Carry bounded uncertainty into layout. |
| 5. Lay out the assembly | Choose datums and constraints, size interfaces, route services and draw assembly, removal, tool and inspection envelopes. Check a coarse layout in all critical states before optimizing detail. | Reconcile geometry, mass, support and motion with the budgets. Identify every intentional joint and open clearance. A collision-free layout alone cannot establish a load path. Revisit 2–4 on a conflict. |
| 6. Detail and verify | Specify materials, processes, tolerances, purchased parts, fasteners, assembly sequence and gauges. Run affected gates as details change. Check extreme cases and confirm finalists on the actual revision. | Link requirements to CAD, BOM, drawings, analysis and inspection results. Identify the limiting case for each margin. Reconcile contradictory evidence before claiming feasibility. |
| 7. Review and learn | Apply the [release rules](ssot-release-governance.md) and the review note in [SKILL.md](../SKILL.md). Plan incoming checks, dry fit and acceptance tests. After an authorized build, compare as-built results against predictions. | Verify specified limits and separately validate the intended task in its operating environment. Record discrepancies and reopen affected decisions. Carry lessons into the next revision. |

## Compare on one basis

- Give every row a configuration ID, revision, mode, boundary conditions, model fidelity and evidence link. Keep component and system metrics separate. Evaluate all binding limits on the **same configuration**. Report a missing result as unknown.
- For an upper limit use margin = limit − worst response. For a lower limit use margin = worst response − limit. Retain units. Keep shared variables and correlations consistent across calculations. Count each allowance once.
- If a shared variable improves one constraint and worsens another, intersect the feasible ranges for each required case. For a fixed setting, intersect across cases too. An empty intersection rules out that combination under the stated assumptions. Keep factory settings fixed across scenarios unless a real adjustment is available. Document how to set and verify each permitted adjustment.
- Name the objectives and directions before ranking. Show the non-dominated options and explain the final preference separately. If only a shortlist received detailed analysis, bound the claim to that shortlist. Report scenario counts as coverage. A probability claim needs justified input distributions and sampling.
- Send physics questions to FEMis with geometry revision, interfaces, loads, acceptance locations and cases. Request response fields, balance checks, uncertainties and applicability limits. Transfer results to a different geometry only with a documented equivalence or conservative bound.

## Reopen the smallest affected set

Trace **changed input → dependent predictions → affected requirements → evidence to replace**.
For example, a larger fastener can invalidate tool access, bearing land, preload, mass, machining, stock and service instructions even when the hole pattern stays fixed.
Rerun affected checks against the new baseline, retain the old evidence under its original revision and check form, fit and function with `ssot_bom_check.py --baseline`.
A changed interface or duty can reopen the architecture. A failed gauge check can often be resolved at the inspection step.

| First decision at risk | Use the existing gates early |
|---|---|
| Installation order or access | 1–3 for motion, tools, handling and removal paths |
| Load transfer, sizing or clearance | 4 for supports and stack-up, 6 for supplier limits and modes |
| Process choice or inspectability | 5 for stock, tooling and measurement uncertainty |
| Requirements, baselines and proposed changes | 7 from the start, including VCRM links and evidence provenance |

Keep exploratory work at `CONCEPT / DRAFT`. Only the existing release rules can support `RELEASE-CANDIDATE`.
Hold fabrication for Gate 0 closure and human authorization. Keep unperformed physical checks `pending_hardware`.

## Compact working record

Reuse the project log or copy these fields into the existing review note. Omit irrelevant fields.

```text
Decision / scope / revision / operating cases
Requirement ID / source / limit / units / measurement points / method / phase
Alternatives / shared assumptions / worst margins / evidence / open deviations
Provisional choice / fallback / result that would change the choice
Next check / expected threshold / owner if known / action on each outcome
Changed inputs / impacted evidence / reruns / remaining human checks
```

## Worked decision using the [flanged housing](../examples/flanged-housing-dfa/README.md)

The installed cartridge needs at least 2.00 mm radial clearance **and** a clear insertion path through the mounted shroud.
A section through the collar gives Rev A only 0.70 mm, a margin of −1.30 mm. Changing assembly order alone cannot recover that margin.
Compare a smaller collar with a larger bore, checking the remaining load-bearing material in either case.
Rev B uses a 36.00 mm straight bore radius and a 33.50 mm collar radius. The nominal margin is +0.50 mm.
If combined eccentricity, tolerance and deflection consume more than 0.50 mm, reopen sizing even if the nominal sweep passes.

Run the example's ordered sweep and gap profile on each STEP, then check the tool arc and grounded support separately.
The [example commands](../examples/flanged-housing-dfa/README.md) reproduce the nominal results.
A physical service demonstration remains a separate validation task.

## Basis and scope

This sequence is a practical adaptation for MechDfX. It introduces no additional certification or release status.

- VDI 2221 [Part 1](https://www.vdi.de/mitgliedschaft/vdi-richtlinien/details/vdi-2221-blatt-1-entwicklung-technischer-produkte-und-systeme-modell-der-produktentwicklung) and [Part 2](https://www.vdi.de/mitgliedschaft/vdi-richtlinien/details/vdi-2221-blatt-2-entwicklung-technischer-produkte-und-systeme-gestaltung-individueller-produktentwicklungsprozesse) describe a general model of design activities and tailoring to the project. Only the public scope summaries were used.
- NASA Systems Engineering Handbook, Rev 2, [§4](https://www.nasa.gov/reference/4-0-system-design-processes/) and [§4.4](https://www.nasa.gov/reference/4-4-design-solution-definition/) cover iterative requirements, decomposition and alternative solutions. [§6.8](https://www.nasa.gov/reference/6-8-decision-analysis/) covers criteria and uncertainty, and [§6.5](https://www.nasa.gov/reference/6-5-configuration-management/) covers changes to baselines.
- NASA [§5.3](https://www.nasa.gov/reference/5-3-product-verification/) and [§5.4](https://www.nasa.gov/reference/5-4-product-validation/) distinguish verifying requirements from validating intended use.

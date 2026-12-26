# Worked Examples

Each example is NDA-free, domain-neutral, and directly reproducible using the deterministic scripts in `scripts/`.

| Example | What it demonstrates | Scripts exercised |
|---|---|---|
| [`flanged-housing-dfa`](flanged-housing-dfa/README.md) | Parametric bolted modular flanged housing comparing **Rev A** (passes static 0-collision CAD, yet fails trajectory sweep, 60° wrench swing, bore drop-through, local `gap(z)` pinch, chamfer-eaten bearing land, under-range torque wrench, overhead third-hand cover, metrology TUR/raw-stock cleanup, COTS temperature rating, and BOM↔drawing bolt count) against **Rev B** (fixed, `0` failures across all 6 deterministic gates). | `scripts/cad_dfa_audit.py`, `scripts/tolerance_bearing_check.py`, `scripts/ergonomics_check.py`, `scripts/dfm_inspection_check.py`, `scripts/cots_envelope_check.py`, `scripts/ssot_bom_check.py` |

# Gate 5 — DFM, Cost & Inspection (DFM / DFT / DFQ / DFC / DFSC)

> **Core invariant:** A drawing that cannot be machined without heroic setups, specifies tolerances
> narrower than the inspection instrument's uncertainty, omits surface-texture or weld alloy standards,
> or cuts custom metal against an unverified OEM sketch is not release-ready — no matter how clean the CAD looks.

## 1. Machining reality (milling, turning, drilling)

Use `scripts/dfm_inspection_check.py pocket-tool` to screen pocket corner radii, `L/D`, and relative
deflection before detailing deep cavities:

| Feature | Practical shop baseline | Classic CAD-only trap | Clean DFM fix |
|---|---|---|---|
| **Internal pocket corners & endmill deflection** | Vertical corner `R >= (1/3–1/4) × depth` (`L/D <= 4–6`), and `R_corner > R_cutter` by `+0.2–0.5 mm` (avoids full-wrap chatter). Euler-Bernoulli deflection scales **`δ ∝ L³ / D⁴`** (`2×` overhang = `8×` deflection; halving `D` at fixed `L, F` = **`16×`** deflection; real fluted `D_eff < D`) | `R0.5` or sharp `90°` corners in a `40 mm` pocket, or `R_corner == R_cutter` causing chatter spike | Open corner radius to standard endmill + relief, use dogbone/T-bone relief for square inserts, or step pocket depth |
| **Pocket floor fillets** | Specify standard bull-nose corner radius (`>= 0.5–1.0 mm`) on internal floors | Sharp `0 mm` floor corner forces fragile square endmills and raises stress concentration | Add standard cutter corner radius or undercut relief where mating part has a chamfer |
| **Turning relief grooves & thread undercuts** | Ground/tight shoulders: **`ISO 18388:2016` / `DIN 509:2022-12`** (Forms E/F ground shoulders, G/H indexable inserts). Thread relief: **`ISO 4755:1983`** (external metric) / **`DIN 76-1:2025-10`** (external & internal metric) | Zero-radius internal shoulder under a ground bearing seat or thread stopping flush at a wall | Call out standard relief groove or thread undercut; verify mating chamfer clears corner |
| **Deep holes & pockets** | Standard twist drill `L/D <= 6–8`; `> 10×D` needs peck/gun-drill; milled pocket depth `<= 4×` min width | Blind `M3` tap `25 mm` deep, or deep narrow slot unreachable by collet/holder | Step bore / counterbore from back, shorten engagement to `1.5–2×D`, or split housing |
| **Thin walls (grouped by modulus `E`)** | Steels (`~200 GPa`): `>= 0.8–1.0 mm`; Al alloys (`~69 GPa`): `>= 1.0–1.5 mm` (`>= 2.0 mm` at `H/t > 10`); Polymers (`~1–3 GPa`): `>= 1.5–2.0 mm` | Tall `0.6 mm` Al rib that chatters, warps from residual stress, and tears under cutting loads | Thicken wall, add gussets/steps, or switch to stock tube/sheet metal |
| **Setups & stock cleanup allowance** | Target `1–2` setups (3-axis) unless 5-axis is justified; design around standard plate, tube OD×WT, bar stock, and catalog flanges; verify `raw_stock_nom - stock_minus_tol - warp_allowance >= finished_max + machined_sides × min_skim_per_side` via `scripts/dfm_inspection_check.py stock-allowance` | Hogging a thin cylinder from billet (`92%` chips) OR calling `16.0 mm` raw plate for a `16.1 mm` finished thickness that cannot clean up | Align features orthogonally, step up to next standard bar/plate gauge, or weld/bolt flanges onto stock tube (+skim allowance) |

## 2. Welding, sheet metal & additive manufacturing (DfAM)

- **Welding (`ISO 5817:2023` vs `ISO 10042:2018`; `ISO 13920:2023`):**
  - **Split imperfection standards by alloy:** **`ISO 5817:2023`** (4th ed., steel/Ni/Ti fusion welds, beam
    welding excluded, `t >= 0.5 mm`, Levels B/C/D) vs **`ISO 10042:2018`** (3rd ed., arc-welded **aluminium**
    & alloys, `t > 0.5 mm`, Levels B/C/D with distinct numeric limits).
  - **Weldment tolerances:** NEVER apply machining tolerances (`ISO 2768`) to raw weldments — specify
    **`ISO 13920:2023`** class pairs (`A–D` linear/angular, `E–H` shape/position, e.g. `ISO 13920-BF`).
  - **Access, HAZ & venting:** verify torch angle (`~30°–60°`) & cup clearance (`>= 25–40 mm`); account for
    distortion and `6061-T6` HAZ temper loss by machining sealing faces/dowel bores *after* welding (+stress
    relief & skim allowance); vent every closed weldment cavity.
- **Sheet metal (`scripts/dfm_inspection_check.py sheet-metal`):**
  - Inside bend radius `R_bend >= 1.0 × t` (ductile steel/soft Al; `>= 1.5–2.0 × t` for `6061-T6`/hard tempers);
    min flange `>= 4·t + R_bend`; hole-to-bend `>= 2.5·t + R_bend`; bend relief `width >= t`, `depth >= R_bend + t`.
  - **Self-clinching fasteners (`PEM®` rule):** catalog minimum centerline-to-edge applies to **one edge
    only**; violating it causes edge bulging and loss of push-out/torque-out strength (thickening the sheet
    does *not* fix edge-distance failure); punch/install post-bend outside bend deformation zones.
  - **Flat-pattern `K`-factor:** `DIN 6935:2011-10` (*cold-bent flat rolled steel*: `k = 0.65 + 0.5·log10(r/s)`
    for `r/s <= 5`, capped at `1.0`; CAD `K = k/2`) gives a steel reference baseline, but always confirm actual
    `K`-factor / bend deduction with the fabricating shop's die and alloy.
- **Additive manufacturing / DfAM (`ISO/ASTM 52910:2018`, `52911-1:2019` metal PBF-LB/M, `52911-2:2019` polymer PBF-LB/P):**
  - Orient self-supporting faces to minimize supports and guarantee physical tool access to remove all
    internal supports.
  - Provide **powder-evacuation / drain ports** on every hollow cavity or internal channel.
  - Validate minimum wall, hole, and overhang limits against the **specific qualified machine & alloy**
    (do *not* rely on universal hardcoded AM minimums).
  - Add **`+stock` datum & machining allowance pads** on every precision bore, thread, or sealing face
    intended for post-machining.

## 3. DFT / DFQ — Metrology decision rules, surface texture & datums

**Rule:** Never put a tight tolerance on a drawing without naming the instrument, its expanded measurement
uncertainty `U`, the physical probe path, and the conformity decision rule (`scripts/dfm_inspection_check.py metrology-guardband`):

- **Conformity decision rules & guard banding (`ISO 14253-1:2017` vs `g = U`, `JCGM 106:2012`, `JCGM 100:2008` / `NIST TN 1297`):**
  - **`ISO 14253-1:2017` default (95% conformance probability, aligned with `JCGM 106:2012`):** for normal
    uncertainty with `(USL − LSL) >> u_c`, guard band **`g ≈ 1.65 · u_c`** (`≈ 0.83 · U` when `k = 2`),
    shrinking acceptance limits inward to `[LSL + g, USL − g]`; readings inside the uncertainty zone prove
    *neither* conformity nor nonconformity (`INCONCLUSIVE`).
  - **Conservative `U`-guard-band (`g = U = k·u_c`, `k = 2`):** legacy `ISO 14253-1:1998/2013` /
    `ASME B89.7.3.1-2001 (R2019)` stringent acceptance / `JCGM 106:2012` `w = U` (~97.7% one-sided).
  - **Test Uncertainty Ratio (`TUR`):** target **`TUR = (USL − LSL) / (2·U) >= 4:1`** for two-sided
    tolerances (one-sided upper `USL` or lower `LSL` limits use `limit / U`, with `metrology-guardband`
    supporting both one-sided `usl` and one-sided `lsl`). This `4:1 TUR` / `PFA <= 2%` industrial benchmark
    traces to `ANSI/NCSL Z540.3-2006` (formally withdrawn Oct 2020 in favor of `ISO/IEC 17025:2017` +
    `JCGM 106:2012`). **Never verify `<= ±0.02 mm` tolerances with shop calipers (`U ≈ ±0.02–0.03 mm`).**
- **Surface texture (`ISO 21920-1/-2/-3:2021` vs `ASME B46.1-2019`):**
  - Always declare the governing surface-texture standard on the drawing (never bare `Ra 1.6`).
  - **`ISO 21920-1/-2/-3:2021`** superseded `ISO 1302` (`→ 21920-1`), `ISO 4287` (`→ 21920-2`), and `ISO 4288`
    (`→ 21920-3`), changing the default acceptance rule from legacy `16%` to the strict **`T_max` (maximum) rule** —
    explicitly indicate `T_16%` (per Annex E) if statistical allowance is intended, or risk surprise shop rejections/cost spikes.
  - Qualitative `Ra` process tiers: `3.2–6.3 µm` as-milled/turned → `1.6 µm` finish mill/turn → `0.4–0.8 µm`
    ground/reamed → `< 0.4 µm` lapped/honed.
- **Physical datums & general tolerances:** anchor datums to real, rigid, accessible features — **forbid**
  anchoring shop datums to unmeasurable virtual intersections without physical datum targets
  (`ASME Y14.5-2018`) or explicit mathematical intersection-feature rules (`ISO 5459:2024`). Specify
  general tolerances under **`ISO 22081:2021`** (replaces withdrawn `ISO 2768-2` `H/K/L` tables with
  designer-chosen profile + datum system) or `ASME Y14.5-2018` (`ISO 2768:2026` superseded `ISO 2768-1:1989`).

## 4. DFC / DFSC — Cost drivers, standardization & Gate 0 OEM verification

- **Eliminate gratuitous tight tolerances:** tightening a non-critical dimension from `±0.1 mm` to
  `±0.01 mm` can drive an *illustrative order-of-magnitude* `3×–5×` cost increase (shop-, process-, and
  volume-dependent, not a quote model). Reserve `ISO 286` tight fits for functional mates.
- **Standardize hardware:** minimize unique fastener sizes/lengths; avoid mixing metric/imperial threads;
  flag single-source or long-lead stock early.
- **Gate 0 — OEM interface verification (HARD HOLD BEFORE CNC):** mark every OEM-mating machined part
  **HOLD FOR GATE 0** until the **actual delivered unit** (or vendor-certified serial-specific drawing) is
  physically measured against CAD. Pair incoming/first-article verification with a lightweight, domain-neutral
  3-part record: (1) part/BOM traceability, (2) material/process/test certificates, and (3) bubbled-drawing
  characteristic verification (triggering partial re-verification on revision changes).

## 5. Gate 5 sign-off checklist

- [ ] `scripts/dfm_inspection_check.py` passes (`metrology-guardband` `TUR >= 4:1`, `pocket-tool` `L³/D⁴` & corner clearance, `sheet-metal` bend/PEM checks where applicable).
- [ ] Turning reliefs (`ISO 18388`/`DIN 509`, `DIN 76-1`), alloy-specific weld callouts (`ISO 5817` vs `ISO 10042`, `ISO 13920`), and DfAM checks verified.
- [ ] Governing surface-texture standard (`ISO 21920-1` `T_max`/`T_16%` vs `ASME B46.1-2019`) and measurable physical datums (`ASME Y14.5-2018` / `ISO 5459:2024`) declared.
- [ ] Hardware standardized, long-lead items flagged, and **Gate 0** OEM holds recorded before CNC.

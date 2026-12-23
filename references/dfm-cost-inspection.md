# Gate 5 — DFM, Cost & Inspection (DFM / DFT / DFQ / DFC / DFSC)

> **Core invariant:** A drawing that cannot be machined without heroic custom setups, cannot be
> inspected with real metrology tools, or cuts custom metal against an unverified OEM catalog sketch
> is not release-ready — no matter how clean the CAD solid looks.

## 1. Machining reality (milling, turning, drilling)

| Feature | Practical shop baseline | Classic CAD-only trap | Clean DFM fix |
|---|---|---|---|
| **Internal pocket corners** | Vertical corner radius `R >= (1/3 to 1/4) × pocket_depth` (keeps endmill `L/D <= 4–6`), and `R_corner > R_cutter` by `+0.2–0.5 mm` to avoid chatter | `R0.5` or sharp `90°` inside corners in a `40 mm` deep pocket (forces EDM or fragile micro-endmills) | Open corner radius to standard endmill + relief, or add dogbone/T-bone relief for mating square inserts |
| **Deep pockets & holes** | Standard twist drill `L/D <= 6–8`; >`10×D` needs peck/gun-drill; milled pocket depth `<= 4×` minimum width | Blind `M3` tap `25 mm` deep, or deep narrow slot unreachable by standard collet/holder | Step bore / counterbore from back, shorten engagement to `1.5–2×D`, or split housing |
| **Thin walls & floors** | Metal wall `>= 1.0–1.5 mm` (`>= 2.0 mm` for tall walls `H/t > 10`); polymers `>= 1.5–2.0 mm` | `0.6 mm` tall aluminum rib that chatters, warps from residual stress, and tears under cutting loads | Thicken wall, add gussets/steps, or use stock thin-wall tubing/sheet metal |
| **Setup count & workholding** | Target `1–2` setups (3-axis) unless 5-axis is justified; keep flat clamping pads & parallel datum faces | Angled compound pockets on 5 faces of one monolithic block requiring 6 custom soft-jaw setups | Align features to orthogonal faces, or split into 2 simple bolted plates |
| **Stock geometry vs billet hogging** | Design around standard plate thicknesses, seamless pipe/tube OD×WT, bar stock, and catalog flanges | Hogging a `Ø200 × 150 mm` thin-walled cylinder out of solid billet (`92%` chips + massive distortion) | Weld/braze/bolt catalog flanges onto stock tube or rolled ring; leave machining allowance (`+1–2 mm`) for post-weld skim |

## 2. Welding, joining & sheet-metal access

- **Weld torch & filler access:** verify line-of-sight and nozzle clearance (`~30°–60°` torch angle,
  `>= 25–40 mm` cup clearance) to EVERY weld seam; an interior fillet weld deep inside a narrow box
  cannot be reached.
- **Distortion & HAZ temper loss:** welding warps flanges and anneals precipitation-hardened alloys
  (e.g., `6061-T6` drops near `T4/O` strength in the heat-affected zone). Machine critical sealing
  faces, dowel bores, and bearing seats **after** welding (specify post-weld stress relief & skim
  allowance on the weldment drawing).
- **Closed cavities in weldments/brazements:** never seal an airtight hollow volume without a vent hole
  (expanding gas blows out the closing weld and traps cleaning fluids).
- **Sheet metal (shop brake rules):**
  - Inside bend radius `R_bend >= 1.0 × t` (ductile steels/soft Al; `>= 1.5–2.0 × t` for `6061-T6` or hard tempers to avoid outer-fiber cracking).
  - Minimum flange length `>= 4 × t + R_bend` (otherwise die cannot grip sheet).
  - Hole-to-bend distance `>= 2.5 × t + R_bend` (prevents ovalization/tearing during bending).
  - Add bend relief notches (`width >= t`, `depth >= R_bend + t`) where flanges meet flat tabs.

## 3. DFT / DFQ — Inspectability & datum discipline (`ASME Y14.5` / `ISO 1101`)

**Rule:** Never put a tight tolerance on a drawing unless you can name the exact instrument (caliper,
micrometer, bore gauge, pin gauge, surface plate + height gauge, CMM probe, optical comparator) and
physical probe path that will measure it.

- **Physical datum features vs theoretical datums:** a **datum** is a theoretically exact plane,
  axis, or point established from a real, rigid, accessible **datum feature** (surface/bore) on the
  part — never anchor primary datums to tiny, rough, or inaccessible bosses.
- **Gauge access:** deep internal grooves, hidden back-side counterbores, and blind concentricity
  callouts often cannot be reached by standard micrometers or CMM styli without special fixtures.
- **General tolerances:** avoid contradictory composite callouts. Specify general geometric tolerances
  under `ISO 22081` / `ASME Y14.5` (noting that `ISO 22081` superseded the geometric part `ISO 2768-2`
  — the `K` class in legacy `ISO 2768-mK` — whereas linear class `m` came from `ISO 2768-1`; cite
  national standards such as DIN/GOST only when required by contract).

## 4. DFC / DFSC — Cost drivers, standardization & Gate 0 OEM verification

- **Eliminate gratuitous tight tolerances:** tightening a non-critical dimension from `±0.1 mm` to
  `±0.01 mm` can increase part cost `3×–5×`. Reserve tight size fits (`H7/g6`, `H7/m6` per `ISO 286`)
  strictly for functional mates; keep clearance/external envelopes at `±0.1–0.25 mm`.
- **Standardize hardware & thread systems:** minimize unique fastener sizes/lengths per assembly (avoid
  mixing metric + imperial threads where one standard suffices); flag single-source, custom extrusion,
  or long-lead alloys early in BOM review.
- **Gate 0 — OEM interface verification (HARD HOLD BEFORE MACHINING):**
  Web sketches, marketing STEP files, and legacy datasheets frequently disagree with the physical
  delivered OEM unit (motor, pump, sensor, actuator, gearbox, connector, rail) on bolt circle, shaft
  keyway, connector clock angle, or housing boss protrusion.
  - Mark every OEM-mating machined part **HOLD FOR GATE 0** until the **actual delivered unit** (or
    vendor-certified serial-specific interface drawing) is physically measured/verified against CAD.

## 5. Gate 5 sign-off checklist

- [ ] Internal pocket radii, wall thicknesses, setups, and stock-vs-billet choices reviewed against shop capability.
- [ ] Weld access, post-weld skim machining, HAZ temper derating, and sheet-metal bend/hole clearances checked.
- [ ] Every critical tolerance (`<= ±0.05 mm` or GD&T callout) has real accessible datum features and a named inspection method.
- [ ] Thread/fastener variety minimized; long-lead/single-source items flagged; **Gate 0** OEM holds recorded before CNC.

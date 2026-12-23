# Gate 3 — Ergonomics, Weight & "Third-Hand" Handling

> **Core invariant:** Hardware that requires a technician to balance a heavy cover, align a loose
> gasket, and start fasteners simultaneously — or tips off a workbench halfway through servicing —
> will be dropped, damaged, or injure someone regardless of its structural safety factor.

## 1. The "Third-Hand" & overhead-holding gate

Gravity and alignment work against the technician whenever a part is installed from **below**
(`overhead` / `inverted`) or **sideways** (`horizontal`):

- **Failure scenario:** holding a cover plate with one hand, preventing a loose O-ring or flat gasket
  from falling out of its groove, while reaching for a screw and hex key with the other.
- **Fail-closed rule (`scripts/ergonomics_check.py`):** ANY `overhead`, `inverted`, OR `horizontal`
  install with `mass_kg > 2 kg` (default configurable threshold) **OR** `simultaneous_items >= 2`
  (e.g., cover + loose gasket/shim) **MUST** incorporate a passive mechanical holding/alignment feature:
  - **2 asymmetric guide studs / dowel pins** (longer than fastener engagement, chamfered nose) that
    take the weight and clock the part before the first bolt starts.
  - **Resting lip, shelf, keyhole slot, or bayonet ledge** allowing the part to hang hands-free.
  - **Hinged cover or captive retention lanyard** for routine service doors.
  - **Retained seal grooves** (dovetail O-ring groove, captive gasket tabs, or bonded seal) so seals
    never fall out when inverted or mounted vertically.
  - **Dedicated assembly fixture / lift table** explicitly called out on the assembly drawing and BOM
    for heavy bottom-loaded modules.

## 2. Configurable mass screening limits (and NIOSH / ISO 11228-1 scope)

The `10 / 15 / 20 kg` values below are **configurable conservative internal screening thresholds**
implemented in `scripts/ergonomics_check.py` — **not** a complete ergonomic compliance assessment.
The Revised NIOSH Lifting Equation (RNLE) covers **two-handed** lifting tasks with task-dependent
multipliers (horizontal reach, vertical travel, asymmetry/twisting, lift frequency, and coupling),
while ISO 11228-1 addresses broader manual lifting and carrying conditions; **one-handed**, overhead,
or awkward-posture tasks fall outside RNLE's two-handed scope and can be unacceptable well below
`10 kg`, requiring dedicated task-specific ergonomic evaluation.

| Mass screening band (default) | Screening gate | Required mechanical provision |
|---|---|---|
| **`<= 10 kg`** | **Delicate-positioning screening limit** (aligning seals, shafts, fragile sensors, starting fine threads) | Ergonomic grip surfaces, deburred edges (`>= 0.5 mm`), third-hand guide if overhead/horizontal; verify reach/posture separately |
| **`> 10 kg` and `<= 15 kg`** | **Routine carry screening band** (waist height, close to torso, non-delicate) | Dedicated carry handles or grip cutouts; fixture/stand if precision alignment is needed |
| **`> 15 kg` and `<= 20 kg`** | **Borderline single-person band (`WARN`)** | Explicit task-specific ergonomic justification OR add two-person handles / bench stand / hoist threads |
| **`> 20 kg`** | **Hard screening limit (`FAIL` without lifting provision)** | **Mandatory** rated lifting eyes/hoist threads (aligned above CoG), two-person handles (`>= 35 mm` knuckle clearance), fork/jack pads, or wheeled stand |

- **Lifting-point placement:** place lifting eyes symmetrically **above** the assembly's center of
  gravity so the unit hangs level under hoist load without pendulum tilt; specify rated swivel hoist
  rings (never side-load fixed shoulder eyebolts without derating).
- **Sharp edges & pinch points:** mandate edge break (`0.3–0.5 mm × 45°` or `R0.5`) on all handled
  edges and flag moving closure gaps between `5 mm` and `25 mm` as finger-pinch hazards.

## 3. Bench center-of-gravity (CoG) stability across service states

Assemblies that sit rock-solid when fully built frequently **tip over** on a workbench once a heavy
counterweight, base cover, or rear module is removed during maintenance.

- Run `scripts/ergonomics_check.py` `cog_stability` across **every** assembly and partial-disassembly
  state (`assembled`, `front_cover_removed`, `rear_drive_removed`, `door_swung_open_90deg`), supplying
  per-state `support_polygon_mm` overrides whenever feet are removed or service outriggers are deployed:
  1. Project aggregate CoG onto the 2D convex hull of the active bench contact feet/pads.
  2. Require strict interior placement (`signed_edge_margin_mm > 0`, `WARN` below `10%` of minimum
     footprint span).
  3. Under realistic technician push/pull or wrench reaction force `F_horiz` at height `z_load`, require
     tipping safety factor `SF_tip = (M · g · d_edge) / (F_horiz · z_load) >= 2.0`.
- **Fix when unstable:** widen support feet, add fold-out service outriggers, bolt the frame to a
  bench fixture, or mandate removal order (heaviest overhanging component comes off FIRST).

## 4. Disassembly forces — breaking stuck flanges, seals & tapers

After thermal cycling, elastomer adhesion, corrosion, vacuum suction, or press-fit fretting, stuck
joints destroy precision faces if technicians resort to screwdrivers and hammers.

- **Engineering screening defaults** (configurable in `scripts/ergonomics_check.py`): controlled
  manual pull without jerking/dropping caps around **`150 N`**, with a **`1.5×`** minimum capacity
  factor for jack screws. Whenever expected breakaway force exceeds `manual_pull_limit_n`:
  - Add **2–3 equally spaced jack-screw tapped holes** (`180°` or `120°` apart) bearing against a
    hardened pad or non-sealing land of the mating flange — and **verify** `jack_screw_count` and
    `jack_screw_capacity_n_each` (`total capacity >= 1.5 × F_breakaway`; omitting capacity fails closed
    as `INCONCLUSIVE`).
  - Provide **machined pry slots** explicitly outside sealing surfaces, OR **puller threads** on
    shafts/bushings/dowels (internally threaded extractable dowels in blind holes).

## 5. Gate 3 sign-off checklist

- [ ] Every handled part passes `scripts/ergonomics_check.py` (`handling`, `cog_stability`, `disassembly`) with verified jack-screw counts/capacities.
- [ ] Overhead/inverted/horizontal parts (`> 2 kg` or `>= 2` simultaneous items) have passive third-hand guides, studs, or fixtures.
- [ ] Awkward-posture, extended-reach, or frequent manual tasks receive full task-specific NIOSH / ISO 11228-1 assessment.
- [ ] Every sealed, piloted, or press-fit joint has jack screws, pry slots, or puller threads outside sealing lands.

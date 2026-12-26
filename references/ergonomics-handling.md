# Gate 3 — Ergonomics, Weight & "Third-Hand" Handling

> **Core invariant:** Hardware that requires a technician to balance a heavy cover, align a loose
> gasket, and start fasteners simultaneously — or tips off a workbench halfway through servicing —
> will be dropped, damaged, or injure someone regardless of its structural safety factor.

## 1. The "Third-Hand" & overhead-holding gate

Gravity and alignment work against the technician whenever a part is installed from **below**
(`overhead` / `inverted`) or **sideways** (`horizontal`):

- **Fail-closed rule (`scripts/ergonomics_check.py`):** ANY `overhead`, `inverted`, OR `horizontal`
  install with `mass_kg > 2 kg` (configurable default) **OR** `simultaneous_items >= 2` (e.g., cover +
  loose gasket/shim) **MUST** incorporate a passive mechanical holding/alignment feature. In addition,
  `overhead` / `inverted` installs **without a rated lifting provision** emit **`WARN` above `5 kg`** and
  **`FAIL` above `10 kg`** (configurable `overhead_warn_limit_kg` / `overhead_fail_limit_kg`) — guide studs
  alone never clear an unsupported heavy overhead lift:
  - **2 asymmetric guide studs / dowel pins** with quantitative `guide_engagement_mm >= critical_guided_stroke_mm`
    (longer than delicate seal/stem engagement; omitting `guide_engagement_mm` when `critical_guided_stroke_mm > 0`
    fails closed as `INCONCLUSIVE`).
  - **Withdrawal clearance & tethered leads:** verify `withdrawal_stroke_mm <= available_clearance_mm` and
    every `attached_tethers` entry is either `unmated_before_move: true` or has `slack_mm >= withdrawal_stroke_mm
    + min_service_margin_mm`.
  - **Resting lip, shelf, keyhole slot, hinged cover, retained seal groove, or rated lift stand** (`lift_point_z_mm > cog_z_mm`).

## 2. Configurable mass screening, RNLE / ISO 11228 scope & lifting hardware

The `10 / 15 / 20 kg` values below are **configurable conservative internal screening thresholds**
implemented in `scripts/ergonomics_check.py` — **not** a complete ergonomic compliance assessment:

| Standard / scope | Quantitative validity envelope & reference limits | Out-of-scope triggers (escalate to human ergonomic review) |
|---|---|---|
| **NIOSH RNLE** (Waters et al. 1993; CDC 94-110) | Two-handed symmetric/asymmetric lift: `LC = 23 kg`; `HM = min(1, 25/H)` (`H <= 63 cm`), `VM = 1 - 0.003|V - 75|` (`V <= 175 cm`), `DM = 0.82 + 4.5/D` (`25 <= D <= 175 cm`), `AM = 1 - 0.0032·A` (`A <= 135°`) | **One-handed**, seated/kneeling, constrained space, unstable load, carry/push/pull, `> 8 h`, high-speed motion (`> 0.76 m/s`), or floor `COF < 0.4` |
| **`ISO 11228-1:2021` / `EN 1005-2:2003+A1:2008`** | Manual lifting/carrying `>= 3 kg`; level carry `0.5–1.0 m/s`; Annex B `m_ref = 25 / 20 / 15 kg` by worker population; Annex C team-lift multiplier **`p_M = 0.85`** (2-person effective factor `1.7×`, ~`34 kg` at `20 kg` single-lift baseline) | High frequency, extended carry distance, awkward posture, precision delicate alignment |
| **`ISO 11228-2:2007+Amd 1:2022` & `ISO 11228-3:2026`** | Part 2 separates peak **initial** vs **sustained** whole-body push/pull forces; Part 3:2026 covers repetitive upper-limb movements/exertions (`>= 1 h/shift` entry threshold) | Wheeled carts/racks or repetitive `< 3 kg` assembly work |
| **`MIL-STD-1472H` (2020) benchmark** | Mixed-gender lift: `16.8 kg` to `152 cm`, `20.0 kg` to `91 cm`; two-person `33.6 kg` to `152 cm` | Cite as optional human-engineering benchmark alongside ISO/NIOSH |

| Mass screening band (default) | Screening gate | Required mechanical provision |
|---|---|---|
| **`<= 10 kg`** | **Delicate-positioning screening limit** (aligning seals, shafts, fragile sensors, fine threads) | Ergonomic grips, rounded edges (`>= 0.75 mm`), third-hand guide if overhead/horizontal; `one_handed` / `awkward_posture` `> 2 kg` escalates to `INCONCLUSIVE` |
| **`> 10 kg` and `<= 15 kg`** | **Routine carry screening band** (waist height, close to torso, non-delicate) | Dedicated carry handles or grip cutouts; fixture/stand if precision alignment is needed |
| **`> 15 kg` and `<= 20 kg`** | **Borderline single-person band (`WARN`)** | Explicit task-specific ergonomic justification OR two-person handles / bench stand / rated hoist points |
| **`> 20 kg`** | **Hard screening limit (`FAIL` without verified lifting provision)** | **Mandatory verified lifting provision** (`lifting_provision_type` + catalog WLL / sling angle in `ergonomics_check.py`; bare `has_lifting_provision=true` without WLL fails closed as `INCONCLUSIVE`) |

### Rated lifting hardware (`ASME B30.26` vs `ISO 3266:2010+Amd 1:2015`)
- **Catalog WLL already embeds hardware design factor** (`5:1` / `4:1`) — do **not** double-count DF when
  comparing `mass_kg` against WLL (apply `min_wll_factor > 1` only for explicit dynamic lift factors).
- **Swivel hoist rings (`ASME B30.26`):** `>= 5:1` DF, durable WLL + installation-torque markings, retain
  full per-ring WLL up to `90°` pull relative to bolt axis. On multi-leg rigid lifts, assume at most **2
  active legs** unless load-equalized and include sling-angle tension `T_leg = M / (n_eff · cos β)`.
- **Forged collar eyebolts (`ISO 3266:2010+Amd 1:2015`, Grade 4):** `4:1` DF (`2×` proof); single eyebolt
  is **axial (`0°`) ONLY**; paired inclined lifting only **`<= 45°`** in eye plane capped at **`1.4 × WLL_single`**
  total (`0.7 × WLL_single` each); **`> 45°` and out-of-plane side pull are prohibited**. Place hoist
  points symmetrically **above CoG** so hardware hangs level.

### Handles, edges, crushing gaps & touch temperatures
- **Handles (`MIL-STD-1472H` benchmark):** knuckle clearance **`>= 50 mm`** bare-hand baseline (increase
  for gloves), grip bar diameter **`19–38 mm`** (`<= 50 mm` max grasp), **`90°` positive stop** on folding
  handles against finger pinch.
- **Edge break (`MIL-STD-1472H` §5.7.6 / `UL 1439`):** round all general exposed/service edges to
  **`>= 0.75 mm`** radius (`>= 1.3 mm` direct sharp-edge hazards, `>= 13 mm` fall-impact zones; or verify
  physical pass per `UL 1439`).
- **Minimum crushing gaps (`ISO 13854:2017` Table 1 — crushing ONLY, not shearing/drawing-in):**
  finger **`25 mm`**, toe **`50 mm`**, hand/wrist **`100 mm`**, arm/foot **`120 mm`**, leg **`180 mm`**,
  head **`300 mm`**, body **`500 mm`**.
- **Thermal touch limits (`ISO 13732-1:2006` hot / `ISO 13732-3:2005` cold):**
  - Uncoated hot metal burn thresholds: **`~65–70 °C`** (`1 s`), **`51 °C`** (`1 min`), **`48 °C`**
    (`10 min`), **`43 °C`** (`>= 8 h` continuous).
  - Cold skin-temperature physiological limits: **`15 °C`** (pain), **`7 °C`** (numbness), **`0 °C`**
    (frostbite). Bare metal cools/burns skin far faster than polymer or guards due to high thermal
    effusivity — guard, insulate, or label any handled surface outside safe touch bounds.

## 3. Bench center-of-gravity (CoG) stability & tilt-angle gates

Run `scripts/ergonomics_check.py` `cog_stability` across **every** assembly and partial-disassembly state
(using `component_library` populated directly from `cad_dfa_audit.py --export-mass-props` to avoid duplicated
mass/CoG tables, and supplying per-state `support_polygon_mm` overrides + explicit `support_plane_z_mm` whenever feet change):
1. **Interior margin:** aggregate CoG must project strictly inside the 2D convex hull of active support
   pads (`signed_edge_margin_mm > 0`, `WARN` below `10%` of minimum footprint span).
2. **Static tilt-angle gate (`IEC 61010-1` Cl. 7.4 / `IEC 62368-1` Cl. 8.6 benchmarks):** require
   `d_edge / (cog_z - support_plane_z_mm) >= tan(theta)` across every hull edge (`default 10°`; optional
   `15°` for steeper incline configurations; `cog_z <= support_plane_z_mm` is rejected as invalid input).
3. **Horizontal & overhanging service loads:** under technician push/pull or wrench reaction `F_horiz` at
   **explicitly supplied** `load_height_mm` (never silently defaulted to `cog_z`), require tipping safety
   factor `SF_tip = (M · g · d_edge) / (F_horiz · (load_height_mm - support_plane_z_mm)) >= 2.0`. Screen
   tall/heavy units (`>= 1 m`, `>= 25 kg`) against `min(250 N, 20% W)` horizontal force at top (`<= 2 m`)
   and model downward working-ledge loads (e.g., `800 N` on ledges `<= 1 m` per `IEC 61010-1` Cl. 7.4) as
   an explicit 2D component in `states[i]["components"]`.

## 4. Disassembly forces — breaking stuck flanges, seals & tapers

After thermal cycling, elastomer adhesion, galvanic/CTE seizure (`MIL-STD-889D` benchmark — avoid bare
dissimilar steel/Al contact without barrier/coating), vacuum suction, or press-fit fretting, stuck joints
destroy precision faces if technicians resort to chisels and hammers.

- **Controlled-disassembly pull screening default:** **`150 N`** (a controlled manual separation pull
  threshold, *not* whole-body push/pull per `ISO 11228-2`), with **`1.5×`** minimum aid capacity factor:
  - **Symmetric jack screws (`>= 2` equally spaced, `180°` or `120°` apart):** single jack screws cock and
    bind piloted/sealed joints (`ergonomics_check.py` fails `jack_screw_count == 1` unless explicitly
    waived via `allow_single_jack: true`). Verify tapped thread engagement in soft housings via
    `scripts/tolerance_bearing_check.py blind-tap` so jack screws do not strip aluminum flanges.
  - **Sealing-face protection (`ASME PCC-1-2022` benchmark):** depressurize/vent first, loosen in cross
    pattern away from technician, bear jack screws only on **sacrificial/hardened non-sealing landing pads**
    (never drive wedges/chisels into gasket faces).
  - **Pry slots & puller threads:** verify rated `aid_capacity_n >= 1.5 × F_breakaway` and explicit
    `sealing_land_protected: true` when relying on pry slots (unverified claims fail closed `INCONCLUSIVE`).

## 5. Gate 3 sign-off checklist

- [ ] Every handled part passes `scripts/ergonomics_check.py` (`handling`, `cog_stability` incl. `10°` tilt, `disassembly` incl. `>= 2` symmetric jack screws / verified aid capacity).
- [ ] Overhead/inverted/horizontal installs (`> 2 kg` or `>= 2` items) have passive third-hand guides, studs, or fixtures; heavy lifts (`> 20 kg`) have WLL-verified hoist rings/eyebolts aligned above CoG.
- [ ] Handles (`>= 50 mm` clearance), edges (`>= 0.75 mm`), crushing gaps (`ISO 13854:2017`), and touch temperatures (`ISO 13732-1/-3`) verified; awkward/one-handed/repetitive tasks escalated for full ergonomic assessment.
- [ ] Every sealed, piloted, or press-fit joint has symmetric jack screws, protected pry slots, or puller threads outside sealing lands.

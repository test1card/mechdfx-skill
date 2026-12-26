# Gate 4 — Load Path, Support Graph & Worst-Case Tolerance Stack-Up

> **Core invariant:** Never trust nominal CAD dimensions, wetted curved areas, or undeclared drawing
> defaults for mechanical seating, bearing stress, seal compression, or radial clearances. Verify the
> **grounded 3D support graph**, **worst-case tolerance corners**, **conforming projected bearing & tear-out**,
> **step-invariant `gap(z)`**, and **explicit ASME vs ISO drawing rules**.

## 1. Grounded 3D support graph & directional bore drop-through

Every loaded, clamped, or gravity-seated component (ball, spring, seal, window, bushing, spacer, thrust
ring) must sit on a valid directed bearing chain terminating at `ground_parts` (`scripts/cad_dfa_audit.py`):

- **No self-support, no floating clusters, no unverified parts:** every non-ground part must pass a
  grounded bearing path to `ground_parts` (or be explicitly documented in `support_exempt_parts`). Floating
  2-part cycles (`A ↔ B`) or ungrounded rings fail.
- **Immediate load-direction bearing contact:** proximity (`distance <= tol`) alone is insufficient because
  a nearby vertical wall can sit `0.01 mm` away from a part floating `1.0 mm` above the floor. Translating
  the part along `drop_axis` within `max_settling_mm` (scaled to thin parts) MUST immediately interfere
  with its specific supporting body.
- **No unintended double-bottoming:** verify fasteners do not bottom out in blind holes or run out of
  shank thread before clamping the joint stack.

## 2. Worst-case bearing wall, conforming stress, shear tear-out & Hertzian screen

A `1.6 mm` nominal shoulder looks solid in 3D until `0.8 mm` inside and outside chamfers leave **zero**
flat bearing land. Run `scripts/tolerance_bearing_check.py bearing-wall` supplying worst-case extremes
(**`d_inner_max`**, **`d_outer_min`**, which simultaneously minimize `w_eff` and `A_proj`):

$$w_{\text{eff}} = t_{\min} - c_{\text{in,max}} - c_{\text{out,max}} > 0$$

- **Conforming projected area (`A_proj`), NEVER wetted curved surface area (`A_wetted`):**
  - **Flat annular thrust seat:** `A_proj = (π/4) · (D_out,eff² - D_in,eff²)` using the post-chamfer flat land.
  - **Pin / shaft in conforming clevis or bushing (`projected_cylinder`):** `A_proj = D · L` (NOT `π·D·L/2`).
  - **Conforming spherical seat:** `A_proj = (π/4) · (D_seat,outer² - D_seat,inner²)` (NOT `2πr²`).
  - **Bearing stress:** `σ_b = F / A_proj <= σ_allowable` against the *weaker* mating material.
- **Lug / clevis shear tear-out (`projected_cylinder`):** checking `F / (D·L)` alone misses tear-out when
  a pin sits too close to a plate edge (`e / D < 1.5–2.0`). Screen using **`AISC 360-22` §J3.11**
  (renumbered from `§J3.10` in 360-16) nominal capacity `R_n = min(1.2 · L_c · t · F_u, 2.4 · d · t · F_u)`
  with resistance/safety factors (`φ = 0.75` LRFD or `Ω = 2.00` ASD; `L_c` = clear distance from hole edge
  to plate edge) and **`EN 1993-1-8`** edge minimums (`e_1 >= 1.2 · d_0`, `α_d = min(e_1 / (3·d_0), 1.0)`).
  `bearing-wall` checks `e/D < 1.2` (`FAIL`), `1.2 <= e/D < 1.5` (`WARN`), and `F <= R_n / SF` when `f_u_mpa`
  and `edge_dist_mm`/`clear_dist_lc_mm` are supplied.
- **Concentrated contact & elastic Hertzian screen (route full contact FEA to `FEMis`):**
  A ball resting on a sharp bore edge has singular curvature — verify the machined edge radius first. For
  finite smooth elastic contacts (`1/E* = (1-ν₁²)/E₁ + (1-ν₂²)/E₂`, `ν ≈ 0.3`):
  - **Sphere-on-flat:** `a = (3·F·R* / (4·E*))^(1/3)`, `p_0 = 3·F / (2·π·a²)`, subsurface shear
    `τ_max ≈ 0.31 · p_0` at `z ≈ 0.48 · a`.
  - **Cylinder-on-flat:** `b = sqrt(4·F·R* / (π·L·E*))`, `p_0 = 2·F / (π·b·L)`, subsurface shear
    `τ_max ≈ 0.30 · p_0` at `z ≈ 0.78 · b`.
  - Elastic yield onset occurs near `τ_max ≈ 0.5 · σ_y` (`p_0 ≈ 1.6 · σ_y`); run nonlinear contact FEA in
    `FEMis` whenever edge crowning, finite roller length, or plasticity is in play.

## 3. Full-axis clearance profile `gap(z)`

Nominal concentric clearance `(ID_outer - OD_inner)/2` routinely hides collisions at flanges, bolt heads,
collars, weld beads, sensor bosses, cable glands, or deflected hoses. Run `scripts/cad_dfa_audit.py`
`clearance_profiles` across the full axial window `[z_min, z_max]` (emits both step-invariant global
minimum and per-station `stations` profile, flagging conservative `kernel_tol_mm` uncertainty). Reserve
explicit stack-up budget in `min_required_gap_mm` for runout, fastener shift, thermal growth `R·Δα·ΔT`,
and structural deflection (verify deflection via `FEMis`).

## 4. O-ring & static seal grooves (`ISO 3601-1:2012`, `ISO 3601-2:2025`, `SAE AS568F`, `Parker ORD 5700`)

Run `scripts/tolerance_bearing_check.py oring-groove` across worst-case extremes:

| Parameter | Worst-case screening formula | Conservative screening baseline | Failure if violated |
|---|---|---|---|
| **Min squeeze (%)** | `(CS'_min - (depth_max + gap_max)) / CS'_min × 100` | `>= 15%` static default (verify `ISO 3601-2:2025`) | Leak path at low compression / cold shrinkage |
| **Max squeeze (%)** | `(CS'_max - depth_min) / CS'_max × 100` | `<= 30%` static default | Compression set, cracking, excess bolt load |
| **Max groove fill (%)** | `A'_ring,max · (1+ΔV_th,+)·(1+ΔV_sw) / (d_min·w_min - bottom_fillet_loss) × 100` | `<= 85%` static ceiling | Elastomeric hydraulic lock → flange cannot close |
| **Min groove width** | `w_min > CS_max` (typical `1.25–1.40 × CS_nom`) | Strict `w_min > CS_max` | Seal pinched during install; zero lateral bulge room |

- **Cord size classes:** NEVER mix **`ISO 3601-1:2012` Class A / `SAE AS568F`** inch-derived cords
  (`1.78 / 2.62 / 3.53 / 5.33 / 6.99 mm`) with **Class B metric** cords (`1.80 / 2.65 / 3.55 / 5.30 / 7.00 mm`).
- **ID stretch, thermal expansion & fluid swell:** installed ID stretch `ε` (typical `1–5%`) thins cord
  section `CS' = CS / sqrt(1 + ε)` and `A' = A / (1 + ε)` (note: Parker ORD 5700 Fig. 3-3 empirical curve
  shows slightly greater thinning at `1–5%` stretch than constant-volume theory). Include hot thermal
  expansion, cold shrinkage (`(1 + ΔV_th)^(1/3)` on `CS_min`), and chemical swell in `oring-groove`.
- **Groove geometry & surface finish:** `oring-groove` screens rectangular glands (`face`, `radial`,
  `piston`, `rod`; undercut `dovetail` fails closed `INCONCLUSIVE` pending CAD cross-section verification) with `corner_count ∈ {0, 2, 4}` (`2` standard flat-lid groove, `4` two-piece
  split groove, `0` sharp reference). Bottom **concave fillets** `0.10–0.40 mm` subtract groove area;
  top **convex mouth edge breaks** (`<= 0.25 mm`) *add* cavity volume (never subtracted; oversized breaks
  invite extrusion); side-wall draft `0°–5°` tapers bottom width. Static sealing faces `Ra <= 1.6 µm` (dynamic `0.1–0.4 µm` with
  `Rmr 50–80%`, governed by `ISO 21920-1` / `ASME B46.1`); lead-in chamfer `15°–20°` at `Ra <= 0.8 µm`.
- **Pressure extrusion gap:** use **worst-case eccentric diametral clearance** (not concentric radial);
  allowable gap drops sharply with pressure and lower hardness (`70` vs `90` Shore A) and drops by **`60%`**
  for silicone/fluorosilicone. Above datasheet limits, tighten fit, increase Shore A, or install **`ISO 3601-4`**
  backup rings (`oring-groove` fails closed `INCONCLUSIVE` when `pressure_mpa > 0` and `extrusion_gap_max_mm > 0`
  without `max_allowable_extrusion_gap_mm`, or emits `WARN` when `has_backup_ring=true` omits the explicit backup-ring gap limit).

## 5. Drawing standards (`ASME` vs `ISO`), fastener GD&T & stack-up selection

Every drawing MUST declare its governing GD&T standard explicitly — NEVER silently mix `ASME` and `ISO`:

| Rule | **ASME Y14.5-2018** | **ISO 8015:2011 / ISO 1101:2017** | Trap if mixed silently |
|---|---|---|---|
| **Size vs Form default** | **Rule #1 (Envelope Principle):** perfect form required at MMC (override via `Ⓘ`) | **Independency Principle:** size and form independent (override via `Ⓔ`) | Identical `Ø10 ± 0.05` rejects bowed pin under ASME while passing under ISO |
| **General tolerances** | Profile/title-block per ASME Y14.5 | **`ISO 22081:2021`** cancelled/replaced withdrawn **`ISO 2768-2:1989`** (`H/K/L`); **`ISO 2768:2026`** superseded **`ISO 2768-1:1989`** (`f/m/c/v`) | Legacy `ISO 2768-mK` callouts reference withdrawn standards |

- **Fastener positional formulas (`ASME Y14.5-2018` Appendix B, `H` = MMC clearance hole, `F` = MMC fastener):**
  - **Floating fastener** (clearance holes in both parts): **`T = H - F`** on *each* part.
  - **Fixed fastener** (threaded/pressed in one part): **`T_1 + T_2 = H - F`** applies **ONLY when a
    Projected Tolerance Zone `Ⓟ`** (height `>=` max mating thickness) is specified on the fixed/threaded
    feature; without `Ⓟ`, fastener tilt causes interference (use tilt-adjusted formula in Appendix B.5).
  - **MMC bonus vs MMB datum shift:** MMC bonus applies per individual feature; **MMB datum shift** allows
    a rigid-body shift of the *entire* pattern only — never hole-to-hole positional bonus.
- **Stack-up method selection (`ISO 286` linear fits vs geometric chains):**

| Method | Formula | When valid |
|---|---|---|
| **Worst-Case (WC)** | `Σ|T_i|` | Safety-/interference-critical joints, prototypes/low volume, or short chains (`n <= 4`) |
| **Bender Modified-RSS** | `min(WC, 1.5 · √ΣT_i²)` | Moderate volume with expected mean shift/drift (cap at `WC` prevents `n=2` overshoot!) |
| **Pure RSS** | `√ΣT_i²` | **ONLY** high-volume SPC-controlled centered normal processes (`Cpk >= 1.33`, `>= 1.67` critical) + ASME `(ST)` note |
| **Monte Carlo** | Numerical sampling | Nonlinear geometry, skewed/non-normal distributions, or coupled 2D/3D chains |

- **Blind taps, spring stacks, CTE & brittle isolation:** check blind/through taps (STI inserts, stack
  bottoming, radial wall, venting) via `blind-tap`; verify catalog fasteners (`ISO 4762`), disc springs
  (`DIN 2093` real catalog `D_e >= 8 mm`, exact `DIN 2092` Almen–Laszlo `<= 0.75·h_0` & `<= 0.80·F_flat`,
  multi-disc `has_guide_element`), helical solid-height clash, leaf-beam boundary-condition stiffness
  (`clamped_clamped` = `4×` `simply_supported`), and `head <-> washer <-> spring <-> hole` radial bearing
  overlap via `scripts/tolerance_bearing_check.py fastener-spring-stack`; check CTE preload shift
  `ΔF ≈ k_eff·L·Δα·ΔT` at `T_min`/`T_max`; **never** clamp bare metal directly onto brittle elements
  (glass, ceramic, sapphire, magnets) — interpose compliant pads or spring preload with hard-stop.

## 6. Gate 4 sign-off checklist

- [ ] Grounded support graph, immediate directional contact, and step-invariant `gap(z)` pass `scripts/cad_dfa_audit.py`.
- [ ] Flat/conforming shoulders (`d_inner_max`, `d_outer_min`), lug shear tear-out (`e/D`, AISC §J3.11), O-ring stretch/swell/extrusion, and blind taps pass `scripts/tolerance_bearing_check.py`; concentrated contacts screened via Hertz / `FEMis`.
- [ ] Governing GD&T standard (`ASME Y14.5-2018` vs `ISO 8015:2011` / `ISO 22081:2021`) explicitly declared; fixed fasteners carry `Ⓟ` where required; stack-up method matches production volume and SPC capability.

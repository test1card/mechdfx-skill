# Gate 4 — Load Path, Support Graph & Worst-Case Tolerance Stack-Up

> **Core invariant:** Never trust nominal CAD dimensions or wetted surface areas for mechanical
> seating, bearing stress, seal compression, or radial clearances. Verify the **grounded 3D support
> graph**, **worst-case tolerance corners**, **conforming projected bearing area**, and **step-invariant
> clearance profile `gap(z)`**.

## 1. Grounded 3D support graph & directional bore drop-through

Every loaded, clamped, or gravity-seated component (ball, spring, seal, lens/window, bushing, spacer,
thrust ring) must sit on a valid directed bearing chain terminating at `ground_parts`
(`scripts/cad_dfa_audit.py` `support_checks`):

- **No self-support, no floating clusters, no unverified parts:** every non-ground part must either
  pass a grounded bearing path to `ground_parts` or be explicitly documented in `support_exempt_parts`
  (e.g., tension-retained bottom cover). Floating 2-part cycles (`A ↔ B`) or ungrounded rings fail.
- **Immediate load-direction bearing contact:** proximity (`distance <= tol`) alone is insufficient
  because a nearby vertical side wall can sit `0.01 mm` away from a part floating `1.0 mm` above the
  floor. Translating the part along `drop_axis` within `max_settling_mm` (scaled to thin parts so thin
  plates are never skipped) MUST immediately interfere with its specific supporting body.
- **No unintended double-bottoming:** verify fasteners do not bottom out in blind holes or run out of
  shank thread before clamping the joint stack.

## 2. Worst-case bearing wall after chamfers & conforming projected bearing stress

A `1.6 mm` nominal shoulder looks solid in 3D until a `0.8 mm` inside chamfer and `0.8 mm` outside
chamfer leave **zero** flat bearing land. Run `scripts/tolerance_bearing_check.py bearing-wall`:

$$w_{\text{eff}} = t_{\min} - c_{\text{in,max}} - c_{\text{out,max}} > 0$$

- **Conforming projected area (`A_proj`), NEVER wetted curved surface area (`A_wetted`):**
  - **Flat annular thrust seat:** `A_proj = (π/4) · (D_out,eff² - D_in,eff²)` using the post-chamfer flat land.
  - **Pin / shaft in conforming clevis or bushing:** `A_proj = D · L` (NOT half-cylinder wetted area `π·D·L/2`).
  - **Conforming spherical seat:** `A_proj = (π/4) · (D_seat,outer² - D_seat,inner²)` (NOT hemispherical surface `2πr²`).
  - **Scope boundary (concentrated contact):** a rigid ball resting on a sharp bore edge (or cylinder on
    flat) is **non-conforming line/point contact** — nominal annular `F / A_proj` does NOT bound peak
    contact stress or edge brinelling. Classical Hertz equations require finite, well-defined local
    radii of curvature (a sharp bore edge has undefined/singular curvature); verify actual machined
    edge radius/chamfer and run suitable nonlinear contact FEA (`FEMis`) or valid Hertzian analysis.
  - **Bearing stress:** `σ_b = F / A_proj <= σ_allowable` against the *weaker* mating material.

## 3. Full-axis clearance profile `gap(z)`

Nominal concentric clearance (`(ID_outer - OD_inner)/2`) routinely hides local collisions at flanges,
bolt heads, collars, weld beads, sensor bosses, cable glands, or deflected hoses.

- Run `scripts/cad_dfa_audit.py` `clearance_profiles` across the **entire axial window `[z_min, z_max]`**:
  the script computes BOTH the step-invariant full-window 3D minimum distance inside `[z_min, z_max]`
  AND the per-station slice profile to localize pinches, applying an explicit `kernel_tol_mm` band.
- Reserve explicit stack-up budget in `min_required_gap_mm` for machining runout/concentricity,
  fastener clearance shift, differential thermal expansion `ΔR = R · Δα · ΔT`, and structural
  deflection under shock/gravity/pressure loads (verify structural deflection via `FEMis`).

## 4. O-ring & static seal grooves (`ISO 3601` screening + application effects)

Evaluating O-rings at nominal dimensions misses both cold/loose leaks and hot/tight flange jacking.
Run `scripts/tolerance_bearing_check.py oring-groove` across worst-case tolerance extremes:

| Parameter | Worst-case screening formula | Conservative screening default (check `ISO 3601-2`) | Failure if violated |
|---|---|---|---|
| **Min squeeze (%)** | `(CS_min - (depth_max + gap_max)) / CS_min × 100` | `>= 15%` static screening default (application-dependent in `ISO 3601-2`) | Leak path at low compression / cold shrinkage |
| **Max squeeze (%)** | `(CS_max - depth_min) / CS_max × 100` | `<= 30%` static screening default | Permanent compression set, cracking, excess bolt load |
| **Max groove fill (%)** | `A_ring_max / (depth_min · width_min - corner_loss) × 100` | `<= 85%` (`ISO 3601-2` / supplier guidance) | Elastomeric hydraulic lock → flange cannot close metal-to-metal |
| **Min groove width** | `width_min > CS_max` (typically `1.25–1.40 × CS_nom`) | Strict `width_min > CS_max` | Seal pinched during install; zero lateral bulge volume |

- **Beyond basic geometric screening:** `ISO 3601-2` specifies application-dependent compression and
  stretch criteria by cross-section and gland type. For radial piston/rod seals, account for installed
  O-ring ID stretch (typically `1–5%` screening range; stretch reduces effective cord cross-section `CS`),
  elastomer thermal expansion, chemical volume swell (can push fill > 95%), gland type (face vs radial
  vs dovetail), and surface finish (`Ra <= 0.8–1.6 µm` static, `<= 0.4–0.8 µm` vacuum/dynamic;
  circumferential lay). Verify final gland dimensions against `ISO 3601-2` and your elastomer supplier's handbook.

## 5. Blind-tap walls, runout, CTE preload retention & brittle-material isolation

- **Blind tapped holes (`scripts/tolerance_bearing_check.py blind-tap`):** always include positive
  drill-point cone height (`point_angle_deg in (0, 180)`, `~0.30 · d_tap_drill` for 118° drill) when
  checking remaining wall `>= max(1.5 mm, 0.5·D)`, AND enforce tap chamfer / chip runout (`~2–5`
  pitches below full thread engagement; `engagement <= drill_depth - runout`).
- **Differential thermal expansion (CTE) & gasket creep:** clamping dissimilar materials across
  temperature swings shifts bolt preload by `ΔF ≈ k_eff · L · Δα · ΔT`. Add compliant disc-spring
  washers, longer bolt grip length, or matched-CTE hardware and check preload at `T_min` and `T_max`.
- **Metal-to-brittle-material isolation (glass, sapphire, ceramic, silicon, magnets):** **NEVER** clamp
  bare metal directly onto a brittle element — interpose a compliant cushion pad, kinematic seat, or
  controlled spring preload with positive mechanical hard-stop.
- **Tolerance analysis (`ISO 286` fits vs `ASME Y14.5` GD&T):** `ISO 286` defines linear size fits
  (e.g. `H7/g6`); `ASME Y14.5` / `ISO 1101` govern geometric tolerances and datums. As a conservative
  engineering heuristic, use **worst-case** (`Σ|tol_i|`) for safety-critical, prototype/low-volume, or
  short (`n <= 4`) chains; use RSS (`√Σtol_i²`) ONLY for high-volume SPC-controlled processes with
  independent centered distributions.

## 6. Gate 4 sign-off checklist

- [ ] Grounded support graph and immediate load-direction bearing checks pass `scripts/cad_dfa_audit.py`.
- [ ] Every flat/conforming shoulder passes `scripts/tolerance_bearing_check.py bearing-wall`; concentrated ball/edge contacts are checked separately via Hertzian/FEA analysis.
- [ ] Full-axis step-invariant `gap(z)` passes across all flanges, bosses, fasteners, and glands.
- [ ] O-ring glands (plus stretch/swell/thermal check) and blind tapped holes (cone + runout + venting) pass worst-case checks.

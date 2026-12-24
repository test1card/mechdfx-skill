# Gate 2 — Tool, Hand & Fastener Access

> **Core invariant:** A fastener that cannot be reached, engaged, turned through a real swing arc
> (accounting for handle width), and tightened to a verifiable preload within a real calibrated tool's
> operating window — accounting for tool error, prevailing torque, and combined tightening stress — is a
> design defect even if static CAD shows zero interference.

## 1. 3D tool-envelope & gloved-hand clearance

Every fastener and adjustment feature must reserve a real 3D swept tool volume checked at the exact
assembly stage where it is tightened (`scripts/cad_dfa_audit.py` `tool_checks`):

| Tool / access type | Minimum 3D geometric envelope to verify | Typical shop trap |
|---|---|---|
| **Socket + ratchet / torque wrench** | Cylinder `OD_socket + 2 × radial_clearance` (e.g., `+4 mm` on dia for `2 mm` radial clearance) × `(L_socket + L_extension)` along fastener axis + ratchet head height & swing arc | Wall or flange fillet clears bolt head by 2 mm, while socket wall (`+3–5 mm` radial) collides |
| **L-key / hex driver (SHCS)** | Straight shank cylinder (`>= L_bit + driver_body`) OR L-key short-leg height + full swing arc of long leg (`>= 60°` hex re-index; ball-end spin/access only at `<= 25°` tilt, final torque with straight shank) | Counting on a ball-end hex key to deliver full rated tightening torque (shears ball tip) |
| **Open-end / box wrench** | Revolved handle sweep `>= 60°` for 6-point hex (`>= 30°` flipped open-end or 12-point box; `>= 15°` fine-tooth ratcheting box) **including finite `handle_width_mm`** outer-corner arc and wrench-head OD | Tight corner leaves only `15°` swing or ignores finite handle width outside nominal start/end angle |
| **Screwdriver / torque driver** | Coaxial cylinder covering full shank + handle diameter (`~28–36 mm`) + wrist clearance | Deep narrow recess clears blade shaft (`6 mm`) while blocking driver handle |
| **Bare & gloved hand access (`ISO 15534-2/-3:2000`; `MIL-STD-1472H` / `MIL-HDBK-759C` reference benchmarks)** | `ISO 15534-2/-3`: P95 index-finger opening **`a_5(P95)+x = 23 + x mm`**; flat-hand opening **`b_3+x = 30 + x mm`** × **`a_4(P95)+y = 97 + y mm`** (`x, y` = task/PPE allowances). `MIL-STD-1472H` / `MIL-HDBK-759C` bare-hand baselines: finger spacing `>= 25 mm` bare / `>= 32 mm` light glove; maintenance openings `110×120 mm` (180° screwdriver), `120×155 mm` (60° hex key), `135×155 mm` (180° T-handle), `270×200 mm` (60° open-end wrench) — add glove increments (`+15–65 mm` by glove type) | Nut placed inside a closed pocket narrower than P95 finger/hand dimensions where technician cannot start threads or swing a tool |

- **Counterbore, fillet & probe anti-cheat rules:** check `OD_washer_max` plus `>= 1.0 mm` radial
  clearance to adjacent fillets, welds, or walls (`blind-tap` `radial_center_to_edge_min_mm` +
  `adjacent_fillet_or_weld_leg_mm`). Use `stepped_cylinder` (shank + wide chuck/handle),
  `line_segment_cylinder`, and `full_revolution` probes in `cad_dfa_audit.py` — **never** truncate
  probe length or shrink CAD fastener head height/diameter below `ISO 4762` catalog dimensions to pass
  an interference check (verified by `tolerance_bearing_check.py fastener-spring-stack`).

## 2. Torque-to-preload, tool tolerance & combined stress (`ISO 6789` / `VDI 2230`)

Use `scripts/tolerance_bearing_check.py bolt-torque` as a deterministic screening gate on every
torque-controlled bolted joint:

$$T = K \cdot F_i \cdot d \quad \text{(lumped } K \text{ screen)} \qquad \text{or} \qquad M_A = F_M \left(\frac{P}{2\pi} + \frac{d_2}{\sqrt{3}}\,\mu_G + \frac{D_{Km}}{2}\,\mu_K\right) \quad \text{(ISO 60° separated friction)}$$

### Calibrated tool range & permissible deviation (`ISO 6789-1:2017` & `ISO 6789-2:2017`)
- **Measurement range (§5.1.3):** `ISO 6789-1:2017` no longer fixes the lower limit universally at 20%
  (unlike `ISO 6789:2003`); the lower limit follows the tool's type/class and manufacturer marking. As a
  conservative default policy, `mechdfx` enforces `torque >= max(tool_min_nm, 20% × tool_max_nm)` and
  `torque <= tool_max_nm` (configurable via `--usable-min-pct` when justified by a certified tool spec).
- **Permissible relative deviation (§5.1.5, Tables 3–4):** **`±6%`** for tools `<= 10 N·m` (and for Type I
  Classes A/D and Type II Classes D/E/F/G at all capacities) vs **`±4%`** for tools `> 10 N·m` (Type I
  Classes B/C/E, Type II Classes A/B/C). `bolt-torque` applies this error band `e` conservatively (`T·(1+e)`
  for `F_max`, `T·(1-e)` for `F_min`) unless an explicit certified `tool_error_pct` is supplied.
- **Calibration uncertainty (`ISO 6789-2:2017`, Clauses 4, 6.2–6.3, 7.3):** relative expanded uncertainty
  interval `W' = 2·W` combines Type A repeatability (`b_re`) and Type B tool components (`r`/`b_r`, `b_rep`,
  `b_od`, `b_int`, `b_l`); calibration rig uncertainty must satisfy **`W'_md <= W' / 4`** (including
  measurement-device zero-signal hysteresis `b_z`).

### Prevailing torque, friction scatter & VDI 2230-1:2015 combined yield
- **Prevailing / running torque (`ISO 2320:2015`; optional reference `NASA-STD-5020B`):** locknuts,
  deformed threads, and locking inserts consume `T_prev` with **zero clamp load contribution**. Drawings
  must state explicitly whether specified torque is **total wrench torque** (subtract `T_prev,max` for
  `F_min` and `T_prev,min` for `F_max`) or **"above running torque"** (verify `T_clamp + T_prev,max <=
  tool_max_nm`).
- **Nut factor `K` & tightening factor `α_A = F_M,max / F_M,min` (`VDI 2230-1:2015` Table A8):**
  - Dry steel-on-steel `K ≈ 0.18–0.30`; lubricated/anti-seize (MoS₂, PTFE, silver) `K ≈ 0.12–0.18`
    (**never lubricate a dry-spec torque without recalculating `T`**).
  - Reference `α_A` bands: `1.2–1.4` (angle/yield/servo + controlled friction), `1.4–1.6` (torque wrench +
    tested friction), **`1.6–2.0`** (standard torque wrench + estimated friction), `2.0–2.5` (wide/unmanaged
    friction), `2.5–4.0` (impact/manual).
  - Conservative slip-joint friction screen (unless coupon-tested): `μ <= 0.2` clean uncoated metal,
    `μ <= 0.1` coated/lubricated surfaces.
- **Combined axial + torsional assembly stress (`VDI 2230-1:2015` §5.4.1):** axial-only `F_max <= 0.90·F_proof`
  misses dry high-friction torsional yielding (`~30–35%` stress boost at `μ_G = 0.25`). With minimum shank/
  thread cross-section diameter `d_0 = min(d_s, d_T)` and consistent area `A_0 = (π/4)·d_0²`:
  $$\sigma_{\text{red}} = \frac{F_M}{A_0}\sqrt{1 + 3\left[C_\tau \cdot \frac{d_2}{d_0}\left(\frac{P}{\pi d_2} + \frac{2}{\sqrt{3}}\mu_G\right)\right]^2} \le \nu \cdot R_p \quad (C_\tau = 1.5\text{ plastic } W_{p,\text{pl}},\; 2.0\text{ elastic})$$
  **Worst-case friction corner:** evaluate `σ_red` at `T_eff,max` at **BOTH** `(μ_G,min, μ_K,min)` AND
  `(μ_G,max, μ_K,min)` (dry thread + lubricated head often governs!).
- **Embedding loss, preload ceiling & under-head bearing (`VDI 2230-1:2015` §5.4.2 Table 5 & Table A9):**
  subtract embedding/thermal preload loss `F_Z` (`preload_loss_n`) before checking `F_min >= F_clamp_required`,
  enforce optional `max_allowed_preload_n` (preventing crush of soft/compliant stacks), use built-in
  `iso_metric_preset` (`M1.6..M24`) for exact ISO 724 geometry, and verify under-head surface pressure `p_G`
  directly in `bolt-torque` (`head_bearing_od_mm`, `hole_or_spring_id_mm`, `allowable_surface_pressure_mpa`)
  or via `bearing-wall --mode annular`.
- **When torque is unreliable:** switch to calibrated disc-spring compression height, feeler-gauge closure,
  turn-of-nut angle, or ultrasonic/strain-gaged bolts.

## 3. Fastener metallurgy, blind taps, inserts & environment

| Risk | Mechanism | Universal design prevention |
|---|---|---|
| **Galling / cold-welding** | Identical austenitic stainless (304/316 on 304/316) or Ti-on-Ti under flank pressure | Pair dissimilar alloys (e.g., 316 bolt + bronze/brass/nitronic/silver-plated nut) or compatible anti-seize |
| **Thread stripping in soft alloys** | Repeated assembly or high-class bolts (`ISO 898-1:2013` `10.9/12.9`) directly in Al, Mg, Cu, or polymers | `1.0D` (steel) / `1.5–2.0D` (Al) / `2.0D` (brass/polymer) is a **low/medium-strength baseline only**; verify stripping shear balance (**Alexander 1977 / `ISO/TR 16224:2012` / `ISO 898-2:2022`**) or install threaded inserts |
| **Threaded inserts & bolted stacks** | Boss bursting, pull-out, bottoming in runout, or backside clash | **Wire-thread (`wire_sti`):** boss OD `>= 2·D`, edge `>= 1.5·D`, tap drill `> D` (`insert_outer_major_dia_mm`). **Key-locking (`key_locking`):** boss OD `>= 1.5·D_ext`, flat edge `>= 0.5·D_ext + 0.8 mm` (`>= 1.5·D_ext` soft-alloy target), keys `45°–90°` to nearest edge. Check worst-case `bolt_length_max - clamped_stack_min <= drill_depth_min - runout_total` and `through_tap` backside clearance in `blind-tap` |
| **Blind-tap runout, chip room & venting** | Bottoming on incomplete threads, chip packing, or hydraulic/virtual-leak lock | Follow **`DIN 2197-1:2015-03`** chamfer forms (**A**: `6–8P`, **B**: `3.5–5.5P`, **C**: `2–3P`, **D**: `3.5–5P`, **E**: `1.5–2P`, **F**: `1–1.5P`) + chip clearance, **`DIN 76-1:2016`** internal run-outs (`e_1`/`e_2`) vs undercuts (Forms C/D), and **`ISO 2306:1972`** tap drills. Remaining wall `>= max(1.5 mm, 0.5·D)` is a **baseline heuristic** (verify under load); vent blind holes in sealed/vacuum cavities |
| **Galvanic corrosion & self-loosening** | Noble fastener in active housing + electrolyte; transverse slip cycles | Isolate with coatings/washers/sealant; keep high preload + positive locking (prevailing locknut, wedge-lock washer, rated threadlocker, safety wire) — never rely solely on split lock washers |

## 4. Gate 2 sign-off checklist

- [ ] Every fastener tool envelope (`cylinder` + `wrench_arc` with `handle_width_mm`) passes `scripts/cad_dfa_audit.py` at its assembly stage; hand openings satisfy `ISO 15534-2/-3` / `MIL-STD-1472H` baselines.
- [ ] Every controlled torque passes `scripts/tolerance_bearing_check.py bolt-torque` including ISO 6789-1 tool error (`±4%`/`±6%`), `T_prev`, `preload_loss_n`, and (for critical/dry joints) VDI 2230 separated-friction combined stress + `p_G` under-head bearing check.
- [ ] SS/Ti galling pairs eliminated; high-strength/soft-alloy threads verified against stripping or fitted with inserts respecting boss/edge rules.
- [ ] Blind tapped holes checked via `blind-tap` with `DIN 2197-1` chamfer form, chip clearance, drill cone, remaining wall, and sealed/vacuum venting.

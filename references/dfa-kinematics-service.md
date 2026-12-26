# Gate 1 — DFA: Assembly & Serviceability Kinematics

> **Core invariant:** Zero static collision in the final CAD state proves nothing about whether a real
> technician can insert, locate, fasten, or later replace every part in order. Validate the **trajectory**
> `T_i(s)`, **peg-in-hole wedging/jamming**, **service teardown depth**, and **deterministic 3-2-1 locating
> + poka-yoke** before releasing drawings.

## 1. Sequential assembly trajectory sweep `T_i(s)` & DFA vs DFS

Apply Boothroyd–Dewhurst Design for Assembly (DFA) discipline systematically:
- **Three part-elimination questions** (a separate part is justified if *yes* to any): (1) does it move
  relative to mating parts during operation? (2) must it be a different material for functional/thermal/
  electrical/wear reasons? (3) must it be separate to enable assembly or service disassembly?
- **Handling & insertion symmetry:** minimize rotational alignment angles `α` (end-to-end about an axis
  perpendicular to insertion) and `β` (about the insertion axis) to reduce handling time; efficiency
  index `E_ma = N_min · t_a / t_ma` (`t_a = 3.0 s` textbook baseline; related frameworks include Lucas
  `E_d = A / (A + B)` and Hitachi AEM penalty scoring).
- **DFA vs DFS/LRU rule:** *never consolidate a Tier-1 wear item or datum-isolated Line-Replaceable Unit
  (LRU) into a primary structure solely to reduce part count or raise `E_ma`.*

Audit assembly in the **exact manual sequence** `{P_0, P_1, ..., P_{n-1}}`, checking each incoming part
`P_i` along its physical path `T_i(s)` against **already-installed** parts `{P_0, ..., P_{i-1}}`:

| Sweep factor often missed in static CAD | Physical clearance required | How to verify |
|---|---|---|
| **Bolt / stud extraction length** | Full fastener length `L_bolt` + axial start lead-in (`>= 2–3` pitches) + driver/hand grip | Set `distance_mm >= L_bolt + lead_in` in `assembly_plan.json` and run `scripts/cad_dfa_audit.py` |
| **Dowel pin & pilot engagement** | Full pin stick-out length `L_pin` along exact coaxial axis; **fixed/press side** `N7/m6` or `P7/m6` (`H7/m6` is tight transition, not guaranteed press), **removable slip side** `E7/m6` for hardened `m6` pins (`ISO 8734:1997`) — note `G7/m6` and `F7/m6` are still transition fits per `ISO 286-2:2010` — OR preferred hole-basis `H7/g6` stepped locating pins (`DIN 6321`: `n6` shank in `H7`, `g6` head in `H7`) OR sliding `H7/h6` / `ISO 2338:1997` `H7/h8` (`m6`/`h8` unhardened pins) | Sweep straight along pin axis for `>= L_pin + 5 mm`; verify lead-in chamfer and blind press-fit hole air-release vent flat, bleed groove, through-hole, or internally threaded vented pin (`ISO 8735:1997`) |
| **Internal bosses, retaining lips & ledges** | Unobstructed extraction corridor across entire cross-section of `P_i` | Run `scripts/cad_dfa_audit.py` (per-obstacle Lipschitz + exact swept-volume certification over `[0, distance_mm]`; uncertified intervals fail closed as `INCONCLUSIVE`, never `PASS`) |
| **Bayonet, twist-lock, helical & angled entry** | Multi-segment or rotational sweep (linear entry + rotation + axial seat) | **Scope boundary:** `scripts/cad_dfa_audit.py` certifies linear translations only; verify rotational/helical/multi-segment kinematics in CAD motion study or physical mockup |
| **Routed harnesses & fluid lines** | Slack / service loop length required to unplug connectors or swing covers open | Model real bend-radius corridor + connector unmate stroke (`>= L_mate + finger_grip`) |
| **Simultaneous multi-part subassemblies & multi-solid bodies** | Pre-kitted subassemblies inserted as one rigid group (e.g., bearing + shaft + spacer); disconnected floating solids inside one named part indicate broken CAD modeling | Sweep combined subassembly via `assembly_steps[i].parts` (supports `fnmatch` globs); `scripts/cad_dfa_audit.py` automatically runs `disconnected_solids` (excuse intentional multi-solid assemblies only via `allow_multisolid_parts`) and provides `--list-parts` / `--export-mass-props` |

### Peg-in-hole wedging, jamming & lead-in chamfers (Whitney, 1982)
Pure-translation CAD sweeps cannot catch friction-induced cocking during manual insertion. Screen rigid
clearance fits (`D_min > d_max`; friction coefficient `μ` is surface/lubrication-dependent, e.g., `~0.1–0.6`
for dry uncoated metals):
- **Two-point wedging (self-locking even at `F_z = 0`):** occurs when two-point contact begins shallowly
  at `l / D <= μ`; require initial approach tilt **`θ < C / μ`** (radians, `C = (D_min - d_max) / D_min`).
- **Two-point jamming parallelogram** (`M` = applied moment about peg tip, `r = d/2`, `λ = l / (2·μ·r)`):
  sliding requires **`|M / (r · F_z) + μ · (λ + 1) · (F_x / F_z)| < λ`** AND **`|F_x / F_z| < 1 / μ`**.
- **Eccentric axial push (`F_x = 0`, `M = e · F_z`):** prevent drawer-bind by keeping engaged guide
  length **`l > 2 · μ · e`** (binding locks at `e >= l / (2·μ)`).
- **Lead-in chamfer:** size radial chamfer width **`c_rad >= Δ_lat,max`** (typical `30°–45°` bevel; note a
  `30°` chamfer measured from the insertion axis gives `c_rad = c_axial · tan 30°`).

## 2. Serviceability & maintainability (`IEC 60300-3-10:2025` reference)

Design service boundaries around **replacement frequency** (see `IEC 60300-3-10:2025`; optional general
human-engineering reference `MIL-STD-1472H` §5.9):

- **Tier 1 (consumables & wear items — seals, filters, fuses, batteries, sensors, brushes, belts):**
  must be replaceable without tearing down primary structural datums, re-aligning precision shafts/optics,
  or cutting/desoldering wired harnesses. Record **teardown step count** and **unique tool-size count**
  for every Tier-1 wear item in the service plan.
- **Disconnect before remove & blind-mate ordering:** every removable cover or module carrying electrical
  or fluid lines needs an accessible service connector (with unmate stroke clearance) or a hinged/tethered
  service position with explicit cable slack. For blind-mate modules, enforce **lead-in engagement order**:
  rigid guide pins engage **first**, followed by seals, followed by electrical/fluid contacts, with guide
  capture float strictly larger than the worst-case positional stack-up.
- **Line-replaceable units (LRUs):** avoid "ship-in-a-bottle" stacks where replacing a cheap seal requires
  pulling 4 upstream stages.
- **Captive hardware:** use captive panel screws, retaining washers, hinges, or captive lanyards on
  field-service covers in FOD-sensitive, sealed, or live-electrical enclosures so loose fasteners cannot
  drop into mechanisms or energized compartments.

## 3. Deterministic 3-2-1 locating & over-constraint elimination

Per **ISO 5459:2024** and **ASME Y14.5-2018** kinematic locating principles (use explicit datum targets
`A1–A3`, `B1–B2`, `C1` on cast, welded, or non-flat housings), a rigid body has **6 degrees of freedom**
(3 translations, 3 rotations). Constrain each DOF **once**:

| Locating scheme | Feature & DOFs constrained | Classic over-constraint bug | Clean mechanical fix |
|---|---|---|---|
| **Planar 3-2-1** | Primary plane `A` (3 pads → `Z, Rx, Ry`); Secondary edge `B` (2 pads → `Y, Rz`); Tertiary stop `C` (1 pad → `X`) | Two separate co-planar faces machined in different setups competing as primary plane `A` | Relief-cut non-datum area; establish one controlled mounting pad plane or 3 datum target pads |
| **Plane + round pin + diamond (relieved) pin** | Primary plane `A` (`Z, Rx, Ry`); Round pin `B` (`X, Y`); **Diamond pin `C`** (`DIN 6321 Form C`): relieved sides face **along `B→C`** (flat planes perpendicular to `B→C`, normals toward/away from `B`), narrow cylindrical active lands (chord width `b ≈ 1/8 D` to `1/3 D`) contact **perpendicular to `B→C`** → `Rz` only | Rotating diamond pin `90°` (active lands facing along `B→C`) OR assuming relieved waist width gives `~1 mm` float | Orient relieved sides facing along `B→C`; check exact **land-corner radial float** `ΔL_max = sqrt(R² - r² + (b/2)²) - b/2 ≈ D(D - d)/(2b)` (undersize `d` relative to `D` for real center-distance float!) |
| **Plane + round pin + slotted hole** | Primary plane `A` (`Z, Rx, Ry`); Round pin `B` in round hole (`X, Y`); Round pin `C` in **slotted hole** whose major slot axis aligns **along `B→C`** → `Rz` only | Two tight round dowel holes on tight center-distance tolerance binding during assembly | Align slotted-hole major axis along `B→C`; size symmetric slot length `>= d_C,max + 2·max(0, δ_req − r_B)` (where `δ_req = L_BC,tol + thermal ΔL`, `r_B` = min radial play at `B`) |
| **Plane + cylindrical pilot** | Primary plane `A` (`Z, Rx, Ry`); Concentric pilot bore `B` (`X, Y`); Single radial clocking pin in radial slot `C` (`Rz`) | Concentric pilot diameter PLUS two round dowels (`8+` constraints on `6` DOFs) | Use pilot diameter for `X, Y` + **one** clocking pin in a radial slot for `Rz` |

- **Angular repeatability (2-pin locating):** compute using **radial** (half-diametral) clearances:
  `Δθ_max ≈ ±[(D_B,max - d_B,min) + (D_C,max - d_C,min)] / (2 · L_BC)` (rad).
- **Never use fastener clearance holes as precision locators:** clearance bolts supply normal clamp force;
  dowels, shoulders, or machined pilots carry alignment and shear.
- **Thermal & elastic growth:** orient the slotted hole or diamond-pin relief along the differential
  expansion vector `ΔL` so thermal growth slides freely instead of shearing pins; verify 2-pin fit
  direction (`removable_side` clearance), thermal/positional float, and angular repeatability
  deterministically via `scripts/tolerance_bearing_check.py pin-locating`.

## 4. Poka-Yoke (mistake-proofing & symmetry breaking)

If a part *can* be installed backwards, upside-down, swapped left-to-right, omitted, or clocked 180° off,
a tired technician eventually *will*:

1. **Asymmetric pin / bolt patterns (exact radial virtual-condition rule):** convert diametral GD&T true-
   position zones `∅t_pos` to radial (`t_pos / 2`). For every forbidden orientation (e.g., `180°`, mirror),
   at least one pin/hole pair `k` MUST satisfy:
   $$\Delta_k > \frac{D_{\max,k} - d_{\min,k}}{2} + \frac{t_{\text{pos,pin},k}}{2} + \frac{t_{\text{pos,hole},k}}{2}$$
   where `Δ_k` is the **residual center mismatch after worst-case feasible 2D rigid-body float `(δx, δy, δθ)`**
   (unrestricted if no separate pilot exists, or bounded by pilot datum shift if one exists). **2-pin trap:**
   shifting one pin axially along the centerline in a 2-pin pattern does **not** break 180° symmetry — pure
   translation slides both pins straight back into both holes! Use unequal pin diameters, a 3rd asymmetric
   feature, or an outline stop.
2. **Mechanical keying on connectors & manifolds:** vary shell size, keyway clock angle, or thread/fitting
   size so adjacent lines cannot be swapped.
3. **Omitted-part controls (Shingo, 1986 — *Contact / Fixed-Value / Motion-Step*):** for blind internal
   parts (shims, O-rings, retaining rings, thermal pads), add witness holes, stepped stacks that prevent
   cover closure if omitted, or kitted fixed-count shadow trays.
4. **Visual + tactile orientation cues:** engrave permanent directional arrows, pin-1 marks, or part
   numbers visible *after* installation (not hidden under the mated face).

## 5. Gate 1 sign-off checklist

- [ ] Ordered linear `assembly_steps` sweep passes `scripts/cad_dfa_audit.py` (`exit 0`, zero unresolved intervals); any rotational/helical path is separately verified; tight pilots checked for Whitney wedging/jamming.
- [ ] Every Tier-1 wear item has a documented teardown step count, unique tool count, and replacement path without disturbing primary datums or cutting harnesses; blind-mate guides engage before seals/contacts.
- [ ] Every precision joint uses deterministic 6-DOF locating (`ISO 5459:2024` / `ASME Y14.5-2018`), verified press-vs-slip dowel fits (`ISO 286-2`), and exact diamond-pin chord-corner float or slotted-hole orientation.
- [ ] Non-symmetric/directional parts satisfy the radial virtual-condition poka-yoke check across all feasible 2D poses, and blind internal parts have omission controls.

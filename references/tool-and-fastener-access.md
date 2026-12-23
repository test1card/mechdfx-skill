# Gate 2 — Tool, Hand & Fastener Access

> **Core invariant:** A fastener that cannot be reached, engaged, turned through a real swing arc
> (accounting for handle width), and tightened to a verifiable preload within a real calibrated tool's
> operating window is a design defect — even if its CAD model shows zero static interference.

## 1. 3D tool-envelope & gloved-hand clearance

Every fastener and adjustment feature must reserve a real 3D swept tool volume checked at the exact
assembly stage where it is tightened (`scripts/cad_dfa_audit.py` `tool_checks`):

| Tool type | Minimum 3D geometric envelope to verify | Typical shop trap |
|---|---|---|
| **Socket + ratchet / torque wrench** | Cylinder of outer diameter `OD_socket + 2 × radial_clearance` (e.g., `+4 mm` on diameter for `2 mm` radial clearance) × `(L_socket + L_extension)` along fastener axis + ratchet head height & swing arc | Wall or flange fillet clears bolt head by 2 mm, while socket wall (`+3–5 mm` radial) collides |
| **L-key / hex driver (SHCS)** | Straight shank cylinder (`>= L_bit + driver_body`) OR L-key short-leg height + full swing arc of long leg (`>= 60°` hex re-index; ball-end max `<= 25°` tilt, reduced torque only) | Counting on a ball-end hex key to deliver full rated tightening torque (shears ball tip) |
| **Open-end / box wrench** | Revolved handle sweep `>= 60°` for standard 6-point hex (`>= 30°` minimum with flipped open-end or 12-point box; `>= 15°` for fine-tooth ratcheting box) **including finite `handle_width_mm`** end-cap clearance and wrench-head OD | Tight corner leaves only `15°` swing or ignores finite handle width outside nominal start/end angle |
| **Screwdriver / torque driver** | Coaxial cylinder covering full shank + handle diameter (`~28–36 mm` diameter) + wrist clearance | Deep narrow recess clears blade shaft (`6 mm`) while blocking driver handle |
| **Human fingers / gloved hand** | Finger-start corridor (`>= 22 mm` dia bare, `>= 30 mm` gloved) for starting nuts/bolts/connectors; two-finger pinch (`>= 50 mm` opening) for blind drops | Nut placed inside a closed box pocket where fingers cannot hold the nut to start threads |

- **Counterbore & washer wall clearance:** check `OD_washer_max` (not nominal) plus `>= 1.0 mm`
  radial clearance to adjacent fillets, walls, or bosses so the washer never rides up a fillet radius.

## 2. Torque-to-preload & calibrated tool range (`ISO 6789` / `VDI 2230`)

Use `scripts/tolerance_bearing_check.py bolt-torque` as a deterministic screening gate on every
torque-controlled bolted joint:

$$T = K \cdot F_i \cdot d$$

- **Calibrated tool range (conservative `20–100%` policy aligned with ISO 6789 practice):**
  Per ISO 6789-1:2017 §5.1.3, the lower specified torque limit depends on tool type/class and
  manufacturer marking (commonly `20%` of full scale for click/indicating torque wrenches). As a
  conservative default policy, `mechdfx` enforces `torque >= max(tool_min_nm, 20% × tool_max_nm)` and
  `torque <= tool_max_nm` (configurable via `--usable-min-pct` when justified by a tool's certified
  calibration certificate).
- **Nut factor `K` scatter is large:**
  - Dry steel-on-steel: `K ≈ 0.18–0.30` (preload scatter `±30–35%`).
  - Lubricated / anti-seize (MoS₂, PTFE, silver-plated): `K ≈ 0.12–0.18` (**never lubricate a dry-spec
    torque without recalculating `T`**, or you will yield/snap the bolt).
- **Dual-bound screening check under `[K_min, K_max]` (not a complete VDI 2230 calculation):**
  1. At `K_min` (lowest friction → highest preload): verify `F_max <= 0.90 × F_proof` (axial screening
     ceiling; full VDI 2230 qualification additionally evaluates combined torsional + axial assembly
     stress, embedding loss, thermal preload change, and operating load factor `Φ`).
  2. At `K_max` (highest friction → lowest preload): verify `F_min >= F_clamp_required` (prevents joint
     separation, slip, or gasket leak). Omitting proof or minimum-clamp limits leaves the check
     `INCONCLUSIVE` unless `--tool-range-only` is explicitly declared.
- **When torque is unreliable (micro-fasteners, soft gaskets, vacuum/dry joints):** switch to a
  physically measurable preload method — calibrated disc-spring/Belleville stack compression height,
  feeler-gauge gap closure, turn-of-nut angle, or ultrasonic/strain-gaged bolt.

## 3. Fastener metallurgy, thread engagement & environment

| Risk | Mechanism | Universal design prevention |
|---|---|---|
| **Galling / cold-welding** | Identical austenitic stainless (304/316 on 304/316) or titanium-on-titanium under thread flank pressure | Pair dissimilar alloys (e.g., A4/316 bolt + bronze/brass/nitronic/silver-plated nut) or specify compatible anti-seize lubricant |
| **Thread stripping in soft alloys** | Repeated assembly or full torque directly into Al, Mg, Cu, or polymers | Install wire-thread inserts (Helicoil / Keensert) OR increase engagement (`>= 1.5·D`–`2.0·D` in Al; `>= 1.0·D` in steel; `>= 2.0·D` in brass/plastics) |
| **Blind-hole trapped pocket** | Unvented blind tapped hole traps air (virtual leak in vacuum) or incompressible fluid/threadlocker (hydraulic fracture on tightening) | Use through-holes where possible; otherwise specify vented fasteners (axial hole or milled flat) or a cross-drilled vent port |
| **Galvanic corrosion** | Noble fastener (SS, Ti, Cu) in active housing (Al, Mg, carbon steel) with moisture/electrolyte | Isolate with anodized/chromated finish, insulating washers/sleeves, or sealant; avoid small-anode/large-cathode area ratios |
| **Vibration self-loosening** | Transverse slip cycles unwind unretained nuts/screws | Maintain high clamping preload + positive locking (prevailing-torque locknut, wedge-lock washer, temperature-rated threadlocker, or safety wire) — never rely solely on split lock washers |

## 4. Gate 2 sign-off checklist

- [ ] Every fastener tool envelope (`cylinder` + `wrench_arc` with `handle_width_mm`) passes `scripts/cad_dfa_audit.py` at its assembly stage.
- [ ] Every controlled torque passes `scripts/tolerance_bearing_check.py bolt-torque` (full joint scope: calibrated tool range, `[K_min, K_max]`, proof limit, and `min_required_preload_n`); critical joints receive full VDI 2230 verification.
- [ ] SS-on-SS / Ti-on-Ti galling pairs eliminated or lubricated; soft-alloy service threads use inserts or verified engagement depth.
- [ ] Blind tapped holes in vacuum or fluid housings are explicitly vented and checked via `blind-tap`.

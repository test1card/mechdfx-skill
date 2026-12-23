# Gate 1 — DFA: Assembly & Serviceability Kinematics

> **Core invariant:** Zero static collision in the final CAD state proves nothing about whether a real
> technician can insert, locate, fasten, or later replace every part in order. Validate the **trajectory**
> `T_i(s)`, the **service teardown depth**, and **deterministic 3-2-1 locating + poka-yoke** before
> releasing drawings.

## 1. Sequential assembly trajectory sweep `T_i(s)`

Following Boothroyd–Dewhurst Design for Assembly (DFA) principles — minimizing part count where
justified, reducing handling/insertion difficulty (symmetry, self-aligning chamfers, avoiding tangling
or hidden blind insertions), and verifying assembly order — audit assembly in the **exact manual
sequence** `{P_0, P_1, ..., P_{n-1}}`, checking each incoming part `P_i` along its physical path
`T_i(s)` against **already-installed** parts `{P_0, ..., P_{i-1}}` — not just at `s = 0`.

| Sweep factor often missed in static CAD | Physical clearance required | How to verify |
|---|---|---|
| **Bolt / stud extraction length** | Full fastener length `L_bolt` + axial start lead-in (`>= 2–3` pitches) + driver/hand grip | Set `distance_mm >= L_bolt + lead_in` in `assembly_plan.json` and run `scripts/cad_dfa_audit.py` |
| **Dowel pin & pilot engagement** | Full pin stick-out length `L_pin` along exact coaxial direction (cannot tilt on tight H7/m6 fit) | Sweep straight along pin axis for `>= L_pin + 5 mm`; check chamfered lead-in |
| **Internal bosses, retaining lips & ledges** | Unobstructed extraction corridor across entire cross-section of `P_i` | Run `scripts/cad_dfa_audit.py` (per-obstacle Lipschitz bisection over full `[0, distance_mm]`; unresolved intervals at `min_substep_mm` fail closed as `INCONCLUSIVE`, never `PASS`) |
| **Bayonet, twist-lock, helical & angled entry** | Multi-segment or rotational sweep (linear entry + rotation + axial seat) | **Scope boundary:** `scripts/cad_dfa_audit.py` certifies linear translations only; verify rotational/helical/multi-segment kinematics in CAD motion study or physical mockup |
| **Routed harnesses & fluid lines** | Slack / service loop length required to unplug connectors or swing covers open | Model real bend-radius corridor + connector unmate stroke (`>= L_mate + finger_grip`) |
| **Simultaneous multi-part subassemblies** | Pre-kitted subassemblies inserted as one rigid group (e.g., bearing + shaft + spacer) | Sweep the combined subassembly solid, or split into separately installable stages |

## 2. Serviceability & mean time to repair (MTTR)

Design service boundaries around **replacement frequency**, not CAD convenience:

- **Tier 1 (consumables & wear items — seals, filters, fuses, batteries, sensors, brushes, belts):**
  must be replaceable without tearing down primary structural datums, re-aligning precision shafts/optics,
  or cutting/desoldering wired harnesses.
- **Disconnect before remove:** every removable cover or module carrying electrical/fluid lines needs
  either an accessible service connector (with unmate stroke clearance) or a hinged/tethered service
  position with explicit cable slack.
- **Line-replaceable units (LRUs):** avoid "ship-in-a-bottle" stacks where replacing a cheap seal
  requires pulling 4 upstream stages. Record the teardown step count for every wear item in the
  service plan.
- **Captive hardware:** use captive panel screws or retaining washers on field-service covers so
  loose fasteners cannot fall into mechanisms, housings, or live electrical enclosures.

## 3. Deterministic 3-2-1 locating & over-constraint elimination

Per ASME Y14.5 / ISO 5459 kinematic locating principles, a rigid body has **6 degrees of freedom**
(3 translations, 3 rotations). Constrain each DOF **once** — keep planar 3-2-1 schemes separate from
pin-and-slot schemes:

| Locating scheme | Feature & DOFs constrained | Classic over-constraint bug | Clean mechanical fix |
|---|---|---|---|
| **Planar 3-2-1** | Primary plane `A` (3 pads → `Z, Rx, Ry`); Secondary edge `B` (2 pads → `Y, Rz`); Tertiary stop `C` (1 pad → `X`) | Two separate co-planar faces machined in different setups competing as primary plane `A` | Relief-cut non-datum area; establish one controlled mounting pad plane |
| **Plane + 2-pin locating** | Primary plane `A` (`Z, Rx, Ry`); Round dowel `B` (`X, Y`); Diamond/slotted pin `C` (slot aligned along `B→C` center line → `Rz` only) | Two tight round dowel holes (`H7/m6`) on tight center-distance tolerance binding during assembly | **Round pin + diamond/slotted pin** (slot axis along the line joining pin centers!) |
| **Plane + cylindrical pilot** | Primary plane `A` (`Z, Rx, Ry`); Concentric pilot bore `B` (`X, Y`); Single radial clocking pin in slot `C` (`Rz`) | Concentric pilot diameter PLUS two round dowels (`8+` constraints on `6` DOFs) | Use pilot diameter for `X, Y` + **one** clocking pin in a radial slot for `Rz` |

- **Never use fastener clearance holes as precision locators:** clearance bolts supply normal clamp
  force; dowels, shoulders, or machined pilots carry alignment and shear.
- **Check thermal & elastic growth:** if a mating pair experiences differential expansion `ΔL`, orient
  the slotted pin along the expansion vector so thermal growth slides freely instead of shearing pins.

## 4. Poka-Yoke (mistake-proofing & symmetry breaking)

If a part *can* be installed backwards, upside-down, swapped left-to-right, or clocked 180° off,
a tired technician eventually *will*:

1. **Asymmetric bolt patterns / clocking pins:** size the offset strictly larger than the full
   worst-case clearance + positional-tolerance chain (`offset > D_hole_max - d_pin_min + Σ|tol_pos|`,
   typically `>= 5 mm` visually unmistakable) so wrong orientation physically cannot start fasteners.
2. **Mechanical keying on connectors & manifolds:** never place identical unmarked connectors or
   inlet/outlet ports side-by-side where a swap causes damage — vary shell size, keyway clock angle,
   or thread/fitting size.
3. **Visual + tactile orientation cues:** engrave permanent directional arrows, pin-1 marks, or part
   numbers visible *after* installation (not hidden under the mated face).

## 5. Gate 1 sign-off checklist

- [ ] Ordered linear `assembly_steps` sweep passes `scripts/cad_dfa_audit.py` (`exit 0`, zero unresolved intervals); any rotational/helical path is separately verified.
- [ ] Every wear/consumable item has a documented replacement path without disturbing primary datums or cutting harnesses.
- [ ] Every precision joint uses deterministic 6-DOF locating (planar 3-2-1 OR plane + round pin + diamond/slot pin, zero redundant pilots).
- [ ] Non-symmetric or directional parts are physically keyed against 180°/mirrored misassembly with worst-case clearance margin.

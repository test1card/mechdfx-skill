# Gate 6 — Routing, COTS Operating Envelopes & Safety State Machine

> **Core invariant:** Mechanical hardware rarely fails in isolation — it fails where cables chafe,
> hoses kink, bought-in components drop below/above their datasheet limits, or safety interlocks
> false-trip during normal startup or fail to reach the hazard-specific safe state on fault.

## 1. Harness, cable & fluid-line routing

Never treat wiring or tubing as weightless 1D lines added "after machining":

- **Real cross-section & bundle fill:** model actual outer diameter (`OD_jacket` + connector backshell
  + heat-shrink boot + clamp clearance), reserving `>= 20–30%` spare passage area for tolerances and
  future service loops.
- **Minimum bend radius (`R_min`):** respect datasheet bend radius (typically `>= 5–8 × OD` for static
  multiconductor/coax cables, `>= 10–15 × OD` for dynamic flexing, `>= 3–5 × OD` for thin-wall tubing)
  right at connector exits — add strain-relief backshells or 90° elbows instead of forcing a hard bend.
- **Anti-chafe, anti-pinch & retention:**
  - Grommets, chamfered edges, or lined P-clamps wherever bundles cross sheet metal or machined cutouts.
  - Keep routed lines clear of cover sealing flanges, bolt threads, hinges, and moving actuators (check
    pinch clearance across full travel).
  - Anchor heavy connectors and bundles every `150–300 mm` so vibration never loads solder/crimp pins.
- **Bulkhead pass-throughs:** verify environmental sealing (IP rating / leak rate), EMI shield
  termination (`360°` backshell bond where required), light-tightness / stray-path baffling, and
  thermal/chemical isolation at every enclosure wall crossing.

## 2. COTS component operating-envelope gate (`scripts/cots_envelope_check.py`)

Every bought-in component — sensors, elastomers/seals, adhesives, threadlockers, lubricants, coatings,
springs, bearings, connectors, relays, switches, power supplies — MUST be audited against the actual
operating envelope (`[T_min, T_max]`, `[P_min, P_max]`, `V`, `I`, `W`, environments):

- **Fail-closed verification rule:** run `scripts/cots_envelope_check.py --input cots.json --json`.
  - Boundary policy: operating values must lie within `[rated_min + margin, eff_rated_max - margin]`
    (inclusive after required margins and ratio-scale derating). Multiplicative derating is permitted
    only on positive ratio-scale limits (never on affine temperatures `°C`/`°F` or negative limits).
  - Any item with `verified != true`, blank `datasheet_source`, or missing rated parameter/environment
    exits `1` (`INCONCLUSIVE`) — **an unverified component is a release blocker**.
  - Any item violating limits, mixing units (`K` vs `°C`), or exposed to an unrated/prohibited
    environment exits `2` (`FAIL`).
- **Hidden COTS failure modes:** adhesive/grease degradation or outgassing, elastomer glass transition
  (`T_g`) causing cold leaks, spring stress relaxation at elevated `T`, hydrogen embrittlement in
  high-strength plated fasteners, and electrical derating in vacuum or elevated ambient temperature.

## 3. Mode & safety state-machine verification (`IEC 60204-1` / `ISO 13849-1` context)

Every powered, pressurized, heated, moving, or interlocked hardware system must pass a **risk-assessed
6-mode safety state-machine table** (for electrical equipment of machinery and safety-related parts
of control systems, full compliance with `IEC 60204-1` and `ISO 13849-1` additionally requires formal
hazard/risk assessment, stop-category selection, performance-level `PLr` architecture, fault-exclusion/
diagnostic-coverage analysis, and validation testing):

| Operating Mode | Expected physical state | Armed protections & proven permissives | Gated steady-state trips (justified) | Hazard-specific safe state on fault |
|---|---|---|---|---|
| **1. Cold / Ambient Startup** | At ambient `T/P`, actuators idle, power rails ramping | E-stop, over-current, over-pressure, guard interlocks; hazardous outputs inhibited until **proven physical permissives** (e.g., measured flow switch, not merely pump command) confirm safe state | Steady-state narrow-band window alarms until operating permissive is reached (zero ambient false lockout) | Risk-assessed safe state (latched OFF or controlled safe hold) |
| **2. Transition / Ramp** | Moving toward operating setpoint | Envelope limits + ramp-rate / startup timeout watchdog + proven permissives | Narrow steady-state tolerance bands only until settled | Controlled ramp-down or latched safe state |
| **3. Normal Operating** | Within steady operating window | Full protection set active (over/under limits, open/short sensor wire detection) | None | Hazard-specific safe state |
| **4. Controlled Shutdown** | Planned return to ambient / safe energy level | Over-limits, E-stop, safe-state verification (e.g., maintain purge/cooling until safe `T`) | Operating-window trips smoothly disarmed as setpoint ramps down | Passive safe state |
| **5. Fault / Power Loss** | Sensor wire break, controller crash, power outage, E-stop | Independent hardware trip path (contactor, brake, relief valve, thermal fuse) | N/A | **Hazard-specific safe state** (de-energize OFF where safe; controlled stop, spring-applied brake, or backup cooling where sudden power loss increases hazard) |
| **6. Manual Reset** | Fault cleared AND physical state verified safe | Deliberate human reset required (never auto-restart hazardous energy after fault or power restoration) | N/A | Remains latched in safe state until verified and reset |

### Three non-negotiable safety invariants
1. **Zero ambient/shutdown false trips AND proven permissives:** verify every setpoint across
   `[ambient → ramp → operating → shutdown]`. Never lock out normal ambient startup, and never enable
   hazardous power (e.g., heaters, motion, pressure) on a command bit alone without a **proven
   physical permissive** (measured flow, closed guard, confirmed pressure).
2. **Physical actuator traceability:** every commanded safety cutoff or stop function MUST trace 1:1
   to an actual physical energy-interrupting or energy-controlling device on the schematic/P&ID
   (hardwired contactor, safety relay, spring-applied brake, relief valve) — never a floating software flag.
3. **Hazard-specific fail-safe response:** broken sensor wires, unplugged interlock cables, blown
   control fuses, or controller hangs must drive the system into its risk-assessed safe state (never
   fail-on into uncontrolled energy release).

## 4. Gate 6 sign-off checklist

- [ ] Cable/tubing cross-sections, bend radii, strain relief, anti-chafe, and bulkhead seals verified in 3D.
- [ ] `scripts/cots_envelope_check.py` exits `0` (`PASS`) with primary datasheet citations for 100% of bought-in items.
- [ ] 6-mode safety state-machine table completed: hazard-specific safe states defined from risk assessment, proven permissives enforced, zero ambient false trips, physical schematic traceability verified, manual reset required.

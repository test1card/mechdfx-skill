# Gate 6 — Routing, COTS Operating Envelopes & Safety State Machine

> **Core invariant:** Mechanical hardware rarely fails in isolation — it fails where cables chafe or
> couple noise, hoses whip or kink, bought-in components drop outside primary datasheet limits, or
> safety interlocks false-trip on startup or violate normative stop-category and fail-safe rules.

## 1. Harness, cable & fluid-line routing

Never treat wiring or tubing as weightless 1D lines added "after machining":

- **Real cross-section & duct fill (`IEC 60204-1:2016+AMD1:2021` Cl. 13.5.2):** model actual outer
  diameter (`OD_jacket` + connector backshell + boot + clamp clearance), keeping conduit/duct fill
  conservative (`<= 40–50%` typical fill, reserving `>= 20–30%` spare passage area for pullability, heat
  dissipation, and service slack).
- **Minimum bend radius & strain relief (`IPC/WHMA-A-620F` Oct 2025, Sec. 9.2/9.2.1 & 14.3.2 / Table 14-1):**
  measure `R_min` on the **inside curve**; a bundle's `R_min` is governed by the **most restrictive** wire/
  cable inside it (manufacturer spec takes precedence when stricter). Baseline Class 2/3 coax: **`5× OD`
  fixed / `10× OD` flexible**; general static multiconductor `>= 5–8× OD`, dynamic flex `>= 10–15× OD`;
  add strain-relief backshells or `90°` elbows right at connector exits.
- **EMC segregation & wiring integrity (`IEC TR 61000-5-2:1997`; `IEC 60204-1` Cl. 13):**
  - Separate noisy power/switching/motor leads from low-level analog/sensor/comm cables by distance or a
    grounded metallic divider; where routes must cross, cross strictly at **`90°`**.
  - Run conductors terminal-to-terminal with **no unboxed mid-run splices** (`Cl. 13.1.2`; plug/socket
    connectors exempt). Identify **excepted circuits** remaining live when the main disconnect is OFF with
    **orange** insulation/marking (`Cl. 13.2.4` / `5.3.5`; green-yellow PE `13.2.2`, light blue neutral `13.2.3`).
- **Pressurized hoses, rigid pipes, clamping & loops (`ISO 4413:2010`, `ISO/TS 17165-2`, `DIN 3015` practice):**
  - Provide **whip restraint or protective shielding** on pressurized flexible hoses whose rupture would
    endanger personnel; keep **`>= 1.5× OD` straight hose exit** behind crimped fittings before any bend.
  - Anchor flexible harnesses every **`150–300 mm`** (with lined P-clamps/grommets, clear of sealing
    flanges, threads, and moving pinch zones). Anchor **rigid piping** on OD-indexed spans (`DIN 3015`
    practice: `~1.0–3.0 m` static, reduced **`25–50%`** under vibration/pulsation, with clamps on **both
    sides of bends** and near valves/fittings).
  - Add downward **drip loops** before wet/condensing bulkhead entries and planned **service-loop slack**
    (`>= 2` connector re-terminations). Verify bulkhead IP sealing, `360°` EMI shield bond, and chemical/
    thermal isolation.

## 2. COTS operating-envelope gate (`scripts/cots_envelope_check.py`)

Audit every bought-in item (sensors, seals, adhesives, lubricants, relays, connectors, valves, PSUs)
against the actual operating envelope (`[T, P, V, I, W, environments]`):

- **Fail-closed verification & separated numeric vs provenance status:**
  - `cots_envelope_check.py` reports **`numeric_status`** (limit arithmetic) separately from
    **`provenance_status`** and per-item **`evidence_status`** (`artifact_hashed`, `self_attested`,
    `unverified`, `hash_mismatch`).
  - Cite **primary manufacturer documentation** (`part_number`, `manufacturer, doc ID, revision, table/page/curve`)
    and set **`source_type` explicitly** (`primary_datasheet`, `oem_drawing`, `manufacturer_certificate`,
    `test_report`) — omitting `part_number` or `source_type` or citing secondary `distributor_summary` /
    `catalog_listing` / `estimate` items fails closed as `INCONCLUSIVE` (`exit 1`, `evidence_status: "unverified"`).
  - **SHA-256 artifact pinning, quote verification & default `WARN` on `self_attested`:** bind local datasheet
    files with `evidence_file` + `evidence_sha256` + optional `evidence_quote` (exact substring verified inside
    text sidecars; enforce across every item via `--require-evidence-files` and `--base-dir`). Without file
    hashes, `verified: true` + `primary_datasheet` is labeled **`self_attested`** and emits **`WARN` (`exit 3`)**
    by default (explicit opt-in `--allow-self-attested` required for `PASS`) — calculator `PASS` verifies
    arithmetic, optional SHA-256 digests, and quote presence, **never** complete PDF transcription.
  - **Multi-mode envelopes & asymmetric margins:** define `operating_modes` (`active_items` / `inactive_items`)
    and per-item `rated` (active) vs `rated_survival` (unpowered/passive storage or bakeout). `margin_required`
    and `warn_headroom` support both symmetric (`T_K`) and asymmetric (`T_min_K` / `T_max_K`) bounds; item-level
    `operating.environments` **unions** with global environments by default (`override_environments: true` to replace).
- **Derating & altitude clearance:**
  - Multiplicative scalar `derating_factor` and piecewise-linear **`derating_curve`** (`P/I/V(T)` with
    monotonic `x`, `f ∈ [0, 1]`, zero out-of-domain extrapolation; stacked conservatively as `r_val·df·f_curve`)
    apply **only** to positive ratio-scale limits (never affine `°C`/`°F`). For thermal-limited electronics,
    apply dual ceiling screening `min(T_j,max - ΔT, T_ceil)` (methodological reference: `ECSS-Q-ST-30-11C Rev.2`).
  - **High-altitude air clearances (`IEC 60664-1:2020` Table F.10):** multiply air clearance by `k_d`:
    `1.00` (`<= 2000 m`, `80 kPa`), **`1.14`** (`3000 m`, `70 kPa`), **`1.29`** (`4000 m`, `62 kPa`),
    **`1.48`** (`5000 m`, `54 kPa`), valid up to `20,000 m` (`5.5 kPa`); **creepage is NOT scaled**.
    **Physical boundary:** do **NOT** extrapolate `k_d` below `5.5 kPa` or into rough/medium vacuum chambers
    where Paschen breakdown minimum governs!
- **Ingress protection (`IEC 60529:1989+AMD1:1999+AMD2:2013`):** water-jet tests (`IPX5`/`IPX6`) and
  immersion tests (`IPX7`/`IPX8`) are **NOT cumulative** — an `IP67`-only housing is *not* certified
  against `IP65` water jets unless explicitly dual-marked (`IP65/IP67`). Exact environment-tag matching in
  `cots_envelope_check.py` is therefore intentionally conservative.

## 3. Mode & safety state-machine verification (`ISO 12100`, `IEC 60204-1`, `ISO 13849-1:2023`, `ISO 13850`)

Follow the **`ISO 12100:2010` 3-step risk-reduction hierarchy**: (1) inherently safe design first,
(2) safeguarding & complementary protective measures second, (3) information for use/PPE last.

### Normative stop categories & E-stop rules (`IEC 60204-1:2016+AMD1:2021` Cl. 9.2.2 & 9.2.3.4.2; `ISO 13850:2015`)
- **Stop Category 0:** uncontrolled stop by immediate removal of power to machine actuators.
- **Stop Category 1:** controlled stop with power available to actuators to achieve stop, then **removal of
  power** once stopped.
- **Stop Category 2:** controlled stop with **power left available** to actuators.
- **Hard E-stop rule:** an Emergency Stop MUST operate strictly as **Stop Category 0 or Stop Category 1**
  — **NEVER Stop Category 2**. E-stop must override all operating modes; local reset of the E-stop actuator
  must ONLY permit a separate deliberate restart command (**reset does not initiate restart**).

### Safety-related control systems context (`ISO 13849-1:2023` 4th ed. — Human Gate, never auto-closed)
Specify a **Safety Requirements Specification (SRS, Cl. 5)** for `SRP/CS` subsystems covering safety function, response time, fault
behavior, operating modes, environment, and mission time (`T_M = 20 yr` default). Evaluate **Common Cause
Failure (CCF, Annex F `>= 65/100` pts)** — routing both channels of a redundant safety circuit through a
single conduit or shared pinch zone defeats redundancy! Reference `ISO 13849-1:2023` Table 4 equivalence
(`PFH` renamed from legacy `PFH_D`): `PL a` (no SIL), **`PL b` & `PL c` → `SIL 1`**, **`PL d` → `SIL 2`**,
**`PL e` → `SIL 3`** (requires formal human/functional-safety qualification).

| Operating Mode | Expected physical state | Armed protections & proven permissives | Gated steady-state trips | Hazard-specific safe state on fault |
|---|---|---|---|---|
| **1. Ambient Startup** | At ambient `T/P`, actuators idle | E-stop (Cat 0/1), over-current/pressure, guards; hazardous energy inhibited until **proven physical permissives** (flow switch, closed guard — never command bit alone) confirm safe state | Steady-state narrow-band window alarms until permissive is met (zero ambient false lockout) | Latched OFF or controlled safe hold |
| **2. Transition / Ramp** | Moving toward setpoint | Envelope limits + ramp/startup timeout watchdog + proven permissives | Narrow steady-state bands until settled | Controlled ramp-down or latched safe state |
| **3. Normal Operating** | Within steady window | Full protection set (over/under limits, open/short sensor wire detection) | None | Hazard-specific safe state |
| **4. Controlled Shutdown** | Planned return to safe energy | Over-limits, E-stop, safe-state verification (maintain purge/cooling until safe) | Operating-window trips disarmed cleanly as setpoint drops | Passive safe state |
| **5. Fault / Power Loss** | Wire break, controller crash, outage, E-stop | Independent hardware trip path (contactor, brake, relief valve, thermal fuse) | N/A | De-energize OFF where safe; controlled stop, spring brake, or backup cooling where sudden loss increases hazard |
| **6. Manual Reset** | Fault cleared & verified safe | Deliberate human reset only (reset ≠ restart; never auto-restart hazardous energy) | N/A | Latched in safe state until verified & restarted |

- **Physical actuator traceability & automated interlock check:** every safety cutoff or stop function MUST
  trace 1:1 to a real energy-interrupting/controlling device on the schematic/P&ID — never a floating software
  flag. Encode the safety matrix in `safety_interlocks` inside `scripts/cots_envelope_check.py` to verify
  E-stop Cat `0`/`1`, `reset_initiates_restart: false`, `separate_from_estop`, startup permissives, and
  non-empty `physical_actuator_id` deterministically.

## 4. Gate 6 sign-off checklist

- [ ] Harness/pipe routing verified (`IPC/WHMA-A-620F` inside-curve `R_min`, `IEC TR 61000-5-2` EMC segregation, `IEC 60204-1` Cl. 13 wiring, `ISO 4413` whip restraint & straight exit, drip/service loops).
- [ ] `scripts/cots_envelope_check.py` exits `0` (`PASS`) with primary manufacturer datasheets (`source_type`), thermal `derating_curve` where applicable, non-cumulative IP dual marking, and `IEC 60664-1` altitude clearance checked (`>= 5.5 kPa`).
- [ ] 6-mode safety state-machine verified: E-stop strictly Cat 0 or Cat 1 (never Cat 2), proven physical permissives, zero ambient false trips, dual-channel CCF routing separated, physical disconnect traced, manual reset != restart.

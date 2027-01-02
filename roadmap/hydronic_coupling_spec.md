# Spec: hydronic coupling in the temperature domain (pure (m, T) ports)

**Date:** 2026-10-01 · **Owner:** Noah Pflugradt · **Status:** decided (owner, 2026-10-01: the frame in §2,
D1–D8 in §10); ready for staged implementation (§9.5). Replaces PR #864. Beads: hisim-component-physics-4g9.16, hisim-component-physics-4g9.21,
hisim-component-physics-4g9.22, hisim-energy-sankeys-9uoo.12, hisim-energy-sankeys-9uoo.15, hisim-energy-sankeys-9uoo.17, hisim-6ehm; renovisorissues #76. **Stage D couples the
space-heating chain on start-of-step values instead of the step-mean node, and above 600 s the boiler and heat-pump
chain runs a fraction of the step at both ends of the buffer (owner, 2026-10-15; §12). A chain without a buffer
(district heating) keeps whole steps. Stage D closes with the buffer chain; the chain without a buffer is split out
to bead hisim-pnw7 (owner, 2026-10-16; §12). A boiler without a buffer heats the distribution system's flow
instead of pumping its own: D25 amended for boilers, with an exception to D1 (owner, 2026-10-22; §4.6, §5.1, §10).**

All `file:line` citations are against `origin/main` at fca81ba0. Code on the #864 branch (`fix/storage-energy`)
is cited by name only.

## 1. Problem

Every generator–vessel–consumer chain in HiSim exchanges water temperatures and mass flows, but the vessels do
not integrate them consistently, so the heat a generator books, the heat a vessel holds and the heat a consumer
receives are three different numbers:

- **The vessel mixes masses instead of integrating.** `calculate_mean_water_temperature_in_water_storage`
  (`hisim/components/simple_water_storage.py:372-397`) sets `T_new = (M T0 + Σ m_i dt T_i) / (M + Σ m_i dt)`, the
  temperature of a vessel that swallowed one step of every inflow without anything leaving. At 900 s the inflow
  mass is comparable to the vessel, so the result is far from the physical one (hisim-component-physics-4g9.16).
- **Energy is booked against the start temperature.** The inflow heat is `m dt c (T_i − T0)`
  (`simple_water_storage.py:991-1006`, DHW `:1834-1846`) and the outlet to every circuit is `T0`
  (`:1010-1012`, DHW `:1872-1873`). A generator thus books heat into a vessel that, by the end of the step, is
  already at its supply temperature and could not have accepted it (the bug class #864 repaired by capping). The
  standby loss is taken at the mixed temperature after the step (`:1147-1160`, DHW `:1956-1969`).
- **Generators are power sources.** The boiler computes a power from a control signal and sets
  `T_out = T_in + ΔT`, `m = P/(c ΔT)` (`GenericBoiler.fired_circuit`); district heating
  (`DistrictHeating._calculate_space_heating_outputs`, DHW `DistrictHeating.hot_water_circuit`) and electric DHW
  heating (`ElectricHeating.hot_water_circuit`) do the same with `P = P_max ΔT/100`. Their own power and the heat the
  water carries agree only by construction of `m`, and nothing checks what the receiver did with it.
- **The distribution system lags one step.** `HeatDistribution.i_simulate` publishes the previous step's state
  (`heat_distribution_system.py:471-491`) and writes this step's result into the state afterwards (`:498-501`).
  District heating feeding it without a buffer bills `m c ΔT_needed` while the HDS books its own exchange: 30.8
  kWh/yr sent and never received (hisim-energy-sankeys-9uoo.12).
- **The heat pump's flow and power disagree.** hplib is cached on inputs rounded to 0.1 K
  (`more_advanced_heat_pump_hplib.py:1997-1999`), while the storage integrates the flow at the unrounded return; the
  flow then carries up to ~0.5 % more heat than `P_th` (hisim-component-physics-4g9.21; the rounding is the likely cause).

PR #864 closed the vessels' balance with an energy back-channel (storages publish the heat they accepted, generators
book it, the HDS requests and is granted heat). That makes watts a second coupling next to the temperatures, and
it does not compose: every series tank, coil, valve or buffer-less loop would need its own accept/grant protocol.

## 2. Decisions already made (owner, 2026-10-01)

1. **No interim fix.** #864's accepted-heat back-channel (`ThermalPowerAcceptedByStorage*`,
   `AcceptedHeat.booked`, HDS `Requested/Granted/Floor`) is not merged; #864 is replaced by this design, keeping
   what §9.3 lists. hisim-component-physics-4g9.16 was closed against the #864 branch and is re-solved here; hisim-6ehm, also closed
   there, stays open as a validation item (§10, D4).
2. **Everything in the temperature domain, with pure (m, T) ports.** A hydronic circuit carries a mass flow, a
   supply temperature and a return temperature, nothing else. Energy is only ever derived, as
   `m c (T_sup − T_ret) dt` with one water `c` (`PhysicsConfig` water, 4180 J/(kg K),
   `hisim/components/configuration.py:911`). No component sends watts to another. The goal is composability: two
   tanks in series, a buffer charging a DHW tank through a coil, mixing valves, pipes, a generator feeding the
   HDS without a buffer.
3. **The circuit-law extension is not adopted now.** An owner publishing its outlet-versus-inlet curve so the
   node can solve a step in 2-3 iterations is bead hisim-component-physics-4g9.22 (P4), for when iterations get slow or biased
   (§7 lists the measured limits that would trigger it).

## 3. Port convention

### 3.1 Circuits, owners, nodes

A **circuit** is one closed water loop between exactly two components. It has:

- one **pump owner**, who decides the mass flow `m ≥ 0` (kg/s) for the step;
- two **legs**, supply (hot) and return (cold); each leg's temperature is owned by the component the water
  *leaves*: the generator owns the supply of its charging circuit, the vessel owns the return; the vessel owns
  the supply of the distribution circuit, the HDS owns its return;
- at least one end that is an **integrating node**: a component that holds water and integrates its temperature
  over the step (a mixed vessel, or the HDS pipe water of §4.6). The other end is algebraic: it maps the
  temperature it receives to the one it sends back within the iteration (a generator, the HDS heat exchange).

A circuit's outputs are its mass flow (kg/s, by the pump owner only), its supply temperature and its return
temperature (°C, each by its owner); the other end reads them. Each component names them under its own output
names, which predate this spec: the boiler's hot-water circuit is `WaterOutputMassFlowDhw` and
`WaterOutputTemperatureDhw`, the heat pump's `MassFlowOutputDHW` and `TemperatureOutputDHW`, and the hot-water tank
publishes the return as `StepMeanWaterTemperatureToHeatGeneratorInCelsius` (renamed 2026-10-10, owner; it was
`WaterTemperatureToHeatGenerator`). A uniform `MassFlow<circuit>` naming is not scheduled; the energy-balance stage
names the three outputs of each circuit in its `HydronicPort` instead.

### 3.2 A node publishes the step mean of its temperature

A node's outlet temperature is the mean of its temperature over the step, `T̄ = (1/dt) ∫ T(t) dt`, not its start
or end temperature. The reason is the energy of the circuit: with the inflow temperature constant over the step,
the heat the node exchanges with circuit i is exactly `m_i c (T_in,i − T̄) dt` (§4.2). Publishing `T0` books
against a temperature the vessel has already left (over-books a charging generator; the #864 bug class);
publishing `T_end` under-books it. Only `T̄` makes the triple `(m, T_sup, T_ret)` that the two ends see
energy-exact for the node's own integration, so the generator, the vessel and the meter derive the same number
from the same three values. The node also publishes `T_end` (next step's state) and `T0` (for controllers, §5.5).

### 3.3 Dual-circuit generators

A generator with a space-heating and a hot-water side (boiler, heat pump, district heating) presents two
circuits, `SpaceHeating` and `Dhw` (the space-heating circuit is written out, never abbreviated; owner, 2026-10-04). The idle one has `m = 0`, and its supply temperature equals its return (no
information, no energy). Which one runs is decided once per step (§10, D6).

### 3.4 Signs

`m ≥ 0` always; direction is given by the topology (supply leg from the supply owner). The heat of a circuit,
`Q = m c (T_sup − T_ret)`, is positive when the supply owner heats the receiving side (a generator charging a
vessel, a vessel feeding the HDS). A cooling heat pump has `T_sup < T_ret` and `Q < 0` on the same circuit;
nothing is mirrored and no circuit changes owner.

### 3.5 Energy for KPIs, meters and the energy balance

Because energy is derived, it is derived by one rule in one place. A `HydronicPort` (originally in the deleted
`hisim/energy_port.py` on `feat/energy-balance`, #870/#871; since superseded by `FluidLoop` and `FluidLoopChannel` in
`hisim/contracts/energy_ports.py`) named the three outputs of a circuit:

```python
@dataclass(frozen=True)
class HydronicPort:
    mass_flow: str          # output name (kg/s) of the pump owner
    supply_temperature: str # output name (°C) of the supply owner
    return_temperature: str # output name (°C) of the return owner
    role: lt.EnergyRole     # OUT for the supply owner, IN for the receiver
    @staticmethod
    def heat_in_kilowatt_hour(*, mass_flow_in_kg_per_second, supply_temperature_in_celsius,
                              return_temperature_in_celsius, seconds_per_timestep) -> float:
        return hydronics.circuit_heat_kwh(...)  # m c (T_sup - T_ret) dt / 3.6e6, keyword-only
```

The balance check applies `heat_in_kilowatt_hour` to the three columns; both ends declare the same port with opposite
roles, so a circuit balances by construction and a mismatch can only come from inside a component. Components
keep their `ThermalPower*`/`ThermalEnergy*` outputs for KPIs and reports, computed by the same function from their
port values; the electricity and fuel meters read only fuel or electricity outputs (§5). On the
energy-balance branch the generators', storages' and HDS's heat ports thus reduce to one `HydronicPort` each, and
a vessel's balance is `Σ circuits − loss − ΔU = 0` from the values the simulation used.

**The two ends come from the wiring, never from a declared peer.** A `HydronicPort` names no other component and
needs no `peer_input`/`peer_output` pointer: the circuit's mass-flow output is read by exactly the component at
the other end of the loop, so the balance check pairs the OUT and IN ports of a circuit through that connection.
A component therefore never knows what it is coupled to, and one boiler serves any vessel, a second circuit
serves a second vessel, and a vessel feeds another vessel through a circuit of its own. Two rules keep the pairing
unambiguous, and both fail the run (owner, 2026-10-02: always fail hard): a mass-flow output read by more than one
component that declares a `HydronicPort` on it (one flow cannot deliver its heat twice; a split is a valve
component with one circuit per branch), and a circuit whose one end declares a `HydronicPort` while the other,
declared component does not declare the matching one. A circuit whose other end declares no ports at all is
reported as undeclared, as today. The `EnergyPort` peer pointer remains only for carriers that are not water: fuel,
electricity, ambient heat and solar.

## 4. The mixed node step

### 4.1 Equation and exact solution

A fully mixed node of heat capacity `C = M c` with inflows `m_i` at temperatures `T_i` (the supply of its
charging circuits, the return of its distribution circuits, the cold refill of a tap) and a loss `UA` to
`T_amb`:

`C dT/dt = Σ_i m_i c (T_i − T) − UA (T − T_amb)`

Within one iteration the `T_i` are constants (they are other components' published values), so the equation is
linear with constant coefficients. With `G = Σ m_i c + UA`, `T∞ = (Σ m_i c T_i + UA T_amb)/G`, `k = G/C` and
`a = k dt`:

- `T_end = T∞ + (T0 − T∞) e^(−a)`
- `T̄ = T∞ + (T0 − T∞) (1 − e^(−a))/a` (for `a → 0`: `T̄ = T0`, no division)

One closed form per call, no sub-stepping, the same for the buffer, the DHW tank and the HDS pipe water. It lives
in a new module `hisim/hydronics.py` (`MixedNode.step(T0, inflows, UA, T_amb, dt, C) -> (T_end, T_mean, Q_i, loss)`;
not under `hisim/components/`, because `hisim/contracts/energy_ports.py`, imported by the base `Component`, delegates to it), so
storages stop carrying their own mixing, booking and loss code. Stage A (PR #890) fixed the constants and the open
parameters (owner, 2026-10-04): water `c = 4180 J/(kg K)`, pinned equal to `PhysicsConfig`'s; water density
`992 kg/m³`, the value at 40 °C both storages use today, so stages C and D replace arithmetic without moving a number
(`PhysicsConfig`'s 1000 is aligned in stage C as one deliberate change); the §6 accelerator, removed on 2026-10-11
(§6), used a secant step after six of the node's own iterates when the estimated contraction lay in [0, 1) (capped at
0.9 from 2026-10-10), under-relaxation by 0.5 on a residual sign change, and the plain iterate otherwise.

### 4.2 Properties

- **Exact closure.** Integrating gives `C (T_end − T0) = Σ m_i c (T_i − T̄) dt − UA (T̄ − T_amb) dt` identically;
  the node's per-step balance closes to floating-point precision (~1e-9 J), whatever the step length.
- **No overshoot.** `T∞` is a weighted mean of the inflow temperatures and `T_amb`, and `T` relaxes
  monotonically towards it, so a vessel never passes its hottest inflow (or its coldest). #864's acceptance cap
  becomes a property of the integration instead of a rule.
- **Cooling falls out.** A flow colder than the vessel cools it with the same equation and `Q < 0`. On the storage
  side hisim-energy-sankeys-9uoo.17 needs nothing more; the refusal #864 introduced for a cooling heat pump into a storage can
  go once the heat pump itself has its cooling model and metering (hisim-energy-sankeys-9uoo.15, §5.2).
- **Standby loss exact.** The loss is `UA (T̄ − T_amb) dt`, taken inside the same integration; it replaces the
  explicit after-step subtraction at `simple_water_storage.py:1147-1160`.

### 4.3 Hot water at the tap (kept from #864)

The tap draw is internal to the DHW tank, not a circuit to another component. #864's thermostatic mixing valve
(`hydronics.mixing_valve_draw`, solved on the step mean by `SimpleDHWStorage.solve_tank_step`, with
`ThermalEnergyUnmetDHWInWattHour`) is kept and expressed on `(m, T)`: the household
asks for `m_d` at `T_warm`; a tank above `T_warm` lets `m_hot = m_d (T_warm − T_cold)/(T − T_cold)` leave and the
same mass of mains water enter at `T_cold`. In the node equation that is one inflow `m_hot` at `T_cold`. Because
`m_hot` depends on the tank temperature, the tank solves the valve on its own step mean with a local scalar
iteration (all inside one `i_simulate`, no simulator iteration): then the heat drawn,
`m_hot c (T̄ − T_cold) dt`, equals the demand exactly while `T̄ > T_warm`. Below `T_warm` all of `m_d` passes
unmixed and the shortfall is `ThermalEnergyUnmetDHWInWattHour`; below `T_cold` nothing is drawn. #864's
`check_water_mass` (a vessel without water is refused at construction) is kept, as
`SimpleDHWStorage.refuse_a_tank_without_water`. The local iteration is the Illinois variant of regula falsi,
`hydronics.solve_bracketed_fixed_point`, bracketed by the range of every temperature the tank mixes
(`hydronics.TemperatureRange`). The tap's heat, `ThermalEnergyConsumptionDHW` and `ThermalPowerConsumptionDHW`, is
booked positive, the heat the tap delivers (owner, 2026-10-10; the energy was booked negative before, and the cost
engine's useful-heat source reads it as heat into the house).

The DHW tank publishes the step mean it computes from its inputs and its saved state, on every pass (owner,
2026-10-10). Until then it published its start temperature `T0` on the first pass of every step and accelerated
later passes from its own iteration history (§6); both are iteration memory inside the component, which component
design principle 5 rules out ("`i_simulate` is a function of the inputs and the saved state"). The first pass now
starts from the previous step's converged values (the simulator's warm start, hisim-component-physics-4g9.23). The acceleration
moved into the simulator on 2026-10-10 and was removed on 2026-10-11 (§6): the tank's step mean is now iterated
like every other output.

### 4.4 The space-heating buffer

On the fully mixed path `SimpleHotWaterStorage` becomes a node with up to two charging circuits and one
distribution circuit. It publishes `T̄` as the return to each generator and the supply to the HDS, `T_end` as its
state and `T0` for controllers. *(The enum for the buffer's position in the system went with stage 3 of
`roadmap/fluid_loops_spec.md`: the buffer always offers all its connections.)*

### 4.5 Stratification path

The non-exchanger branch (`heat_exchanger_is_present=False`, `simple_water_storage.py:179`, mixing factor
`dt/3600` at `:399-416`, outlets at `:1014-1055`) mixes a supply into an outlet by a resolution-dependent factor;
it is not an integration. It is kept as it is for now and tackled by a separate bead (§10, D5). The two coexist
like this: the node rule of §4.1-4.2 and the step-mean outlet of §3.2 apply to the default, fully mixed path
(`heat_exchanger_is_present=True`); a storage configured without the exchanger keeps today's mass mixing,
start-temperature booking and mixing-factor outlets unchanged. It is documented as not energy-consistent and is
outside the balance guarantee of §4.2 and §9.4. It still declares its `HydronicPort`s, so the energy-balance check
(#870) computes its residual and reports the storage as a known non-conserving component instead of hiding it.
No recorded setup uses this path (only `tests/test_simple_hot_water_storage.py:71`).

### 4.6 The distribution system as a flow circuit

`HeatDistribution` is the pump owner of the distribution circuit with its design flow
(`heat_distribution_system.py:419-425`, sized at `:1499-1512`). Given the supply `T_sup` (the buffer's `T̄`) and the
building's demand, it computes its return in the same step with the existing law (`:556-620`):
`T_ret = max(T_sup − Q_dem/(m c), T_room)` when heating, clamped symmetrically when cooling, and no exchange when
`T_sup ≤ T_room`. The one-step lag of `:471-491` goes: the delivered heat is derived from this step's
`(m, T_sup, T_ret)`.

Without a buffer (district heating, or a generator with `NO_STORAGE_*`, `:74-75`), the HDS's own pipe water is
the node: its mass is already computed (`mass_of_water_in_hds`, `:531`, 8.8 m of 16 mm pipe per m² of floor area,
`:526`), and the free-convection decay of `:503-554` is the `m = 0` case of the same node equation with the
building as `T_amb`. The generator then sees the pipe water's `T̄` as its return, which fixes hisim-energy-sankeys-9uoo.12: the
heat district heating bills is the heat that entered the pipe water, and the heat the building gets is what left
it, with the pipe water's `ΔU` in between (§10, D3).

**Who pumps follows from the circuit (owner, 2026-10-04, assemblies D25).** In stage D the HDS stops being told its
position by `position_hot_water_storage_in_system`: if the component at the other end of its space-heating circuit
publishes `MassFlowSpaceHeating` (a heat pump, a substation with a pump), the HDS reads that flow through its
default connections from that class; otherwise (a buffer in front of it, a substation without a pump, today's
`NO_STORAGE_MASS_FLOW_FIX`, or a boiler, as amended below) the HDS pumps with its design flow. The enum is removed with
the re-record of this stage, so a heating assembly with or without a buffer (two assemblies, no parameter) needs no
site setting to agree with. *(As first written, a boiler was among the components whose flow the HDS reads.)*

**D25 amended for boilers (owner, 2026-10-22, hisim-boiler-circuit-flow-gap-g2mx).** A boiler without a buffer is a
heater on the distribution system's flow, like a substation without a pump: the HDS pumps its design flow (today's
`NO_STORAGE_MASS_FLOW_FIX`), and the boiler reads that flow through its optional input `WaterInputMassFlowSh` and heats
it, holding a power rather than a lift (§5.1, the exception to D1 in §10). The boiler's `WaterOutputMassFlowSh` is then
the flow it read, so nothing reads it back. Why the HDS and not the boiler pumps, measured on `gas_boiler_household`,
full year 2021 (hisim-boiler-flow-mismatch-4awa):

| Who pumps | Booked minus delivered space heat at 60 / 900 / 3600 s | Gas at 60 / 900 / 3600 s, kWh |
|---|---|---|
| both, before the fix: the boiler books its own pump's 0.359 kg/s, the HDS pumps 0.27 kg/s | +33.0 / +33.0 / +33.1 % | 15,289 / 15,274 / 15,248 |
| the boiler, D25 as first written (the HDS reads the boiler's flow) | +0.41 / +3.36 / +12.9 % | 11,527 / 11,864 / 12,968 |
| the HDS, the boiler heats its flow (this amendment) | +0.001 / +0.021 / +0.085 % | 11,479 / 11,470 / 11,456 |

With the boiler pumping, the circuit stands still whenever the boiler idles, the HDS's free convection cools the
published return, and the boiler restarts on that stale return for a whole step; with the HDS pumping, the circuit runs
whenever the room asks for heat. What remains is the HDS's one-step lag of its return, which closes over the year but
not per step; the pipe-water node that closes it per step, the removal of the enum and district heating's bill stay
with hisim-pnw7, which builds on this ownership. For the HDS the rule now reads: it reads the flow of a heat pump or of
a substation with a pump, and pumps its design flow behind a buffer, beside a substation without a pump and beside a
boiler.

## 5. Generators

Every generator reads its node's return temperature and answers, within its limits, with a supply temperature
and (as pump owner) a mass flow. Its heat is `Q = m c (T_sup − T_ret) dt` (§3.5); its fuel or electricity follows
from its own model, which at the converged iterate carries exactly that heat. The one generator that is not a pump
owner is a boiler without a buffer: it heats the distribution system's flow and publishes that flow (owner,
2026-10-22; §4.6, §5.1).

**Maximum supply temperature (owner, 2026-10-09).** Every generator that holds a lift (the boiler, the electric
heater's hot-water side, the heat pump's hot-water side) has a maximum supply temperature and throttles like the
district-heating substation (§5.4): when `T_ret + ΔT` would exceed `T_max`, the supply is `max(T_max, T_ret)`, the
flow stays the one the unthrottled law pumps, and the heat is `m c (T_max − T_ret)`. The fuel or electricity of a
throttled step follows from that heat through the generator's own efficiency or COP law; unthrottled steps stay as
D1 and D2 say. Without the limit, a full-power charge decided on `T0` (D4) heated the conserving DHW tank past
90 °C at 3600 s, and at 900 s for a small tank or a large generator (hisim-hydronics-fxix.9).

**Hot-water supply capped at the controller's set temperature (owner, 2026-10-09).** A generator's hot-water
supply is also capped at its controller's set temperature, the value the controller already aims at:
`T_sup = max(min(T_set, T_max, T̄ + ΔT), T̄)` (never below the return, as §5.4's throttle; `ΔT ≥ 0` for every hot-water
circuit), with the flow as before and the heat `m c (T_sup − T̄)`; the fuel or
electricity follows from that heat (§5.1). The boiler's `T_set` is its controller's 60 °C warm-water aim plus its
10 K hysteresis, 70 °C (`GenericBoilerController.SupplyTemperatureSetForDHWInCelsius`); the electric heater's is its
controller's 60 °C aim plus its 15 K hysteresis, 75 °C (`ElectricHeatingController.SupplyTemperatureSetForDHWInCelsius`);
the heat pump's is its hot-water controller's `t_max`, 60 °C, plus the energy manager's raise while it is active
(`MoreAdvancedHeatPumpHPLibControllerDHW.SupplyTemperatureSetForDHWInCelsius`); `T_max` (80 °C, 80 °C, 75 °C) stays the upper
bound. The rule is one library function, `hydronics.capped_hot_water_supply_temperature_c`, which the three
generators call; their set-temperature inputs are mandatory, and a set temperature above `T_max`, which a charge
could never reach, is refused (owner, 2026-10-10; the inputs were optional before, and an unwired one silently
dropped the cap). The district-heating substation throttles at its set temperature with the same library rule,
`hydronics.throttled_supply_temperature_c`. So a charge ends at its target inside the step rather than a whole
step past it, which made the fuel and electricity depend on the step length (gas fuel +4.4 % at 3600 s against
60 s over a year before the cap). This is an in-step supply cap at the controller's target, not a forecast: the
controller still decides on `T0` (D4, §10). A supply capped at the set temperature brings the tank towards it but
never past it, so the heat pump's hot-water controller ends a charge `charge_end_below_target_in_kelvin` (2 K by
default) below it (§5.5).

### 5.1 Boiler (D1: power control kept)

The boiler keeps its power control and fixed lift. The controller sets, from start-of-step values, the
`control_signal` through `modulate_power` (`generic_boiler.py:1544-1578`), the mode and the lift
`ΔT = T_set − T0` (`:1461-1525`); the boiler turns the signal into its thermal power `P_th` with the existing
efficiency law (`:663-682`, as #864's `combustion_efficiency_at_burner_power`), pumps `m = P_th/(c ΔT)`
(`:686-690`) and publishes `T_sup = T_ret + ΔT`, where `T_ret` is now the node's step mean `T̄`, not `T0`. The
derived heat is then `m c ΔT = P_th` at every converged iterate, so fuel follows from the forward law and no
inverse is needed. The minimum run and idle times (`:1527-1542`) stay. The controller reads the node's `T0`
output, the boiler its `T̄` output; on main both read the same start temperature.

Consequence: a firing boiler holds its lift, so every firing boiler step is the power-limited case of §7: the node
cannot see the boiler's within-step reaction, and the iteration needs about 11 tries at 900 s, just past the
simulator's `force_convergence` limit of 10. The iteration histogram test covers the boiler setups explicitly; since
the acceleration was removed (§6), the boiler charges forced at 900 s are accepted (hisim-component-physics-4g9.50). The **electric
DHW heater** stays the same way: it keeps its `P_max ΔT/100` regulation (`ElectricHeating.hot_water_circuit`) and
fixed lift, publishing `T_sup = T_ret + ΔT`.

The boiler's maximum supply temperature is `GenericBoilerConfig.maximal_flow_temperature_in_celsius`, 80 °C: the usual
upper flow-temperature setting of domestic gas, oil and solid-fuel boilers, whose safety high-limit cut-outs act
above it, and above the controller's 70 °C hot-water flow aim, at which the hot-water supply is capped (§5).
On a throttled step the burner cycles at the power it was commanded to: the fuel is the throttled heat over the
efficiency at the commanded burner power, `combustion_efficiency_at_burner_power(P_commanded)` (owner,
2026-10-09; this replaced the inverse of the efficiency law). The electric heater's is `ElectricHeatingConfig.maximal_dhw_supply_temperature_in_celsius`,
80 °C, the usual upper thermostat setting of a domestic electric water heater; its electricity is the throttled heat.
A hot-water step whose controller asks for no lift moves no water, so the boiler does not fire on it (owner,
2026-10-09); the same holds for a space-heating step without a lift, which booked the burner's heat at zero flow
before (owner, 2026-10-10). A boiler that does not fire publishes zero fuel power (`TotalFuelConsumption`); before
2026-10-10 it published its commanded burner power while off.

**A boiler without a buffer heats the distribution system's flow (owner, 2026-10-22; D25 as amended in §4.6, the
exception to D1 in §10).** With `WaterInputMassFlowSh` wired to the HDS's `WaterMassFlowHDS`, the space-heating circuit
holds the power its control signal commands, not a lift: `T_sup = T_ret + P_th/(m c)` with `m` the flow it reads,
throttled at `T_max` as above; the heat is `m c (T_sup − T_ret)` with that flow; the fuel is the commanded power, or on a
throttled step the heat over the efficiency at the commanded power (`GenericBoiler.fired_on_distribution_flow`). The
controller's lift only says whether to fire. At `m = 0` the boiler does not fire, like a boiler's flow switch: no fuel
and no heat on that circuit (before, the household's boiler fired into a standing circuit in 205 steps of 2021 at
900 s). The published `WaterOutputMassFlowSh` is the flow it reads in every step, firing or not; a part-load ratio below
1, which the controller sends only with a buffer wired, keeps that flow and scales the heat and the fuel. Unwired, the
boiler pumps its own flow exactly as before, and every boiler with a buffer, RenoVisor's included, leaves the input
unwired. No default connection wires it: a boiler with a buffer also sits beside an HDS, and a default connection from
the HDS class would wire it there too.

### 5.2 Heat pump (D2: hplib's flow is authoritative)

hplib returns `P_th`, `P_el`, `COP`, `T_out` and `m_dot` for a return temperature (parallel mode,
`more_advanced_heat_pump_hplib.py:1504-1530`). hplib's `m_dot` and `T_out` are authoritative and published as
the circuit's mass flow and supply; the heat pump books `P_th = m c (T_out − T_in)` with `T_in` the node's
unrounded `T̄`, and `P_el = P_th / COP`. This resolves hisim-component-physics-4g9.21 this way round: the booked heat is what the
flow carries, and it may differ from hplib's calibrated `P_th` (and so from the calibrated SCOP,
`ScopCalibration`, `:236`) by up to ~0.5 %, the excess hisim-component-physics-4g9.21 measured. The fixed-flow mode (`:1531-1580`,
`m_dot_ref`, `T_out = T_in + P_th/(m c)`) is consistent under the same rule.

The cache keeps today's 0.1 K rounding of its inputs (`:1997-1999`); the rounding is the likely cause of the
0.5 %. Risk: as a function of the return temperature the rounded result is a staircase, so an iteration can hop
between two bins at the 1e-4 tolerance. The iteration histogram test (§6) watches for it; interpolation between
grid points is the remedy if it shows. It showed, and the remedy is applied in stage C (owner, 2026-10-09): the
cache stays keyed on the 0.1 K grid, and the results of the two neighbouring grid points are interpolated
linearly in the return temperature, which is not rounded any more (`T_out`, `m_dot`, `P_th`, `P_el` and `COP`
alike); the source and ambient temperatures stay rounded, since they are constant while a step iterates. Cooling uses the same circuit with `T_sup < T_ret`; its electricity and
the brine pump must reach the meter (hisim-energy-sankeys-9uoo.15) before #864's cooling refusal is removed (hisim-energy-sankeys-9uoo.17).

The heat pump's hot-water outlet is limited to
`MoreAdvancedHeatPumpHPLibConfig.maximal_dhw_supply_temperature_in_celsius`, 75 °C (owner, 2026-10-09): hplib has
no outlet limit; 75 °C is the highest flow temperature air/water heat pumps on the market reach (propane units state
70-75 °C), and it lies above the hot-water controller's switch-off point, 60 °C plus the energy manager's 10 K
surplus raise. A throttled step keeps hplib's flow and COP; its electricity is the throttled heat over that COP.
Below that maximum the hot-water outlet is capped at the hot-water controller's set temperature, `t_max` (60 °C)
plus the energy manager's raise while it is active (owner, 2026-10-09; §5): `T_out = max(min(T_set, T_max, hplib's
T_out), T̄)` (hplib's hot-water outlet lies above its inlet `T̄`), the flow stays hplib's, the heat is `m c (T_out − T̄)`
and the electricity that heat over the COP.

### 5.3 Solar thermal

The collector heat depends on the inlet temperature (`solar_thermal_system.py:767-777`); on main the outlet is
`T_in + 2 ΔT_n` at a flow sized for `ΔT_n` (`:784-796`), so the water carried twice the heat the collector booked.
Corrected (owner, 2026-10-09): the outlet stays `T_in + 2 ΔT_n`, because `ΔT_n` is the inlet-to-mean difference the
efficiency curve is evaluated at, and the flow is sized for `2 ΔT_n`: the collector is pump owner at
`m = Q_coll(T̄)/(c · 2 ΔT_n)`, reads the node's `T̄` and publishes `T_sup = T̄ + 2 ΔT_n`, so its water carries exactly
`Q_coll(T̄)`. While the pump stands or the collector has no heat, the circuit moves no water and its supply is its
return. The pump decides on `T0` (owner, 2026-10-11; hisim-hydronics-fxix.21): the collector publishes, whether or not the pump
runs, the flow its heat at the tank's start-of-step temperature needs, `Q_coll(T0)/(c · 2 ΔT_n)`
(`RequiredWaterMassFlowAtStartOfStepInKgPerSecond`, from the tank's `WaterTemperatureAtStartOfStepInCelsius` wired to
its `TemperatureCollectorInletAtStartOfStepInCelsius`), and the controller switches the pump on and off on that flow.
No pass of a step moves it, so the pump's own heat cannot switch it off in the step it switches on (from the second
pass on: the first pass reads the previous step's values, from which the simulator starts the step). The collector
still runs at `T̄`, and its circuit carries `Q_coll(T̄)/(c · 2 ΔT_n)` while the pump runs (`WaterMassFlowOutput`).
The step-mean flow it also published whether or not the pump ran (`RequiredWaterMassFlowOutput`) had no reader once
the controller decided on `T0` and was removed on 2026-10-14. From 2026-10-09 to 2026-10-11 the pump decided on the
step-mean flow, an exception to D4 (owner, 2026-10-09), because deciding on `T0`
had made the collector's yield and the tank's hot-water fuel depend on the step length; with the step-mean decision
about 50 steps a year at 900 s had no consistent on/off state (hisim-hydronics-fxix.21). The controller's former switch-on comparison, the
collector's outlet at `T̄` against `T̄` plus `set_temperature_difference_for_on`, is removed with that field and the
collector's `CollectorTemperatureAtStepMeanInCelsius` output (owner, 2026-10-10): the difference was `2 ΔT_n`
whenever the collector had heat and 0 otherwise, so the comparison only repeated the minimum flow below 20 K and
stopped the pump for good from 20 K on; results are unchanged with the default 10 K. The controller's full-tank stop (the tank above its
maximum storage temperature, `SolarThermalSystemController.MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS`: 80 °C since
2026-10-11, the backups' 60 °C warm-water aim before) stays on `T0`, which the controller reads from
the tank's `WaterTemperatureAtStartOfStepInCelsius`: on `T̄` it has no fixed point when the pump's own heat lifts the
step mean across the maximum, and
such a step ended at `force_convergence` (owner decision, 2026-10-09: the stop stays on `T0` because on `T̄` it has
no fixed point; the gas-and-solar twin's year has 21507 forced steps at 60 s with the stop on `T̄`, 13 with it on
`T0`, and 1110 against 11 at 900 s). The controller's minimum pump flow is halved to
0.005 kg/s, the same collector heat as before (owner, 2026-10-09). Since 2026-10-11 the pump switches with a
hysteresis, as a differential solar controller does (on at about 7 K, off at about 3 K): a pump that stood in the
previous step switches on at 0.005 kg/s, a pump that ran switches off below 0.0025 kg/s, and whether it ran is the
controller's saved state (owner, 2026-10-11; hisim-hydronics-fxix.19). The full-tank stop has a restart hysteresis too (owner,
2026-10-11): once the tank starts a step above the maximum the stop holds until it starts a step at least 3 K below it
(`SolarThermalSystemController.FULL_STORAGE_RESTART_BELOW_MAXIMUM_IN_KELVIN`), as solar controllers restart a few
kelvin below their maximum storage temperature; the stop is saved state as well. Without it a tank that started a
step just above the stop's temperature cooled below it by the next step's standby loss and restarted the pump, so
the pump switched every second step.

The maximum storage temperature is the solar controller's own, 80 °C (owner, 2026-10-11; hisim-hydronics-fxix.22), above the 60 °C
warm-water aim the backups charge to. Real solar controllers let the sun heat the tank past the backup's set point up to
a maximum installers set between about 60 and 80 °C, with a thermostatic mixing valve at the tap, which the tank's tap
valve already is (`hydronics.mixing_valve_draw`: above the 40 °C tap temperature the tap draws less tank water for the
same heat, so the hot-water demand does not rise with the tank). With the maximum at 60 °C, the backups' aim, the
restart band let the tank wait between 57 and 60 °C on sunny days while the backup supplied the rest (measured on the
part-load stack with the collector's part load of #917 and the start-of-step decision in place: gas + solar, year 2021
at 900 s, collector heat 392.1 kWh without the band, 314.4 kWh with it). With 80 °C, measured 2026-10-13 on #915 with
the hysteresis of #941 but without the collector's part load (year 2021, predefined occupancy, 900 s, #941 → 80 °C):
collector heat 352.0 → 973.1 kWh (`household_gas_solar_thermal`) and 591.3 → 1102.8 kWh (heat pump + solar), the
backup's hot-water heat 2767.8 → 2170.5 kWh and 2477.6 → 1992.6 kWh, the tank's standby loss 267.4 → 291.2 kWh and 235.9
→ 262.8 kWh; at 60 s the collector heat is 971.1 and 1099.8 kWh. Measured again on 2026-10-14 with the collector's part
load (#917) below the flow-hysteresis #941, the same way: collector heat 341.3 → 968.1 kWh and 584.7 → 1098.7 kWh, the
backup's hot-water heat 2778.3 → 2175.1 kWh and 2483.6 → 1996.6 kWh, the standby loss 267.2 → 290.8 kWh and 235.1 →
262.4 kWh; the 60 s years do not change. With the part load a charging step ends at 80.025 °C, so on the flow-hysteresis
#941 the tank stayed at or below 80.05 °C at 900 s and 3600 s, where the whole-step pump had carried it to 81.4 and
86.5 °C (gas + solar), and a 20 m² collector, the top of the solar assembly's range, ran the year at 3600 s (at most
80.46 °C) instead of stopping at the tank's 90 °C check (94.3 °C). On the differential controller of #941 (measured
2026-10-14, the same way, #941 → 80 °C, 60 s / 900 s): collector heat 400.6 → 1062.1 / 393.7 → 1053.6 kWh (gas +
solar) and 607.2 → 1237.9 / 571.7 → 1229.7 kWh (heat pump + solar), the backup's hot-water heat 2719.9 → 2083.9 /
2726.1 → 2091.7 kWh and 2652.6 → 2055.0 / 2689.4 → 2064.4 kWh, the standby loss 268.0 → 293.6 / 267.4 → 292.9 kWh and
235.8 → 264.7 / 236.5 → 265.9 kWh. The tank stays at or below 80.05 °C at 900 s in both twins and at 3600 s in gas +
solar, reaches 80.56 °C at 3600 s in heat pump + solar, and a 20 m² collector runs the year at 900 s (at most 80.05 °C)
and at 3600 s (at most 83.63 °C), below the tank's 90 °C check. A tank above a backup's aim keeps that backup off,
since each decides on `T0` against its own aim (§5.5): 60
°C for the boiler, the district-heating substation and the electric heater, and for the heat pump 58 °C, or up to 68
°C while the energy manager raises its set temperature on PV surplus, which still lies below the solar maximum. The
larger standby loss of the hotter tank is accepted (owner: "more losses of solar heat really don't matter").

**Since 2026-10-14 the pump is speed-controlled and its controller is a differential controller** (owner, 2026-10-14:
"build it and fold it into 941"). The flow thresholds above were totals for the whole collector field, so the
hysteresis band was about 12 K of tank temperature at 4 m² and 2 K at 24 m², and it depended on `ΔT_n`
(review941b, R6/R13). They, and the collector's `RequiredWaterMassFlowAtStartOfStepInKgPerSecond`, are removed.

- **The pump** (`SpeedControlledSolarPump`, three fields of `SolarThermalSystemConfig`) runs `m = Q/(c · lift)` for
  its target lift (20 K, the lift of before), clamped to a minimum and a maximum specific flow, 5 and 40 kg/(m² h);
  at a bound the lift follows from the heat. A constant-flow pump has both bounds equal. Every bound is per m², so
  fields of any size run alike per m².
- **The curve's mean temperature** is the inlet plus half the lift (`FlatPlateCollectorCurve`), which replaces the
  fixed `ΔT_n` (`delta_temperature_n_k` is removed). At the target lift it is the 10 K of before, so a pump within its
  bounds gives the heat, flow and supply of before to the last bit. At the minimum flow the lift and the heat solve
  `c m L = Q(T_in + L/2)`, a quadratic in `L`. With the fixed `ΔT_n` a collector whose stagnation temperature lies
  less than 10 K above the tank gives no heat at all, so a pump switched on at 7 K read its outlet at the tank
  temperature in the next step and switched off again: about 26 switch-ons a day at 60 s against 2 at 900 s on a
  45 °C tank (probe on the 2021 Aachen weather).
- **The sensors.** The collector publishes `CollectorSensorTemperatureAtStartOfStepInCelsius`, a start-of-step
  quantity: the temperature the collector starts the step at. The collector has a heat capacity per m²
  (`heat_capacity_per_area_in_joule_per_m2_kelvin`, 7 kJ/(m² K)), and its temperature at the end of a step is its
  saved state (`SolarCollectorThermalNode`). While its pump stands it approaches its stagnation temperature, from
  `eta_0 G = a_1 (T − T_a) + a_2 (T − T_a)²`; while the pump runs, its steady outlet.
- **The switching.** A pump that stood switches on when the sensor reads more than 7 K above `T0`, a pump that ran
  keeps running while it reads more than 3 K above `T0` (owner, 2026-10-14). The full-tank stop with its restart
  band, the start-of-step decision and the forced-pass rule (`pump_ran_as_reported`) are unchanged. In an unforced
  pass the controller saves the pump as running only with a requested part-load ratio above 0.
- **The minimum flow sets the switching.** It is 10 kg/(m² h), because the same pump also runs 40 and pumps rarely go
  below 30 % of full speed (owner, 2026-12-27; 5 before). At 5 kg/(m² h) a collector that stagnated 7 K above the tank
  lifts the water by 3.3 to 4.3 K once the pump runs (tanks of 20 to 60 °C, air of −5 to 25 °C), above the 3 K
  switch-off difference. At 10 kg/(m² h) the lift there is about 2 K. Over a year at 900 s, 10 instead of 5 gives
  3.2 % (gas house) and 4.9 % (heat pump house) more collector heat and 6 to 8 % more pump starts. Before the collector had a heat capacity, the pump then
  switched on and off in alternate steps while the sun stood near the switch-on point, about 7 switch-ons a day at
  60 s against 1 at 900 s on a 45 °C tank; the capacity keeps the outlet warm for minutes after the pump starts, and
  both step lengths give about 0.9.

### 5.4 District heating substation

The substation is a power-limited heat exchanger: `T_sup = T_ret + min(T_set − T_ret, P_connected/(m c))` on
whichever circuit runs, replacing `P = m c ΔT_needed` (`generic_district_heating.py:653-685`) and the
`P_connected ΔT/100` regulation of its DHW side (`:687-707`). It books the derived heat, so its bill is what the
node received (hisim-energy-sankeys-9uoo.12). On the DHW circuit the pump runs at `m = P_connected / (c · 100 K)`, the flow the
former regulation implied, and `T_set` is the controller's `T0` plus the lift it asks for (owner, 2026-10-09). Its
early return under `force_convergence` (`:452-453`) keeps the balance
consistent, since the node integrates what the frozen supply carries; only its reaction is stale.

### 5.5 Controllers (D4: as on main)

Controllers stay as on main: on/off, mode (SH/DHW/off), set temperatures and the boiler's signal and lift are
decided from the node's start-of-step temperature `T0`, never from `T̄` or `T_end`, so they are constants of the
iteration and freezing them under `force_convergence` changes nothing. There is no temperature forecast for
on/off controllers and no `DhwChargeYield`; #864's `StorageForecast` and `DhwChargeYield` are dropped. DHW
priority stays in `DiverterValve` (`hisim/subcomponents/valves.py`), one circuit per step (D6). Whether
heat-pump buffers run dry and underheat at coarse steps once the vessels conserve energy (hisim-6ehm) is a
validation item (§9.4); if it returns, it is solved then. The heat pump's hot-water controller ends a charge when
`T0 ≥ t_max + raise − charge_end_below_target_in_kelvin`, with
`MoreAdvancedHeatPumpHPLibControllerDHWConfig.charge_end_below_target_in_kelvin` 2 K by default (owner,
2026-10-21, hisim-room-air-dhw-dip-a5by): 58 °C, or 68 °C under the energy manager's raise. Its supply is capped at
`t_max + raise` (§5.2), so the tank approaches that target without passing it, and with the former strict
`T0 > t_max + raise` a charge never ended (hot-water mode on 56.9 % of the time at 60 s). The owner's decision of
2026-10-09 ended it at `t_max + raise − 0.5 K`; at 0.5 K the last kelvins came slowly (a charge ran 75 minutes in the
median and up to 195 at 900 s) while the space-heating buffer emptied, which the 2 K of 2026-10-21 shortens. The
energy manager's switch-on with a surplus (`raise > 0` and the tank below `t_max`) stops at the same
`t_max − charge_end_below_target_in_kelvin` (owner decision, 2026-10-09, then at `t_max − 0.5 K`): at `t_max`, a
tank between `t_max − charge_end_below_target_in_kelvin` and `t_max` would be switched on with the raise and off
without it, and the raise follows the heat pump's draw, so it can come and go within a step
(hisim-component-physics-4g9.28); with the stop at the same point the charge's state cannot toggle with it (forced
steps of the heat-pump twin's year at 60 s, measured with the 0.5 K of 2026-10-09: 112312 with the switch-on at
`t_max`, 97983 with it at `t_max − 0.5 K`). The solar pump decided on the node's `T̄` from 2026-10-09 to
2026-10-11 and decides on `T0` since (§5.3). The hot-water supply cap at the controller's set temperature (§5) is not a decision on
`T̄`: the controller's set temperature is a constant, and the controller still switches on `T0`.

## 6. Convergence with pure ports

The simulator iterates every component in order until no output changes by more than 1e-4
(`SingleTimeStepValues.is_close_enough_to_previous` in `hisim/component.py`, the loop of
`Simulator.process_one_timestep` in `hisim/simulator.py`); after 10 tries it sets `force_convergence`, which
freezes controllers, and after 100 it aborts (the same loop). D7: the iteration is not changed; since the
D7 amendment (owner, 2026-10-09) every step starts from the values the previous step converged to, and only step 0
from zeros. Since 2026-10-12 (owner) a pass evaluates the components kind by kind (data sources, L2 controllers, L1
controllers, physics, meters; each class inherits its kind base class from `hisim/component.py`), in the order they
were added within one kind, except that an L2 controller reading another L2 controller (the heating curve reading the
energy manager's raise) follows it, and that every device an L1 controller commands goes before the other physics the
controller reads (`hisim/evaluation_order.py`); the outputs and result columns keep the order added.

**Why it converges.** For a node fed by one circuit whose supply follows the return 1:1 (a generator holding its
lift), the derivative of the node's `T̄` with respect to the inflow temperature is
`θ = 1 − (1 − e^(−a))/a`, with `a = Σ m dt / M` (the flow-through ratio of the step; with several circuits, times
the circuit's share of the flow). `θ` is in `(0, 1)`, so the fixed point contracts and does not oscillate; the
iterations needed to reach 1e-4 from an error of order 1 K are about `ln(1e-4)/ln θ`:

| `a` | 0.1 | 0.5 | 1 | 2 | 5 |
|---|---|---|---|---|---|
| `θ` | 0.05 | 0.21 | 0.37 | 0.57 | 0.80 |
| iterations | 3 | 6 | 9 | 16 | 41 |

Under D1 and D2 the boiler, the electric heater and the heat pump all hold their lift, so `θ` governs them; a
substation below its connected load holds its supply temperature (`θ ≈ 0`, 2 iterations). Slow cases are long
steps and small nodes (`a` large): every firing boiler step at 900 s (~11), a heat pump at 3600 s, the HDS pipe
water without a buffer (~24 at 900 s), a small DHW tank under a full boiler. Note, not a plan: the 1e-4 tolerance
is absolute and applies to watt outputs too; a derived power at `m c ≈ 700 W/K` needs its temperatures to
~1.5e-7 K, which adds `ln(1e-3)/ln θ` iterations. A per-output tolerance is considered only if the histogram
shows the watt outputs dominate.

**Acceleration removed (owner, 2026-10-11, #927).** The simulator no longer accelerates any output: it replaced a
component's output in the middle of the iteration, so the other components reacted to values no component had
computed. `hisim/fixed_point_acceleration.py`, the `is_accelerated` flag and the simulator's use of it are gone; the
hot-water tank publishes its step mean as it computes it. #927 changed no component, so the slow loops the
acceleration had shortened now run the plain iteration. A boiler charge at 900 s needs 12 to 13 passes and is forced
within about 1e-3 W of its end; the owner accepted that (hisim-component-physics-4g9.50, closed). The air-conditioned house's slow loop
is open (hisim-component-physics-4g9.49), and so is the energy manager's raise cycle in the heat-pump twins (hisim-component-physics-4g9.53). A rule that
forces a step when the iteration stops making progress, instead of after a fixed ten passes, is hisim-component-physics-4g9.55. What
changed the iteration since: every step starts from the previous step's converged values (the warm start, #914,
hisim-component-physics-4g9.23), and a pass evaluates the components kind by kind (#922, above). The boiler's part-load rule (#915)
and its measured forced steps are in `roadmap/hydronic_part_load_spec.md` §11. The two paragraphs below and their
table record the design that was removed and what it measured.

**Acceleration in the simulator (owner, 2026-10-10).** A component declares an output whose value is the image of
a fixed-point map, a node's `T̄`, with `add_output(..., is_accelerated=True)`; the hot-water tank declares its two
step-mean outputs. After the component has run, the simulator replaces the value it computed
(`hisim/fixed_point_acceleration.py`): up to six passes on a step the plain value, after them a secant (Aitken) step
on the output's own fixed-point residual while the secant's contraction estimate `θ̂` lies in [0, 0.9]
(`SecantAcceleration.MAXIMAL_CONTRACTION_FACTOR`, so the step `r / (1 − θ̂)` is at most ten times the residual), and the
under-relaxed value (weight 0.5) when the residual changes sign (an oscillation, which a contraction with `θ > 0`
should not produce, but a circuit whose heat falls steeply with `T̄` can, such as the heat pump's hot-water supply
capped at its controller's set temperature). A converged iteration can alternate between two neighbouring floats;
the energy manager, which switches its set-temperature raise on the sign of the surplus after the battery, keeps
its previous step's decision within 0.01 W of zero surplus (hisim-component-physics-4g9.31), so that alternation no longer becomes a
cycle of its own. Once the simulator forces convergence it stops accelerating: the controllers are then frozen,
and a secant from a history that spans their switching aims at a fixed point that no longer exists (with the
extrapolation kept under forced convergence the heat-pump twin's year at 3600 s aborted on a 100-pass cycle). The
acceleration changes only how fast the fixed point is reached, never which one; the iteration history belongs to
the simulator, which runs the iteration, so every component stays a function of its inputs and its saved state.
Until 2026-10-10 the tank kept this history itself, published `T0` on the first pass of a step and clamped the
extrapolation to the range of the temperatures it mixes. That clamp was lost when the acceleration moved into the
simulator, which knows no output's range, and the extrapolation was unbounded: two passes at 55.000 and 55.001 °C with
residuals of 0.0100 and 0.009999 K estimate `θ̂ = 0.999` and jumped to 65.00 °C. The bound on the contraction estimate
replaces the clamp generically (owner, 2026-10-10, review of #909): above `θ̂ = 0.9` the plain iterate is published.
Measured on the six twins below, full year 2021 at 60, 900 and 3600 s without the warm start: the bound leaves 16 of
the 18 runs bit-identical; the heat-pump twin moves by float noise at 900 s (4e-14) and at 3600 s takes 2992 forced
steps instead of 2980 (mean passes 8.79 → 8.81), its space-heating electricity 0.4 % lower.

Measured on the six twins with a hot-water tank, full year 2021, mean passes per step and forced steps (more than
ten passes), before (the tank's own memory) and after (the simulator's acceleration), both with the simulator's warm
start (hisim-component-physics-4g9.23):

| twin | 60 s before | 60 s after | 900 s before | 900 s after | 3600 s before | 3600 s after |
|---|---|---|---|---|---|---|
| gas | 4.06, 0 | 3.90, 0 | 4.10, 0 | 3.95, 0 | 4.20, 0 | 4.06, 0 |
| heat pump | 5.06, 30904 | 4.48, 30589 | 5.71, 3937 | 5.36, 3797 | 7.12, 1893 | 6.82, 1915 |
| electric heating | 5.04, 0 | 4.75, 0 | 6.16, 0 | 5.90, 0 | 7.61, 0 | 7.41, 0 |
| district heating | 4.00, 0 | 3.27, 0 | 4.00, 0 | 3.34, 0 | 4.00, 0 | 3.43, 0 |
| gas + solar | 4.10, 14 | 3.92, 14 | 4.20, 13 | 4.04, 10 | 4.34, 7 | 4.21, 7 |
| heat pump + solar | 4.63, 9977 | 4.04, 10309 | 4.99, 1906 | 4.49, 1826 | aborted at step 4426 | 5.06, 646 |

The hot-water KPIs (tap heat, generators' hot-water heat and fuel or electricity, unmet heat) of the gas, electric,
district-heating and gas-and-solar twins agree within 0.2 % (the collector heat of the gas-and-solar twin within
1.3 % at 900 s, its pump decisions being whole-step); the heat-pump twins' within 0.8 %, their forced steps being
the energy manager's cycles (hisim-component-physics-4g9.28, hisim-component-physics-4g9.31). Without the warm start (the state of this stage alone) the
heat-pump twins' forced steps at 900 s rise by 6 % (heat pump, 7909 → 8396) and 10 % (heat pump + solar,
1561 → 1725), fall by 11 % at 60 s (heat pump, 97983 → 86860), and the other twins are unchanged or better; the
heat-pump-and-solar year at 3600 s no longer aborts either way.

**Iteration histogram test.** The recorded twins run at 60, 900 and 3600 s and the iterations per step
(`Simulator.process_one_timestep` returns the count and the forced flag) are asserted: at 900 s at most
`MAXIMAL_FORCED_STEP_SHARE` (0.5 %) of the steps of a file without a heat pump reach `force_convergence` (more than
10 tries; the accepted boiler charges, hisim-component-physics-4g9.50), and the heat-pump files are recorded, not asserted
(hisim-component-physics-4g9.53). The boiler twins (gas, oil, pellets, wood chips, hydrogen, gas + solar thermal), the heat-pump twins (for
the energy manager's on/off loop; the rounding staircase is interpolated since stage C) and the district-heating twin (no buffer) are listed explicitly. The histogram and each
twin's mean are a CI artifact, so drifts are seen.

**Escalation to hisim-component-physics-4g9.22** if, after stage D (§9.5), a twin still has 900 s steps at `force_convergence`, or
the §7 bias exceeds 1 % of an annual KPI against 60 s; the buffer-less district-heating loop (D3) goes first.

## 7. Known limits of pure ports

Per iteration the node treats each inflow temperature as constant over the step. A generator that holds its
*lift* rather than its supply temperature (a heat pump, the boiler under D1, a saturated substation) would in
reality raise its supply as the return rises within the step; the node does not see that reaction. The iteration
converges to a self-consistent answer (the published `T̄` and the supply computed from it agree), but that
answer is biased against the within-step physics. Measured on a toy loop (300 kg tank at 35 °C, 6 kW draw, heat
pump at 0.16 kg/s with `P_th = 9000 (1 − 0.015x − 0.0004x²)`, `x` the return temperature):

| step | mean temperature bias | heat bias | iterations |
|---|---|---|---|
| 900 s (the RenoVisor resolution, `hisim/renovisor/simulation.py:74`) | +0.06 K | < 0.1 % | 8 |
| 3600 s | +0.62 K | — | 17 |

The earlier draft measured a power-limited boiler at 4 / 11 / 41 iterations at 60 / 900 / 3600 s, and district
heating feeding the HDS without a buffer at 24 iterations and 0.5 K off at 900 s: past the simulator's freeze
after 10 tries, inside its abort at 100. With D1 the boiler figure applies to every firing boiler step; hence
the escalation of §6 (and the acceleration of §6, removed on 2026-10-11). Circuit laws (hisim-component-physics-4g9.22) remove bias
and iterations at a richer port.

## 8. Composability test cases

Each is a unit test asserting every node's per-step balance (relative 1e-6) and equal circuit energies at both ends:

1. **Two tanks in series.** A generator charges tank A, A's outlet feeds tank B, B's return goes back to A. Each
   tank is a node; the A→B circuit's supply is A's `T̄`, its return B's `T̄`.
2. **Buffer charging a DHW tank through a coil.** The coil is a circuit from the buffer (supply `T̄_buf`) whose
   return is `T̄_dhw + (T̄_buf − T̄_dhw) e^(−UA_coil/(m c))` (an ε-NTU exchanger, algebraic in the step means).
3. **Mixing valves.** The tap valve of §4.3, and the space-heating mixing valve. *Decided otherwise (owner,
   2026-12-10 and 2026-12-13, bead hisim-floor-heating-50c-supply-a325):* the space-heating valve is not a component
   of its own but internal to `HeatDistribution`. It caps the emitters' supply at their design supply plus
   `HeatDistribution.SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN` (5 K), not at a set flow temperature, and draws from the
   hot end only `m_drawn = m_emitter (T_eff − T_ret)/(T_in − T_ret)`, which it publishes on the distribution loop,
   so both ends book the same heat in the same step. It mixes only where the circuit has its own pump (`PARALLEL`,
   `NO_STORAGE_MASS_FLOW_FIX`), since recirculating the return needs a pump on the emitter side; a circuit its
   generator pumps (`SERIES`, `NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR`) passes the flow on unmixed, and a converged
   step in which it carries an inlet above the cap is refused. The emitters spec, §4.9, holds the details.
4. **Generator → HDS without a buffer.** District heating directly on the HDS pipe-water node: per step, the heat
   district heating books equals the pipe water's `ΔU` plus the heat delivered to the building.
5. **Cooling into a buffer.** A heat pump with `T_sup < T_ret` lowers the buffer; the storage side books `Q < 0`
   and closes; the heat pump's cooling electricity is asserted to reach the meter once hisim-energy-sankeys-9uoo.15 is done.

## 9. Migration

### 9.1 Components

| Component | Change |
|---|---|
| `hydronics.py` (new) | `MixedNode.step`, water `c` (`Water`), circuit heat, supply caps, tap valve, bracketed solve; the simulator's acceleration of §6 was removed on 2026-10-11 |
| `SimpleHotWaterStorage`, `SimpleDHWStorage` | fully mixed path: node step, publish `T̄`, `T_end`, `T0`; drop mass mixing (`:372-397`), start-temperature booking, explicit loss. Stratification path unchanged (D5) |
| `HeatDistribution` | same-step return; pipe-water node without a buffer; drop the lag (`:471-491`) |
| `GenericBoiler` + controller | keep `control_signal`, `modulate_power` and fixed lift; supply from `T̄`; controller reads `T0` |
| `MoreAdvancedHeatPumpHPLib` | `m_dot`/`T_out` authoritative, `P_th` derived, `P_el = P_th/COP`; 0.1 K grid kept, interpolated in the return (stage C); cooling metered |
| `ElectricHeating` | keep power regulation and fixed lift; supply from `T̄` |
| `DistrictHeating`, `SolarThermalSystem` | supply from return within their limits; book derived heat |

### 9.2 Default connections, setups, twins, RenoVisor

Most rewiring is in `get_default_connections_from_*` (storages `simple_water_storage.py:800-878`,
`:1529-1683`; boiler `generic_boiler.py:519-586`; district heating `generic_district_heating.py:346-424`). The 14
setups in `system_setups/` that use a water storage and the energy-system files that reference one (26 of the
files in `energy_systems/`, including the `*.grouped.energy_system.yaml` twins) are re-recorded in the stage that
changes their wiring. The grouped twins are the RenoVisor base files (`hisim/renovisor/translate.py:486-511`), so
the translator follows them; the translation map (`roadmap/renovisor/translation_map.html`) is regenerated with
`python -m hisim.renovisor map` in the same stage.

### 9.3 What happens to #864

| #864 part | Fate |
|---|---|
| `AcceptedHeat.booked`, `ThermalPowerAcceptedByStorage*` inputs and their default connections | dropped |
| HDS `ThermalPowerRequestedFromStorage`, `ThermalPowerGrantedByStorage`, `SupplyTemperatureFloor` | dropped |
| boiler `ThermalPowerSetpoint` feed-forward, `MINIMUM_TEMPERATURE_LIFT_IN_KELVIN`, `fuel_power_for_thermal_power` | dropped (D1: power control kept, fuel from the forward law) |
| `combustion_efficiency_at_burner_power`, the power-band guard | kept |
| `hot_water_draw` (now `hydronics.mixing_valve_draw` and `solve_tank_step`), `ThermalEnergyUnmetDHWInWattHour`, `check_water_mass` (now `refuse_a_tank_without_water`) | kept, on `(m, T)` (§4.3) |
| `StorageForecast`, `DhwChargeYield` and the controllers' forecast inputs | dropped (D4) |
| cooling-into-storage refusal | kept until hisim-energy-sankeys-9uoo.15 / 9uoo.17 land |
| `tests/test_water_storage_energy_balance.py` | winter-week, tap and boiler-law scenarios kept, assertions rewritten to node closure; forecast and yield tests dropped |
| #864's re-blessed golden references | discarded |

### 9.4 Golden references and validation

#864's goldens are discarded. Under D8 every stage re-blesses the goldens it changes (`golden_references/`,
`scripts/golden_kpis.py`) in its own PR, with a short before/after table of the changed KPIs.

- **Per step, per component:** every fully mixed node's balance closes (relative 1e-6) and both ends of every
  circuit derive the same heat, on every step of every recorded twin at 900 s. Storages on the stratification
  path are excluded and flagged by the balance check (§4.5).
- **Resolution independence:** annual heat delivered, fuel and electricity at 60 / 900 / 3600 s within 1 % of
  each other (extends `tests/test_time_resolution.py`).
- **Fuel plausibility:** pellet/gas fuel ratio for the same house close to the efficiency ratio (~1.1, not the
  ~2.5 measured earlier). The stated-versus-simulated seasonal efficiency of renovisorissues #76 is reported in the
  same run; its part-load efficiency curve (hisim-energy-sankeys-9uoo.13) is out of scope here.
- **Heat-pump comfort (hisim-6ehm):** underheating hours and minimum buffer temperature of the heat-pump twins at
  900 s against 60 s; a regression reopens the control question then, not before.
- **Comparison runs** main / #864 / new on gas, pellets, heat pump, gas + solar thermal and district heating
  building-sizer twins (full year, 900 s): heat delivered, fuel/electricity, unmet DHW, comfort hours, iteration
  histogram, attached to the last stage's PR.

### 9.5 Staging

Staged PRs straight into main (D8). Every stage that changes RenoVisor results (B, C, D, F) is announced on
renovisorissues before it merges, naming the KPIs that move and by how much. Each stage's scope and "done when":

- **A. Node and port library.** Scope: `hydronics.py` (`MixedNode.step`, water `c`, `HydronicPort` arithmetic,
  acceleration, removed again on 2026-10-11, §6) with unit tests, used by nothing. Done when: closure and no-overshoot property tests pass and no
  golden changes.
- **B. Heat-pump consistency.** Scope: `P_th = m c (T_out − T_in)`, `P_el = P_th/COP` in both modes, rounding
  kept. Done when: the flow heat equals the booked `P_th` on every step of the heat-pump twins, hisim-component-physics-4g9.21 is
  closed, goldens re-blessed.
- **C. DHW chain.** Scope: `SimpleDHWStorage` as node, tap valve and unmet DHW, the DHW circuits of boiler, heat
  pump, district heating, electric heater and solar thermal, controllers on `T0`. Done when: the DHW tank closes
  per step in every twin, 60 / 900 / 3600 s agree within 1 %, twins and goldens re-recorded.
  *Amended (owner, 2026-10-09):* the 1 % applies to the generators' hot-water heat and to their fuel or
  electricity, at 900 s and at 3600 s against 60 s. The electric heater's 1.08 % at 3600 s (full year 2021) is
  accepted. For the houses with solar thermal the residual comes from the solar pump's whole-step decisions
  (collector yield -7 % / -24 % with a gas boiler and -15 % / -15 % with a heat pump at 900 / 3600 s, the backup's
  gas +1.3 % / +4.3 % and electricity +9.2 % / +43 %, measured before the heat pump's hot-water cap); it moves to
  hisim-hydronics-fxix.11, due before RenoVisor's solar results are relied on (RenoVisor runs at 900 s). The heat pump's
  hot-water electricity residual (+1.73 % at 900 s, +18.1 % at 3600 s against 60 s, while its hot-water heat agrees
  within 0.4 %) comes from whole-step charge decisions (D4) into hplib's near-COP-1 range above about 63 °C and from
  the energy manager's raise switching inside a step; it moves to hisim-hydronics-fxix.12 (owner, 2026-10-09). The
  heat-pump-and-solar twin's year at 3600 s aborts on a 2-cycle the pinned 0.5 under-relaxation cannot damp
  (hisim-hydronics-fxix.13; the owner kept 0.5, 2026-10-09).
  *Amended (owner, Noah, 2026-10-16):* at 3600 s the generators' hot-water heat, net of the change of the heat the
  tank holds over the window, may differ from the 60 s run by up to 1.5 %; at 900 s it stays within 1 %
  (`tests/test_dhw_chain_time_resolution.py`, the first four weeks of 2021). The excess at 3600 s is the standby
  loss of a hotter tank under start-of-step control: a controller decides on the tank's start temperature, which
  does not move while the step iterates, so an hour-long charge keeps the tank near its supply cap, the
  controller's set temperature, longer than a quarter-hour one. The rest of the amendment of 2026-10-09 stands.
- **D. SH chain.** *Replaced by §12 (owner, 2026-10-15): start-of-step coupling instead of the step-mean node. The
  done-when below is the first one; §12 says how the stage stands against it.* Scope as first written:
  `SimpleHotWaterStorage` as node, HDS same-step return and pipe-water node without a buffer, the SH circuits, the
  iteration histogram test. Done when: buffer and HDS close per step, district heating's bill equals pipe-water `ΔU`
  plus delivered heat (hisim-energy-sankeys-9uoo.12 closed), no step at `force_convergence` at 900 s in the boiler, heat-pump and
  district-heating twins, goldens re-blessed.
  *Amended (owner, Noah, 2026-10-16):* stage D closes with the buffer chain. The half without a buffer -- the
  pipe-water node, D25 (who pumps a circuit without a buffer) and district heating's bill (hisim-energy-sankeys-9uoo.12) -- is split
  out to bead hisim-pnw7, with the parts of the done-when that concern it.
- **E. Energy balance.** Scope: `HydronicPort` on every circuit in #870/#871's check. Done when: the balance
  report closes for every twin, stratification-path storages flagged, no result changes.
- **F. Cooling.** Scope: cooling into a buffer, heat-pump cooling and brine-pump electricity to the meter, the
  refusal removed. Done when: hisim-energy-sankeys-9uoo.15 and hisim-energy-sankeys-9uoo.17 closed, test case 5 of §8 passes.
- **G. Close-out.** Scope: comparison runs, close #864. Done when: the comparison table is on the PR and #864 is
  closed.

C and D touch the same dual-circuit generators: between them a generator's DHW circuit is on pure ports and its
SH circuit is not. If main must never hold that mixed state, C and D go in one PR.

## 10. Owner decisions (2026-10-01)

**D1 — Boiler control: keep the power `control_signal` and fixed lift.** `T_sup = T_ret + ΔT` with
`P_th` from `control_signal` and `modulate_power`, `m = P_th/(c ΔT)`; no flow thermostat. Consequence: every
firing boiler step is the power-limited pure-port case of §7 (≈11 iterations at 900 s, just past the 10-try
`force_convergence` limit), so the node acceleration (removed on 2026-10-11; the forced charges are accepted,
hisim-component-physics-4g9.50) and the iteration histogram test cover the boiler setups explicitly (§6, §9.5 D). #864's setpoint feed-forward and inverse fuel law are dropped.

*Exception (owner, 2026-10-22, hisim-boiler-circuit-flow-gap-g2mx).* A boiler without a buffer, on the distribution
system's flow (D25 as amended in §4.6), holds a power, not a lift: `T_sup = T_ret + P_th/(m c)` with the flow `m` it
reads, throttled at `T_max`; heat `m c (T_sup − T_ret)` with that flow; fuel the commanded power, or on a throttled step
the heat over the efficiency at the commanded power; no fire at `m = 0` (§5.1). Every other boiler keeps D1.

*Amendment (owner, 2026-10-09).* Every fixed-lift generator (boiler, electric heater's DHW side, heat pump's DHW
side) has a maximum supply temperature and throttles to it when `T_ret + ΔT` would exceed it (§5); on a throttled
step the heat is `m c (T_max − T_ret)` and the fuel or electricity follows from it through the generator's own
efficiency or COP law. Unthrottled steps stay as above. *Second amendment (owner, 2026-10-09):* the boiler's and the
electric heater's hot-water supply is also capped at their controller's set temperature (70 °C, 75 °C), with
`T_max` as the upper bound (§5), and a throttled boiler burns at the efficiency of its commanded power, so the
inverse fuel law is not used (§5.1). The heat pump's hot-water outlet is capped the same way at its controller's
`t_max` plus the energy manager's raise, below its 75 °C maximum (§5.2).

**D2 — Heat-pump authority: hplib's `m_dot` and `T_out`.** `P_th = m c (T_out − T_in)`, `P_el = P_th/COP`;
resolves hisim-component-physics-4g9.21, with the delivered heat differing from the calibrated SCOP value by up to ~0.5 %. The
cache keeps today's 0.1 K rounding (`more_advanced_heat_pump_hplib.py:1997-1999`). Consequence: a staircase in
the return temperature that can make an iteration hop between bins; the histogram test watches for it, and
interpolation is the remedy if it shows. *Amendment (owner, 2026-10-09):* the staircase showed (a heat pump's
hot-water outlet throttled at 75 °C left the storage's step mean without a fixed point), and the interpolation is
applied in stage C (§5.2).

**D3 — Generator → HDS without a buffer: the HDS pipe water is the node** (§4.6). Fixes hisim-energy-sankeys-9uoo.12 and keeps
the RenoVisor district-heating path as it is. Consequence: ≈24 iterations at 900 s (the acceleration once planned
for it was removed on 2026-10-11, §6); the first candidate for hisim-component-physics-4g9.22 if the histogram fails.

**D4 — Feed-forward and DHW priority: drop both.** No temperature forecast for on/off controllers, no
`DhwChargeYield`; controllers stay as on main, deciding on start-of-step values. Consequence: hisim-6ehm stays
open as a validation item; heat-pump comfort at 900 s is compared in the validation runs (§9.4) and, if the
underheating returns, it is solved then. *Amendment (owner, 2026-10-09, withdrawn 2026-10-11):* the solar controller decided on the
node's step mean `T̄` and the collector's answer there to switch the pump on (§5.3); since 2026-10-11 it decides on
`T0` like every other controller, on the collector's answer at `T0`. The in-step supply cap at the
controller's set temperature (§5) relates to D4 as a limit, not a forecast: the generator stops its supply at the
controller's target inside the step, while the controller still decides on `T0`; the heat pump's hot-water
controller ends a charge `charge_end_below_target_in_kelvin` (2 K by default) below its set temperature, since a
capped supply never passes it (§5.5).
*Amendment (owner, 2026-10-11):* the solar controller's full-tank stop is its own maximum storage temperature,
80 °C, not the backups' 60 °C warm-water aim (§5.3, hisim-hydronics-fxix.22); every controller still decides on `T0` against
its own temperature, and nothing ranks the collector against the backup.

**D5 — Stratification path: keep for now** (replaced by D7 of `stratified_water_storage_spec.md`: the path is
deleted). `heat_exchanger_is_present=False` and the `dt/3600` mixing stay as they
are; bead hisim-hydronics-fxix.1 tackles it later. Consequence: the node rule covers only the fully mixed path;
the stratification path is documented as not energy-consistent, outside the balance guarantee, and flagged by the
energy-balance check (#870) rather than hidden (§4.5).

**D6 — Dual circuits: one circuit per step,** SH or DHW as `DiverterValve` decides on `T0`. Consequence: a DHW
charge takes whole steps; within a step every flow is constant, as §4.1 assumes.

**D7 — Simulator: no change.** (As first decided; the amendments below change it: the simulator warm-starts every
step and, since 2026-10-11, accelerates nothing.) Node-side acceleration and the iteration histogram test only; the
convergence burden sits in the nodes. A per-output tolerance only if the histogram shows the watt outputs dominate (§6).
*Amendment (owner, 2026-10-10):* the iteration memory moves out of the nodes. The simulator accelerates the outputs
a component declares accelerated (§6) and starts every step from the previous step's converged values (the warm
start, hisim-component-physics-4g9.23); both are generic and know nothing about a component.
*Amendment (owner, 2026-10-09):* the warm start. Every step's iteration starts from the values the previous step
converged to, where it used to start from all zeros; only step 0 still starts from zeros. The iteration itself, its
tolerance and its `force_convergence` limit are unchanged. Measured on the stack after stage C, before the review
fixes of 2026-10-10, full year at 900 s: the heat-pump twin needs 5.71 passes per step instead of 7.26, and half the
forced steps (3937 instead of 7909); its energies move by up to 2 % (grid energy +1.8 %, space-heating heat +0.8 %)
and its underheating below the set temperature by -4 %. The gas twin needs 4.10 passes instead of 5.01, with no
forced steps either way and KPIs equal to float noise (3e-12); the electric-heating twin needs 6.16 instead of 6.95,
its KPIs equal to 1e-7. On main, before stage B, the verification also measured the order sensitivity of the
heat-pump twin's annual KPIs: it fell 3-7x. The heat pump's DHW zero guard stays as a step-0 guard until the
controller restore fix (hisim-component-physics-4g9.28). *Note (2026-10-28):* the guard is gone; the hot-water
controller now decides every unforced pass from the start of the step (hisim-component-physics-4g9.24).
*Amendment (owner, 2026-10-11):* the acceleration is removed again (§6); the simulator only iterates.

**D8 — Staging: staged PRs straight into main,** each re-blessing the goldens it changes (§9.5). Consequence:
goldens and RenoVisor results move in several steps, and each stage that changes results is announced on
renovisorissues.

## 11. Beads

hisim-component-physics-4g9.16 (vessels conserve energy; re-solved by §4), hisim-component-physics-4g9.21 (heat-pump flow vs `P_th`; resolved by D2,
§5.2), hisim-component-physics-4g9.22 (circuit laws; §6 escalation, D3 first candidate), hisim-energy-sankeys-9uoo.12 (district heating without a
buffer; §4.6, D3), hisim-energy-sankeys-9uoo.15 (cooling and brine-pump electricity metering; §5.2), hisim-energy-sankeys-9uoo.17 (cooling
through a buffer; §4.2), hisim-6ehm (buffer control at coarse steps; open as a validation item, D4, §9.4);
renovisorissues #76 (stated vs simulated boiler efficiency; §9.4); the D5 stratification bead hisim-hydronics-fxix.1; the epic hisim-hydronics-fxix with one bead per stage (A hisim-hydronics-fxix.2 … G hisim-hydronics-fxix.8).

## 12. Stage D as decided: start-of-step coupling (owner, 2026-10-15)

**Since 2026-10-17 this section holds for the space-heating buffer above 600 s only.** The owner decided on a
two-mode buffer (`roadmap/two_mode_buffer_spec.md`, decision 23 of `roadmap/hydronic_part_load_spec.md`): at and
below the part-load threshold (600 s) the buffer is an iterated mixed node again, publishing its step mean to its
circuits while its controllers read its start-of-step temperature; above it the start-of-step coupling below runs
unchanged. The convergence problem described next arises above 600 s, which is why the threshold sits there.
Measured on 2026-10-18 (full year 2021, local occupancy), the start-of-step buffer at 900 s against the iterated
buffer's 60 s goldens: gas delivered −0.16 %, fuel −8.15 %, 43.1 against 9.1 degree-hours; pellets −0.04 %, fuel
−1.02 %; heat pump delivered −0.45 %, booked −0.90 %, space-heating electricity −3.67 %, 27.9 against 8.8
degree-hours; heat pump with solar thermal +0.15 %, +0.18 %, −1.95 %, 27.7 against 16.6. The measurements in the
rest of this section were taken against the start-of-step buffer's own 60 s runs.

**Why not the step-mean node.** The design of §4.4 and §4.6 makes the buffer a node that publishes its step mean `T̄`
to both its generators and the heat distribution system. Probes on the stack top (design summary of 2026-10-14)
showed that this does not converge with plain iteration: the buffer sits between a generator that holds a lift and a
distribution system that holds a drop (it takes the building's demand whatever its supply), so the step mean
contracts per pass only by `θ = 1 − (1 − e^(−a))/a` (§6), and the twins have `a` of 2 to 3.4 at 900 s. The gas twin
needed 34 passes per step at 900 s (96 % of the steps at `force_convergence`) and aborted at 3600 s; the heat-pump
twin aborted at 900 s. The acceleration the design counted on was removed on 2026-10-11. The circuit laws of
hisim-component-physics-4g9.22 converged in a prototype (7 passes at 900 s) but the owner found them too complex to maintain.

**The decision.** Every node of the space-heating chain publishes the temperature it starts the step at, `T0`, a
value no pass of the step moves:

- the buffer (`SimpleHotWaterStorage` with its heat exchanger) publishes `T0` as the return to its generators, as
  the supply to the heat distribution system and as the value its generators' controllers decide on;
- a generator (boiler, heat pump, district-heating substation) supplies `T0 + lift` and books `m c lift`;
- the heat distribution system returns `T0 − drop`, never below the room temperature the building reports at the
  start of the step, and books `m c (T0 − T_ret)`;
- the node integrates the step's energy exactly: `T_end = T0 + (Σ m_i c (T_i − T0) dt − UA (T0 − T_amb) dt) / C`
  (`hydronics.StartOfStepNode`).

All ports stay `(m, T)`, energy is derived as `m c ΔT`, components stay black boxes. Both ends of every circuit book
from the same triple and the node closes on every step at any step length. Nothing in the chain reads a value that
changes within the step, so the chain adds no iteration. The price: a node does not see its own temperature change
inside the step, so a generator that holds its lift keeps bringing its heat however far the node has risen, and the
distribution system keeps drawing however far the node has fallen. Above 600 s both ends of the buffer therefore run
a fraction of the step (the part-load mode below, decided in a second and a third round on 2026-10-15).

The hot-water cylinder keeps stage C's step-mean node: its generators' supplies are capped at set temperatures, so it
converges.

**The design summary's decisions S2–S10, under start-of-step coupling.** S2 (scope of circuit laws) falls away. S3
(the boiler's space-heating limit) becomes the boiler's space-heating part load with the heating curve's supply
temperature as its target. S4 (the distribution system's room clamp on the building's start-of-step indoor
temperature) and S5 (zero flow with the valve shut) stand. S6 (comfort: give the rest of a hot-water part-load step to
space heating), S8 (0.5 % forced steps at 900 s for the boiler twins) and S10 (D25 without a buffer, to be built under
hisim-pnw7) stand as recommended; S6 is the comfort remainder of the part-load mode. S9 (heat within 1 % at 900 s and
3600 s against 60 s, fuel and electricity reported) is amended (owner, 2026-10-16; the decisions after the review,
below). S7 (the heat-pump twins add no forced steps) is not met with the heat pump's part load; the owner accepted
that for stage D (hisim-hydronics-fxix.26, filed with pull request 8). S9 as first written is not met everywhere either (the
second table below): the delivered heat is within 1 % at 900 s in all four twins, but not at 3600 s (gas −1.01 %, heat
pump −1.99 %, heat pump + solar thermal −1.15 %), and the booked heat misses 1 % in the pellet twin (−1.31 %,
−1.72 %), in the heat-pump twin (−1.08 %, −2.34 %) and with solar thermal at 3600 s (−1.09 %).

**As built and measured** (full year 2021, predefined occupancy; 60 s is the reference every coarse step is compared
with). Item n is pull request n of stage D, stacked on #1000 and on this spec: 1 #1007, 2 #1008, 3 #1009, 4 #1010,
5 #1011, 6 #1013, 7 #1014, 8 #1012. None of them is merged with this spec, so the classes and ports named below exist
on those branches only:

1. The distribution system's own pump stands while its valve is shut (S5).
2. The building publishes its start-of-step indoor temperature (S4).
3. `hydronics.StartOfStepNode`.
4. The occupants open the windows only more than 0.01 K above the cooling set temperature: a room the distribution
   system cools in the same step ends exactly at that temperature, and float noise flipped the windows until the step
   aborted (gas twin, June at 900 s and 3600 s, August at 60 s).
5. The buffer as a start-of-step node, the distribution system in the same step behind it. The buffer closes on every
   step; the space heat booked at 900 s against 60 s is −0.36 % (gas), −0.53 % (heat pump), −0.44 % (pellets); forced
   steps at 900 s are those of the stack top (gas 94, pellets 94, heat pump 1601 against 1620). The overbooking of the
   mixing law is gone (at 900 s, booked: gas 11909.1 → 11124.5 kWh, pellets 15146.0 → 11440.8 kWh, heat pump
   15700.5 → 12402.2 kWh, with the heat delivered to the building unchanged within 0.3 %). Alone it does not carry
   coarse steps: the gas twin's year at 3600 s aborts (below), and comfort falls (gas twin 92.9 degree-hours at 900 s
   against 9.5 at 60 s).
6. The ports of the part-load mode, with no result change: the buffer publishes its end temperature and, per circuit,
   its end temperature without that circuit (`WaterTemperatureAtEndOfStepWithout{HeatGenerator,
   SecondaryHeatGenerator, HeatDistribution}InCelsius`), and `part_load.StartOfStepPartLoadRule` gains the exact
   raising and lowering ratios.
7. The part-load mode for the boiler and district-heating chain (second decision below). The district-heating
   twin has no buffer, so it runs whole steps and its results are those of item 5.
8. The heat pump's space-heating part load (third decision below).

A first space-heating part load with the existing rule of `hisim/part_load.py` stopped the stack (owner's stop rule:
more forced steps than today): the pellet twin at 900 s forced 5714 steps instead of 94. The rule takes the buffer's
start temperature as its end temperature at ratio 0, but the distribution system draws from the buffer all step, so
the end temperature at ratio 0 lies far below the start and the rule alternates (the case of hisim-hydronics-fxix.17). It was
dropped for the part-load mode.

**Second decision (owner, 2026-10-15): the part-load mode above 600 s for the boiler and district-heating chain.**
At and below 600 s every circuit runs whole steps. Above it the buffer's circuits run a fraction of the step, set by
four pieces:

- *The store's end temperature without a circuit.* For a start-of-step node the end temperature is exactly linear in
  a circuit's ratio, so the buffer publishes, beside its end temperature, its end temperature without each circuit as
  port quantities. A rule that reads them lands in one pass once the other circuits' ratios stand; it needs no model
  of the store. The circuit ends of one buffer read each other's ratios of the pass before, so together they settle
  within a few passes (`tests/test_start_of_step_part_load.py` iterates both rules against a real node; this
  coupling is one of the candidate causes of hisim-hydronics-fxix.25). This amends decision 7 of
  `roadmap/hydronic_part_load_spec.md` (decision 21 there) and answers hisim-hydronics-fxix.17's option (c) for start-of-step
  stores.
- *The generator's exact fraction, with a steady charge.* The boiler's controller sets the fraction that ends the
  buffer at the heating curve's supply temperature (`StartOfStepPartLoadRule.raising_ratio`). A buffer that starts at
  or above that temperature but would end below it under the draw is charged as well, at full power, for the
  fraction that ends it at the target. Its controller asks for a lift of 0.1 K only so that the boiler fires; the
  boiler's pump raises that to the rise its full heat gives at the pump's largest flow (`BoilerPump`), the smallest
  lift the pump allows at full power.
- *The distribution's floor fraction.* The distribution controller sets the fraction that keeps the buffer's end
  temperature at or above the room's start-of-step temperature (`StartOfStepPartLoadRule.lowering_ratio`); it applies
  the rule in forced passes too, so a forced step cannot drain the buffer below the room.
- *The comfort remainder (S6).* In the heating season the rest of a hot-water part-load step charges the buffer, at
  most that rest, with the lift to the supply temperature.

The mode acts where a buffer sits. District heating feeds its distribution system without one (S10), as the boiler of
`gas_boiler_household` does; in such a chain every ratio is 1 and the distribution system still publishes the
previous step's heat and temperatures (see Open).

The threshold is `SimulationParameters.part_load_above_seconds`, 600 s by default. Whole steps into a start-of-step
buffer are measured at 60 s, not at 600 s. A run whose step length is at or below its threshold runs whole steps, so a
threshold raised above the default gives a coarse step item 5's behaviour, and the heat pump's before the third
decision: the gas twin's year at 3600 s aborts and the heat pump overshoots its buffer. Such a system is refused when
it is built (owner, 2026-10-16; the decisions after the review, below).

**Third decision (owner, 2026-10-15): the heat pump's space heating runs the mode too.** With whole steps the heat pump
overshot a start-of-step buffer, and the heat-pump assemblies failed: sample s007 reached 93.3 °C. (A 50 l buffer in the
volume sweep also drained to −0.27 °C, but because the distribution controller's test partner could not read the buffer,
so its floor never acted; pull request 8 binds it.) Its space-heating controller now sets the same exact fraction, with
the heating curve's supply temperature plus the energy manager's raise as the target; while it heats, a buffer at its
target that its draw would empty is charged too, and the distribution's floor applies as for the boilers. The heat
pump's hot-water part load stays parked with #916 (decision 18 of the part-load spec). Decision 22 of the part-load spec
records it.

Measured, full year 2021, predefined occupancy, against 60 s. The boilers with the mode (pull request 7), the heat
pumps with their part load (pull request 8). The 60 s references:

| Twin | Booked, kWh | Fuel or electricity, kWh | Delivered, kWh | Degree-hours |
|---|---|---|---|---|
| gas | 11164.2 | 15367.1 | 11012.8 | 9.5 |
| pellets | 11491.4 | 12769.4 | 11020.2 | 0.0 |
| heat pump | 12472.2 | 2704.3 | 11846.0 | 16.3 |
| heat pump + solar thermal | 12112.2 | 2574.7 | 11768.1 | 11.1 |

At 60 s the gas twin is bit-identical to pull request 5. The heat-pump twin moves by +0.04 % of booked heat in pull
request 7 (12467.8 kWh before), with 5174 instead of 5028 forced steps: it already forces about 5000 steps a year at
60 s through the energy manager's raise cycle (hisim-component-physics-4g9.28), and the distribution controller's new inputs change the
order the simulator evaluates the components in. Pull request 8 leaves 60 s unchanged.

Forced steps in brackets are the stack top's; degree-hours are below the set temperature less 1 K:

| Twin, step | Forced steps | Space heat booked | Delivered | Fuel or electricity | Degree-hours |
|---|---|---|---|---|---|
| gas 900 s | 98 (94) | +0.02 % | −0.13 % | −9.31 % | 36.8 |
| gas 3600 s | 504 (47) | −0.66 % | −1.01 % | −19.36 % | 192.8 |
| pellets 900 s | 94 (94) | −1.31 % | −0.09 % | −1.32 % | 0.4 |
| pellets 3600 s | 55 (47) | −1.72 % | −0.24 % | −1.73 % | 11.3 |
| heat pump 900 s | 1668 (1620) | −1.08 % | −0.70 % | −3.54 % | 23.0 |
| heat pump 3600 s | 805 (618) | −2.34 % | −1.99 % | −5.91 % | 109.3 |
| heat pump + solar thermal 900 s | 1326 (946) | −0.70 % | −0.66 % | −2.79 % | 15.5 |
| heat pump + solar thermal 3600 s | 543 (313) | −1.09 % | −1.15 % | −3.78 % | 93.7 |

With whole steps (pull request 7) the heat-pump twin delivered −0.70 % and −3.75 % and used −2.88 % and −9.85 %
electricity, with 1587 and 957 forced steps and 44.5 and 617.0 degree-hours. The gas twin's year at 3600 s runs
again; its buffer stays at or above 19.6 °C. Every assembly contract passes, the heat pump's included. Three
RenoVisor flats at 900 s (2019, Ireland; pellets, biomass, gas) book 5775.3, 7029.6 and 6725.3 kWh instead of the
stack top's 8785.4, 10677.4 and 8147.8 kWh, deliver the same heat within 0.03 %, keep their forced steps (22, 42, 42)
and reach 0.0 degree-hours instead of 16.9, 21.2 and 21.2.

**Decided with it (owner, 2026-10-15):**

- *The gas fuel at coarse steps.* The heat is asserted and the balance closes; the fuel is recorded against 60 s.
  Which heat is asserted against 60 s is narrowed by the amended S9 (owner, 2026-10-16, below): the delivered heat at
  900 s. Built on this stack is the per-step half: `tests/test_space_heating_buffer_twins.py` asserts that the buffer
  closes and that both ends of each circuit book the same heat; the assertion against 60 s comes with the close-out
  PR. The
  gas twin's fuel gap (−9.31 % at 900 s, −19.36 % at 3600 s, while its booked heat is +0.02 % and −0.66 % and its
  delivered heat −0.13 % and −1.01 %) comes from the boiler's efficiency law, which rises with burner power, so a
  fraction of the step at full power burns less fuel than modulating low all step. It is not a coupling error. The law
  is parked as the P1 bead hisim-component-physics-4g9.66 until the open pull requests are merged; stage D is not stacked on it.
- *The gas twin's extra forced steps* (98 against 94 at 900 s, 504 against 47 at 3600 s) are accepted for now
  (the P3 bead hisim-hydronics-fxix.25, filed with pull request 7). Since solved: 28 at 3600 s and 5 at 900 s, with the
  thermostat law of the valve and the circuit's fraction taken at the present valve opening; the table above keeps the
  figures of then.
- *The heat-pump twins' extra forced steps* (S7 not met): 1668 against 1620 and 805 against 618, with solar thermal
  1326 against 946 and 543 against 313. Accepted for stage D and recorded, not asserted; the P1 bead hisim-hydronics-fxix.26,
  filed with pull request 8, addresses them once the current pull requests are merged.
- *The heat pump's electricity at coarse steps*: −3.54 % at 900 s and −5.91 % at 3600 s against 60 s (with solar
  thermal −2.79 % and −3.78 %), while its delivered heat is within 1 % at 900 s. Accepted for stage D and recorded,
  not asserted, like the gas fuel; the P1 bead hisim-hydronics-fxix.27, filed with pull request 8, addresses it once the
  current pull requests are merged.
  RenoVisor runs at 900 s, so a RenoVisor heat pump's electricity is about 3.5 % low against 60 s.
  *Since 2026-10-19 (hisim-hydronics-fxix.27, owner decision of that day)* the heat pump's space-heating charge aims half the
  controller's upper offset (2.5 K) above the supply temperature: full year 2021 against the iterated buffer's 60 s,
  heat-pump twin SH electricity +0.49 % at 900 s and −2.54 % at 3600 s (before −4.27 % / −7.08 %), delivered −0.33 % /
  −1.81 %, 12.3 / 121.4 degree-hours (60 s 16.0); with solar thermal +3.09 % / +1.04 % (before −2.07 % / −3.75 %).

**Against the first done-when of §9.5 D** (and hisim-hydronics-fxix.5's):

- *The buffer and the distribution system close per step:* met behind a buffer
  (`tests/test_space_heating_buffer_twins.py`, every file with a buffer, a January day at 900 s); without a buffer
  split out to hisim-pnw7 (owner, 2026-10-16).
- *District heating's bill (hisim-energy-sankeys-9uoo.12):* split out to hisim-pnw7 (owner, 2026-10-16).
- *No step at `force_convergence` at 900 s:* not met. The owner accepted the gas twin's forced steps
  (hisim-hydronics-fxix.25, since closed with 5 forced steps left at 900 s)
  and the heat-pump twins' (hisim-hydronics-fxix.26); the district-heating twin forces none.
- *Heat-pump comfort at 900 s (hisim-6ehm):* 23.0 degree-hours against 16.3 at 60 s (gas 36.8 against 9.5); open.
- *Goldens re-blessed, the change announced on renovisorissues (D8):* still to do. Pull requests 1, 4, 5, 7 and 8 name
  the golden references they move, to be re-blessed with the golden-update workflow; none records an announcement yet.

**Decided after the review of #1006 (owner, Noah, 2026-10-16):**

- *Stage D closes with the buffer chain.* The chain without a buffer (district heating, `gas_boiler_household`) is
  split out of stage D into bead hisim-pnw7: the pipe-water node of §4.6 as a start-of-step node, S10's flow
  ownership (D25: the distribution system learns from the circuit who pumps, and its position enum
  `PositionHotWaterStorageInSystemSetup` goes) and district heating's bill (hisim-energy-sankeys-9uoo.12). *Since
  2026-10-22 (owner) the boiler's half of that ownership is decided ahead of hisim-pnw7: the distribution system pumps
  and the boiler heats its flow (§4.6, §5.1); hisim-pnw7 keeps the node, the enum and the bill.* The district-heating twin
  forces no steps and its results did not move in stage D, so this half does not block stage D's merge.
- *S9 amended: stage D asserts the delivered heat within 1 % of the 60 s run at 900 s*, RenoVisor's step length, for
  the four twins with a buffer: gas, pellets, heat pump, and heat pump + solar thermal (−0.13, −0.09, −0.70 and
  −0.66 % in the table above). Everything else is recorded, not asserted: the booked heat, the fuel or electricity,
  and every value at 3600 s. The 3600 s gaps (delivered heat −1.01 % gas, −1.99 % heat pump, −1.15 % heat pump +
  solar thermal) are the same underheating as the comfort at coarse steps and are tracked with it in hisim-6ehm. The
  test comes with the close-out PR of stage D, over a window like the hot-water chain's resolution test, not a full
  year.
- *A start-of-step buffer refuses whole steps above 600 s.* A system with a start-of-step buffer refuses, when it is
  built, a step length above 600 s together with a part-load threshold
  (`SimulationParameters.part_load_above_seconds`) at or above the step: that run would give whole steps into the
  buffer where the part-load mode is needed, which is the behaviour of item 5 (the gas twin's year at 3600 s aborts,
  the heat pump overshoots). The message names the threshold. A lowered threshold and a system without a buffer are
  unaffected. The close-out PR implements the refusal and measures whole steps into a start-of-step buffer at 600 s
  (gas and heat-pump twins), to back the 600 s default.

**Open:**

- *Comfort at coarse steps* (hisim-6ehm): degree-hours at 3600 s are 192.8 (gas), 109.3 (heat pump) and 93.7 (heat
  pump + solar thermal), against the stack top's 2.7, 4.2 and 3.6. The 3600 s gaps of the delivered heat against
  60 s (amended S9, above) are tracked there too.

**Amended (owner, 2026-10-17):** the buffer runs the start-of-step node of this section only above
`part_load_above_seconds` (600 s); at or below it, it is an iterated `MixedNode`. The two-mode buffer, its shared
port interface and its implementation plan are in `roadmap/two_mode_buffer_spec.md`.

**Amended (2026-12-25, `hisim-pnw7` & `hisim-boiler-circuit-flow-gap-g2mx`):** chains without a space-heating buffer
(`gas_boiler_household`, `household_district_heating_building_sizer`) integrate `HeatDistribution`'s pipe water
(`C = M_pipe * c`, ~0.89 MJ/K for 121.2 m²) analytically in `hisim/components/heat_distribution_system/pipe_water_node.py` (`PipeWaterNode`),
solving `C dT/dt = m c (T_in - T) - Q_del` via `MixedNode.relaxation_mean_factor(a)` and publishing `T_mean` as the
generator return (`WaterTemperatureOutput`), `T0` as the invariant controller sensor
(`WaterTemperatureAtStartOfStepInCelsius`), and `C (T_end - T0)` as `ThermalEnergyIncreaseInPipeWater`
(`EnergyRole.STORED_CHANGE`, `SPACE_HEATING_HEAT`). The one-step output lag is removed and `HeatDistribution` declares
its energy ports in every position. Firing is flow-gated (owner decision A4): `HeatDistributionController`'s PI room
thermostat valve sets the flow (`m = opening * m_design`), while `DistrictHeating` and a bufferless `GenericBoiler`
(`pumps_space_heating_loop: false`) heat that flow toward the heating curve's supply set point whenever `m > 0` and
book `m c (T_sup - T_mean)` with `0 W` at `m == 0`. Because the exponential integrator is unconditionally bounded and
exact at any `a = m c dt / C`, both bufferless twins close per step to `<= 1.7e-12 Wh` at 60 / 900 / 3600 s with
delivered heat at 900 s and 3600 s within `+0.03 %` of 60 s (`T_air_min >= 19.83 °C`), without needing a separate
>600 s part-load ratio layer on the bufferless pipe-water node.

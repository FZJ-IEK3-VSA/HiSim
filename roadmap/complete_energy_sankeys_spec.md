# Spec: one connected energy Sankey shows the whole house, from the grid, the fuels and the environment to every end use and loss

Status: implemented (D1 to D4 decided 2026-10-19; D1 revised for meters by Q-J 2026-10-20; D4 amended for readable
HTML drawings 2026-11-06; D4/D13 amended 2026-12-25 for the matplotlib overall Sankey renderer in
`roadmap/sankey_matplotlib_layout_spec.md`, retiring plotly `overall.html` while keeping `energy_sankey.json` and
per-carrier plotly HTMLs; Q-R, a car's diesel, decided 2026-12-26). Owner: Noah Pflugradt. Epic:
hisim-energy-sankeys-9uoo, acceptance bead hisim-mzft. Builds on: #870 and #871 (the energy-port contract, the balance
check, the per-carrier Sankeys), `roadmap/hydronic_coupling_spec.md`, #1019 (the Sankeys carry their numbers).

All code citations are against `origin/main` at 4ae6eb82.

## 1. Problem

A full-year run of `household_heatpump_building_sizer` at 900 s writes a Sankey with one declared node, the heat
pump (the example run shown on #1019). Ambient heat (11,651 kWh) and electricity enter it,
space heat and hot-water heat leave it, and every other node is grey and "undeclared": the buffer, the hot-water
tank, the distribution system, the building, the PV system, the battery, the occupants. The heat pump's
electricity (3,647 kWh) appears to come from `L2EMSElectricityController`, because the heat pump's electricity
ports name their peer through the output the energy manager reads (`EnergyPort(..., peer_output=ElectricalInputPowerSH)`
in `more_advanced_heat_pump_hplib.py`, resolved by `Wiring.peer_of` in
`hisim/postprocessing/energy_balance/ports.py`). The gas boiler's fuel likewise comes from "undeclared: GasMeter".
14 of 15 components are undeclared in both the heat-pump and the gas twin (`balance_report.json` of §7).

The diagrams are also split by carrier (`SankeyDiagram.per_carrier` in `sankey.py`): electricity, ambient heat,
space-heating heat and hot-water heat each get their own picture, and the heat pump joins them only in
`overall.html`, where every link is the same grey (hisim-energy-sankeys-9uoo.18).

What is wanted (hisim-mzft): for every recorded twin, one diagram from the sources (grid, sun, ambient heat, fuel,
district heat) through the devices, storages and the distribution system to the end uses and losses, with no
undeclared node and a residual of zero within the tolerance.

## 2. Decisions

**D1 — Controllers are not nodes of the energy Sankey; meters are** (owner, 2026-10-19; revised for meters by Q-J,
2026-10-20). "I don't see any way to make that make sense": a controller decides, it moves no energy. As first
decided, meters were not nodes either: electricity was to flow between the devices through a per-building "house
electricity bus", with grid import and export derived as the bus's per-step residual and the meter as a
cross-check. Q-J withdrew the bus and the residual: "HiSim explicitly does not use buses as a concept, since they
bring a whole host of problems", and a bus closes by construction, so electricity that a declared port gets wrong
or misses would disappear into grid import or export instead of showing as an imbalance. Q-J also made every meter
a node: "verifying if all the electricity is metered is a really good check". Consequence: a meter stands between
its boundary node (grid import and export, `natural gas supply`, …) and the devices whose flows it reads through
explicit connections (§4.4); grid import and export are what the electricity meter publishes, never derived; what a
meter publishes must equal what it reads in every step, and a gap is a red `unaccounted` flow at the meter.

**D2 — One connected all-carrier diagram, in which energy changes carrier along the chain** (owner, 2026-10-19).
In the style of the owner's data-center Sankey, not separate per-carrier diagrams joined by artificial couplings.
Consequence: appliance electricity becomes internal heat gains and flows into the building, where it appears once;
heat-pump electricity plus ambient heat becomes space-heating and hot-water heat, then flows through buffer and
tank and the distribution system into the building; losses branch off at every node (inverter, charging, standby,
distribution, combustion); storages show charge, discharge and the change of what they hold; the boundary flows are
grid import and export, ambient heat, sun, fuel, district heat and the building's transmission and ventilation
losses to outside. Per-carrier views may remain, as filters of the same graph.

**D3 — An imbalance a newly declared component shows is fixed, one by one; no temporary exemption for a
component whose balance does not close** (owner, 2026-10-19). "That is the main point after all." Consequence: each
device-group PR (§9) declares the ports, runs the balance on the recorded twins, and either closes or lists every
imbalance it found, each with its own bug bead and its own fix PR. Because the check fails every run with a
non-closing declared component and `golden-year.yml` runs every golden setup for a full year, a fix lands before
the PR that declares the component, or in it, never after. The exemption list (§5, Q-B) holds only components that
have no energy port to declare: controllers, data sources without energy, helpers, and a meter that declares nothing
it meters.

**D4 — The renderer is plotly, as today; an arrow-style renderer is a later step** (owner, 2026-10-19). Start
with the interactive HTML and look at how the complete diagram reads. The owner prefers arrows in the style of his
data-center picture (`matplotlib.sankey`-like, losses as side branches), but its automatic layout is involved.
Consequence: the graph model (§4) does not depend on the drawing; one graph, one renderer (plotly) now. The arrow
renderer is bead hisim-energy-sankeys-9uoo.19 (P3), with what it needs: orientation rules per node kind, losses as side branches,
sources ordered left and sinks right.

**D4 amendment — the HTML draws each view made readable; the JSON keeps every edge** (owner Noah Pflugradt,
2026-11-06, bead hisim-sankey-readability-8e20). A full-year preview of five twins showed labels of nodes a few pixels
high overlapping at both edges (plotly places a label beside its node and has no collision handling), the unconverted
sunlight filling about three quarters of every `overall` with PV, raw output names (`ModuleAndInverterLossInWatt`)
as labels, and 0 kWh nodes and views. Consequence: the HTML of a view is a drawing of it (§4.8): `overall` starts the
PV at its electricity and the split of the sunlight is drawn in the `solar` view only, flows below 1 Wh are left out
and a view with nothing left gets no HTML, nodes below 0.5 % of the view's largest flow merge into "other" nodes, one
per sink, and labels are one line, "name · 1,234 kWh", with display names. `energy_sankey.json` keeps every view and
every edge, unmerged: it is what tests and tools read, so it stays the whole graph, and a drawing step can change
without touching a number. Q-D stands for the graph: the PV starts at the sun in the JSON and in the `solar` view.

**D4 / D13 amendment — matplotlib renders `overall`; plotly `overall.html` is retired** (owner Noah Pflugradt,
2026-12-25, `roadmap/sankey_matplotlib_layout_spec.md`, bead hisim-sankey-mpl-report-integration-2d7a). The
arrow-style `matplotlib.sankey` renderer (`hisim/postprocessing/energy_balance/figure/`) now draws the connected
`overall` view as `overall.png`, `overall.pdf`, `overall.svg` and `overall.layout.json` under `PLOT_SANKEY` (including
schema-7 state statistics, plausibility ranges, warnings box, loop temperatures, unmet hot-water stubs and data panel),
and runs in both weekly and full-year golden checks. Plotly `overall.html` is retired (decision D13); `energy_sankey.json`
retains every view including `overall`, and the per-carrier plotly HTML views (`electricity.html`,
`space_heating_heat.html`, `domestic_hot_water_heat.html`, `cooling_subsystem.html`, etc.) remain alongside the
matplotlib figure. Because the PDF report was retired (`hisim-retire-pdf-report-be23`), `hisim-4hed` and
`hisim-energy-sankeys-9uoo.19` and `hisim-sankey-layout-48b8` are closed as superseded.

**Cooling-subsystem view (owner decision, 2026-12-17, bead hisim-i7yq).** The existing `cooling` key stays the
pure `COOLING`-carrier filter of §4.5. When a run has a `COOLING` link, `SankeyDiagram.views()` adds a separate
`cooling_subsystem` view (and `cooling_subsystem.html`) under its own key. It keeps every `COOLING` link, each cooling
device's outgoing ambient-heat rejection links (to `ambient heat sink` or a ground source, not its losses), and the
cooling electricity the device explicitly marks. Cooling electricity is never identified by a port label and never
falls back to all electricity of the device: an `EnergyPort` of electricity says it with `cooling_only=True` on a
cooling-only port (hplib's `ElectricalInputPowerForCooling`, `SimpleAirConditioner.ElectricalPowerConsumption`), or
names an unported companion output of the same component with `cooling_share_output` for the cooling share of a shared
port (AirConditioner `ElectricalPowerConsumptionForCoolingInWatt`, GenericHeatPump
`ElectricityOutputForCoolingInWatt`, MoreAdvancedHeatPumpHPLib `ElectricalPowerBrinePumpForCoolingInWatt` and
`StartUpLossPowerForCoolingInWatt`; `IdealizedElectricHeater` has no cooling electricity). The shared port remains the
one metered port the balance reads, so no balance number, report schema or golden moves; the view draws a shared
electricity link at its cooling share, and `COOLING / cooling electricity` is the seasonal EER. Passive brine cooling
thus shows only the brine pump's cooling share, not its space-heating, hot-water, heating-rod or non-cooling pump
electricity.

The epic's earlier decisions stand: the tolerance (decision 6 of hisim-energy-sankeys-9uoo: `max(1e-6 kWh, 0.1 %)` of the
throughput, over the run and per step), and every failing balance or one-sided link fails the run (owner, 2026-10-02).

## 3. Terms

- **Port**: an output of a component declared with an `EnergyPort` (role `IN`, `OUT`, `LOSS`, `STORED_CHANGE`, a
  carrier, a peer) or a `HydronicPort` (a water circuit: mass flow, supply and return temperature, role `IN` or
  `OUT`). Read in kWh per step (`EnergyPort.kilowatt_hours_per_step`).
- **Component node**: a physical component (kind `PhysicsComponent`, or a data source that moves energy, the
  occupancy) that declares ports. Its balance is `ΣIN − ΣOUT − ΣLOSS − ΣSTORED_CHANGE = 0` per step over all its
  ports and carriers.
- **Exempt component**: a component that has no energy port: by its kind (L1 and L2 controllers, and a meter that
  declares no metered exchange) or by a stated reason (§5). It is never a node and never a peer.
- **Meter node**: a component that declares what it publishes as the exchange of a carrier at the system boundary
  (`Component.metered_exchanges`, a `MeteredExchange`: carrier, import output, optional export output). Drawn under
  its own name (`ElectricityMeter`, `GasMeter`, `FuelMeter`) between its boundary node and the devices it reads
  (§4.4).
- **Metered port**: an `IN` or `OUT` port of electricity or of a bought carrier other than vehicle diesel
  (`EnergyPort.is_metered`). Its flow must pass a meter; a metered port whose peer is no meter and no component is
  **unmetered** (§4.4).
- **Vehicle electricity**: the carrier `VEHICLE_ELECTRICITY`, the electricity a car battery gives its car's drive
  (Q-K). It flows from one component straight into the other, past every meter, so it is a carrier of its own: no
  meter reads it and no port of it is metered. The battery takes its charge as `ELECTRICITY` through the meter.
- **Vehicle diesel**: the carrier `VEHICLE_DIESEL`, the diesel a car burns, bought at a filling station past every
  meter of the house (Q-R). No port of it is metered; it enters at the boundary node `diesel supply`.
- **Driving energy**: the carrier `DRIVING`, the energy a car's drive takes to move the car, whatever it runs on
  (Q-L), so the losses of the motor or the engine are part of it. It leaves the system at the boundary node `driving`.
- **Wind electricity**: the carrier `WIND_ELECTRICITY`, the electricity of a wind turbine that the run does not model,
  read from a series (Q-Q). It enters at the boundary node `wind turbine`, which the port of the component that reads
  the series names, as the sun enters a PV system; no meter reads it, and that component turns it into `ELECTRICITY`.
- **Boundary node**: where energy enters or leaves the system: grid import, grid export, the supply of each bought
  carrier, the ambient heat source and the ambient heat sink (the outside air as a device's source and as its sink,
  Q-M), the heat source of a ground collector (Q-O), sun, the wind turbine a series stands for (Q-Q), the residents'
  body heat, hot water drawn at the taps, driving, and the two sinks of a loss: unconverted sunlight (a `LOSS` of
  carrier `SOLAR`) and heat loss to outdoors (every other `LOSS`). The two sinks replaced the single sink "outdoors"
  with decision D-e of `roadmap/device_location_spec.md` (2026-11-04).
- **Loss node**: one per `LOSS` port, named after its component and port (`Battery · inverter loss`).
- **Storage node**: one per component with a `STORED_CHANGE` port (`Battery · stored`).
- **Residual**: `ΣIN − ΣOUT − ΣLOSS − ΣSTORED_CHANGE` of a component over the run, drawn to or from the red
  `unaccounted` node; zero within the tolerance in every run that finishes.
- **Persistent stored change**: the change of the energy a component holds from the start to the end of a step,
  computed from the state it carries into the next step. A `STORED_CHANGE` port publishes this, never a quantity
  that only the step's own equations use (otherwise the check proves nothing; §6.4 B1).

## 4. Design: the graph model

### 4.1 Node kinds

| Kind | Formed from | Example | Colour (plotly, today's palette) |
|---|---|---|---|
| component | every component that declares at least one port | `MoreAdvancedHeatPumpHPLib`, `Building`, `UTSPConnector` | blue |
| meter | each component that declares a metered exchange (§4.4) | `ElectricityMeter`, `GasMeter` | dark grey |
| boundary | the environment of a port (§4.3) or of a meter's published exchange (§4.4) | `grid import`, `natural gas supply`, `ambient heat source`, `ambient heat sink`, `sun`, `unconverted sunlight`, `heat loss to outdoors` | green |
| loss | each `LOSS` port | `SimpleHotWaterStorage · standby loss` | orange |
| storage change | each `STORED_CHANGE` port | `Battery · stored` | gold |
| unaccounted | each component residual, each meter residual and each link difference | `unaccounted` | red |
| undeclared | a physical component that declares no port and has no exemption: a coverage view until the acceptance PR, a failure after it (§9, PR 6) | `undeclared: Building` | light grey |

Node names in the graph and the JSON are the component's instance name, and for a loss or storage node the port's
output name or `stored` after it. The drawing labels them with display names (§4.8): a component keeps its instance
name (until hisim-9w3g gives components display names), a loss node's port is written in words.

### 4.2 Edge kinds and how an edge is formed

Every edge carries one carrier (`lt.EnergyBalanceCarrier`), a yearly value in kWh (always drawn positive; a negative
total turns the edge round, as `SankeyBuilder.add` does) and the ports it came from. Links are coloured by carrier
(hisim-energy-sankeys-9uoo.18; a colour-blind-safe palette such as Okabe-Ito).

1. **Transfer** between two components that both declare ports: a producer's `OUT` port and a consumer's `IN` port
   of the same carrier whose peers name each other through the wiring (`DeclaredPorts.declared_links`, unchanged).
   Drawn once, at the receiver's value; the check fails a pair whose totals differ beyond the tolerance and a pair
   only one side books (as today). A difference beyond the tolerance is drawn at the sender, to or from
   `unaccounted`.
2. **Circuit**: the two ends of a water circuit, originally specified as `HydronicPort` (supply owner `OUT`, receiver
   `IN`) and superseded by `FluidLoop` / `FluidLoopChannel` in the "Fluid loops" section of
   `hisim/contracts/energy_ports.py`, paired by who reads the circuit's mass-flow output. Its heat
   is `m c (T_sup − T_ret) dt` from the three published values, computed once for both ends, so a circuit cannot
   disagree with itself. **`HydronicPort` gains a carrier** (`SPACE_HEATING_HEAT` or `DOMESTIC_HOT_WATER_HEAT`): the
   diagram must know which heat a circuit carries. A cooling circuit keeps the carrier of its circuit and its
   negative heat, which turns the edge round (§4.6).
3. **Metered edge**: a metered port whose peer is a meter: `IN` is meter → component, `OUT` component → meter (§4.4).
4. **Meter boundary edge**: what a meter publishes: its import from its boundary node (`grid import`,
   `<carrier> supply`) and its export to `grid export` (§4.4). Never derived from the devices.
5. **Boundary edge**: an `IN` port from its environment node (fuel, district heat, ambient heat source, heat source,
   sun, body heat), or an `OUT` port to its environment node (hot water drawn at the taps, ambient heat sink,
   driving).
6. **Loss edge**: a `LOSS` port to its loss node. A loss node carries its total onward to its sink, `unconverted
   sunlight` for a `SOLAR` loss and `heat loss to outdoors` for every other (D-e of `roadmap/device_location_spec.md`),
   only in the aggregate (the drawing merges small loss nodes, §4.8); the graph keeps one node per loss so that every
   loss is readable where it occurs.
7. **Storage edge**: a `STORED_CHANGE` port between the component and its storage node, component → storage when
   the run's net is positive (it charged), storage → component when negative.
8. **Residual edge**: a component's or a meter's residual, to or from `unaccounted`, drawn only where it is beyond
   the balance's tolerance, the same tolerance that fails a run (owner, 2026-10-20). A residual within the
   tolerance, float noise above all, is not drawn; the report lists every residual.

### 4.3 How a port finds its peer

Today's rule (`Wiring.peer_of`) resolves `peer_input`/`peer_output` through the wiring and takes the first reader,
preferring declared readers. Three changes make D1 and Q-J hold:

- **An exempt component is never a peer.** Readers and sources whose kind is `L1ControllerComponent` or
  `L2ControllerComponent` (`hisim.component.ComponentKinds.of`), a meter that declares no metered exchange, or a
  component that carries an exemption reason (§5) are skipped.
- **A metered port goes to the meter that reads it** (Q-J). A metered port (§3) watches its own output, whatever its
  role (or its `peer_output`), and its peer is the first that reads it through an explicit connection: (1) a
  component that reads it directly and is not exempt, a meter of the port's carrier first, then a component that
  declares ports, then the first in the order of the run; (2) else a meter of the port's carrier reached through
  exempt components, breadth first, each passing the flow on through its outputs of the same load type. Since
  hisim-component-physics-4g9.39 (owner decision of 2026-10-10: a meter reads physics ports only) the electricity
  meter reads every electricity port directly, by its role, so in the household twins every device links to the meter
  by rule (1); rule (2) remains for a meter a file still wires through a controller (until then, the energy manager
  gave the meter one signed sum, `TotalElectricityToOrFromGrid`, and the heat pump's cooling and brine-pump ports,
  which it does not read, were unmetered). What a controller hands to anything but a meter is a decision (a set
  point), not the flow, so only a meter is taken through a controller. A meter is the peer only of a port of a
  carrier it meters. Nothing depends on how another component is modelled: only on published ports, declared
  metered exchanges and the explicit connections.
- **Every other port falls back to its carrier's boundary default**, used when the wiring names no peer:

| Carrier | Default for `IN` | Default for `OUT` | Default for `LOSS` |
|---|---|---|---|
| `ELECTRICITY` | none: unlinked (and unmetered) | none: unlinked (and unmetered) | heat loss to outdoors |
| `NATURAL_GAS`, `HEATING_OIL`, `PELLETS`, `WOOD_CHIPS`, `HYDROGEN`, `DIESEL` | `<carrier> supply` boundary (unmetered) | none: an error | heat loss to outdoors |
| `DISTRICT_HEAT` | `district heat supply` boundary (unmetered) | none: an error | heat loss to outdoors |
| `AMBIENT_HEAT` | `ambient heat source` (Q-M; `ambient heat` until 5a) | `ambient heat sink` (heat rejected by a cooling device, Q-M) | heat loss to outdoors |
| `SOLAR` | `sun` (today `solar`) | none: an error | unconverted sunlight |
| heat carriers (`SPACE_HEATING_HEAT`, `DOMESTIC_HOT_WATER_HEAT`, `COOLING`, `ROOM_HEAT`) | none: names a component, a circuit or an environment node | same | heat loss to outdoors |
| `VEHICLE_ELECTRICITY` (Q-K) | none: the car's input port names the car battery it reads | none: the car reads it | heat loss to outdoors |
| `VEHICLE_DIESEL` (Q-R) | `diesel supply` boundary, never metered | none: an error | heat loss to outdoors |
| `DRIVING` (Q-L) | none: an error | none: the car's port names `driving` | heat loss to outdoors |
| `WIND_ELECTRICITY` (Q-Q) | none: the reader's port names `wind turbine` | none: an error | heat loss to outdoors |

So the heat pump's electricity ports drop `peer_output` and link to the electricity meter that reads them;
the boiler's fuel ports drop `peer_output=EnergyDemandSh` and link to the gas or fuel meter that reads them; the
district-heat ports link to the fuel meter. The meters stay wired as they are and are drawn. A port that has no peer
after these rules is `unlinked`: reported today, a failure from the acceptance PR on (fail loudly: energy that goes
nowhere physical is a wiring fault).

New members of `lt.EnvironmentNode`: `GRID_IMPORT` ("grid import"), `GRID_EXPORT` ("grid export"),
`HOT_WATER_USE` ("hot water drawn at the taps"), `RESIDENTS` ("residents' body heat"); `SOLAR` is renamed in its
value to "sun". PR 5a (Q-M, Q-O): `AMBIENT_HEAT` ("ambient heat") is split into `AMBIENT_HEAT_SOURCE` ("ambient heat
source"), the default of an ambient-heat `IN` port, and `AMBIENT_HEAT_SINK` ("ambient heat sink"), the default of an
ambient-heat `OUT` port, so the Sankey draws the source left and the sink right; `HEAT_SOURCE` ("heat source") is the
node the ground collector's ports name. Q-Q: `WIND_TURBINE` ("wind turbine") is the node a reader of a wind turbine's
series names on its `WIND_ELECTRICITY` port. The `<carrier> supply` nodes are derived from the carrier, not listed;
so are the `<carrier> export` nodes a meter's export of a bought carrier goes to ("hydrogen export").

The `LOSS` column, revised by decision D-e of `roadmap/device_location_spec.md` (owner, 2026-11-04; bead
hisim-device-location-820d.4): the single sink `OUTDOORS` ("outdoors") is replaced by two, chosen by the loss's
carrier alone in `EnergyPort.default_boundary`, with no list of devices. `UNCONVERTED_SUNLIGHT` ("unconverted
sunlight") takes a `LOSS` of carrier `SOLAR`, the light a PV module or a collector does not convert;
`HEAT_LOSS_TO_OUTDOORS` ("heat loss to outdoors") takes every other `LOSS`, which ends as heat outside the house: the
building's envelope losses, the devices' losses, the appliance electricity not released indoors. A port that names
its environment still goes there. The node names change in `balance_report.json` and the Sankeys; no number does.

New carrier `lt.EnergyBalanceCarrier.ROOM_HEAT` (Q-G): heat released into or lost from the heated zone, the carrier
of internal gains, of the building's losses and of its thermal mass. Space heating keeps `SPACE_HEATING_HEAT` up to
the building's input, so the space-heating filter shows the heating chain and not the whole building.

### 4.4 The meters (owner decision Q-J)

There is no bus and no derived residual anywhere. A meter is a node, formed from what it declares and what it reads:

- **What it publishes.** A meter declares one `MeteredExchange` per carrier it meters
  (`Component.metered_exchanges`): `ElectricityMeter` its `ElectricityFromGridInWatt` and `ElectricityToGridInWatt`,
  `GasMeter` its `GasFromGrid` and `GasToGridInWattHour` (natural gas or hydrogen, as configured; the export since
  Q-Q, what the producers it reads give beyond what the consumers burn), `FuelMeter` its `HeatConsumption` (oil,
  pellets, wood chips or district heat, as configured). The published import enters the meter from `grid import` or
  `<carrier> supply`; the published export leaves it to `grid export` or `<carrier> export`. Grid import and export are these published
  outputs, never derived. `HeatingMeter` declares no exchange (no setup uses it) and stays exempt.
- **What it reads.** Its peers: every metered port of its carrier whose peer resolves to it (§4.3). A consumer's `IN`
  port takes from it, a producer's `OUT` port gives to it. A battery is read twice, charging as `IN` and discharging
  as `OUT`.
- **The check (system balance, hisim-energy-sankeys-9uoo.8)**, per step `t`, in kWh:
  `residual_t = (import_t − export_t) − (Σ IN_t − Σ OUT_t)` over the ports it reads. It must be zero within the
  tolerance of the balance (decision 6), relative to the step's throughput `max(import + Σ OUT, export + Σ IN)`. A
  gap beyond the tolerance is the meter's residual, drawn as a red `unaccounted` flow at the meter node and listed
  as a failing entry under `meters` in the report (which lists every meter's residual and its largest per-step
  residual, within the tolerance too); it is never absorbed into the import or the export. A gap means the meter reads a
  flow no declared port carries (an undeclared device, or a device the energy manager sums but whose port is
  wrong), or a port linked to it that the meter does not count.
- **Every bought carrier passes a meter**, except a car's diesel, which no meter of the house could read (Q-R). A
  metered port whose peer is neither a meter nor a component (a boiler's
  gas port that no meter reads comes straight from `natural gas supply`; an electricity port nothing reads is
  unlinked) is **unmetered**, listed under `unmetered` in the report. A metered port whose peer is a component hands
  its flow on, and that component's ports are checked in turn.
- **Enforcement (Q-H).** Both findings are computed and written in every run. While a component of the run is
  undeclared, a meter may read flows no port declares, so they are reported with `enforced: false` and the reason;
  in a run without undeclared components they fail the run. From PR 6 on undeclared components fail the run anyway.
- One meter per building follows from the wiring: each building's meter reads its own devices; nothing groups ports
  by building.

### 4.5 Carrier conversion and the per-carrier filters

A component converts carriers inside its node: its in-edges and out-edges may carry different carriers, and only its
total over all carriers balances (as `BalanceCheck.balance` does today; the per-carrier totals stay in the report).
The one connected graph is `overall`. A per-carrier view keeps the edges of one carrier; a converting node then shows
only one side, which is expected, and the view draws no residual for it (today's `single_carrier` rule). The
storyline of D2 is the connected graph; the filters are for reading one carrier's flows. Beside them,
`cooling_subsystem` is the explicit multi-carrier cooling-subsystem view of the decision in §2 (bead hisim-i7yq),
while `cooling` remains the pure `COOLING` filter. In the same way, a run with hydrogen or a combined heat and power
unit (CHP) gets `hydrogen_subsystem` (bead hisim-svh4) beside the `hydrogen` filter: every `HYDROGEN` link and every
link of a hydrogen or CHP device, with its losses and its residual, so the efficiency of each stage can be read from
the widths. A run with a car gets `mobility` (bead hisim-cw22): every link of the car and its battery.
A partner that is no mobility device, such as the building that a car battery in the heated zone warms, shows with that
one link, so its node does not balance in this view.

### 4.6 Signs

Port values follow `system_docs/modelling_guide.md` §2: positive `IN` enters, positive `OUT` and `LOSS` leave,
positive `STORED_CHANGE` is stored. A new output carries a value `>= 0` in the direction its name says, or is one
signed output whose description states the positive direction; `negated` is for existing outputs. Every new output
names its unit (`...InWatt`, `...InWattHour`).

- A loss may run negative in a step: the buffer's `StandbyHeatLoss` reaches −9.9 W in the gas twin, a tank colder
  than its surroundings gains heat. The check keeps the signed value per step; the diagram draws the run's net.
- A component that can heat and cool publishes two outputs (`ThermalPowerDeliveredForSpaceHeating` and
  `ThermalPowerDrawnForCooling` of the heat pump are the pattern): heating is `OUT` of a heat carrier, cooling is
  `IN` of `COOLING` (heat taken out of the receiver, positive). On a water circuit the sign stays the circuit's own
  (§4.2, 2).

### 4.7 Fuels handed over as mass flows (Q-P, hisim-hydrogen-transfer-links-m4tx)

A fuel that one component hands to another travels on the wire as a mass flow in kg/s: an electrolyzer publishes the
hydrogen it produces, a tank reads it. The energy port sits on that channel, and the input that reads it carries
the paired port (D9 of `roadmap/fluid_loops_spec.md`), so the transfer links and is checked like electricity or heat,
through the wire that carries the fuel (owner, 2026-10-28):

- **Unit.** A port may sit on a channel in kg/s when its carrier is a fuel with a stated lower heating value
  (`EnergyPort.MASS_FLOW_FUELS`): hydrogen, natural gas, heating oil, pellets and wood chips. The balance converts the
  column with that value, `kg/s × dt × LHV`, read from `PhysicsConfig.get_properties_for_energy_carrier`, the one
  source; no component keeps a constant of its own for it. Any other carrier in kg/s is refused when the channel is
  declared (`EnergyPort.validate_unit`, which names the rule). Diesel has a value per litre only, so a car's diesel
  is booked in W (Q-R); a fuel joins with a `PhysicsConfig` entry that gives its value per kilogram and names its source,
  and a line in `MASS_FLOW_FUELS`.
- **Inputs of a bought carrier.** A metered carrier is booked on the output its meter reads (Q-J), so an input port
  of one is refused, except on a mass flow (`EnergyPort.check_fits_an_input`): a fuel handed over between two
  components passes no meter. The receiver's input port has the sender as its peer; the sender's output port, which
  is metered, has the receiver as its peer by rule (1) of §4.3. A fuel bought from the boundary still passes its
  meter, booked on the consumer's output.
- **Only where the wire carries the delivered flow.** A wire that carries a request or an offer, answered on a second
  wire, is no transfer: a port on it books what was asked for, not what moved. Such a transfer keeps a power output
  until the components exchange the flow itself (§5.5: the tank's release).
- No new carrier and no new node. The W copy-outputs PR 5c added for hydrogen have been removed where the flow's own
  channel carries the port: `AdvancedElectrolyzer.HydrogenProductionInWatt`,
  `HydrogenStorage.HydrogenReceivedInWatt`, `CHP.FuelConsumptionInWatt`,
  `SimpleCHP.FuelConsumptionInWatt` (its port sits on `FuelDelivered`: kg/s by the lower heating value for hydrogen,
  Wh for natural gas) and `FuelCell.HydrogenConsumptionInWatt` (no KPI reads any of them).

### 4.8 Drawing a view (D4 amendment, 2026-11-06, hisim-sankey-readability-8e20)

`energy_sankey.json` is the graph: every view, `overall`, one filter per carrier and, when cooling runs, the
`cooling_subsystem` view, with every edge of §4.2, which nothing below changes. The HTML of a view is a drawing of it
(`SankeyDrawing` in
`hisim/postprocessing/energy_balance/sankey.py`), made readable in four steps, in this order:

1. **`overall` starts a solar converter at what it makes of the sunlight.** In the drawing of `overall` only, a
   component's `SOLAR` `LOSS` ports are netted against the `SOLAR` it receives: its solar loss nodes are left out, and
   the edge from `sun` carries its solar input minus its solar losses, for the PV system its electricity, for a solar
   collector the heat it absorbs. The `solar` view, the filter of the carrier `SOLAR`, draws the whole split: `sun` →
   PV system → its module and inverter loss → its boundary node. No other view has a `SOLAR` edge. The sunlight a
   building takes through its windows has no solar loss and is drawn in full.
2. **Empty flows are left out.** An edge below 1 Wh is not drawn, and a node left without edges goes with it; a view
   with nothing left gets no HTML (the JSON keeps it). 1 Wh, not 1 kWh, so that the flows of a short run are still
   drawn. Example: the 2.4e-7 kWh of cooling the heat-pump twins' hot-water circuit books over a year, and with it
   their `cooling` view.
3. **Small nodes merge into "other" nodes, one per sink.** A component, loss or storage node through which less than
   0.5 % of the view's largest edge passes is small. Boundary nodes, meters and the nodes that show a fault
   (`unaccounted`, `undeclared: …`, `unlinked`) are always drawn, so a merge never hides where energy enters or leaves
   or what fails. Small nodes linked to each other form a group (a small battery with its losses and its store), and
   each group goes into one "other" node: `other → <sink>` in front of the node the group gives most to,
   `other (sources)` for a group that only gives (a store giving up a little), `other (sinks)` for one that only
   takes; groups toward the same sink share it. Edges inside a group vanish; edges between a group and the rest are
   redrawn to or from its "other" node, one per pair of nodes and carrier, so a link keeps its carrier's colour, and
   their hover text lists the edges they merge. An "other" node is labelled "other (n flows)", n the edges it gives on
   (for `other (sinks)`: takes in), and its hover text lists the nodes it stands for; one that stands for a single
   node keeps that node's name and colour, since merging one node gains nothing. A group linked to nothing outside it
   is drawn as it is.
4. **Labels are one line, "name · energy".** Whole kWh with thousands separators from 10 kWh on ("grid import ·
   1,805 kWh"), two significant digits below ("Tank · stored · 0.25 kWh"). A component keeps the name the energy
   system gives it; a loss node writes its port in words: the unit suffix (`InWatt`, `InWattHour`, `InKilowatt`,
   `InKilowattHour`, `InKilogramPerSecond`) left out, CamelCase split into lower-case words, acronyms kept
   (`ModuleAndInverterLossInWatt` → "module and inverter loss", `StandbyHeatLoss` → "standby heat loss"), with a small
   table of overrides where that reads poorly: `TransmissionLossOpaqueInWatt` → "opaque transmission loss",
   `TransmissionLossWindowsAndDoorsInWatt` → "window and door transmission loss",
   `ApplianceElectricityNotReleasedIndoorsInWatt` → "appliance energy leaving the house". A node's hover text names
   it as the JSON does.

Example, `household_heatpump_building_sizer`, 2021 at 900 s: `overall` draws `sun · 30,137 kWh` (26,315 kWh to the
PV system, 3,822 kWh through the windows) instead of 130,746 kWh, the largest edge is 26,315 kWh and the threshold
132 kWh; the stores of the building, the battery and the two tanks (19, 11, 2 and 2 kWh) come from one
`other (4 flows) · 34 kWh`, the building's 47 kWh of gains lost through its windows keep their name, and the
`cooling` view gets no HTML. Labels still overlap where plotly stacks small nodes of one column (the battery's cell
loss on the hot-water tank) and in front of the boundary column (the building's loss nodes beside `grid export`), and
the battery still draws a ring from and to the meter; the follow-ups are explicit node columns (`node.x`/`node.y`)
with a minimum gap per label and a height scaled by the nodes per column, and a storage's change as a node of its
own instead of the ring.

Nothing else changes: the graph, `energy_sankey.json`, `balance_report.json`, every number and KPI.

## 5. Port tables per device group

Columns: carrier, role, the HiSim output that carries it (existing, or **new**), peer. "Twin" names a recorded
twin that exercises the component.

### 5.1 Water storages and the heat distribution system (PR 3; hydronic stage E)

Each circuit becomes one `HydronicPort` at both ends; the storages' and generators' heat `EnergyPort`s on the
circuit are replaced by it (`hydronic_coupling_spec.md` §3.5).

**`SimpleHotWaterStorage` (buffer)**, twins: gas, oil, pellets, wood chips, hydrogen, heat pump, solar thermal.

| Carrier | Role | Output(s) | Peer |
|---|---|---|---|
| SH heat | `IN` circuit from generator | generator's `MassFlowOutputSH`/`WaterOutputMassFlowSh`, generator's supply temperature, buffer's `WaterTemperatureToHeatGenerator` | the generator |
| SH heat | `IN` secondary circuit | `...SecondaryHeatGenerator` outputs | second generator |
| SH heat | `OUT` circuit to HDS | HDS's `WaterMassFlowHDS`, buffer's `WaterTemperatureToHeatDistribution`, HDS's `WaterTemperatureOutput` | the HDS |
| SH heat | `LOSS` | `StandbyHeatLoss` (W) | heat loss to outdoors (Q-F) |
| SH heat | `STORED_CHANGE` | `ThermalEnergyIncreaseInStorage` (Wh) | its storage node |

**`SimpleDHWStorage` (hot-water tank)**, twins: every household twin.

| Carrier | Role | Output(s) | Peer |
|---|---|---|---|
| DHW heat | `IN` circuit(s) | generator's DHW mass flow and supply temperature, tank's `StepMeanWaterTemperatureToHeatGeneratorInCelsius` (and the secondary one) | the generator(s) |
| DHW heat | `OUT` | `ThermalPowerConsumptionDHW` (W) | `HOT_WATER_USE` boundary |
| DHW heat | `LOSS` | `StandbyHeatLoss` (W) | heat loss to outdoors |
| DHW heat | `STORED_CHANGE` | `ThermalEnergyIncreaseInStorage` (Wh) | storage node |

The tap draw goes to a boundary node, not to the occupancy: the occupancy is a data source, which reads nothing and
so cannot publish the heat it receives. `ThermalEnergyUnmetDHWInWattHour` is not a flow (it was never delivered) and
gets no port; the report may list it beside the diagram.

**`HeatDistribution` (HDS)**, twins: every twin with a hydronic system.

| Carrier | Role | Output(s) | Peer |
|---|---|---|---|
| SH heat | `IN` circuit from the buffer (or the generator without buffer) | `WaterMassFlowHDS`, `WaterTemperatureInlet`, `WaterTemperatureOutput` | buffer or generator |
| SH heat | `OUT` | `HeatDeliveredInWatt` (W, `>= 0`: the positive part of the signed `ThermalPowerDelivered`) | the building (`peer_output` `ThermalPowerDelivered`) |
| Cooling | `IN` | `HeatDrawnForCoolingInWatt` (W, `>= 0`: minus the negative part of `ThermalPowerDelivered`) | the building (`peer_output` `ThermalPowerDelivered`) |
| SH heat | `LOSS` | none today: the model has no pipe loss | – |

Sign: the signed `ThermalPowerDelivered`, which the building reads, carries no port; its two directions are the two
outputs above, each `>= 0` (hisim-hds-cooling-option-m4g6). The circuit cools only where the heat distribution
controller's configuration enables it: `HeatDistributionControllerConfig.cooling_enabled`, off in every preset and
so in every twin (owner, 2026-10-27). The controller then never opens the valve for cooling, the system copies the
option as the sizing fact `heat_distribution_cooling_enabled` and refuses a cooling command without it, and
`HeatDrawnForCoolingInWatt` is 0 in every step of every twin. Before the option, every buffered twin cooled a little
through its HDS (in 2021 at 900 s, 18.3 kWh in `household_heatpump_building_sizer` and 25.0 kWh in
`household_gas_building_sizer`), buffer water cooler than the room taking room heat into the buffer. A system that
cools through the HDS switches the option on beside a generator that can cool (hisim-energy-sankeys-9uoo.17,
hisim-hydronics-fxix.7).

The generators' circuit ends (boiler, heat pump, district heating, electric heater, solar collector) become
`HydronicPort`s in the same PR; their fuel, electricity, ambient, solar and loss ports stay `EnergyPort`s.

### 5.2 The remaining heat generators (built in #871, re-pointed in PR 1)

| Component | `IN` | `OUT` | `LOSS` | Change in PR 1 |
|---|---|---|---|---|
| `GenericBoiler` | fuel (`EnergyDemandSh`, `EnergyDemandDhw`, Wh) | SH and DHW circuits | `CombustionHeatLoss` (W) | fuel peer: the gas or fuel meter that reads it (Q-J) |
| `MoreAdvancedHeatPumpHPLib` | `ElectricalInputPowerSH`, `...DHW`, `...ForCooling`, `...BrinePump` (W); `HeatFromAmbientInWatt` (W, from `ambient heat source`; until hisim-hplib-cooling-rejection-node-q4m7 the signed `ThermalPowerInputFromEnvironment`, which keeps no port) | SH, DHW circuits; `ThermalPowerDrawnForCooling` (`COOLING` `IN`); `HeatToAmbientInWatt` (W, the drawn heat plus the electricity while cooling, to `ambient heat sink`) | `ElectricityLostInWatt` (electricity beyond the heat at a calibrated COP below 1, to `heat loss to outdoors`; hplib is a converter: heat = electricity + ambient) | electricity peer: the electricity meter, which reads all four by their role (Q-J; `...ForCooling` and `...BrinePump` since hisim-component-physics-4g9.39); for the cooling subsystem `...ForCooling` is `cooling_only` and `...BrinePump` and `StartUpLossPowerInWatt` name the unported cooling-share outputs `ElectricalPowerBrinePumpForCoolingInWatt` and `StartUpLossPowerForCoolingInWatt` (hisim-i7yq) |
| `DistrictHeating` | `ThermalOutputShEnergy`, `ThermalOutputDhwEnergy` as `DISTRICT_HEAT` (Wh) | SH, DHW | none today; the substation's pipe water is hisim-pnw7 | district heat peer: the fuel meter |
| `ElectricHeating` | `ElectricOutputShPower`, `...DhwPower` (W) | `ThermalOutputShPower` to the building, DHW circuit | none (efficiency 1) | electricity peer: the electricity meter |
| `SolarThermalSystem` | `SolarPowerOnCollector` (W, `SOLAR`), `ElectricityConsumptionOutput` (W) | DHW circuit | `CollectorHeatLoss` (`SOLAR`), `SolarPumpHeatLoss` (`ELECTRICITY`) | electricity peer: the electricity meter; sun node renamed |

### 5.3 Electricity devices (PR 2)

**`PVSystem`**, every twin with PV.

| Carrier | Role | Output | Peer |
|---|---|---|---|
| `ELECTRICITY` | `OUT` | `ElectricityOutput` (W, AC) | the electricity meter, which reads it by its role |
| `SOLAR` | `IN` | **new** `SolarPowerOnModulesInWatt`: plane-of-array irradiance times module area (Q-D) | sun |
| `SOLAR` | `LOSS` | **new** `ModuleAndInverterLossInWatt`: solar in minus AC out | unconverted sunlight |

The two new outputs need the plane-of-array irradiance in the PV series (`produce_pv_series` in
`generic_pv_system/calculation.py` returns AC power ratios only), so the PV cache key changes; no KPI moves. If Q-D
is answered "start at the electricity", PVSystem declares only the `OUT` port and is a source of the meter.

**`Battery` (`advanced_battery_bslib`)**, every `*_building_sizer` household twin.

| Carrier | Role | Output | Peer |
|---|---|---|---|
| `ELECTRICITY` | `IN` | `ChargingPower` (W, `>= 0`) | the electricity meter, which reads it by its role (hisim-component-physics-4g9.39; before, through the energy manager's signed `AcBatteryPowerUsed`) |
| `ELECTRICITY` | `OUT` | `DischargingPower` (W, published `<= 0`: `negated=True`) | the electricity meter, which reads it by its role with its sign turned |
| `ELECTRICITY` | `LOSS` | **new** `InverterLossInWatt` = `AcBatteryPowerUsed − DcBatteryPowerUsed` | its loss node |
| `ELECTRICITY` | `LOSS` | **new** `CellLossInWatt` = `DcBatteryPowerUsed − StoredEnergyIncreaseInWattHour / dt` | its loss node |
| `ELECTRICITY` | `STORED_CHANGE` | `StoredEnergyIncreaseInWattHour` (Wh, from the state of charge) | storage node |

bslib is a black box with three published numbers (AC, DC, state of charge), so the two losses are differences of
them. The balance then checks that the published flows are consistent with each other (no sign or unit error), not
bslib's physics. Measured: inverter loss 808 kWh and cell loss 157 kWh a year in the heat-pump twin, never negative
in a step (§7).

**`UtspLpgConnector` (occupancy: residents and appliances)**, every household twin. A data source that moves
energy: it declares.

| Carrier | Role | Output | Peer |
|---|---|---|---|
| `ELECTRICITY` | `IN` | `ElectricalPowerConsumption` (W) | the electricity meter, which reads it by its role |
| `ROOM_HEAT` | `IN` | `HeatingByResidents` (W) | `RESIDENTS` boundary |
| `ROOM_HEAT` | `OUT` | `HeatingByDevices` (W) | the building (reads it) |
| `ROOM_HEAT` | `OUT` | **new** `BodyHeatToBuildingInWatt`, equal to `HeatingByResidents` (an output carries one port, so the body heat's way out needs its own output) | the building |
| `ELECTRICITY` | `LOSS` | **new** `ApplianceElectricityNotReleasedIndoorsInWatt` = consumption − device heat gains | heat loss to outdoors |

The LoadProfileGenerator gives device heat gains as a profile of its own, not as the electricity: 2,887 of
4,659 kWh a year become gains, 1,772 kWh leave with waste water, exhaust air and light (§7); the device gains never
exceed the electricity in a step. The body heat passes through the occupancy node so that the building has one peer
for all internal gains. The hot water the residents draw is the tank's `OUT` to `HOT_WATER_USE` (§5.1).

**`L2GenericEnergyManagementSystem`**: exempt (D1). **`ElectricityMeter`**: a node (Q-J), §4.4.

### 5.4 The building (PR 4)

`Building` (`hisim/components/building/building.py`), every household twin. The 5R1C model of ISO 13790 solved by
Crank-Nicolson (`calc_crank_nicolson`): the air and surface nodes have no heat capacity, the thermal mass `C_m` has.

| Carrier | Role | Output | Peer |
|---|---|---|---|
| `SPACE_HEATING_HEAT` | `IN` | **new** `HeatReceivedInWatt` = the `ThermalPowerDelivered` input when `>= 0` (`peer_input=ThermalPowerDelivered`) | HDS or electric heater |
| `SPACE_HEATING_HEAT` | `IN` | **new** `HeatReceivedFromChpInWatt` (`peer_input=ThermalPowerCHP`) | CHP |
| `COOLING` | `OUT` | **new** `HeatRemovedByCoolingInWatt` = minus the input when `< 0` | air conditioner, cooling HDS |
| `ROOM_HEAT` | `IN` | `InternalHeatGainsFromOccupancy` (W, residents plus devices; `peer_input=HeatingByDevices`) | the occupancy; the link pairs it with the sum of the occupancy's two `OUT` ports |
| `SOLAR` | `IN` | `SolarGainThroughWindows` (W) | sun |
| `ROOM_HEAT` | `LOSS` | **new** `VentilationLossInWatt` = `H_ve (θ_air − θ_e)` | heat loss to outdoors |
| `ROOM_HEAT` | `LOSS` | **new** `TransmissionLossWindowsAndDoorsInWatt` = `H_tr_w (θ_s − θ_e)` | heat loss to outdoors |
| `ROOM_HEAT` | `LOSS` | **new** `TransmissionLossOpaqueInWatt` = `H_tr_em (θ_m − θ_e)` | heat loss to outdoors |
| `ROOM_HEAT` | `LOSS` | **new** `GainsLostThroughWindowsInWatt` = `H_tr_w / (9.1 A_t) · (0.5 Φ_int + Φ_sol)`, Φ_sol the sun's gains without the radiation to the sky | heat loss to outdoors |
| `ROOM_HEAT` | `STORED_CHANGE` | **new** `ThermalMassStoredEnergyIncreaseInWattHour` = `C_m (θ_m,end − θ_m,start)` of the state | storage node |

Notes:

- The losses use the node temperatures the solver used, before the window opening overwrites the air temperature
  (below). `θ_m` in the opaque loss is the step's average bulk temperature, as the solver uses it.
- **The gain split of ISO 13790 (C.3)** puts `1 − A_m/A_t − H_tr_w/(9.1 A_t)` of the solar and half the internal
  gains on the surface node and `A_m/A_t` on the mass; the share `H_tr_w/(9.1 A_t)` (0.77 % in the twins) goes to no
  node. The standard means it as gains on the window surfaces that leave through the windows; the building declares
  it as the loss `GainsLostThroughWindowsInWatt`, a law of the model, not a fix. Measured 46.7 kWh a year; with it
  the building closes to 0.0000 W in every step against the step's own mass equation (§7).
- **The stored change must be the persistent one**, the energy the mass carries into the next step. Today the mass
  state carried forward is the step's *average* bulk temperature (`self.state.thermal_mass_temperature_in_celsius =
  thermal_mass_average_bulk_temperature_in_celsius` in `Building.i_simulate`), not the end temperature
  `θ_m,next` that the step's equation solved. So a step's flows put `C_m (θ_next − θ_prev)` into the mass and the
  mass keeps half of it: imbalance B1 of §6.4.
- **Window opening** (`occupants_open_the_windows`) overwrites the published indoor air temperature with
  `max(initial, outside)` after the solve and removes no heat: no node temperature, no flow and no state changes
  with it. The Sankey therefore has nothing to draw for it, and the published air temperature differs from the
  solver's by up to 7.96 K in 1,986 steps of the heat-pump year. Q-E asks how to treat it.
- **Cooling** by an air conditioner arrives as a negative `ThermalPowerDelivered` and leaves the building as
  `COOLING` `OUT` to the cooling device; the device takes it in as `COOLING` `IN` and rejects it with its
  electricity to `ambient heat sink` (Q-M). The pure `cooling` filter is just these `COOLING` edges; the
  `cooling_subsystem` view of hisim-i7yq keeps them beside each cooling device's marked cooling electricity and
  ambient rejection (§2).

### 5.5 The rest, and every component's verdict (PR 5)

Every component class in `hisim/components` (64, listed with `ComponentKinds.of` on 4ae6eb82). "Declares" means it
has ports after this epic; "exempt" means it is never a node.

| Component (module) | Kind | Verdict | Carriers (in / out / loss / stored) or reason | PR |
|---|---|---|---|---|
| `Battery` (advanced_battery_bslib) | physics | declares | §5.3 | 2 |
| `CarBattery` (advanced_ev_battery_bslib) | physics | declares | el in from its meter (`AcBatteryChargingPower`, which also takes the KPI consumption flag from the charge controller's copy), vehicle electricity out to the car (`AcBatteryDischargingPower`, carrier `VEHICLE_ELECTRICITY`, Q-K: the car reads it, no meter does), new `StoredEnergyIncreaseInWattHour` (el) (built in 5b); the inverter and cell losses as `HeatToHeatedZoneInWatt` (`ROOM_HEAT`, to the building) or `HeatLossInWatt` (el, loss) by its installation location (`roadmap/device_location_spec.md`, D-h); `InverterLossInWatt` and `CellLossInWatt` tell the split without a port | 5b |
| `CHP` (advanced_fuel_cell) | physics | declares | hydrogen or natural gas in (`GasDemandReal` in kg/s, by the fuel's lower heating value, §4.7; PR 5c's `FuelConsumptionInWatt` went with Q-P), el out (`ElectricityOutput`), SH heat out (`ThermalOutputPower`, an `EnergyPort`: its water circuit is wired in no setup, hisim-hydrogen-transfer-links-m4tx), new `ConversionLossInWatt` (fuel) (built in 5c) | 5c |
| `AirConditioner` (air_conditioner) | physics | declares | el in (`ElectricalPowerConsumption`, to its meter; since hisim-i7yq its cooling share is the unported `ElectricalPowerConsumptionForCoolingInWatt`); heating: new `HeatFromAmbientInWatt` (ambient, from `ambient heat source`) in, new `HeatDeliveredInWatt` (SH heat) out to the building; cooling: new `HeatDrawnForCoolingInWatt` (`COOLING`) in from the building, new `HeatToAmbientInWatt` (ambient, the drawn heat plus the electricity, to `ambient heat sink`, Q-M) out; the signed `ThermalPowerDelivered` carries no port (D20) (built in 5a) | 5a |
| `AirConditionerController` | L1 | exempt (kind) | controller | – |
| `Building` (building.building) | physics | declares | §5.4 | 4 |
| `ElectrolyzerController`, `SimpleController`, `FuelCellController`, `L1Controller` (EV charge), `GenericBoilerController`, `L1CHPController`, `DistrictHeatingController`, `ElectricHeatingController`, `GenericHeatPumpController`, `HeatDistributionController`, `IdealizedElectricHeaterController`, `MoreAdvancedHeatPumpHPLibControllerDHW`, `...SpaceHeating`, `SimpleAirConditionerController`, `SolarThermalSystemController` | L1 | exempt (kind) | controllers decide, move no energy (D1) | – |
| `L2GenericEnergyManagementSystem`, `PTXController`, `XTPController`, `HeatingCurveController`, `NightSetbackController` | L2 | exempt (kind) | D1 | – |
| `ElectricityMeter`, `GasMeter`, `FuelMeter` | meter | node (Q-J) | publishes its exchange (`metered_exchanges`), checked against what it reads, §4.4; the `GasMeter` reads a producer's mass flow on its channel `production_mass_flow` (kg/s, tags `GAS_PRODUCTION` and `MASS_FLOW`) and publishes its export `GasToGridInWattHour` (Q-Q) | 1 |
| `HeatingMeter` | meter | exempt (kind) | declares no metered exchange; no setup uses it | – |
| `CSVLoader` | data source | exempt (reason) | an arbitrary series; a consumer reading energy from it books the energy on its own port, from its carrier default or the boundary node the port names (the transformer's wind electricity from `wind turbine`, Q-Q) | 5 |
| `RandomNumbers`, `TariffProvider`, `Weather` | data source | exempt (reason) | no energy; the sun and the ambient heat are boundary nodes of the ports that take them | 5 |
| `UtspLpgConnector` | data source | declares | §5.3 | 2 |
| `ExampleComponent`, `SimpleStorage` (example_storage), `ExampleTransformer` | physics | exempt (reason) | teaching examples whose outputs have no physical carrier | 5 |
| `ComponentName` (example_template) | physics | declares | el in (`OutputWithoutState`, with its consumption flag), new `ConversionLossInWatt` (el): the template teaches the pattern (`CLAUDE.md`, "Adding a new component") | 5d |
| `CalculateOperation`, `SumBuilderForTwoInputs`, `SumBuilderForThreeInputs` (sumbuilder) | physics | exempt (reason) | arithmetic helpers; summing energy is not moving it | 5 |
| `GenericBoiler`, `MoreAdvancedHeatPumpHPLib`, `DistrictHeating`, `ElectricHeating`, `SolarThermalSystem` | physics | declare (built) | §5.2 | 1, 3 |
| `Car` (generic_car) | physics | declares | electric: vehicle electricity in from the car battery (the new input `ElectricityFromCarBatteryInWatt`, wired to the battery's discharge, carries the `CONSUMPTION` port of `VEHICLE_ELECTRICITY`, an input port under D9 of `roadmap/fluid_loops_spec.md`), driving energy out (`ElectricityOutput`, new carrier `DRIVING`) to the new boundary `driving` (Q-L) (built in 5b); diesel: `VEHICLE_DIESEL` in from `diesel supply` (`DieselPowerInWatt`, the litres of `FuelConsumption` times the lower heating value of diesel), driving energy out (`DrivingPowerInWatt`) to `driving` (Q-R) (built in hisim-diesel-car-ports-q3v8) | 5b |
| `SimpleCHP` (generic_chp) | physics | declares | natural gas or hydrogen in (`FuelDelivered`, `CONSUMPTION`, the configured `p_fuel` while on: hydrogen in kg/s converted by the fuel's lower heating value, natural gas in Wh per step; PR 5c's `FuelConsumptionInWatt` went with hisim-simple-chp-hydrogen-heating-value-hobt, B11), el out, SH heat out (`ThermalPowerOutputBuilding`), DHW heat out (`ThermalPowerOutputDHW`), new `ConversionLossInWatt` (fuel) (built in 5c) | 5c |
| `AdvancedElectrolyzer`, `Electrolyzer` | physics | declare | el in (`ElectricityRealNeeded`, `CurrentLoad`); hydrogen out: the advanced one on `HydrogenOutput` in kg/s (§4.7), which a tank's `ChargingHydrogenAmount` reads, `Electrolyzer` on `CurrentHydrogenFlowRate` in kg/s since Q-Q (its hydrogen, oxygen and water flows published in kg/s, B11; the W copy `HydrogenProductionInWatt` went), which its hydrogen meter reads; `CurrentLoad` carries the consumption flag since Q-Q; loss: `EnergyLosses` (advanced, does not close: B6), new `ConversionLossInWatt` (el) (built in 5c) | 5c |
| `HydrogenStorage` | physics | declares | hydrogen in on its input `ChargingHydrogenAmount` (kg/s, §4.7: the offered flow it reads, its peer the component that hands it over), new `HydrogenReleasedInWatt` out (what it releases from its fill plus what is offered and asked for in the same step and passes straight through; a W output, because the consumer's wire to it, `DischargingHydrogenAmountTarget`, carries a request answered on `HydrogenNotReleased`), `HydrogenLossInWatt` loss, `StoredEnergyIncreaseInWattHour` stored (from the fill carried into the next step; `HydrogenLosses` and `StorageDelta` are in kg and kg/s); el in (`HydrogenStorageEnergyDemand`) and new `CompressionLossInWatt` (el) (built in 5c; B7) | 5c |
| `FuelCell` (generic_fuel_cell) | physics | declares | hydrogen in on its mass flow `CurrentHydrogenFlowRate` in kg/s (its hydrogen, oxygen and water flows published in kg/s, B11; the W copy `HydrogenConsumptionInWatt` went); el out (`PowerOutput`); heat as new `ConversionLossInWatt` (hydrogen) (built in 5c; B8) | 5c |
| `GenericHeatPump` (generic_heat_pump) | physics | declares | el in (`ElectricityOutput`, to its meter; since hisim-i7yq its cooling share is the unported `ElectricityOutputForCoolingInWatt`); heating: new `HeatFromAmbientInWatt` in from `ambient heat source`, `Heating` (SH heat) out to the building; cooling: new `HeatDrawnForCoolingInWatt` (`COOLING`) in, new `HeatToAmbientInWatt` out to `ambient heat sink` (Q-M); the signed `ThermalPowerDelivered` carries no port (D20) (built in 5a) | 5a |
| `HeatDistribution` | physics | declares | §5.1 | 3 |
| `IdealizedElectricHeater` | physics | declares | el in (new `ElectricityConsumptionInWatt`, equal to its heating: a resistance heater without losses; since 5d it carries the consumption flag, and the tests that run it meter it), SH heat out (`HeatingPowerDelivered`); cooling: new `HeatDrawnForCoolingInWatt` (`COOLING`) in, new `HeatToAmbientInWatt` out to `ambient heat sink` (Q-M), without electricity (an idealized cooler); electricity = heat kept (Q-N) (built in 5a) | 5a |
| `MoreAdvancedHeatPumpHPLib` | physics | declares (built) | §5.2 | 1, 3 |
| `PVSystem` | physics | declares | §5.3 | 2 |
| `SimpleAirConditioner` | physics | declares | as `AirConditioner`, cooling only: `ElectricalPowerConsumption` in (since hisim-i7yq `cooling_only`), new `HeatDrawnForCoolingInWatt` in, new `HeatToAmbientInWatt` out to `ambient heat sink` (Q-M) (built in 5a) | 5a |
| `SimpleHeatSource` | physics | declares | the supplier of a brine fluid loop (`FluidLoop` "brine", fluid `BRINE`, carrier `AMBIENT_HEAT`, which `FluidLoop.LOOP_CARRIERS` admits since 5a) on `MassFlowOutput`, `TemperatureInput` and `TemperatureOutput`; the heat it gives the brine from its own boundary node `heat source` (new `HeatFromAmbientInWatt`), heat the returning brine gives back to it (new `HeatToAmbientInWatt`), both naming `lt.EnvironmentNode.HEAT_SOURCE` (Q-O; the loop keeps the carrier `AMBIENT_HEAT`) (built in 5a; runs in no setup) | 5a |
| `SimpleDHWStorage`, `SimpleHotWaterStorage` | physics | declare | §5.1 | 3 |
| `SimpleWaterStorage` | physics | n/a | abstract base of the two storages, never instantiated | – |
| `Transformer` (transformer_rectifier) | physics | declares | in: `ElectricityReceivedInWatt` of its configured `received_carrier`: electricity (metered, so booked on an output) or, in `electrolyzer_with_renewables`, wind electricity from `wind turbine` (Q-Q); el out `ElectricityDeliveredInWatt`, at most its rating; `ConversionLossInWatt` (el); the input beyond its rating is curtailed, `CurtailedInputInWatt`, no port (built in 5c, W and the rating since Q-Q) | 5c, Q-Q |

Not components (helpers, no verdict): `configuration`, `generic_car_profile`,
`lpg_car_information`, `lpg_local_time`, `pylpg_workspace`, the
`calculation`/`config`/`hplib_operation`/`information`/`seasonal_cop`/`solar_gains`/`window` modules of the packages.

## 6. What changes and what does not

### 6.1 Results

- Declaring ports adds outputs and changes no KPI: a new output carries no `postprocessing_flag` that a KPI sums
  (`InandOutputType.ELECTRICITY_CONSUMPTION_*`, `ELECTRICITY_PRODUCTION`). The goldens compare KPIs only
  (`golden_references/README.md`), so a declaring PR moves no golden.
- A fix PR (D3) moves results where the fix changes the model; it follows `system_docs/results_and_interfaces.md`:
  KPI deltas in the PR description, goldens re-blessed through `golden-update.yml`, a heads-up on renovisorissues.
  The building's mass-state fix (B1) moves every building KPI of every household twin.

### 6.2 Interfaces

- `balance_report.json` gets schema `hisim.energy_balance/2`: an `exempt` list with each component's reason,
  `unlinked` ports, `meters` (each meter's published import and export, the ports it reads, its residual, failing
  steps, worst step and verdict, `enforced` and why not), `unmetered` (the metered ports that pass no meter, with
  `enforced` and why not), and `HydronicPort` circuits under `links`.
- `energy_sankeys/energy_sankey.json`: node kinds of §4.1, every edge with its carrier; `overall.html` is the
  connected diagram, one HTML per carrier as filters. Since the D4 amendment (§4.8) the HTML draws a view made
  readable and a view with nothing to draw has no HTML; the JSON keeps every view and every edge.
- `lt.EnergyBalanceCarrier.ROOM_HEAT`, `lt.EnvironmentNode` members of §4.3, `HydronicPort.carrier`,
  `Component.metered_exchanges()` with `MeteredExchange` (Q-J).
- PR 5b: `lt.EnergyBalanceCarrier.DRIVING` and `lt.EnvironmentNode.DRIVING` ("driving"), the energy a car's drive
  takes (Q-L), and `lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY` ("vehicle_electricity"), the electricity a car
  battery gives its car past every meter (Q-K). The energy-system and assembly schemas list both carriers.
- hisim-diesel-car-ports-q3v8: `lt.EnergyBalanceCarrier.VEHICLE_DIESEL` ("vehicle_diesel"), the diesel a car burns
  (Q-R), which the assembly schema lists too, and the outputs `DieselPowerInWatt` and `DrivingPowerInWatt` of a
  diesel `Car`.
- PR 5c: hydrogen and the CHPs' fuel are counted by their lower heating value
  (`PhysicsConfig.get_properties_for_energy_carrier`); every hydrogen and fuel port was a new output in W, since a
  port was a power or an energy and the components exchange hydrogen in kg/s. No new carrier and no new node.
- Q-P (hisim-hydrogen-transfer-links-m4tx, §4.7): an energy port may sit on a fuel's mass flow in kg/s, converted by
  the carrier's lower heating value from `PhysicsConfig` (`EnergyPort.MASS_FLOW_FUELS`,
  `EnergyPort.lower_heating_value_in_joule_per_kg`); `EnergyPort.validate_unit` and
  `EnergyPort.kilowatt_hours_per_step` take the carrier, `EnergyPort.check_fits_an_input` the input's unit, and an
  input port of a bought carrier fits a mass flow. Removed columns: `AdvancedElectrolyzer.HydrogenProductionInWatt`,
  `HydrogenStorage.HydrogenReceivedInWatt`, `CHP.FuelConsumptionInWatt`, `SimpleCHP.FuelConsumptionInWatt` (its
  port sits on `FuelDelivered`: kg/s by the lower heating value for hydrogen, Wh for natural gas);
  `HydrogenStorage.HydrogenReleasedInWatt` now includes the hydrogen that passes straight through. Report schema unchanged (a port's `unit` may read
  `kg/s`).
- PR 5a: a device that heats and cools publishes its heat to the building as two non-negative outputs, heating
  (`SPACE_HEATING_HEAT`, `PRODUCTION`) and the heat it draws while cooling (`HeatDrawnForCoolingInWatt`, `COOLING`,
  `CONSUMPTION`), which the building reads with an input each once it declares (D20 of `roadmap/fluid_loops_spec.md`);
  its signed `ThermalPowerDelivered` carries no port. The outside air is a device's source while heating and its sink
  while cooling, two boundary nodes (Q-M): `lt.EnvironmentNode.AMBIENT_HEAT` ("ambient heat") becomes
  `AMBIENT_HEAT_SOURCE` ("ambient heat source"), which `HeatFromAmbientInWatt` and the hplib heat pump's
  `ThermalPowerFromEnvironment` come from, and the new `AMBIENT_HEAT_SINK` ("ambient heat sink") takes
  `HeatToAmbientInWatt`. The new `HEAT_SOURCE` ("heat source") is the ground collector's node (Q-O).
  `FluidLoop.LOOP_CARRIERS` admits `AMBIENT_HEAT` for a collector loop (`SimpleHeatSource`'s brine loop). No new
  carrier; the Sankey's `ambient heat` node is renamed, which changes no number.
- Q-Q (hisim-component-physics-4g9.69): `lt.EnergyBalanceCarrier.WIND_ELECTRICITY` ("wind_electricity") and
  `lt.EnvironmentNode.WIND_TURBINE` ("wind turbine"); `TransformerConfig.received_carrier`; the transformer's outputs
  are in W and renamed by their unit (`MyTransformerOutput` → `ElectricityDeliveredInWatt`,
  `ElectricityReceivedInKilowatt` → `ElectricityReceivedInWatt`, `ConversionLossInKilowatt` →
  `ConversionLossInWatt`), new `CurtailedInputInWatt`; the electrolyzer controller's input `ProvidedLoad` (kW) is
  `ProvidedLoadInWatt` (W); the electrolyzer's hydrogen, oxygen and water flows are in kg/s, its
  `HydrogenProductionInWatt` is removed; the `GasMeter` gains the channel `production_mass_flow` and the output
  `GasToGridInWattHour`, which its `MeteredExchange` names as its export. The schemas list the new carrier.
- hisim-hydrogen-flow-units-c5re (the fuel cell's half of B11): the fuel cell publishes its hydrogen, oxygen and water
  flows in kg/s and its hydrogen port sits on `CurrentHydrogenFlowRate`; `HydrogenConsumptionInWatt` is removed. No
  setup runs the fuel cell, so no result changes; where the cell is run, its `CurrentHydrogenFlowRate`,
  `CurrentOxygenFlowRate` and `CurrentWaterFlowRate` columns are 1/3,600 of their old values.
- The fluid-loop names (owner, 2026-11-07, `roadmap/fluid_loops_spec.md` stage 1a's table): `balance_report.json`
  gets schema `hisim.energy_balance/5`. The list `circuit_faults` is `loop_faults`; a loop end's port entry lists the
  loop's three outputs under `loop` (was `circuit`), and its `output` reads `loop <component>.<mass flow>` (was
  `circuit …`), as its node does in the Sankeys; the fault sentences say "loop" where they said "circuit". No number
  changes.
- D-e of `roadmap/device_location_spec.md` (hisim-device-location-820d.4, §4.3): `lt.EnvironmentNode.OUTDOORS`
  ("outdoors") is replaced by `UNCONVERTED_SUNLIGHT` ("unconverted sunlight"), the sink of a `SOLAR` loss, and
  `HEAT_LOSS_TO_OUTDOORS` ("heat loss to outdoors"), the sink of every other loss (`EnergyPort.default_boundary`).
  The node names in `balance_report.json` and the Sankeys change, no number does; the report schema stays
  `hisim.energy_balance/5`, since a node's name is data, as with the split of `ambient heat` in PR 5a.
- New outputs of §5 (named with their units). No output is renamed, except the transformer's under Q-Q.

### 6.3 What does not change

- The tolerance, the fail-hard rule, the check running in every simulation.
- The meters and the energy manager keep their wiring and outputs; the meters are drawn (Q-J), the energy manager
  is not.

### 6.4 Imbalances already found (each needs its bug bead and fix PR under D3)

| # | Component | Finding | Size (heat-pump twin, 2021, 900 s) | Fix |
|---|---|---|---|---|
| B1 | `Building` | The mass carries its step-average temperature into the next step, so it keeps half of the energy the step's flows put into it | with B2 declared: per step up to 2.56 kW; Σ\|residual\| 4,470 kWh/yr against 19,806 kWh/yr of gains; the run's net only −19.7 kWh because it telescopes; 34,903 of 35,040 steps beyond tolerance (gas twin: 3,280 kWh/yr, 34,876 steps) | carry `θ_m,next` as the state (ISO 13790 and RC_BuildingSimulator do): a model change, results move (the building's response to gains is today as slow as with twice its heat capacity) |
| B2 | `Building` | ISO 13790's gain split leaves `H_tr_w/(9.1 A_t)` of the gains on no node | 46.7 kWh/yr, 0.24 % of the gains | declared as the loss `GainsLostThroughWindowsInWatt`; no result change |
| B3 | `DistrictHeating` without buffer | bills the heat its controller asks for, not what the HDS receives (hisim-energy-sankeys-9uoo.12) | 30.8 kWh/yr (bead) | hisim-pnw7, before PR 3 declares the HDS in the district-heating twin |
| B4 | `ElectricityMeter` in the car twin | read the car's charging from the charge controller's copy (`BatteryChargingPowerToEMS`), which reads the battery's output of the pass before, so in a step the last pass moved the meter billed up to 1.9e-5 W other than the battery took | car twin, 2021 at 900 s: 146 of 35,040 steps, grid import −9.8e-8 kWh/yr (relative 5e-11) | in PR 5b, inseparable from it: the meter reads the battery's charging port by its role and the by-name read goes; KPIs move by at most 5e-11 relative, within the golden tolerance (1e-9) |
| B5 | `dynamic_components` | its energy manager never reads the occupancy's consumption (the setup names an `ElectricityOutput` the occupancy does not publish, and the connection is skipped silently), so it never asks the CHPs for power: they run no step | CHPs 0 kWh in the golden year; their ports close at zero | hisim-dynamic-components-chp-idle-v8mt; no imbalance, the CHPs' balance is exercised only at zero until it lands |
| B6 | `AdvancedElectrolyzer` | its supplier's hydrogen rates give up to 6.2 times more hydrogen than the electricity it uses, beside a stated 400 W waste heat | one step: 1,200 W in, residual −98.6 W; 2,400 W in, 14,976 W of hydrogen, residual −12,976 W | hisim-advanced-electrolyzer-energy-ws1d; no setup runs it, a run that does fails |
| B7 | `HydrogenStorage` | a withdrawal above the discharging rate or above the fill takes hydrogen from the fill and releases none; since Q-P (§4.7) also hydrogen offered above the charging rate or beyond the capacity: it is received on the wire and not stored, the electrolyzer still publishing it (B6) | one step at 900 s: +66.6 kW (above the rate), +40.0 kW (above the fill); 3 kg/h offered at a 2 kg/h rate: +33.3 kW | hisim-hydrogen-tank-drops-hn7k; no setup runs it |
| B8 | `FuelCell` | reads its nominal flow, configured in m³/h, as kg/h (its preset fails its first step); on at or below its minimum power it makes electricity from no hydrogen (a negative loss, not a residual) | preset: IndexError; 4 kW from 0 W of hydrogen | hisim-fuel-cell-hydrogen-flow-q2zc; no setup runs it |
| B9 | `electrolyzer_with_renewables` | the transformer delivers 95 % of the wind whatever its rating, the electrolyzer draws only what it can, and the rest reaches no component; both close, and their electricity ports are unlinked because the electrolyzer reads its load through its controller | second January week at 900 s: delivered 219,343 kWh, drawn 114,925 kWh, 104,418 kWh reach no component | resolved by Q-Q (hisim-component-physics-4g9.69, closed): the transformer delivers at most its rating, now the turbine's 5,000 kW, so no wind is curtailed; the electricity meter reads the delivery and the electrolyzer's draw and exports the difference; the hydrogen meter passes the hydrogen out. The same week: wind 230,888 kWh, received 230,888, delivered 219,343, drawn 114,926, exported 104,421 (imported 3.2), curtailed 0 |
| B10 | `SimpleAirConditioner` | its COP is 0.3 times a Carnot COP between the indoor and the outdoor air, without the lift of evaporator and condenser, and it never cools while the outside is cooler than the room | `simple_air_conditioner_household_building_sizer`, 2021 at 900 s: COP 11.4 to 920, 246.5 kWh of cooling for 8.6 kWh of electricity | hisim-simple-air-conditioner-cop-r4kd; not a residual: the device closes |
| B11 | `Electrolyzer`, `FuelCell`, `SimpleCHP` | their published hydrogen mass flows do not hold the hydrogen their energy ports book: `CurrentHydrogenFlowRate` of the electrolyzer and the fuel cell carries kg/h under a kg/s declaration (3,600 times the hydrogen for a reader that trusts the unit), and `SimpleCHP.FuelDelivered` divides the fuel power by 39.39 kWh/kg, hydrogen's higher heating value, where every port counts the lower, 33.32 kWh/kg | resolved: all three now carry their hydrogen port directly on their flow channel | hisim-hydrogen-flow-units-c5re, hisim-simple-chp-hydrogen-heating-value-hobt; resolved: the electrolyzer's half was fixed under Q-Q, SimpleCHP's under hisim-simple-chp-hydrogen-heating-value-hobt (`FuelDelivered` converts hydrogen by its lower heating value and carries the port), and the fuel cell's under hisim-hydrogen-flow-units-c5re (hydrogen, oxygen and water flows in kg/s, port on `CurrentHydrogenFlowRate`) |

The window opening (Q-E) is not an imbalance of the declared ports: it moves no energy in the model.

## 7. Measured results

Full year 2021 at 900 s, `origin/main` 4ae6eb82, local LoadProfileGenerator (CHR01, couple both at work), Aachen
test reference year; `EXPORT_ENERGY_BALANCE`, all outputs to CSV, 2026-10-19. The building's conductances and heat
capacity were read from the twin's own `Building` (`C_m = 19.998 MJ/K`, `H_ve = 61.8 W/K`, `H_tr_w = 38.0 W/K`,
`H_tr_em = 127.8 W/K`). Values in kWh over the year.

**Today's report.** In both twins the one declared generator closes (heat pump: 15,301.4 in and out, residual 0.0;
condensing gas boiler: 17,182.7, residual 0.0) and 14 components are undeclared.

### 7.1 `household_heatpump_building_sizer`

| Node | In | Out | Loss | Stored | Closes per step today |
|---|---|---|---|---|---|
| ElectricityMeter | PV 26,315.1, grid import 1,708.8, battery discharge 2,506.9 | appliances 4,658.5, heat pump SH 2,537.1, heat pump DHW 1,113.6, battery charge 3,461.3, grid export 18,760.3 | – | – | yes: what it publishes equals what it reads in all 35,040 steps (measured on 2026-10-19 as a derived bus against the meter, the same condition) |
| Battery | 3,461.3 | 2,506.9 | inverter 808.3, cell 157.2 | −11.2 | yes (losses never negative) |
| heat pump | electricity 3,650.7, ambient 11,650.6 | SH 11,980.4, DHW 3,321.0 | – | – | yes (declared today) |
| buffer | 11,980.4 | to HDS 11,408.2 | standby 575.1 | −2.8 | yes, 0 steps beyond tolerance; both circuits agree with their other end in every step |
| hot-water tank | 3,321.0 | drawn at the taps 3,037.3 | standby 286.2 | −2.5 | yes (unmet hot water 6.8, not a flow) |
| HDS | circuit 11,408.2 | to the building 11,408.2 | – | – | yes |
| occupancy | electricity 4,658.5, body heat 1,689.6 | device gains 2,886.7, body heat 1,689.6 | not released indoors 1,771.8 | – | yes, by its definition |
| Building | HDS 11,408.2, internal 4,576.3, solar 3,821.6 | – | ventilation 5,662.6, windows and doors 3,315.4, opaque 10,820.7, gains through windows 46.7 | step equation −39.4; persistent −19.7 | with B2 declared and the step's own stored change: yes, 0.0000 W; with the persistent change: no (B1) |

Sources of the connected diagram: sun 3,821.6 (windows; PV's sun input depends on Q-D), PV 26,315.1, ambient heat
11,650.6, grid import 1,708.8, body heat 1,689.6. Sinks: grid export 18,760.3, outdoors (since D-e of `roadmap/device_location_spec.md` "heat loss to outdoors"; building 19,845.4, tanks
861.3, battery 965.5, appliances not released 1,771.8), hot water drawn 3,037.3.

### 7.2 `household_gas_building_sizer`

| Node | In | Out | Loss | Stored | Closes per step today |
|---|---|---|---|---|---|
| ElectricityMeter | PV 26,315.1, grid import 511.4, battery discharge 1,928.0 | appliances 4,658.5, battery charge 2,670.6, grid export 21,425.4 | – | – | yes, in every step |
| Battery | 2,670.6 | 1,928.0 | inverter 633.5, cell 118.7 | −9.6 | yes |
| gas boiler | natural gas 17,182.7 | SH 10,903.4, DHW 3,312.1 | combustion 2,967.2 | – | yes (declared today) |
| buffer | 10,903.4 | to HDS 10,733.3 | standby 171.3 (negative in some steps, min −9.9 W) | −1.2 | yes |
| hot-water tank | 3,312.1 | drawn at the taps 3,044.2 | standby 265.5 | +2.4 | yes |
| HDS | 10,733.3 | to the building 10,733.3 | – | – | yes |
| occupancy | as in 7.1 | as in 7.1 | 1,771.8 | – | yes |
| Building | HDS 10,733.3, internal 4,576.3, solar 3,821.6 | – | ventilation 5,463.4, windows and doors 3,202.7, opaque 10,457.9, gains through windows 46.7 | step equation −39.5; persistent −19.7 | as in 7.1; B1 Σ\|residual\| 3,280 kWh/yr |

So, of everything the complete diagram of these two twins would show, only the building does not close; the
hydronic chain closes per step since hydronic stage D (#1011, #1035), and the electricity meter publishes what it
reads in every step once the electricity devices declare their ports.

## 8. Open questions

**Decided by the owner on 2026-10-19 (interview on this spec)** — they override the recommendations below where they differ:

| Question | Decision |
|---|---|
| Q-B exemption list | (a) exempt by kind plus a class attribute stating the reason, enforced by a `base` test (no objection) |
| Q-D where the PV starts | (a) at the sun: irradiance on the modules as a boundary flow, the conversion loss as a loss branch |
| Q-E window opening | neither option: window opening needs a proper ventilation model with an adjustable air-exchange rate (open windows do not make the indoor air equal the outdoor air without strong wind or fans). Bead hisim-opxv (P2). Until it lands, the Sankey draws no window flow. |
| Q-F tanks' standby losses | outdoors as modelled today (the tank in an unheated cellar); configurable later, bead hisim-af8m (P3 feature) |
| Q-G room heat | (a) the new carrier `ROOM_HEAT` |
| Q-H when the meter check fails the run (2026-10-20) | it is always computed and written to the report, and fails the run only once no component is undeclared; until then the report says `enforced: false` and why (built in PR 1, #1086). From PR 6 on undeclared components fail the run anyway, so the check is then always enforced. Under Q-J it applies to both meter findings: a meter that publishes other than it reads, and an unmetered port |
| Q-I static Sankey images for the PDF report (2026-10-20) | a P3 bead: PNG/SVG export of the connected diagram, after PR 6 and preferably with the arrow renderer (hisim-energy-sankeys-9uoo.19) |
| Q-J no bus; meters are nodes and follow their wiring (2026-10-20) | "HiSim explicitly does not use buses as a concept, since they bring a whole host of problems." The house electricity bus of the first D1 is removed with its derived residual: it closed by construction, so electricity a port got wrong or missed vanished into grid import or export. And: "verifying if all the electricity is metered is a really good check", so D1 is revised for meters: every meter is a node under its own name, between its boundary node and the devices whose flows it reads through explicit connections, traced through exempt controllers (§4.3); grid import and export are the meter's published outputs; per step what a meter publishes equals what it reads, a gap is a red `unaccounted` flow at the meter and a failing entry; every metered port passes a meter, or it is an `unmetered` finding. Both findings follow Q-H. Controllers stay exempt and are never nodes. Built in PR 1 (#1086). Follow-up answers the same day: a meter keeps its component name as its label; a residual (component, meter or transfer) is drawn only beyond the tolerance and always listed in the report; the setups that buy a carrier without a meter get one in hisim-meter-bought-carriers-lyfl, not in PR 1 |
| Q-K the car battery's electricity to the car (2026-10-27) | "a separate carrier instead" of a flag on the port that would exempt it from the meter: the electricity that flows from the car battery into the car, past every meter, is booked under the carrier `VEHICLE_ELECTRICITY`, which the electricity meter never reads (it reads only `ELECTRICITY`). The battery's discharge is its `PRODUCTION` port, the car's battery input its `CONSUMPTION` port (an input port, D9 of `roadmap/fluid_loops_spec.md`). Built in PR 5b |
| Q-L the energy a car drives with (2026-10-27) | kept as built in PR 5b: the carrier `DRIVING` and the boundary node `lt.EnvironmentNode.DRIVING` ("driving"); the electric car's `ElectricityOutput` is its `PRODUCTION` port to that node, and a diesel car's `DrivingPowerInWatt` is the same port (hisim-diesel-car-ports-q3v8) |
| Q-R a car's diesel (2026-12-26, hisim-diesel-car-ports-q3v8) | option (a), a carrier of its own that no meter reads, as the car battery's electricity to the car (Q-K): a car's diesel is bought at a filling station, so it is booked under `VEHICLE_DIESEL` and comes from `diesel supply`; a setup with a diesel car needs no `FuelMeter` for it. Not taken: (b) a `FuelMeter` in every setup with a diesel car |
| Q-M the outside air as a device's source and sink (2026-10-28) | "Separate source and sink nodes": heat a device takes from the outside air while heating comes from the boundary node `ambient heat source` (`lt.EnvironmentNode.AMBIENT_HEAT_SOURCE`, the former `ambient heat`), heat it rejects to the outside air while cooling goes to `ambient heat sink` (`AMBIENT_HEAT_SINK`), so the Sankey draws the one left and the other right. `EnergyPort.default_boundary` gives an ambient-heat `CONSUMPTION` port the source and a `PRODUCTION` port the sink: the `HeatFromAmbientInWatt` and `HeatToAmbientInWatt` of `GenericHeatPump`, `AirConditioner`, `SimpleAirConditioner` and `IdealizedElectricHeater`, and `MoreAdvancedHeatPumpHPLib.ThermalPowerFromEnvironment` (#871), which booked the heat it rejects while cooling as negative intake from the source until hisim-hplib-cooling-rejection-node-q4m7 split it into `HeatFromAmbientInWatt`, `HeatToAmbientInWatt` and `ElectricityLostInWatt`. Built in PR 5a; no number changes (bead hisim-heat-cooling-port-choices-w2nj) |
| Q-N the idealized electric heater's electricity (2026-10-28) | "Keep electricity = heat": it heats with as much electricity (`ElectricityConsumptionInWatt`, a resistance heater without losses) and cools without electricity, as built in PR 5a; no meter reads it in the tests that run it, which PR 6 has to settle when it enforces unmetered ports |
| Q-Q `electrolyzer_with_renewables`' wind and surplus (2026-10-28, hisim-component-physics-4g9.69) | option (b), "grid-connected": the transformer and rectifier delivers up to its rating; what the electrolyzer does not take is exported to the grid through an electricity meter, which reads the transformer's delivery and the electrolyzer's draw by their roles. Built with these choices of the implementing change: the series is a wind turbine's electricity, the new carrier `WIND_ELECTRICITY` from the new boundary node `wind turbine`, booked on the transformer's received port (`TransformerConfig.received_carrier`); the wind beyond what the transformer can carry at its rating is curtailed (published as `CurtailedInputInWatt`, no port: never generated); the transformer publishes in W; the electrolyzer's hydrogen leaves through a hydrogen `GasMeter` with an export output (`GasToGridInWattHour`, node "hydrogen export"), on its mass flow in kg/s (the electrolyzer's half of B11). Rating (2026-10-28, "Rate transformer at 5 MW"): the setup rates the transformer at the wind turbine's 5,000 kW, the peak of its series, instead of the electrolyzer's 1,028 kW maximum load, so no wind is curtailed and all of it reaches the grid connection; the curtailment stays in the transformer for an undersized unit. Its investment cost and embodied CO2 scale with the rating, about 4.9 times (150 EUR/kW: 750,000 EUR instead of 154,234 EUR). Year 2021 at 900 s: wind 10,847,997 kWh, received 10,847,997, curtailed 0 (in every step), delivered 10,305,597, transformer loss 542,400, electrolyzer 5,272,972 (its loss 2,067,061), exported 5,033,067, imported 442, hydrogen 3,205,911 kWh (96,211 kg) |
| Q-O the ground collector's heat (2026-10-28) | "Separate 'heat source' node", as §5.5 first proposed: `SimpleHeatSource` takes the heat it gives its brine from the boundary node `heat source` (`lt.EnvironmentNode.HEAT_SOURCE`), and heat the returning brine gives back goes to the same node, both named on its ports; not the outside air's `ambient heat source`. The brine loop keeps the carrier `AMBIENT_HEAT`: the carrier says what the loop carries, environmental heat for a heat pump to lift, the node where it comes from, so a heat pump reading the loop books ambient heat as the air-source one does. Built in PR 5a |


- **Q-B. Where the exemption list lives.** A component is exempt either by kind or by a reason. (a) *Kind plus a
  class attribute*: controllers and meters are exempt by `ComponentKinds.of`; every other component that declares no
  port states `ENERGY_PORTS_EXEMPT_BECAUSE: ClassVar[str]` on its own class, and a `base` test instantiating no run
  walks every component class and refuses a physics class or a data source with neither ports nor the attribute.
  The class states it about itself (a black box), and a new component cannot slip through. (b) *One central file*,
  `hisim/postprocessing/energy_balance/exempt_components.yaml`, class name to reason, read by the check and kept
  honest by a test, like RenoVisor's `not_implemented_yet.yaml`; one place to review, but the knowledge sits away
  from the class. (c) *Kind only*: every physics component and data source must declare, the helpers too (SumBuilder
  would declare pass-through ports, Weather none and fail): no list at all, but ports with no meaning.
  Recommendation: (a). Bead: to be filed with the decision (`owner-decision`).
- **Q-D. Where the PV system starts.** (a) *At the sun*: PV declares the irradiance on its modules times their
  area as `SOLAR` `IN` and module plus inverter loss, like the solar collector does today; at about 20 % module
  efficiency the sun into PV is roughly five times its 26,315 kWh of electricity and the widest band of the diagram.
  Costs the plane-of-array irradiance in the PV series (cache key changes, no KPI moves). (b) *At its electricity*:
  PV is a source of the meter; no sun edge for PV, the narrowest diagram; inconsistent with the collector and the
  heat pump's ambient heat, which start at the environment. (c) *At its DC output* with the inverter loss only:
  between the two, needs the DC power from pvlib. Recommendation: (a), for one rule for every converter of
  environmental energy; the electricity filter shows PV without its sun.
- **Q-E. The window opening.** Today it overwrites the published air temperature (up to 7.96 K in 1,986 steps of
  the heat-pump year) and removes no heat. (a) Draw nothing for it now (it moves no energy in the model) and file a
  bug bead to model airing as an extra ventilation conductance inside the solve, so the heat leaves through
  `VentilationLossInWatt`; that fix moves summer results. (b) Book the heat the lower air temperature implies as a
  ventilation loss without changing the solver: the building would not close (refused by D3). (c) Leave it as it is
  and document that airing only shapes the reported temperature. Recommendation: (a).
- **Q-F. Where the tanks' standby losses go.** The model sends them nowhere; they leave the system. (a) Draw them to
  `outdoors`, as modelled (861 kWh a year in the heat-pump twin, 437 kWh in the gas twin).
  (b) Add them to the building's internal gains when the tank stands in the heated zone, a model change with its
  own bead. Recommendation: (a) now; (b) only as its own decision.
- **Q-G. The carrier of heat inside the zone.** (a) A new carrier `ROOM_HEAT` for internal gains, the building's
  losses and its thermal mass, so the space-heating filter shows the heating chain up to the building and nothing
  else. (b) Reuse `SPACE_HEATING_HEAT` for all of it: no new carrier, but the space-heating filter then also shows
  body heat and appliance gains, and the building's losses, which the heating system covers only in part.
  Recommendation: (a).

## 9. Pull requests

One PR per device group, stacked (AGENTS.md); each declares its group, runs the balance on the recorded twins the
group touches (the week of `test_energy_balance_generators.py` in CI, the full year at 900 s in the PR description),
and either closes or lists each imbalance with a bug bead and a fix PR below it in the stack (D3). Each closes its
beads in its own branch.

| PR | Scope | Tests | Goldens | Beads closed |
|---|---|---|---|---|
| 0 | This spec, the note on hisim-energy-sankeys-9uoo.18, bead hisim-energy-sankeys-9uoo.19 | – | none | – |
| 1 | The graph model of §4: exempt controllers are never peers, the meters as nodes with their check and the unmetered ports (§4.3, §4.4, Q-J), carrier defaults, the boundary, loss and storage nodes, `ROOM_HEAT`, the new environment nodes, links coloured by carrier, `overall` as the connected diagram, per-carrier views as filters, report schema 2. Re-points the built generators' fuel and electricity ports (§5.2). | `base`: `tests/test_energy_balance.py` gains graph tests on hand-built port sets (a device the meter reads links to it, also through an exempt controller; grid import and export are the meter's outputs; a meter publishing other than it reads has an `unaccounted` flow and fails, or is reported while a component is undeclared; an unmetered bought-carrier port is reported, then fails; exempt peer skipped, unlinked reported). `extendedbase2`: `tests/test_energy_balance_generators.py`'s expected links change (`natural gas supply` → `GasMeter` → boiler instead of `undeclared: GasMeter`, `ElectricityMeter` instead of the energy manager). | none | hisim-energy-sankeys-9uoo.18 (as decided by D1, D2, D4, Q-J); hisim-energy-sankeys-9uoo.1, .2, .4, .9 confirmed built (below) |
| 2 | Electricity devices: PV, battery, occupancy (§5.3), linked to the electricity meter through the energy manager; the electricity meter check (the electricity part of hisim-energy-sankeys-9uoo.8). | `extendedbase2`, new `tests/test_energy_balance_electricity.py`: the heat-pump and gas twins, second January week at 900 s: PV, battery and occupancy close, the electricity meter publishes what it reads in every step. | none (new outputs only) | – (hisim-energy-sankeys-9uoo.5 closes with PR 5b) |
| 3 | Water storages and HDS as `HydronicPort` circuits, the generators' circuit ends with them (§5.1) = hydronic stage E. Needs hisim-pnw7 (B3) merged for the district-heating twin. | `extendedbase2`, `tests/test_energy_balance_storages.py`: buffer, tank, HDS and every circuit close per step in the gas, heat-pump, solar and district-heating twins; `tests/test_energy_port_hydronic.py` gains the pairing rules (one reader, both ends). | none | hisim-energy-sankeys-9uoo.3, hisim-hydronics-fxix.6 |
| 4a | Fix B1: the building carries `θ_m,next` as its mass state. | `base`: the step's mass equation and the carried state agree (`C_m Δθ` of the state equals the flows' net). | re-bless all household twins; KPI deltas; renovisorissues heads-up | B1's bug bead |
| 4 | The building's ports (§5.4), including B2 as a declared loss. | `extendedbase2`, `tests/test_energy_balance_building.py`: the building closes per step in the heat-pump and gas twins, a January and a July week (heating, solar gains, window opening). | none | hisim-energy-sankeys-9uoo.6 |
| 5a | Other heat and cooling devices: `GenericHeatPump`, `AirConditioner`, `SimpleAirConditioner`, `IdealizedElectricHeater`, `SimpleHeatSource`. | `extendedbase2`: `basic_household`, `air_conditioned_house`, `simple_air_conditioner_household_building_sizer` close, a January and a July week (`tests/test_energy_balance_heat_and_cooling.py`); `base`: one step of each class (`tests/test_energy_ports_heat_and_cooling.py`). | none | – (hisim-i7yq's view needs hisim-energy-sankeys-9uoo.17 too); files B10 |
| 5b | Car and car battery; `L1Controller` exempt. | `extendedbase2`: `household_heatpump_car_building_sizer` closes, the car's charging is read by the electricity meter. | none | hisim-energy-sankeys-9uoo.5 |
| 5c | Hydrogen and CHP: electrolyzers, hydrogen storage, fuel cell, both CHPs, transformer. | `extendedbase2`: `dynamic_components`, `electrolyzer_with_renewables` close (`tests/test_energy_balance_hydrogen.py`); `base`: one step of each class (`tests/test_energy_ports_hydrogen_and_chp.py`). | none | – (hisim-svh4's view follows, after hisim-hydrogen-transfer-links-m4tx); files B5 to B8, measures B9 |
| 5c-Q-P | Ports on fuels' mass flows (§4.7, Q-P): the contract, the advanced electrolyzer's `HydrogenOutput`, the tank's `ChargingHydrogenAmount`, the CHP's `GasDemandReal`, the SimpleCHP's `FuelDelivered` (kg/s by the lower heating value for hydrogen, Wh for natural gas; `FuelConsumptionInWatt` removed); four W copies removed. | `base`: the contract and a wired electrolyzer and tank linking and closing through one wire (`tests/test_energy_balance.py`), one step of each class with its input ports (`tests/test_energy_ports_hydrogen_and_chp.py`); `extendedbase2`: `tests/test_energy_balance_hydrogen.py`. | none (both setups' week bit-identical apart from the removed columns) | – (hisim-hydrogen-transfer-links-m4tx keeps the CHP's heat); hisim-simple-chp-hydrogen-heating-value-hobt (B11) |
| 5c-Q-Q | `electrolyzer_with_renewables` grid-connected (Q-Q, B9): the transformer's rating and W outputs, the setup's transformer rated at the turbine's 5,000 kW (no curtailment), the wind electricity carrier and node, the electricity and hydrogen meters, the electrolyzer's flows in kg/s. | `base`: `tests/test_transformer_rectifier.py`, `tests/test_gas_meter.py`, `tests/test_energy_ports_hydrogen_and_chp.py`; `extendedbase2`: `tests/test_energy_balance_hydrogen.py` (no port unmetered or unlinked, both meters agree). | `electrolyzer_with_renewables` moves (owner accepted) | hisim-component-physics-4g9.69 |
| 5d | The exemptions (Q-B), the example template's port, the `base` test that every component is declared or exempt. | `base`: walk every component class. | none | hisim-energy-sankeys-9uoo.7 |
| 6 | System balance and acceptance: undeclared physics and unlinked ports fail the run, so every meter check and the unmetered ports are enforced (§4.4), the acceptance test. | `extendedbase2`, `tests/test_complete_energy_sankeys.py`: heat-pump and gas twin, a week: no `undeclared` node, `unaccounted` within tolerance, every meter publishes what it reads, no unmetered port. The full year of every golden setup runs in `golden-year.yml` with the check on. | none | hisim-energy-sankeys-9uoo.8, hisim-energy-sankeys-9uoo.10, hisim-energy-sankeys-9uoo.11, hisim-mzft (after the owner has reviewed one twin per heating system) |

Order: PR 1 first, because every later PR's links resolve through it. PR 2 before PR 4, because the building's
internal gains come from the occupancy. PR 3 before PR 4, because the building's heat comes from the HDS. The
special views `cooling_subsystem` (hisim-i7yq), `hydrogen_subsystem` (hisim-svh4) and `mobility` (hisim-cw22) are
explicit multi-carrier views beside the carrier filters (§4.5). The arrow renderer (hisim-energy-sankeys-9uoo.19, D4) comes after PR 6.

**Foundation beads already built** (checked on 4ae6eb82):

- hisim-energy-sankeys-9uoo.1 (the contract): `hisim/contracts/energy_ports.py` (`EnergyPort` with role, carrier and peer; originally also `HydronicPort`, since replaced by `FluidLoop` / `FluidLoopChannel`),
  `lt.EnergyRole` and `lt.EnergyBalanceCarrier` with every carrier the bead names plus diesel and cooling,
  `Component.add_output(energy_port=...)` with unit validation; #870.
- hisim-energy-sankeys-9uoo.2 (the check): `hisim/postprocessing/energy_balance/check.py` computes the residual per component and
  step with the owner's tolerance, runs in every simulation (`PostProcessor.check_energy_balance`), lists every
  failing component and link in one error rather than stopping at the first, and writes `balance_report.json`
  (`export.py`); #870.
- hisim-energy-sankeys-9uoo.4 (the generators): boiler, heat pump, district heating, electric heating and solar thermal declare
  their ports and close, `tests/test_energy_balance_generators.py`; #871. PR 1 re-points their fuel and
  electricity peers (D1), which is new work, not a reopening.
- hisim-energy-sankeys-9uoo.9 (the Sankeys): `sankey.py` writes one diagram per carrier plus `overall`, the red `unaccounted` and
  grey `undeclared` nodes, under `PostProcessingOptions.EXPORT_ENERGY_BALANCE`; #870, numbers on the nodes since
  #1019. D2 replaces the per-carrier diagrams by the connected graph in PR 1, under hisim-energy-sankeys-9uoo.18.

hisim-energy-sankeys-9uoo.11 (CI fails on an imbalance) is met by construction once everything declares: the check fails the run,
and `golden-year.yml` runs every golden setup for a year; it closes with PR 6.

## 10. Beads

Epic hisim-energy-sankeys-9uoo, acceptance hisim-mzft.

| Bead | Content | PR |
|---|---|---|
| hisim-energy-sankeys-9uoo.18 (P1) | D1, D2 recorded; colours by carrier, electricity from its physical source | 1 |
| hisim-energy-sankeys-9uoo.19 (P3) | The arrow-style renderer (D4) | after 6 |
| hisim-sankey-readability-8e20 (P2) | The drawing of a view (D4 amendment, §4.8): solar netted in `overall`, empty flows left out, small nodes merged, one-line labels; then node columns and a storage node of its own if labels still overlap | – |
| hisim-energy-sankeys-9uoo.3 (P1), hisim-hydronics-fxix.6 | Storages and HDS, hydronic stage E | 3 |
| hisim-energy-sankeys-9uoo.5 (P1) | Electricity devices | 2, 5b |
| hisim-energy-sankeys-9uoo.6 (P1) | The building | 4 (4a first) |
| hisim-energy-sankeys-9uoo.7 (P1) | The rest, exemptions | 5a to 5d |
| hisim-energy-sankeys-9uoo.8 (P1) | System balance per carrier | 2 (electricity), 6 |
| hisim-energy-sankeys-9uoo.10, .11 (P1) | Sweep, CI | 6 |
| hisim-energy-sankeys-9uoo.12 (P1), hisim-pnw7 | District heating without buffer (B3) | before 3 |
| hisim-energy-sankeys-9uoo.17 (P1) | Cooling into a buffer | hydronic stage F, before hisim-i7yq |
| hisim-mzft (P1) | Acceptance | 6 |
| hisim-meter-bought-carriers-lyfl (P2) | Every setup that buys a carrier meters it: `gas_boiler_household`, `dynamic_components`, `simple_air_conditioner_household_building_sizer` (and `.grouped`), `electrolyzer_with_renewables` (Q-J) | before 6 |
| to file with PR 4a | B1, the building's mass state | 4a |
| to file with the decision | Q-B, Q-D, Q-E, Q-F, Q-G (`owner-decision`) | – |

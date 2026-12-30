# Component design principles

What every HiSim component follows, so that each one can be improved on its own -- a stratified tank, a dynamic
heat pump, a new controller -- without breaking the others. New components follow these rules, reviews check
them, and a component that breaks one gets a bead. Agreed with the owner on 2026-10-10.

## A. Component kinds

Every component is exactly one of four kinds; controllers come in two levels. A component class states its kind
by inheriting the one matching base class from `hisim/component.py`: `DataSourceComponent`, `PhysicsComponent`,
`L1ControllerComponent`, `L2ControllerComponent` or `MeterComponent` (for example
`class ElectricityMeter(DynamicComponent, MeterComponent)`). The class is the declaration; the simulator refuses a
component whose class inherits none or more than one.

| Kind | Examples | Reads | Sends | Decides |
|---|---|---|---|---|
| Data source | weather, CSV loader, LPG connector | nothing from other components | data, to anyone | nothing |
| Physics | heat pump, boiler, storage tank, building, heat distribution, PV, battery | data sources, port quantities of the physics it is connected to, commands of its L1 controller; never an L2 signal, except the one listed exception below (the `Building`'s read of the room thermostat's band and the heating curve's season) | port quantities to the physics it is connected to; sensor values | nothing; it only enforces its own physical and safety limits, including minimum run and idle times (device protection) |
| L1 controller | heat pump controller, boiler controller, heat distribution controller, window controller | data sources, sensor values of physics, signals of L2 controllers | commands to exactly one device | on/off, mode, set point and run fraction of its device |
| L2 controller | energy management system, PtX energy management, heating curve, room thermostat | anything except meters | incentive signals to L1 controllers, never to a device | coordination between devices: priorities, prices, set-point shifts; the room band (`RoomThermostat`) |
| Meter | electricity, gas, heat and fuel meters | port quantities of physics | reports for KPIs and post-processing; nothing in the simulation reads a meter, except the listed exceptions of bead hisim-repo-cleanup-o6a.22 | nothing; it never acts on what it reads |

- A data source does not react to the simulation: its outputs for a step are the same in every iteration.
- A command to a device comes only from an L1 controller, and every device has exactly one L1 controller, which
  decides between all its services (a heat pump's space heating and hot water are modes of one controller). An
  L2 controller only changes what an L1 controller aims for; how the device responds within its limits is the
  L1 controller's decision.
- A set point several L1 controllers share, such as the heating curve's supply temperature, comes from an L2
  controller, never from one L1 controller to another.
- The room band (heating and cooling set point, in °C) is owned by the one `RoomThermostat` (L2) of a Building; the
  energy manager's raise and the night setback shift it there, and every L1 controller that decides on a room temperature
  reads the effective band from it. No L1 controller owns a room set point.
- No L2 signal reaches a physics component, with one exception that stays: the `Building` works out its theoretical
  demand, the heat an ideal heating or cooling device would have to deliver to hold the room at its set temperature. It
  needs the solved step and the walls and air of the building, which no other component may know, so it is worked out
  there, as a figure for the report and the KPIs that no device follows. For it the `Building` reads the `RoomThermostat`'s
  effective band and the `HeatingCurveController`'s `HeatingSeason`, which decides whether the demand heats or cools. It
  also still reads the configured band for its comfort KPIs and report; that use ends when they read the thermostat's
  published columns (B11, bead hisim-building-band-exception-b896).
- The occupants who open the windows are an L1 controller, the `WindowController`: it reads the room, the weather, the
  thermostat's effective band and the season, and sends the `Building` the share of the step the windows are open. The
  building computes the air exchange and its heat. The `WindowController` is no L2 controller, because it commands a device, the windows.
- Minimum run and idle times protect the device, so physics enforces them, like a maximum temperature. A
  controller may hold stricter times of its own.
- Nothing in the simulation reads a meter, except the listed exceptions of bead hisim-repo-cleanup-o6a.22 (for example
  `GenericHeatPumpController` reading `ElectricityMeter.ElectricityAvailable`, hisim-gpim). A controller that needs
  a balance, such as the energy manager's grid balance, sums the physics ports itself; the meter sums them
  independently for the bill.
- The simulator evaluates a pass kind by kind: data sources, L2 controllers, L1 controllers, physics, meters
  (`EvaluationOrder.KINDS`). Within one kind the components keep the order they were added in, except
  that an L2 controller goes after the L2 controllers it reads, and every device an L1 controller commands goes
  before the other physics that controller reads (`hisim/evaluation_order.py`). Components that require one another
  first in a cycle are placed as one block, in the order added, where the first of them would go, and the simulator
  warns of the cycle; so an ordering rule is broken only between the members of a cycle. An L2 signal read by
  another L2 controller, such as the energy manager's raise the heating curve applies, thus reaches the reader in
  the same pass; a command reaches its device in the same pass, and the device's answer reaches the controller in the
  next pass together with the answer of the store it charges. An L2 output read by a physics component, such as the
  Building's read of the room thermostat's band and the heating curve's season under the listed exception, does not
  make that component a device of anyone: the device rule concerns L1 outputs only.

## B. Principles

1. **A component is a black box.** Others see it only through its wired inputs and outputs (and, at
   configuration time, through the sizing contributions it declares). No component imports another's model to
   compute with, reads its config or state, or bypasses the wiring through side channels.
2. **Interfaces carry port quantities, not model internals.** Allowed: mass flows, temperatures at a defined
   port or sensor, heat and power, on/off and mode signals, set points and incentive signals. Not allowed: model
   coefficients of another component (slopes, UA, heat capacity, time constants), linearisations, "what if"
   quantities that assume a model form. Test: would the output still mean the same with a more detailed model
   behind it, for example a stratified tank with ten layers?
3. **Each kind keeps to its role (A).** Physics simulates and never decides. An L1 controller decides for its one
   device. An L2 controller coordinates only through signals to L1 controllers. A meter reads and never acts. A
   priority between devices is therefore either static configuration of the L1 controllers (for example
   different set points) or a signal of an L2 controller, never physics.
4. **Every quantity has one owner.** The set point belongs to its controller; everyone else reads it from the
   controller's output instead of keeping a copy. At a port, sender and receiver book the same energy. A fluid loop
   is a named loop with one declared pump owner and one declared supplier; every other member passes the flow through
   unchanged, every member books the heat its own flow and temperatures carry, and a check after the run verifies
   both. Each member tags its four channels of the loop, flow and temperature in and out (`fluid_loop=` on
   `add_input`/`add_output`, stating whether it supplies and whether it pumps), and the build finds the loop through
   the wiring (`roadmap/fluid_loops_spec.md`).
5. **Components are safe to iterate.** `i_simulate` is a function of the inputs and the saved state. A pass works out
   the state the step would end in; only `i_save_state` makes it the state the next step starts from. A converged step
   does not depend on the order the components are evaluated in.
   From the 13th pass of a step on the simulator forces it (`force_convergence`). Physics then calculates as in every
   other pass. A controller with a memory holds the decision of its last unforced pass, and the state it saves is the one
   that belongs to what it published. `ExplicitStateController` does both, so a new controller with a memory uses it. One
   controller differs: the solar pump's controller holds what its collector last ran. A controller without a memory has
   nothing to hold: it may calculate as in every other pass or keep its outputs. A component that returned early after
   its restore would keep its outputs but lose the state of the step.
   Written exceptions, agreed with the owner on 2026-12-27: above `part_load_above_seconds` the `HeatDistribution`
   rescales the part-load ratio its controller requests with its own result of the pass before
   (`PartLoadCommand.draw_budget_in_watt`), which keeps the buffer at its lowest temperature while the valve still
   moves and leaves a settled step unchanged; every controller with a `PiThermostatValve` searches for the valve's opening
   from pass to pass, beginning at the last opening in the same direction (or 0 when the direction changes); and the classes listed in
   `tests/test_component_iteration_safety.py`, those controllers among them, carry something from pass to pass, each with a
   task that looks for a way without it. No other new class joins them without the owner's agreement.
6. **The step length is the component's own business.** A component behaves the same at every step length. A
   coarse-step adaptation stays inside the component, switches on above `part_load_above_seconds`, and 60 s is
   the reference without any adaptation.
7. **Shared mechanisms stay generic.** Helpers such as `MixedNode.step` or the part-load iteration know nothing
   about a particular component.
8. **Units are in the names** (AGENTS.md, "Guidelines for coding").
9. **Fixed input series go through the preparation phase, never side channels.** A component that computes from
   fixed inputs or another component's precomputed series (as the PV system does from the weather's) declares a
   preparation step (`PREPARATION_STEPS`, `roadmap/preparation_phase_spec.md` §4.2) and reads the finished result from
   `self.prepared_series` in `i_prepare_simulation`. Static parameters shared across components go through sizing
   contributions (`SIZING_CONTRIBUTIONS`); any value that changes from step to step goes through a wired port.
10. **One sign convention per port kind.** Every port kind has one sign convention, stated in its output's
    description (for example: positive means energy into the component). A signed net value never goes into an
    output whose name means one direction ("production", "consumption"). Existing outputs are aligned when they
    are next touched.
11. **A component's KPIs come from its own outputs and its own configuration.** A KPI does not re-derive another
    component's physics or repeat its constants; it reads that component's outputs or KPIs instead.
12. **A port does not name the device at its other end.** The building offers heat to its room air, not an input for an
    air conditioner. Where the number or the kind of partners varies, the port is a tagged channel
    (`DynamicConnectionChannel`, `InandOutputType`), and a second or another device connects without a change here.
13. **One job, one mechanism.** Before a component gets a way of its own to find partners, size itself, share a loop or
    book energy, look for the general one: tagged channels, energy ports, fluid loops, sizing contributions,
    `hisim/subcomponents/`, the assemblies. If the general one falls short, extend it.
14. **A generic device describes its kind, not one product.** Values called generic, standard, typical or default come from
    several makers or from a standard, and the source says which. A real product keeps its own data and its own size: it
    is not scaled or mixed with another one under its name. Neighbouring sizes of a generic device do not jump, because the
    device has no reason to.

### Six changes to try on a design

A bad design runs, closes its balance and passes its tests. It shows when the next person needs a second device or another
maker. So before building a component or a port, and again in the review, try these six changes and name
what would have to change in *other* components. The right answer is: nothing.

1. **A second one.** The house gets two of these devices.
2. **Another kind.** A device that does the same job in another way takes its place, for example a fan coil instead of an
   air conditioner.
3. **A second room.** The building gets several zones that influence each other. The device needs to know its zone,
   nothing more.
4. **Another model behind the port.** The building, the tank or the grid is no longer linear, or is a measured series.
5. **Another maker.** No number of one product is used for another.
6. **The real thing.** A real thermostat, valve or inverter knows its sensors, its set points and its own device. A controller
   that needs more, or that works out how the room answers to a watt, is wrong, also when it learns that by itself.

A design that holds only for one zone, one device or one step length says so in its docstring or spec.

## C. Subcomponents

A **subcomponent** is a plain class that models part of a device's behaviour: a burner's modulation band, a
boiler's circulation pump, a collector's efficiency curve, an emitter's design point. Agreed with the owner on
2026-10-23 (bead hisim-repo-cleanup-o6a.28).

- **Used inside a component.** A component builds its subcomponents from its own configuration and calls them in
  its own code, in `i_simulate` and its helpers. A subcomponent has no ports and no lifecycle, and the simulator
  never sees it, so it costs no convergence pass. It is tested alone, without building a simulation.
- **Hierarchy: assembly -> component -> subcomponent.** An assembly wires components, a component owns its
  subcomponents. A subcomponent never holds or calls a component.
- **Classes are shared, instances are not.** Any component may use a subcomponent class: one pump class
  (`FixedLiftPump`) serves the solar collector and district heating's hot water. Each component
  builds its own instances; an instance is never reachable from two components. Two components that must agree on
  a value do so through the same configuration value, a sizing rule or a port, never through a shared object.
- **Marked.** Every subcomponent class inherits `hisim.subcomponents.base.Subcomponent`, a marker without behaviour.
  `tests/subcomponents/` checks that no subcomponent is also a component and that no instance is shared.
- **Location.** A component is one file in `hisim/components/`, or a folder there with all its files; `__init__.py`
  exports the component under the folder's name (`generic_boiler/`). A part that a single component uses stays in the
  component's file, or in a file of its own in the component's folder. A subcomponent moves into the package
  `hisim/subcomponents/` when a second component uses it. `tests/test_subcomponent_import_lint.py` refuses a module in
  `hisim/subcomponents/` that fewer than two components use (components in one file, and files in one component folder,
  count as one component) and refuses any non-component file or folder (other than `shared/`) lying loose directly in
  `hisim/components/`; it does not look for a shared subcomponent kept inside a component folder. `hisim/hydronics.py` stays where it is: plain physics
  functions and constants that subcomponents use.
- **Imports.** A module in `hisim/subcomponents/` imports only the standard library, numpy, `hisim.config`,
  `hisim.hydronics`, `hisim.loadtypes`, `hisim.units` and other subcomponent modules; never `hisim.component`,
  `hisim.components`, the simulator, post-processing, `hisim.energy_system` or `hisim.renovisor`. A file
  of its own beside the component may import more, for example another file of the same device, but neither
  `hisim.component` nor a module that defines a component, nor the simulator, post-processing, `hisim.energy_system`
  or `hisim.renovisor`. `tests/test_subcomponent_import_lint.py` checks both.
- **Not a sizing law.** A sizing law (`hisim/config/laws.py`: `SizingLaw`, the `*_LAW` constants) says how a
  configuration value follows from the surrounding system before the run. It is a different concept and keeps its
  name.
- **Not every helper class is a subcomponent.** Per-step results (`BoilerFiring`, `PumpOperatingPoint`,
  `CompressorResult`), state records (`HotWaterPriorityTimer`, `OperatingTrack`), and input bundles
  (`PvSeriesInputs`), channel groups (`BoilerCircuitChannels`) and infrastructure (`PylpgWorkspace`) are not.

### Interface

- **Plain values in.** Arguments are plain values, keyword-only, with their units in their names
  (`heat_power_in_watt=...`). No `SingleTimeStepValues`, no `ComponentInput` or `ComponentOutput`, no simulation
  parameters object: the component reads its inputs and passes the values.
- **Built once, checked when built.** A component builds its subcomponents once, through their constructors or a
  classmethod that holds a sizing formula, from values it got from its configuration or a sizing rule
  (`ControllerLiftPump.sized_for(...)`). `__post_init__` refuses an invalid setting, so a bad subcomponent fails when
  its component is built, not in the first step.
- **One class per law.** Interchangeable laws of one part are one class each, with only their own fields and a
  method that takes exactly the values that law reads (a strategy, `coding_style.md` §3): the pumps
  `ConstantFlowPump`, `FixedLiftPump`, `ControllerLiftPump` and `TargetSupplyTemperaturePump`. Not one class with a
  mode Enum, fields that only some modes read and a branch over the mode in every call. Agreed with the owner on
  2026-10-25.
- **Stateless.** A subcomponent holds no state across steps. State that changes from step to step stays in the
  component's state dataclass, and the component passes it in.

### Performance

A subcomponent is called in every pass of every step, so its result objects are part of the hot path. Measured on
2026-10-23 with Python 3.12, the cost per call of returning a three-field result on top of a pump-sized law of
179 ns: a tuple +28 ns, a slots dataclass +110 ns, a `NamedTuple` +152 ns, a frozen dataclass +271 ns, a frozen
dataclass built with keywords +361 ns (its `__init__` goes through `object.__setattr__`). Hence:

1. **Instances are frozen dataclasses.** They are built once, so their construction cost does not matter.
2. **Per-call results in the hot path are `NamedTuple`s**: immutable, named and typed, at about half the cost of a
   frozen dataclass. A single value is returned as a plain float, its unit in the method name
   (`lift_in_kelvin(...)`).
3. **No frozen dataclass is constructed per call in an `i_simulate` path** (`coding_style.md`, §2 rule 12).

# Energy systems

This directory holds **energy-system files**: declarative descriptions of one simulated household,
written as YAML, with no Python involved. A file states what each component is, how it is
configured, where it takes its inputs from and — only where that would otherwise be ambiguous —
which component it takes each of its sizing facts from. Everything else, including every value a
preset pins and every value the system computes for itself, follows from those declarations.

## What is here

| File | What it is |
|---|---|
| `gas_boiler_household.energy_system.yaml` | A single-family house with a condensing gas boiler, floor heating and grid electricity. The reference system of this directory, written by hand. |
| `two_electric_cars.energy_system.yaml` | A household with two electric cars, each with its `CarDriving`, battery and charger, written by hand. Shows how a car names its driving: the occupancy's entry, the household's position in it and the car's name. |
| `basic_household.energy_system.yaml` and the other flat files | Demonstrations and test houses that name every component themselves; see "What a flat house file states" below. |
| `<house>.composed.energy_system.yaml` | A household composed of the tested assemblies in `energy_systems/assemblies/`; see "Assemblies" below. |
| `parameters/*.simulation.json` | Simulation-parameter files in JSON, read like the YAML files of `simulation_parameters/`. |

Two kinds of file live side by side and are never mixed:

- `*.energy_system.yaml` says what the household **is**. It carries no period, no resolution and no
  post-processing, so the same household can be run over a day and over a year without a second
  copy of it.
- `*.simulation.yaml` says what to **do** with it: the period, the time-step length, the logging
  level and which post-processing to run. Those live one directory up, in `simulation_parameters/`,
  because a parameter set belongs to no particular household — see the README there. A
  `*.simulation.json` of the same shape is read as well (see `energy_systems/parameters/`).

Every energy-system file and every assembly file states the format it is written in, `schema_version: 6`.
An older number is refused: fields and component names were renamed or deleted since, so the file has to
be made again from its input, or rewritten with the present names.

Every energy-system file states what it is in its top-level key `setup_kind`, written after
`name`: `demo` (a demonstration or a test rig), `residential` (a building people live in),
`commercial` (a building people work in) or `plant` (a system without a building). The key is
mandatory and has no default; a Python setup declares the same with
`my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)` as the first line of its setup function. The
kind selects which setup rules the system waives: `hisim setup-rules list` prints every rule and
the kinds that waive it, and `hisim setup-rules check <file>` runs the rules on a file without
simulating it.

## Running one

Either of these runs the same thing:

```bash
hisim energy-system run energy_systems/gas_boiler_household.energy_system.yaml \
    simulation_parameters/one_day_15min_export.simulation.yaml

python hisim/hisim_main.py energy_systems/gas_boiler_household.energy_system.yaml \
    simulation_parameters/one_day_15min_export.simulation.yaml
```

The run writes its results, and beside them four files that describe what was actually run:
`realized.energy_system.yaml` — the file again with every preset expanded and every computed value
written out, annotated with where each number came from; `realized.audit.yaml` — the same
provenance as plain data; `component_connections.json` — the flat log of every connection that
was made; and `realized.simulation.yaml` — the parameter set the run was given, without the
settings that describe the machine rather than the run. All four are written before the first
timestep, so a run that dies halfway still describes itself.

The first and the last are the two arguments of the command that produced them, so a result
directory re-runs from its own contents, and `--rerun` checks that it reproduces field by field:

```bash
hisim energy-system run results/.../realized.energy_system.yaml \
    results/.../realized.simulation.yaml --rerun
```

### Reading a run's KPIs by address

A run with `COMPUTE_KPIS` and `WRITE_KPIS_TO_JSON` writes `all_kpis.json`, nested building, then
tag, then key, then entry (`roadmap/kpi_address_spec.md`). A KPI a component reports is always
keyed `"<name> (<source.name>)"`, whether or not another component reports the same name, and its
entry carries `source`, the component's structured address; a derived KPI (the General tag, cost
and district totals) keeps its bare name and says `"source": null`. So a key never changes when a
neighbour is added. Before and after, for the Building component of a house:

```text
before: "Conditioned floor area": {"name": "Conditioned floor area", "value": 140.0, ...,
            "nameOfSourceComponent": "Building"}
after:  "Conditioned floor area (Building)": {"name": "Conditioned floor area", "value": 140.0, ...,
            "nameOfSourceComponent": "Building",
            "source": {"import": null, "instance": null, "path": [], "member": "Building",
                       "assembly": null, "name": "Building", "display_name": "Building",
                       "label": null}}
```

`...` stands for the entry's other fields (`unit`, `description`, `tag`, `valueMin`, `valueMax`).
`nameOfSourceComponent` is deprecated and kept for one release as the same string as
`source.name`. Never build or split a key: filter on the fields instead, with
`hisim.postprocessing.kpi_computation.kpi_address.KpiFinder` (`KpiFinder(json.load(f)).value(name=...,
source=...)`) or on the command line, which prints the dotted address (`building.tag.key`, the
golden references' form), its value and its unit per KPI:

```bash
hisim kpis list results/<run directory> --tag "Electricity Meter"
# BUI1.Electricity Meter.Total energy from grid (ElectricityMeter) = 3412.7 kWh
```

The filters are `--building`, `--tag`, `--name`, `--source` (the source's runtime name), `--import`
and `--instance`.

### Energy balance and the matplotlib Sankey figure

Every simulation checks its energy balance automatically; `EXPORT_ENERGY_BALANCE` writes
`balance_report.json` (schema `hisim.energy_balance/7`, including flow-weighted fluid-loop
statistics and device state statistics) and `energy_sankeys/energy_sankey.json` plus per-carrier
interactive plotly HTML views (`electricity.html`, `space_heating_heat.html`, etc.).

Adding `PLOT_SANKEY` (together with `COMPUTE_KPIS`) renders the connected all-carrier matplotlib
Sankey figure into `energy_sankeys/` as `overall.png`, `overall.pdf`, `overall.svg` and
`overall.layout.json`, including component metrics, plausibility warnings, loop temperatures,
unmet hot-water stubs and the data panel below the diagram (`roadmap/sankey_matplotlib_layout_spec.md`).
To re-render a finished result directory (optionally with a hand-tuned pin file), run:

```bash
hisim energy-system sankey results/<run directory>
```

## Finding out what to write

```bash
hisim energy-system describe hisim.components.generic_boiler.GenericBoiler
hisim energy-system facts energy_systems/gas_boiler_household.energy_system.yaml
```

`describe` prints one class in full: its fields, its named presets and what each of them leaves to
be sized, its named constructors and their parameters, how each sizable field is computed and from
which facts, and which facts it contributes to the rest of a system. `facts` prints, for a whole
file and without running it, the file's knobs — a flag per group and a selected option per variant,
which is everything a consumer of a checked-in system edits — and then every fact somebody
provides, every fact somebody reads, and which provider each read resolved to.

A constructor's arguments are written and decoded exactly like a `config` value: an enum by its
member name or its value, a nested object as a mapping of its own fields, several of them as a
list, and a wrong one refused by name, listing the accepted members or types.

Editors get the same knowledge from `hisim/energy_system_v3.schema.json`, which every file in this
directory binds to with its first line. The schema is generated from the same declarations
`describe` reads — regenerate it with `hisim energy-system schema` whenever a component gains a
preset, a constructor or a field.

A component that lives in a folder is named by its package path `hisim.components.<folder>.<Class>`,
the shortest path whose package `__init__` exports the class, so reorganising the folder's submodules
does not change the files. The reader also accepts the defining-module spelling
`hisim.components.<folder>.<module>.<Class>` that older files may carry, resolving it to the same class.
The record of a run keeps the spelling of the file it ran.

### Stating a size instead of letting the system size it

A preset that leaves a sizable field `AUTO` sizes the device from the system around it: the heat
pump `MoreAdvancedHeatPumpHPLib` from the building's heating load, with a margin for defrosting on an air/water machine
(7 % at -7 °C outside and 52 °C water), the battery `Battery` from the
household's yearly electricity consumption and the photovoltaic peak power: its capacity is
`max(min(2.0 * mean daily household consumption, 1.5 kWh/kWp * PV peak power), 10 kWh)` rounded to
0.5 kWh (the floor wins over the PV cap), and its inverter power follows that rounded capacity at
500 W per kWh. To build a device of a size you already know, add the number to the
entry's `config:` block, beside the fields the file already states there; the field's law is then
not evaluated and the number reaches the component unchanged. In
`household_gas_solar_thermal.energy_system.yaml` a boiler of a known size reads:

```yaml
  CondensingGasBoiler:
    class: hisim.components.generic_boiler.GenericBoiler
    preset: condensing_gas
    config:
      maximal_thermal_power_in_watt: 12000  # added: 12 kW, written in watt as the name says
```

In a composed file the device stands in an assembly, and the import states the size through the
assembly's parameters. In `household_heatpump_building_sizer.composed.energy_system.yaml`:

```yaml
imports:
  heating:
    assembly: heating/air_source_heat_pump
    parameters: {thermal_power_in_watt: 8000}  # added: 8 kW
  battery:
    assembly: storage/battery
    instances:
      battery: {capacity_in_kwh: 10, power_in_watt: 5000}  # added, both numbers
```

Write the sizes into your own copy of a file: the golden references hold the files of this directory
to devices the system sizes.

Components sized *from* the device follow the stated number: the heating-water buffer beside the
heat pump reads the heat pump's power, whether computed or written. The battery's two fields are
stated together or not at all: the inverter power follows the resolved capacity, so a capacity
alone would be built with a power derived from a capacity the pin replaced, a C-rate nobody chose.
A battery that states one of them and leaves the other `AUTO` is refused at sizing, `EF-4J`,
naming both fields and the value stated: "state both or neither". The class declares the pair in
`BatteryConfig.SIZED_TOGETHER`, and the sizing kernel refuses it for a file and for a Python setup
that sizes through it (`config.resolve`, `resolve_all`) alike. An import of the `storage/battery`
assembly stating only one of `capacity_in_kwh` and `power_in_watt` is refused before sizing, by its
`all_or_none_of` (`EF-77`, see the assemblies section below). Leaving both lines out keeps the
automatic sizing. The battery assembly carries a scalar fact port for the household's yearly
electricity (`{fact: household_electricity_consumption_in_kwh_per_year, into: [Battery]}`), so a
site with one occupancy provider binds it by default and one with two names its choice with
`bind: {household_electricity: ...}`.
`tests/test_energy_system_explicit_sizes.py` checks all of this on the composed heat-pump house.
The RenoVisor translator's pinned or days-based battery sizing is
unchanged: it always writes both battery fields, so a request that states only the capacity gets a
power of 500 W per kWh, a C-rate of 0.5, the rule the measure catalogue states for an unset power.

### Several PV arrays

A house with more than one array — an east and a west roof, or a garage beside the house — has one
`PVSystem` entry per array, each with a name of its own and its own `power_in_watt`, `azimuth` and
`tilt`. Nothing else needs to know how many there are:

- the energy manager takes one production input per array and works on their sum, and so does the
  electricity meter of a household without a manager (in the worked example the meter reads the
  manager's grid balance instead);
- the battery's capacity law caps the household's consumption term at 1.5 kWh per kWp of every
  array, summing their peak power (`Sum(Many(...))`); a
  `sizing_sources: {pv_peak_power_in_watt: [PVSouth.pv_peak_power_in_watt]}` line sizes it to the
  arrays it names instead;
- each array is a cost subject of its own, priced at its own power (`component_breakdowns` in
  `lifecycle_costs.json`), and its generation per year stands on its energy ports (`annual_port_energies`
  in the same file);
- the General KPIs (`PV production`, self-consumption, grid injection) are the building's totals
  over all arrays; each array also reports its own `PV production` under the tag "Rooftop PV", with the array as
  its `source`, and its generation per step is in its result columns `ElectricityOutput` (power, W) and
  `ElectricityEnergyOutput` (energy per step, Wh). The batteries' charging energy, discharging energy and losses
  come in the same two forms, both under the tag "Battery".

A composed file imports `pv/array` once with one instance per array (`instances: {south: {...},
west: {...}}`). `tests/energy_systems/two_pv_arrays.energy_system.yaml` (south 4 kWp, west 2 kWp)
and its composed twin are the worked example, and `tests/test_multiple_pv_arrays.py` checks that
each array generates exactly what it generates alone and that everything downstream sees the sum.

## What a flat house file states and what it leaves out

A flat file such as `automatic_default_connections.energy_system.yaml` names every component of the house itself. It is
edited by hand. It leaves out what a preset already says:

```yaml
  PVSystem:
    class: hisim.components.generic_pv_system.PVSystem
    preset: rooftop
```

`preset: rooftop` sizes the array from the roof, so there is no line for `power_in_watt`. Point the same file at another
building and the array follows it. A field with a sizing rule needs a line in two cases only: the house shall have another
value than the rule gives, or no component of the file provides what the rule reads. The second case carries a comment
such as `# pinned: no provider of <fact> in this system yet`.

The same preset names the generic PVWatts V5 inverter, sized from the array's peak power at a DC/AC ratio of 1.1; the
yield per kWp is the same for every array size, and a run logs the inverter's AC rating. A database row named under
`config:` instead is a microinverter, one per module (for example the Sandia setup of
`air_conditioned_house.energy_system.yaml`, which pins `HEATED_ZONE`). A row rated at more than twice one module's peak
power is refused, because a string inverter is the generic one. For microinverters on the roof set
`installation_location: OUTDOORS`, or their loss is booked in the technical room.

A preset may have a rule of its own. The minimal power of the pellet boiler is a twelfth of its maximum, while the class
rule is a fifth. Leave the line out to keep the preset's rule; a line `AUTO` would put the class rule in its place.

Every run writes the numbers it used beside its results, in `realized.energy_system.yaml`: every field with its value, the
rule that computed it and the component that provided each fact. `hisim energy-system facts <file>` prints
without a run which component provides each fact and which ones read it, but no field values and no rules.

## Groups and variants

A hand-written file may state optional structure itself: `groups:` holds components that are there or not
together, and `variants:` holds options of which one is selected, for example a house with an energy manager
and a battery or with neither. No file here uses them; a household with a choice of devices is composed of
assemblies, where leaving out an import or naming another assembly makes the difference.

## Simulation-parameters files are shared, never duplicated

A house may use any file of `simulation_parameters/`. Two files that mean the same are refused by
`tests/test_simulation_parameters_library.py`: the same period, resolution, set of post-processing options, logging level,
country and year. A file is named for its content, as in `one_week_minutely_kpis.simulation.yaml`, and never for the
house that first needed it.

Settings of a machine do not belong into such a file, above all `cache_dir_path` and `cache_directories`. A run
resolves its cache directories from `cache_directories`, else `HISIM_CACHE_DIRECTORIES`, else
`cache_dir_path` (`SimulationParameters.cache_locations()`). The default is
`.hisim-cache` at the root of the checkout; an installed HiSim has none.

## Assemblies: importing tested fragments (v1)

An **assembly** is a fragment of an energy system in a file of its own,
`<family>/<name>.assembly.yaml`: components whose names are local to it, parameters (each with a
type, a default, a description, and for a number a `unit` of `lt.Units` and a `range`),
`exactly_one_of` constraints (the defaults state exactly one member; an import that states one member
unstates the others' defaults, which resolve to `none`; a member written as `none` is an explicit
unstatement; one stating two is refused, `EF-77`), `all_or_none_of` constraints (every member stated
or none, as the battery's `capacity_in_kwh` and `power_in_watt`; an import stating some members and
leaving others at `AUTO` or `none` is refused, `EF-77`, and nothing is filled in for it),
internal variants a parameter selects (`selected_by`, `when:`), an interface of ports, and its test contract (`tests:` with `bounds`, `monotone` and `expect` at the
defaults, and optionally the `day` and further `partners` of its runs). A file imports assemblies under `imports:`, once or as named
instances:

```yaml
imports:
  pv:     {assembly: pv/array, instances: {east: {azimuth_in_degree: 90}, west: {azimuth_in_degree: 270}}}
  heater: {assembly: heating/electric_heater, optional-bind: {ems_modifier: Ems}, installation_year: 2025}
```

Before anything else sees the file, the expansion of imports turns every import into ordinary
components of one flat file without imports: the members are named by their structured address,
`pv-east-PVSystem` (`ComponentID.path`). It writes only overrides: a
parameter substituted into a config field writes no line when it equals the value the member's preset
gives that field (without a preset: the field's default), nor when it is `AUTO` or `none` (G9, D28). The
reserved `installation_year` on an import or instance is recorded for the economics and, under the same G9
rule, written as a config override to every member whose configuration class declares an
`installation_year` field (such as `GenericBoilerConfig.installation_year`, which selects the efficiency
row). It is authoritative over an `installation_year` the member's own config or constructor states, and
for a preset or default member no line is written when it already resolves to that year; a parameter
named `installation_year` stays refused, so one device never carries two years (D18). The reserved year
must be a plausible calendar year from 1900 to 2100, a typo guard shared with `plan_start_year` and the
simulation's weather year; the schema states the same bounds.
An import with `instances` carries neither import-level parameters nor the reserved fields; each instance
states its own `installation_year` and `quote`, and states at least one instance.
The sequence in which the simulator adds them is set by an
optional flat integer `order:` on a site entry or an import, and nowhere else: the entries carrying
one come first, ascending (a number used twice is refused, `EF-7P`), then the others in file order,
site entries before imports; an import is one block, its instances in written order and its members
in the order the assembly writes them. The order is reviewed, because it moves results through
on/off decisions and forced convergence. A port is how anything crosses an assembly's boundary: a
**need** `{into: [Member], partner: Class}` binds to the one component of its partner class in the
file and lowers to a bare name at the member's `{$port: <need>}` placeholder (its default
connections from that class) or, with `wires:`, to explicit wires; a **provided** output `{output:
Member.Output}` is what a need names when it must read one output. A site entry declares its own
needs under `ports:`. Every port with a candidate is decided in the file, with one of three verbs
on the import or the site entry: `bind: {port: partner}` (the partner must exist), `optional-bind:
{port: partner}` (an optional port only: binds if it exists; on a required port it is refused,
`EF-7C`), `none: [port]` (declines an optional port). The partner of
either verb is an import or a component the file declares; it may be absent only because its group
is disabled or its variant option not selected, which leaves an `optional-bind:` unbound with that
reason in the record, and a name the file does not declare is refused (`EF-7D`), so a typo is never
read as a house without the partner. `required_when`/`active_when` switch a port by the parameters.
What cannot be decided — no partner, several and no verb, a verb on an inactive port — is refused
with `EF-7A` … `EF-7J`; the refusals that decide among candidates name them and a line to paste. The realized record of the run
carries the import record (assembly and its sha256, parameters as given and as resolved, variants,
addresses, every port's decision, `installation_year`/`quote`, the final sequence) and the source
map in its metadata, so `--rerun` reproduces it without any assembly; a record whose components no
longer stand in its stated sequence is refused (`EF-7P`).

Assemblies are found in `energy_systems/assemblies/` and then the directories of
`HISIM_ASSEMBLY_PATH`; a name found twice is refused. Every imported assembly passes the library
check first, which lists every problem of a file at once (`EF-75`): documentation, defaults, units
against the config fields they feed (`sized_field(unit=…)` or `field(metadata={"unit": …})`), a
parameter that does nothing, variants that do not partition their selector, ports naming missing
members, the test contract. `hisim energy-system describe <family>/<name>` prints an assembly's
interface, parameters and contract; `hisim energy-system schema` writes `assembly_v4.schema.json`
beside the energy-system schema.

Beyond needs, four kinds of port cross an assembly's boundary (`assemblies_spec.md` §3.2-§6):

- a **circuit end**, `{circuit: dhw, member: Boiler}` (a site entry writes `ports: {dhw: {circuit:
  dhw}}`), binds the one other end of the same circuit in the file — the circuit name is the medium,
  `dhw` or `space_heating`; by convention a `dhw` end's members declare the outputs `MassFlowDhw`,
  `SupplyTemperatureDhw` and `ReturnTemperatureDhw` (the mock members do), while the `space_heating`
  outputs are not declared yet — and lowers, in both directions, to a bare name of every member of the other
  end at every member carrying the port's `{$port: dhw}` placeholder; `bind:` decides several ends, an
  end of another circuit is refused;
- a **carrier need**, `{carrier: natural_gas, outputs: [Boiler.FuelUse]}`, needs the one provider of
  its carrier (an `lt.EnergyBalanceCarrier` value), `provides: {connection: {carrier: natural_gas,
  meter: Meter}}`. For a fuel each named consuming output lands at the meter's `{$port: connection}`
  placeholder as the feed the meter's class declares for it, written explicitly (`from`, tags, weight)
  by the wiring, which reads the constructed meter's declarations; a named output without exactly one
  declared feed is refused (`EF-7N`), an unnamed one is not metered (D30; the wiring warns when it takes the
  carrier in), and each consuming output's energy
  port must carry the carrier (`EF-7M`). Electricity has no link and no meter on the provision: the need only requires the one grid
  connection. Two providers of one carrier, a need without one and a fuel provider nobody consumes from
  are refused. In a file with several burners the expansion also writes into each fuel meter's `sizing_sources`
  which of them it reads its fuel, heating value and density from, for example `GasBoiler` for the gas meter
  beside an oil boiler; consumers of one meter that burn different fuels are refused (`EF-7L`);
- a **fact need**, `{fact: pv_peak_power_in_watt, into: [Battery]}`, is written only where the author
  must choose among providers or sum them (`many`); a scalar read with one provider in the file
  crosses the boundary by the engine's bare-fact rule and needs no port, as in the twins (D29). It
  lowers to a `sizing_sources` line naming the one provider in the file — a site entry whose class contributes the fact, or an
  import's provided fact `{fact: pv_peak_power_in_watt, member: PVSystem}`, which must be in that
  class's `SIZING_CONTRIBUTIONS` — and with `many: true` to the list of every provider, site entries
  first, then the imports and instances as written. A law sums such a list with
  `Sum(Many(Size.PV_PEAK_POWER_IN_WATT))`; a many read without a line sums every provider in the
  file, a list into a one-provider law or one provider into a sum is refused (`EF-4E`), and an empty
  or repeating list is `EF-4G`. The battery's capacity law caps the consumption term at the sum
  over every array's peak power and its preset `sized_to_pv` leaves both fields `AUTO`, so a
  battery sees every array; the inverter follows the resolved capacity;
- an **observer port**, `observes: {reading: {into: [Meter], default: declared}}`, and `observes:` on
  a site entry or an import (replacing its assembly's default): `declared` is every output the
  observer's class declares a dynamic default connection from among the components present —
  HiSim's `connect_automatically`; for the electricity meter every electricity port any component
  declares, a `CONSUMPTION` port as consumption and a `PRODUCTION` port as production — and a list of selectors
  (`{component_type: PV}`, `{flow: ELECTRICITY_PRODUCTION}`, `{output: ElectricityOutput}`) filters it.
  The selection runs in the wiring, on the constructed observer, and the realized record writes the selected feeds as
  ordinary feeds, so `--rerun` selects nothing. A derived input or dispatch output name carries the
  source's runtime name with the address separator `-` mapped to `_` (`pv-east-PVSystem` feeds
  `ElectricityOutputFrompv_east_PVSystem`; `NameSyntax.port_name_part`). A controller — an observer whose class ranks a feed
  below weight 999 — ranks at its class's own weights (`DEFAULT_WEIGHTS`), a second device of one type
  at the next weight (a derived weight that reaches another type's weight is refused, `EF-7V`: pin the
  weight on the feed); a provided output names what it actuates, `controllable: {target_input:
  ElectricityOfferFromEMSInWatt, target_component: BatteryController}` (the input of the device's L1 controller;
  without `target_component` the input is on the device itself) or `{via: ems_modifier}`, and is ranked by exactly
  the one controller it binds.
  A meter reading the energy manager's balance and a flow the manager observes counts it twice and is
  refused, in every file.

| Code | Refused |
|---|---|
| `EF-70` … `EF-72` | an assembly file of the wrong shape, not found, found twice |
| `EF-73` | a construct v1 does not have, by name |
| `EF-75`, `EF-78`, `EF-79` | the library check (every problem at once), units |
| `EF-76`, `EF-77` | an import's parameter, a violated `exactly_one_of` or `all_or_none_of` |
| `EF-7A` … `EF-7F` | no partner, several and no verb, `none:` on a required port, an absent `bind:` partner, an undecided optional port, a verb on an inactive port |
| `EF-7G`, `EF-7H`, `EF-7J` | a verb on a port no verb binds, a bound output not read, a port that does not fit its members |
| `EF-7K`, `EF-7L` | a circuit end of another circuit; a carrier without exactly one provider, an idle fuel provider, or one meter for different fuels |
| `EF-7M`, `EF-7N` | (wiring) a consuming output of another carrier; a named consuming output its meter declares no feed or more than one feed for |
| `EF-7S`, `EF-7T`, `EF-7U`, `EF-7V` | (wiring) an observer that cannot select or a selector matching nothing; a flow counted twice; a controllable output not actuated by exactly its one controller; a derived weight reaching another kind's base weight |
| `EF-4E`, `EF-4G` | (sizing) a sources line of the wrong cardinality; an empty or repeating many list, one fact read once and many-fold |
| `EF-4J` | (sizing) a group of fields its class sizes together stated in part: a battery's capacity without its inverter power, or the other way round |

### Testing an assembly

Every assembly carries its test contract in its own file (`assemblies_spec.md` §9.4, D24), and pytest
runs it; nothing is written per assembly in Python:

```yaml
tests:
  day: "2021-03-15"    # optional: the day every run simulates; 2021-01-01 without it
  partners: [HeatPump] # optional: partners of test_partners.yaml, each once, that join besides those the ports need
  bounds:     # an output in its unit, or a KPI of a member (without a member: the derived KPI of that name)
    - {output: PVSystem.ElectricityOutput, unit: WATT, min: 0, max: 20000}
    - {kpi: PV production, member: PVSystem, min: 0}
  monotone:   # one numeric parameter rises, everything else fixed: the KPI moves one way
    - {parameter: power_in_watt, kpi: PV production, member: PVSystem, direction: increasing}
  expect:     # a KPI at the defaults lies in a band
    - {kpi: PV production, member: PVSystem, min: 0, max: 100}
```

`tests/assemblies/test_library_contracts.py` draws the samples from the declarations — the defaults,
the `min` and `max` of every `range`, every allowed value, every internal variant, and a seeded Latin
hypercube per `exactly_one_of` branch (`--samples` points per branch, an upper bound for a branch whose
dimensions are all discrete, where two points drawing the same values are one sample) — every sample
within the constraints: a value that states one member of an `all_or_none_of` states the others at
their companion value (a stated default, else the middle of the range, else the first stated allowed
value), the hypercube states every member, and a sweep of one member from a base that leaves the
constraint unstated holds the others at their companion values — and runs each
sample once in isolation: the assembly as one import beside a test partner for every active port whose
binding changes what the assembly computes (optional ports included; a providing port gets none, except
a consumer for a fuel it provides), and beside the provider of every sizing fact its members read from
the site without a fact port (the engine's bare-fact rule, as in the importing system, D29), one day at 900 s (`day`, a day of 2021 written as
YYYY-MM-DD, or 1 January 2021), the energy balance and `i_doublecheck` on. One
test per check kind reads that run: the run raised nothing (a failure names the innermost raising
`file.py:line`), the balance closed, every result column is finite, the member contract holds (every
energy or temperature output of a member has a `bounds` entry in its unit, every KPI named is one the
member reports; an energy manager's dispatch outputs, named by what the system gives it to steer, are
exempt), and every applicable `bounds` entry and, at the defaults, every `expect` entry holds; a
bounded column that is not numeric or not finite fails. Every `monotone` entry sweeps its parameter
across its range in four equidistant steps from the samples that admit a sweep, one sweep per distinct
point set, within the golden gate's tolerance; an int parameter takes the nearest integer of each step,
so its sweep yields up to four distinct values across the range. An entry with `applies_when` (a
conjunctive `{parameter: [values]}`, like a port's `required_when`; `none` and `AUTO` name an unstated
parameter) sweeps only from the bases that meet it; from any other base its test is skipped, naming the
unmet condition: the heat pumps sweep the W35 SCOP with `applies_when: {scop_en14825_w55: [none]}`. An `increasing` or
`decreasing` entry whose KPI stays the same from every deterministic sample fails, as it tests nothing: name a day or
partners with which the parameter moves the KPI. An entry whose points a member refuses from every deterministic sample fails
too. A failure is named by assembly,
sample, check and subject:
`pv/array sample s003 bounds PVSystem.ElectricityOutput [WATT] in [-100, 33000]: …`. A run's directory (under pytest's `tmp_path`) holds its `isolation.energy_system.yaml` and
parameters while its sample's checks run, and is deleted with the run once they are done.

```bash
pytest -m assemblies tests/assemblies/test_library_contracts.py            # the deterministic samples (PR gate)
                                                                           # of the mock and the real library
pytest -m nightly tests/assemblies/test_library_contracts.py --samples 16 --seed 20261003
pytest -m nightly -n 4 --dist loadgroup tests/assemblies/test_library_contracts.py   # shards, one run per sample
pytest tests/assemblies/test_library_contracts.py --assembly-library path/to/library # another library
```

Without `--assembly-library` the harness runs the mock library and the real one,
`energy_systems/assemblies/` with its `test_partners.yaml`. `assemblies` is the deterministic tier, run in the PR
gate's own job `pytest (assemblies)` (every test under `tests/assemblies/` carries that marker or `nightly`, and
needs the local LoadProfileGenerator); `nightly` is the hypercube, run by
the workflow `assemblies-nightly.yml`, daily at 02:00 UTC (`--samples`, default 16 per branch, and `--seed`,
default 20261003). `--assembly-library DIR` tests another library: its assemblies and the
`test_partners.yaml` beside them, which names the site entry standing in for each partner class,
circuit end, carrier provider or consumer, fact provider, observed component and controller
(`tests/assemblies/partners.py` documents the format;
`energy_systems/assemblies/test_partners.yaml` is the complete example). A port no partner serves fails its sample's tests, naming the class it needs.

**Not in v1** (owner, 2026-10-06, D26): nesting (inner `imports`, `from:` re-exports, `internal:`
ports), `order:` paths and `order:` on an instance or an assembly member, presets inside
assemblies, `$switch`/`$fact` (the value placeholders are `$param` and `$derived`, see below),
`at_most_one_of`/`requires`, fact exports and the scoped-provider rule, `priorities`, `actuates` and
`feed:`/`required:` on selectors. Each is refused by name (`EF-73`): assemblies are flat, which the
first real assemblies need, and a cut feature returns as its own change when a real assembly needs
it. A member's `config` and `constructor` may hold `{$param: <parameter>}` and `{$derived: <name>}`: `instance_index` is
the position of the instance in its import, counted from 1 in the order the file writes the instances, and
`instance_key` its key. The position tells the instances of one import apart, not those of two: every import counts from 1.
It feeds only a whole field or argument that takes a whole number and declares no unit (`EF-78`). Anywhere else they are refused (`EF-70`); only a `preset` may be a `$param` too.
The spec is `roadmap/declarative_energy_systems/assemblies_spec.md` (§13.1). The tests run on the
real library; the mock library, `tests/assemblies/mock_assemblies/library/`, keeps only the shapes the
real one cannot show (§9.3).

**The real library** (§13 steps 4 and 5) is `energy_systems/assemblies/`: `heating/air_source_heat_pump`,
`heating/air_source_heat_pump_space_heating_only` (no DHW: a second assembly, D29),
`heating/gas_condensing_boiler`, `heating/gas_conventional_boiler`, `heating/oil_boiler` (conventional),
`heating/oil_condensing_boiler`, `heating/pellet_boiler`, `heating/wood_chip_boiler`,
`heating/hydrogen_boiler` (one assembly per fuel and boiler type, D21's amendment), `heating/district_heating`,
`heating/electric_resistive`, `heating/air_conditioner` (one split unit that heats and cools the house alone, in the size its
heating load asks for), `heating/solar_thermal` (the collectors and their pump controller, charging a
cylinder's solar coil),
`dhw/indirect_cylinder` (one water temperature), `dhw/stratified_cylinder` (ten water layers, in the houses with a collector),
`pv/array`, `storage/battery`, `control/ems_self_consumption`, `supply/electricity_grid`,
`supply/gas_connection`, `supply/oil_tank`, `supply/pellet_store`, `supply/wood_chip_store`,
`supply/hydrogen_connection` (one supply per fuel; the hydrogen connection's meter is a `GasMeter`) and
`supply/district_heating_connection`, `mobility/electric_car` (the car, its battery and the charge controller of its
wallbox; the battery stands outdoors, and `location: HEATED_ZONE` puts it into an integral garage, where its charging
losses heat the building) and `cooling/air_conditioner` (a split unit that only cools, and its controller).

**The composed houses.** Thirteen houses of this directory are composed of these assemblies and have golden references.
`household_heatpump_building_sizer.composed.energy_system.yaml` is a site plus six imports: the heat pump with hot
water, the cylinder, the array, the battery, the energy manager and the grid. The gas, oil, pellet, wood-chip and
hydrogen houses (`household_<fuel>_building_sizer.composed.energy_system.yaml`) have the fuel's boiler and its supply in
place of the heat pump. The district-heating house feeds the heat distribution directly, without a buffer. The
electric-heating house has no heat distribution: its `Building` reads the direct electric heater through a need of its own. The two solar houses
(`household_gas_solar_thermal_building_sizer` and `household_heatpump_solar_thermal_building_sizer`) import
`heating/solar_thermal` beside the boiler or the heat pump and bind the cylinder's optional `solar_dhw` end: the
generator charges the cylinder's primary coil, the collector its solar coil.
`household_heatpump_car_building_sizer.composed.energy_system.yaml` is the heat-pump house with an electric car: the
site names the car's driving in a `CarDriving` entry, and the energy manager charges the car on the surplus before the
home battery. Two imported cars beside the imported `control/ems_self_consumption` are refused (`EF-7V`), with a home
battery and without one: the second car would get weight 6, the battery's. An import cannot state the weight of a device's feed to the manager. A house
whose energy manager steers two cars writes the manager and both cars as components of its own, gives the two chargers'
feeds the weights 5 and 7 in the manager's `inputs`, and lists every other device type in its `observes`.
`air_conditioner_household_building_sizer.composed.energy_system.yaml` is a house that one air conditioner heats
and cools: the site plus `heating/air_conditioner` and the grid. A unit that only cools, `cooling/air_conditioner`, can also stand
beside a heating assembly, and a house may import several: the building's `observes:` finds the heat every device gives to the
room air or takes from it by the tags
`HEATING_OF_ROOM_AIR` and `COOLING_OF_ROOM_AIR`, and adds it up.
A house whose occupants open the windows sets `enable_opening_windows: true` on the building, declares a `WindowController`
and names it in the building's `inputs`; without one the file is refused (`EF-31`). The closing temperature
`window_closing_temperature_in_celsius` (default 22 °C) belongs to `WindowController.config`, having moved there from
`Building.config`. Beside an air conditioner
they air on the days of the heating season and leave the cooling to the unit on the others. A house
that is cooled by its heat distribution system or by a reversible heat pump states `heating_device_also_cools: true` for that.

The golden references of these houses keep plain component names such as `MoreAdvancedHeatPumpHPLib`, and the
table `hisim/energy_system/assemblies/twins.py` names the member behind each. `tests/assemblies/test_twin_gates.py` runs
every composed house for one day and asserts that its balance closes and that every KPI has a name in the table;
`tests/assemblies/test_metered_directly_gates.py` builds each house without battery and energy manager and asserts that
the meter counts every device itself. Such a house is a copy of the composed file without the imports `battery` and
`control` and without the `optional-bind:` lines that name `control`.
`household_heatpump_without_energy_manager.composed.energy_system.yaml` is that copy of the heat-pump house, wired as
RenoVisor builds a house without a battery. The golden check runs it for the January week, and the other houses for their
weeks and the full year (`golden_references/README.md`).


`gas_boiler_household.energy_system.yaml` has a second life as a design document:
`roadmap/declarative_energy_systems/energy_system_mockup_minimal.yaml` is the normative mockup of
the file format, and the file here is its runnable, canonically written twin. A test asserts that
the two are identical once both are canonicalised, so a change to one has to be made to the other.

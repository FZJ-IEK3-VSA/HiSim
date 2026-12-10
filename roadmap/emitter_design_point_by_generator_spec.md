# Spec: the base case sizes its emitters at a design point per emitter type and heat generator, and kept emitters keep the design point they were rated at

Status: decided (owner, 2026-12-10), nothing built. Owner: Noah. Epics: hisim-hydronics-fxix (bead
hisim-emitter-design-point-by-generator-f3c5), hisim-renovisor-translator-epc
(hisim-renovisor-kept-emitter-design-point-f080, hisim-stated-design-flow-overrides-table-d25b). Builds on:
`roadmap/emitters_and_room_temperature_spec.md` (D1 to D6, amended 2026-12-10 to point here), PR #1310 (the emitters'
rating and the derived heating curve), PR #1339 (the rating at the room's set temperature), PR #1315 (kept emitters
rated at the base case's load, the heat pump rated at max(T_dd, 52 °C), `generator_reach`). Measured 2026-12-10 on main
b8f352d14, `/home/noah/hisim/agent-tmp/emitter-by-generator/MEASUREMENT.md` (not committed). Code is cited against
main at b8f352d14.

## 1. Problem

`EmitterDesign.for_type` (`hisim/components/heating_curve.py`) is the one source of an emitter's design point, and it
knows only the emitter type: radiators 70/55 °C, low-temperature radiators 55/45 °C, floor heating 35/28 °C. So the
base case of every RenoVisor request, and every recorded twin, sizes radiators at 70/55 °C whatever heats them. A
house that already has a heat pump on radiators (origin `OWN`) is rated as if a boiler fed them: 16,781 W at 70/55 °C
on the mockup's house, a design-day supply of 75.0 °C, above the compressor's reach of 63.8 °C at −3 °C, so
`generator_reach.cannot_reach_design_day_supply` is true and the space-heating SPF is 2.89. A heat pump installed on
new radiators (origin `NEW_BY_MEASURE`) is treated the same. That is not how such systems are designed: a heat-pump
system gets radiators sized for a 55 °C supply (SEAI DEAP), a boiler system radiators for 70 °C (German practice for
condensing boilers; 90/70 °C in old houses).

Seven sites compute the design point again from the type alone (section 4.3), so a generator-dependent design point
has to be decided once and handed to all of them.

## 2. Decisions

| ID | Decision | Owner | Date |
|---|---|---|---|
| D1 | The base case sizes its emitters at a design point per emitter type and heat generator: the table of section 2.1 | Noah | 2026-12-10 |
| D2 | Kept emitters keep the design point they were rated at; the translator writes it explicitly beside their rating | Noah | 2026-12-10 |
| D3 | The heat generator publishes its design-supply class as a sizing fact; the heat-distribution controller resolves the design point from it (candidate A of the measurement) | Noah | 2026-12-10 |
| D4 | What stays: the heating curve follows the emitters, the heat pump is rated at max(T_dd, 52 °C), floor heating is 35/28 °C under every generator | Noah | 2026-12-10 |

**D1 — the base case sizes its emitters at a design point per emitter type and heat generator** (owner, 2026-12-10).
The owner's reasoning: "we automatically size emitters [for the base case] … in the renovation-simulation we use the
exact same emitters with the same sizing parameters if there is no emitter-change-measure"; "radiators can be 55 or 70
depending on the heating system"; "that radiators and low-temperature radiators have the same temperature doesn't seem
right". Consequence: the table of section 2.1 replaces the type-only table; only a heat pump on radiators or
low-temperature radiators moves.

**D2 — a renovation without an emitter measure keeps the base case's emitters with their design point** (owner,
2026-12-10). Since #1315 the kept emitters are rated at the base case's load (D2 of the emitter spec); now they keep the
base case's design point too. A boiler house renovated to a heat pump keeps its 70/55 °C radiators, and
`generator_reach` shows the heat pump cannot reach their design-day supply. The owner: "if we have a heating system
sized for 70/55 and no insulation and we insulate the house, then the same radiators are in most cases more than
sufficient to run with 55/45 or even lower" — that is already modelled, since the heating curve follows the kept
emitters (D5 of the emitter spec). Consequence: the translator writes the design point explicitly for kept emitters
(section 4.4). Without that, a rule keyed to the package's generator would reinterpret a gas house's kept radiators at
55/45 °C: the rating in W is stated at the design point, so 16,781 W at 55/45 °C is a 1.57× larger radiator than
16,781 W at 70/55 °C, and the number would not show the change.

**D3 — the heat generator publishes its design-supply class as a sizing fact, and the heat-distribution controller
resolves the design point from it with a sized field** (owner, 2026-12-10, candidate A of the measurement). The emitter
circuit never learns that its generator is a heat pump: it reads a quantity the generator publishes about itself, at
configuration time, through `SIZING_CONTRIBUTIONS` (`system_docs/component_design_principles.md` B1). Candidate B (an
author's choice on the controller, written by every file) lets a YAML that swaps a boiler for a heat pump keep 70/55 °C
silently; candidate C (a setup rule that looks up the generator class) infers a role from component identity.
Consequence: section 4.

**D4 — what stays** (owner, 2026-12-10). The heating curve is derived from the emitters (D5 of the emitter spec); the
heat pump is rated at max(T_dd, 52 °C) until hisim-heat-pump-model-rework-fpqz.5 replaces hplib's capacity surface; floor
heating is 35/28 °C under every generator; a stated `design_flow_temperature_in_celsius` is not read (section 8).

### 2.1 The design point table

| emitter | boiler, district heating and every other generator with a water circuit that is no heat pump | heat pump (air-source, ground-source, hybrid) |
|---|---|---|
| radiators (`RADIATOR`, n = 1.3) | 70/55 °C (today's value) | 55/45 °C |
| low-temperature radiators (`LOW_TEMPERATURE_RADIATOR`, n = 1.2) | 55/45 °C (today's value) | 45/35 °C |
| floor heating (`FLOORHEATING`, n = 1.1) | 35/28 °C | 35/28 °C |

Supply/return in °C on the design day in a 20 °C room (EN 442-2); the exponent n stays the type's. Sources: SEAI DEAP
heat-pump defaults (radiators 55 °C, fan coils 45 °C, underfloor 35 °C,
https://deapguide.seai.ie/en/space-heating/heating-systems/heat-pumps/flow-temperature); German practice (70/55 °C for
condensing boilers, 90/70 °C in old houses, 35/28 °C floor heating). The column is the generator's **design-supply
class**: `CONVENTIONAL` for every water-circuit generator that is no heat pump, `LOW_TEMPERATURE` for a heat pump. In
HiSim the hybrid heat pump is `MoreAdvancedHeatPumpHPLib` (the translator maps `hybrid_heat_pump` to the heat-pump
twin, `translate.py`), so the three heat pumps of the request are one class.

## 3. Terms

- **Design point**: an emitter type's supply and return temperature on the design day, in °C, and its exponent n
  (`EmitterDesign`). The rating Q_n in W is the heat at that point in a 20 °C room.
- **Design-supply class** (`DesignSupplyClass`, a closed Enum: `CONVENTIONAL`, `LOW_TEMPERATURE`): which column of
  the table a generator is built for. No unit; it is a class, not a quantity.
- **T_dd**: the heating curve's supply on the design day, in °C (`HeatingCurveController.design_day_supply_temperature_in_celsius`).
- **Origins** of a translated house's emitters (`EmitterOrigin`, `hisim/renovisor/emitters.py`): `OWN` (a request
  without measures), `KEPT` (a package without the emitter measure), `NEW_BY_MEASURE` (the `heat_distribution_system`
  measure), `FIRST_WATER_CIRCUIT` (the base case has no water circuit; the package brings one).

## 4. Design

### 4.1 The generator's fact

Every heat generator config with a water circuit declares one more fact in its `SIZING_CONTRIBUTIONS`,
`generator_design_supply_class` (a `DesignSupplyClass`; a new `SizingContext` field with its `Size.GENERATOR_DESIGN_SUPPLY_CLASS`
term, `hisim/config/context.py`, beside the non-numeric facts `energy_carrier` and `heat_distribution_system_type`):

| config class | declares |
|---|---|
| `MoreAdvancedHeatPumpHPLibConfig` (`hisim/components/more_advanced_heat_pump/heat_pump.py`) | `LOW_TEMPERATURE` |
| `GenericBoilerConfig` (`hisim/components/generic_boiler.py`: gas, oil, pellets, wood chips, hydrogen) | `CONVENTIONAL` |
| `DistrictHeatingConfig` (`hisim/components/generic_district_heating.py`) | `CONVENTIONAL` |

The `SolarThermalSystem` declares nothing: it charges the storage and never sets the emitters' supply. Direct
electric heating has no water circuit and no heat-distribution controller. `GenericHeatPump` (`generic_heat_pump.py`)
heats without a heat-distribution controller in both twins that use it and declares nothing; the day it feeds one, it
declares `LOW_TEMPERATURE`.

The binding is the engine's usual one (`hisim/config/engine.py`): a bare fact binds when exactly one resolved config
declares it, which every recorded twin with a heat-distribution controller satisfies (one of `GenericBoiler`,
`DistrictHeating`, `MoreAdvancedHeatPumpHPLib`, checked 2026-12-10); two declaring generators need a `sizing_sources`
line, as `maximal_thermal_power_in_watt` does today; none fails the sizing, naming the consumer and the fact. A test
that resolves a `HeatDistributionControllerConfig` alone seeds the fact in its `SizingContext`, as it seeds
`heating_load_in_watt`.

### 4.2 The controller's sized field and the facts it hands on

`HeatDistributionControllerConfig` (`hisim/components/heat_distribution_system.py`) gets

```python
#: Which column of the design point table the emitters are designed for, the generator's design-supply class
#: (owner decision D3 of 2026-12-10); written explicitly for emitters kept from an earlier generator.
emitter_design_supply_class: Sizable[DesignSupplyClass] = sized_field(
    rule=Size.GENERATOR_DESIGN_SUPPLY_CLASS, value_type=DesignSupplyClass)
```

left `AUTO` by the preset. The table moves to `EmitterDesign.for_type_and_class(type, design_supply_class)`, which
replaces `for_type`; the exponent stays the type's. The controller resolves its design point once and contributes it
onward as two facts beside the four it declares today: `emitter_design_supply_temperature_in_celsius` and
`emitter_design_return_temperature_in_celsius` (two new `SizingContext` fields and `Size` terms). `HeatingCurveControllerConfig`
and `HeatDistributionConfig` read them as sized fields and build their `EmitterDesign` from the type's exponent and the
two temperatures (`EmitterDesign.at(type, supply, return)`), so neither the curve nor the physics learns why the
design point is what it is, and a later override (section 8) changes the controller alone. The curve's
`preset_direct_room_heating`, which pins the type for a house without a controller, pins the type's `CONVENTIONAL`
design point.

`describe` prints the law of the new field as `generator_design_supply_class`; the committed schema
`hisim/energy_system_v3.schema.json` is regenerated (`hisim energy-system schema`); no recorded twin changes, since the
twins record no `AUTO` field.

### 4.3 The seven sites

All seven compute `EmitterDesign.for_type(type)` today (line numbers at b8f352d14). After the change:

| site | today | after |
|---|---|---|
| `HeatingCurveController.__init__`, `heating_curve.py:390` | `for_type` | `EmitterDesign.at` from its two new sized fields and the type |
| `HeatDistribution.__init__`, `heat_distribution_system.py:408` (the EN 442 cap) | `for_type` | the same two sized fields on `HeatDistributionConfig` |
| `HeatDistributionControllerConfig.emitter_design_load_for`, `:1417` (the rating law) | `for_type` | `for_type_and_class`; the law's `fields` gain `emitter_design_supply_class` |
| `HeatDistributionControllerInformation`, `:1915` (the design flow) | `for_type` | `for_type_and_class(config.heating_system, config.emitter_design_supply_class)` |
| `DesignDay.supply_temperature_in_celsius`, `renovisor/emitters.py:294` (T_dd, the heat pump's rating point) | `for_type` | `for_type_and_class` with the class of section 4.4 |
| `RealizedDesignDay`, `renovisor/emitters.py:479` (flag (a), `generator_reach`) | `for_type` | reads the resolved controller's class from the realized record |
| `SemanticChecks._set_point_below_emitter_return`, `renovisor/request.py:2537` | `for_type` | `for_type_and_class` with the class of section 4.4; the design return is the lower one for a heat pump |

### 4.4 The translator

`EmitterRating` (`hisim/renovisor/emitters.py`) gets a sibling, the design-supply class per origin, written to
`HeatDistributionController.config.emitter_design_supply_class`:

| origin | class the translator uses for T_dd and the request check | written to the file |
|---|---|---|
| `OWN` | the house's own generator's | nothing, `AUTO` |
| `NEW_BY_MEASURE`, `FIRST_WATER_CIRCUIT` | the package's generator's (the generator the package installs, or the house's if it installs none) | nothing, `AUTO` |
| `KEPT` | the base case's generator's | the class, explicitly, beside `emitter_design_load_in_watt` |

The class of a catalogue generator is one function, `DesignSupplyClass.of_generator(HeatGenerator)` beside
`HeatGenerator.heat_pumps()` (`hisim/renovisor/vocabulary.py`): a heat pump is `LOW_TEMPERATURE`, every other
water-circuit generator `CONVENTIONAL`. A test pins it against the components: for every `HeatGenerator` with a twin,
the class the function gives equals the one the twin's generator config declares (detect, not prevent). The mapping
report's rating line names the design point beside the rating ("16,781 W at 70/55 °C, kept from the gas boiler's base
case"); the T_dd line names the class. The translator version is bumped (`TRANSLATOR_VERSION`); heads-up on
renovisorissues: every building heat pump on radiators and every heat-pump package with new radiators changes its
electricity (section 6).

The `not_implemented_yet.yaml` entries for `design_flow_temperature_in_celsius` stay as they are (section 8).

## 5. What changes and what does not

- **Results.** Only a heat pump on `RADIATOR` or `LOW_TEMPERATURE_RADIATOR` moves. No recorded twin does: the three
  heat-pump twins use floor heating, the one radiator twin (`basic_household_only_heating`) has a boiler. Boilers,
  district heating and floor heating keep today's numbers to the last digit.
- **Goldens.** 0 of 115 golden files (23 setups × 5 periods) need a bless; the goldens hold KPIs only.
- **RenoVisor.** 33 capability probes change their tier-1 verify diff (T_dd and the heat pump's
  `flow_temperature_in_celsius`): the 32 `field:already_performed_measures.heating_system.*` probes that put a heat
  pump on the anchor's radiators (origin `OWN`), and `pair:heat_pump_and_external_insulation_with_new_emitters`. The 35
  `KEPT` probes (`measure:heating_system`, `option:heating_system.*`) do not change. Capability statuses carry no
  numbers and do not change. `roadmap/renovisor/translation_map.html` quotes "75.0 °C" for a building heat pump on
  radiators eight times and is regenerated (`python -m hisim.renovisor map`), else `tests/renovisor/test_map.py` fails.
  The worked mockup does not change: its low-temperature radiator is written as floor heating until
  hisim-renovisor-translator-epc.1 lands; from then on it is 45/35 °C.
- **Public interfaces.** New configuration field `emitter_design_supply_class`; three new sizing facts; the mapping
  report's rating and T_dd notes; the translator version.
- **Unchanged.** `emitter_design_load_in_watt` and its rule; the kept emitters' rating; the heating curve's scale; the
  design flow's formula (its value moves with the spread, 15 → 10 K for heat-pump radiators); the heat pump's
  52 °C floor; the cost engine, which prices radiators per m² of floor area (`hisim/economics/adapter.py`), so the
  1.57× larger heat-pump radiators cost the same as a boiler's (a known limit, not changed here).

## 6. Measured results (2026-12-10, main b8f352d14, full year at 900 s)

Measured with an 11-line switch in `EmitterDesign.for_type` that returns the heat-pump column process-wide; correct
for every case whose emitters all belong to a heat pump, wrong for `KEPT`, which was therefore run without the switch
(under D2 its "after" is its "before" by construction). Details and every number:
`/home/noah/hisim/agent-tmp/emitter-by-generator/MEASUREMENT.md`.

Twin variants of `household_heatpump_building_sizer` (German SFH, Aachen, 7,781 W at −7 °C, 20 °C rooms, heat pump
rated 7,781 W at 52 °C, compressor reach 56.7 °C at −7 °C) with a one-line `heating_system` override:

| quantity | radiators 70/55 → 55/45 °C | low-temperature radiators 55/45 → 45/35 °C |
|---|---|---|
| emitter rating at its design point | 8,559 W → 8,559 W | 8,559 W → 8,559 W |
| same emitter at the old design point | 8,559 W → 13,440 W (1.57×) | 8,559 W → 14,125 W (1.65×) |
| T_dd | 70.0 °C → 55.0 °C | 55.0 °C → 45.0 °C |
| design mass flow | 0.137 → 0.205 kg/s | 0.205 → 0.205 kg/s |
| SPF of space heating | 2.63 → 3.18 | 3.23 → 3.64 |
| heat-pump space-heating electricity | 5,047 → 4,061 kWh (−19.5 %) | 3,990 → 3,479 kWh (−12.8 %) |
| backup rod electricity | 392 → 11.5 kWh | 10.9 → 9.3 kWh |
| mean / max heat-pump flow temperature | 48.8 / 77.7 → 42.3 / 61.7 °C | 41.6 / 61.3 → 37.5 / 54.1 °C |
| underheating (hours below set − 0.5 K) | 0 h → 0 h | 0 h → 0 h |

RenoVisor on the mockup's house (Irish SFH of 1975, 16,781 W at −3 °C, 21 °C rooms, heat pump rated 16,781 W at
max(T_dd, 52 °C), compressor reach 63.8 °C at −3 °C):

| quantity | (i) building heat pump, own radiators, empty package (`OWN`) | (ii) gas house + heat-pump package, kept radiators (`KEPT`) | (iii) gas house + heat-pump package + new radiators (`NEW_BY_MEASURE`) |
|---|---|---|---|
| emitter rating at its design point | 16,781 W (70/55) → 16,781 W (55/45) | 16,781 W (70/55), unchanged | 19,052 W (70/55) → 19,308 W (55/45) |
| same emitter at 70/55 °C | 16,781 → 26,352 W (1.57×) | 16,781 W | 19,052 → 30,320 W (1.59×) |
| T_dd = heat pump's rating flow | 75.0 → 58.9 °C | 75.0 °C | 70.0 → 55.0 °C |
| `generator_reach.cannot_reach_design_day_supply` | true → false | true | true → false |
| SPF of space heating | 2.89 → 3.44 | 2.89 | 3.04 → 3.62 |
| heat-pump space-heating electricity | 13,600 → 11,381 kWh (−16.3 %) | 13,600 kWh | 12,922 → 10,830 kWh (−16.2 %) |
| total electricity | 17,560 → 15,346 kWh | 17,560 kWh | 16,882 → 14,788 kWh |
| underheating (hours, K·h) | 0 h, 0 K·h → same | 0 h, 0 K·h | 0 h, 0 K·h → same |

Plausibility: the rating in W hardly moves because Q_n is stated at the type's own design point (+1.3 % at 21 °C from
the room conversion); the physical radiator grows 1.57× (n = 1.3) to 1.65× (n = 1.2), the design flow 1.5× (spread
15 → 10 K); the SPF rises 19–21 % for radiators and 13 % for low-temperature radiators, in line with 2–2.5 % per K of
mean flow (−6.5 to −8.4 K) plus the vanished rod; space heating delivered rises 0.1–1.8 % because the buffer's standby
loss, an internal gain, falls by up to 760 kWh; the energy balance closes in every run. Case (ii) equals case (i)
before to the last digit: without an envelope measure the kept rating equals the own rating and both run 70/55 °C
radiators with the same heat pump.

## 7. Verification

- **The fact** (`tests/test_generic_boiler.py`, `tests/test_generic_district_heating.py`,
  `tests/test_more_advanced_heat_pump_hplib.py`):
  each config's `sizing_facts` returns its class; `tests/test_sizing.py` keeps one `Size` term per new context field.
- **The resolution** (`tests/test_heat_distribution_system.py`, `tests/test_heating_curve.py`): a controller resolved
  beside a `LOW_TEMPERATURE` fact rates radiators at 55/45 °C and low-temperature radiators at 45/35 °C, beside a
  `CONVENTIONAL` fact at 70/55 and 55/45 °C, floor heating at 35/28 °C under both; the table of section 2.1 as a
  parametrised test of `for_type_and_class`; the curve and `HeatDistribution` built from the two temperature facts give
  the same `EmitterDesign` as the controller; a written `emitter_design_supply_class` is taken as it is; the design flow
  is Q_n,set / (c · spread) at the resolved spread (0.137 → 0.205 kg/s on the twin's radiators).
- **The translator** (`tests/renovisor/test_emitters.py`): a gas house with a planned heat pump and no emitter measure
  keeps its radiators at 70/55 °C, the file carries `emitter_design_supply_class: conventional` beside the rating, T_dd
  stays 75.0 °C on the mockup's house and `generator_reach` stays flagged (the owner's example of D2); a building heat
  pump's own radiators are 55/45 °C (T_dd 58.9 °C, not flagged); a heat-pump package with new radiators sizes them at
  55/45 °C (19,308 W, T_dd 55.0 °C); new low-temperature radiators beside a heat pump are 45/35 °C (once epc.1 writes
  them as themselves; until then the test states floor heating's 35/28 °C); floor heating is 35/28 °C under a boiler
  and a heat pump; `DesignSupplyClass.of_generator` agrees with every twin's generator declaration. The three tests
  whose numbers change: `test_a_heat_pump_on_new_70_55_radiators_is_flagged` (55 °C, no longer flagged; rename it),
  `test_a_heat_pump_bringing_the_first_water_circuit_gets_new_emitters` (19,052 → 19,308 W, 70 → 55 °C),
  `test_a_package_with_the_emitter_measure_sizes_new_emitters_to_its_own_load` (13,155 W grows about 1.3 %).
  `tests/renovisor/test_run.py::test_a_heat_pump_on_the_unrenovated_houses_radiators_runs_and_is_flagged` stays as
  it is (`KEPT`).
- **Golden gate**: unchanged, 0 of 115; the recorded twins stay byte-identical
  (`tests/test_energy_system_recording_fleet.py`).

## 8. Open questions

- **Q1. Does a stated `heat_distribution_system.design_flow_temperature_in_celsius` override the table?** Bead
  hisim-stated-design-flow-overrides-table-d25b (`owner-decision`, P3). Today the field is deliberately not read
  beside a heat pump (owner decision 2026-12-05, `not_implemented_yet.yaml`), and tracked by hisim-component-physics-4g9.4
  on the boilers. PR #1326 (branch `renovisor-design-flow-temperature`, closed 2026-12-10) rated the emitters at a
  stated design flow by restating the rating at the type's design point, which its review found inexact for the design
  flow and return (`/home/noah/hisim/agent-tmp/reviews/1326-round2-verified.md`, V1 to V9; its beads
  hisim-emitter-stated-design-point-b7d1 and hisim-renovisor-translator-epc.33 live on that branch and on the local
  branch `wip/restack-1326-partial`). Options: (a) the table alone, a stated value stays unread; (b) a stated value
  overrides the table's supply, like a DEAP heating design sheet overrides its default, with the type's spread, as an
  explicit design point written on the controller (candidate (b) of b7d1: the two temperature facts of section 4.2
  then come from two written fields instead of the class). Recommendation: (a) now, (b) when a request states a return
  temperature too or a measurement shows the difference matters. Until decided, nothing here reads the field.

## 9. Implementation plan and beads

Two pull requests on main, in this order:

| PR | Bead | Content | Tests |
|---|---|---|---|
| 1 | hisim-emitter-design-point-by-generator-f3c5 (components, P2) | `DesignSupplyClass`; the generators' fact; the controller's sized field; `for_type_and_class` and `EmitterDesign.at`; the two temperature facts read by the curve and `HeatDistribution`; the four HiSim sites of section 4.3; the schema | section 7, the fact and the resolution |
| 2 | hisim-renovisor-kept-emitter-design-point-f080 (renovisor, P2) | the translator's class per origin, written for `KEPT`; the three RenoVisor sites; the report notes; `of_generator`; the translation map; the translator version; heads-up | section 7, the translator |
| open | hisim-stated-design-flow-overrides-table-d25b (renovisor, P3, `owner-decision`) | Q1 | – |
| beside | hisim-legacy-capex-no-lt-radiator-row-5ccb (data, P2) | the legacy CAPEX table `capex_techno_economic_parameters` (`hisim/components/configuration.py`) has no `HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR` row for DE, so a twin with low-temperature radiators fails in CAPEX post-processing with a `KeyError`; found while measuring, independent of this spec | – |
| later | hisim-renovisor-translator-epc.1 (renovisor, P2) | writes `LOW_TEMPERATURE_RADIATOR` as itself; from then on the 45/35 °C row reaches the mockup | – |

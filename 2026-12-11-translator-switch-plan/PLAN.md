# Plan: hisim-assemblies-lt0b.24, the RenoVisor translator on site plus assembly imports

Measured on origin/main 197871651 (2026-12-11) in a throwaway worktree. All file:line references are to that commit.
The measurement scripts are in `scripts/` beside this file; their outputs were not kept (rerun them on 197871651).

## Summary (one page)

**What the translator does today.** It loads one recorded grouped twin per generator family
(`BaseFiles`, translate.py:492-613), then writes the house into it through **35 write sites**:
- 25 direct `state.write(...)` calls;
- 5 rating writes through `_write_or_fail`;
- 3 constructor swaps (Building, Weather, UTSPConnector);
- 2 selections of the `electricity_management` variant.

The stages and the economics also read the twin by component name at **10 read sites**, and a further ~15 places
outside translate.py do the same (economics.py, emitters.py, result.py, apply.py).

The translator adds and removes no component:
- "no PV" is a PV array pinned to 0 W;
- "no battery" selects the `metered_directly` variant;
- solar thermal selects a different twin;
- everything else is not implemented yet ("listed").

Over the 1220 capability probes (1153 translate, 67 are refused), the base files are:

| Base twin | Probes |
|---|---:|
| gas | 958 |
| heat pump | 68 |
| gas plus solar thermal | 28 |
| electric | 28 |
| oil | 26 |
| pellets | 16 |
| district heating | 13 |
| wood chips | 8 |
| hydrogen | 8 |
| heat pump plus solar thermal | 0 |

**What exists.**
- **Composed files.** Eight composed files reproduce eight twins, and each is proven by a twin gate (structure plus a
  one-day run, bit for bit): gas, oil, pellets, wood chips, hydrogen, district heating, electric, and the
  **air-source heat pump**. So the heat pumps can switch too, not only the generators the bead lists.
- **The variant without a battery.** I built the `metered_directly` option of five families (gas, heat pump, district
  heating, electric, wood chips) as composed files without `battery` and `control`. Each equals its twin, apart from
  the gates' known buffer/cylinder swap.
- **Solar thermal.** The two solar twins have no composed file yet (lt0b.23). Hydronic stage C, which blocked them, is
  closed (fxix.4).
- **No shared site file.** D17's single site file does not exist. There are three site shapes:
  - boiler and heat pump, with a buffer port;
  - district heating, with no buffer and `NO_STORAGE_MASS_FLOW_FIX`;
  - electric, with no water circuit.

  The **composed files are the natural new base files**: one per family, already gated against its twin.

**Gaps.** These are parameters the translator writes today that no assembly takes; the number of probes hit is in
brackets:
- boiler `boiler_type` (976);
- boiler `installation_year` (987). D18 reserves that name on the import and **forbids a parameter** of that name, but
  the boiler component reads it (contradiction);
- heat-pump `flow_temperature_in_celsius` (68);
- heat-pump heating rod (4);
- buffer volume beside boilers (2);
- cylinder heat-transfer coefficient (2);
- solar collector azimuth and tilt (28);
- PV `location` label (1153; nothing reads it).

**Ranges.** Assembly parameter ranges are enforced at import (EF-76, parameters.py:57) and are narrower than the
request bounds:
- **61 probe writes** (counted per write) fall outside a range;
- every zero-PV probe (1141) writes power 0, which the `[500, 30000]` range refuses.

A PV array at `share_of_maximum_pv_potential: 0` works (measured), so "no PV" needs no range change. The battery
state of health needs no new parameter, only a lower range end.

**Format gaps.**
- **Two PV arrays fail.** The site Building's `pv_heat` port is a required single-partner need: EF-7B, "2 candidates,
  no verb".
- **No PV import fails.** Removing the `pv` import fails both `pv_heat` and the battery's required `pv_peak_power`
  port (EF-7A).
- **Two PV quantities together are refused.** One probe writes PV share and power together, which `exactly_one_of`
  refuses (EF-77).

**Names change.** Imported members are named by address (`heating-Boiler`, `pv-pv_system-PVSystem`). Cost subjects in
the mapping report and in `economics_result.json` (`by_subject[].subject`), report targets and `hisim_targets` change
with them. So "identical outputs" can only mean **identical under a rename**, and D15 (the frontend's serialization of
addresses, still open) must be settled first.

**Recommended criterion.** Before the switch I measured the existing tier-1 verify: 1220 probes, 107 s; cells
req 1220 as_expected; map 323 / 897; sys 411 / 729 / 12 / 68. The criterion has five parts:
1. **Structure.** The structure of each family is proven by the twin gates, plus new build-only gates for
   `metered_directly`.
2. **Realized configurations.** Per probe, the realized (expanded, sized) configuration of every component equals the
   old one under the gates' rename map, apart from a short list of intended differences.
3. **Reports.** Mapping reports are equal after a target and subject rename; the verify matrix is identical; the
   capability document is identical apart from `hisim_targets` and the version.
4. **Sample runs.** About 24 sampled one-day runs, old against new, give equal result columns and KPIs.
5. **Cost.** A one-off local comparison of about 15 minutes, and about 20 s more CI per PR, permanently.

Reuse one `AssemblyResolver`. A fresh default resolver costs 104 ms per expansion, a warm one 3 ms; without that,
the translator gets about 3x slower.

**Recommended path.** Switch everything at once, after the solar composed files exist; no second writer on main.
1. Close the gaps (four small PRs).
2. Solar composed files (lt0b.23).
3. Build-only gates for `metered_directly`.
4. A refactor that routes all 35 writes through one role-based writer (byte-identical outputs).
5. The switch.
6. Several PV arrays (3e71).
7. Cleanup.

That is 10 to 11 PRs. Result-moving work goes before the refactor or after the switch, so the window stays clean:
f3c5/f080, c0e1 and epc.32.

**Owner decisions** (§7): D-1 one switch or per family; D-2 the verification criterion; D-3 ranges against request
bounds; D-4 no PV; D-5 the installation year against D18; D-6 boiler type; D-7 exposed names and D15; D-8 the twins
afterwards; D-9 PV instance keys and pricing; D-10 the PV location label; D-11 Building `pv_heat` for N arrays;
D-12 the spec's single site file against three; D-13 the freeze window.

---

## 1. Today's translator output

### 1.1 Base-file choice

`BaseFiles.select` (translate.py:570-591) picks a `*_building_sizer.grouped` twin by generator. The table is in
`BY_GENERATOR` (translate.py:516-533) and `WITH_SOLAR_THERMAL` (translate.py:536-540):

| Generator(s) | Twin | How it is read |
|---|---|---|
| condensing gas | gas | as is |
| conventional gas, conventional LPG | gas | `boiler_type: CONVENTIONAL` written (`BOILER_TYPE`, translate.py:543-547) |
| condensing LPG | gas | approximated |
| conventional oil | oil | as is |
| condensing oil | oil | `boiler_type: CONDENSING` written |
| HVO | oil | approximated |
| pellet, biomass | pellets | biomass approximated |
| woodchip | wood chips | as is |
| hydrogen | hydrogen | as is |
| air-source, ground-source, hybrid heat pump | heat pump | ground-source and hybrid approximated or listed |
| electric heating (and storage heater) | electric | as is |
| district heating | district heating | as is |
| condensing or conventional gas with a collector | gas + solar thermal | — |
| air-source heat pump with a collector | heat pump + solar thermal | — |

Solid fuel, micro CHP and warm air are refused by the validation and have no twin.

The generator's recorded name is in `GENERATOR_COMPONENT` (translate.py:550-561). The tabula.py archetype only feeds
the Building's constructor arguments (`_envelope`, translate.py:1400-1431).

The rule today is `DiffRule` (translate.py:392-489): only config values, constructor arguments and variant
selections may change; no component, input, sizing source or group is added. It runs on every translation
(translate.py:794-798, :1004).

### 1.2 Every write site

The edit helpers are `state.write` (translate.py:1306-1332), `state.swap` (:1334-1350) and `state.select`
(:1352-1363). The "Probes" column is the number of the 1153 translating probes that make the write (script
`probe_writes.py`). The "Assembly target" column is where the value goes after the switch.

**Site writes (components that stay site entries).** 16 write sites, about 10,300 writes over the probes.

| # | translate.py | Kind | Field (twin name) | Twins | Probes | Assembly target |
|---|---|---|---|---|---:|---|
| 1 | 1417 | swap | Building `for_tabula_code` | all | 1153 | site Building constructor |
| 2 | 1483 | write | Building.set_heating_temperature_in_celsius | all | 1152 | site |
| 3 | 1578 | write | Building.{roof,facade,floor,window,door}_u_value… (one call, 5 elements) | all | 1152 each | site |
| 4 | 1608 | write | Building.{element}_area_in_m2 | all | facade 1153, others 2 | site |
| 5 | 1675 | swap | Weather `for_location` | all | 1153 | site |
| 6 | 1739 | swap | UTSPConnector `for_household` | all | 1153 | site |
| 7 | 1931 | write | HeatDistributionController.heating_system | water-circuit twins | 1125 | site |
| 8 | 1995 | write | HeatDistributionController.emitter_design_load_in_watt | water-circuit twins | 1110 | site |

**Generator, buffer and cylinder** (become parameters of the `heating` and `dhw` imports):

| # | translate.py | Kind | Field (twin name) | Twins | Probes | Assembly target |
|---|---|---|---|---|---:|---|
| 9 | 1778 | write | <boiler>.boiler_type | gas, oil | 976 | **gap** |
| 10 | 2045 | write | MoreAdvancedHeatPumpHPLib.flow_temperature_in_celsius | heat pump | 68 | **gap** |
| 11 | 2147 | `_write_or_fail` | <gen>.maximal_thermal_power_in_watt / connected_load_in_w / maximum_electric_power_w (`RATED_POWER_BY_CLASS`, :848-853) | boilers, district heating, electric | 10 | `heating.power_in_watt` (range) |
| 12 | 2151 | `_write_or_fail` | heat pump standardized_scop_en14825_w35/w55 | heat pump | 16 | `heating.scop_en14825_w35/_w55` (range) |
| 13 | 2154 | `_write_or_fail` | SimpleHotWaterStorage.volume_heating_water_storage_in_liter | boilers, heat pump | 4 | heat pump: `heating.buffer_volume_in_liter`; boilers: **gap** |
| 14 | 2159 | `_write_or_fail` | heat pump heating_rod_rated_electrical_power_in_watt = 0 | heat pump | 4 | **gap** |
| 15 | 2194 | `_write_or_fail` | heat pump set_thermal_output_power_in_watt | heat pump | 16 | `heating.thermal_power_in_watt` (range) |
| 16 | 2462 | write | <boiler>.installation_year | boiler twins | 987 | **gap**, D18 conflict |
| 17 | 2529 | write | DHWStorage.volume_heating_water_storage_in_liter | all | 2 | `dhw.volume_in_liter` (range) |
| 18 | 2553 | write | DHWStorage.heat_transfer_coefficient_in_watt_per_m2_per_kelvin | all | 2 | **gap** |

**PV** (becomes the `pv` import's instance `pv_system`):

| # | translate.py | Kind | Field (twin name) | Twins | Probes | Assembly target |
|---|---|---|---|---|---:|---|
| 19 | 1684 | write | PVSystem.location (label) | all | 1153 | **gap**; G11 dropped it |
| 20 | 2643 | write | PVSystem.azimuth | all | 1153 | `pv.<key>.azimuth_in_degree` |
| 21 | 2644 | write | PVSystem.tilt | all | 1153 | `pv.<key>.tilt_in_degree` |
| 22 | 2646 | write | PVSystem.power_in_watt = 0 (no PV) | all | 1141 | refused by the range; `share 0` works (§2.4) |
| 23 | 2664 | write | PVSystem.share_of_maximum_pv_potential | all | 10 | `pv.<key>.share…`; refused (EF-77) beside a power: 1 probe |
| 24 | 2682 | write | PVSystem.power_in_watt | all | 2 | `pv.<key>.power_in_watt` (range) |

**Battery and energy management** (become the `battery` and `control` imports):

| # | translate.py | Kind | Field (twin name) | Twins | Probes | Assembly target |
|---|---|---|---|---|---:|---|
| 25 | 2787 | select | electricity_management = metered_directly | all | 1129 | drop the `battery` and `control` imports and the `optional-bind` lines naming them (measured equal, §2.3) |
| 26 | 2799 | select | electricity_management = ems_with_battery | all | 24 | keep both imports |
| 27 | 2829 | write | Battery.custom_pv_inverter_power… (stated) | battery | (24 total) | `battery.battery.power_in_watt` (range) |
| 28 | 2839 | write | Battery inverter power at 0.5 C | battery | | same |
| 29 | 2874 | write | Battery capacity (as new) | battery | | `battery.battery.capacity_in_kwh` (range) |
| 30 | 2883 | write | Battery capacity x state of health | battery | | same; 0.008 kWh observed |

**Solar thermal** (becomes the solar import; the base file waits for lt0b.23):

| # | translate.py | Kind | Field (twin name) | Twins | Probes | Assembly target |
|---|---|---|---|---|---:|---|
| 31 | 2932 | write | SolarThermalSystem.area_m2 | solar twins | 4 | `solar.area_in_m2` (range) |
| 32-35 | 2936, 2939, 2942, 2945 | write | SolarThermalSystem.azimuth / tilt (stated or roof default) | solar twins | 28 | **gap** (collector plane) |

The count is 25 `state.write` calls (the helper's own call at :2213 not counted), 5 `_write_or_fail` calls,
3 swaps and 2 selects: **35 write sites**.

By component:
- Building: 4
- Weather and UTSPConnector: 1 each
- HeatDistributionController: 2
- generator: 8
- buffer: 1
- DHWStorage: 2
- PVSystem: 6
- variant: 2
- Battery: 4
- SolarThermalSystem: 5

No probe combines a battery with a nonzero PV array; the 24 battery probes all have PV at 0 W.

**Read sites on the edited twin.** There are 10. Each must follow the names:
- `editor.build()` and `RealizedTwin.of` (translate.py:959, :967, :974, :2289, :2995);
- `editor.has(...)` (:1084, :1924, and :1320 and :1336 inside the helpers);
- `editor.entry(...)` (:1466, :1722, :1728, :2145 for the generator's class, :2195).

**Name readers outside translate.py:**
- `RealizedTwin.of` expands only groups (economics.py:427-453) and must expand imports first (`expand_imports`,
  hisim/energy_system/assemblies/expansion.py:316);
- `DeviceAssets` by component name (economics.py:285-311: `PVSystem`, `Battery`, `SolarThermalSystem`);
- `PHOTOVOLTAIC_COMPONENT` (economics.py:1300);
- the generator subject (economics.py:2359-2360);
- `EQUIPMENT_PATH` report lines `economic_context.existing_assets.<component>` (economics.py:1739);
- `DesignDaySupply.of_realized(realized, generator_component)` (emitters.py:515-553), called from result.py:281;
- report target strings in apply.py (:352-355, :1386, :1395, :1466, :1595).

`TwinEquipment` is keyed by class (economics.py:393-397) and survives unchanged.

### 1.3 Added or removed structure

The translator adds and removes nothing (rule above).
- **PV:** "no PV" is row 22 (pin 0 W), never a missing component.
- **Battery:** row 25 or 26 picks one of the two variant options.
- **Solar thermal:** chosen by base file. A collector beside another generator is listed (translate.py:2915-2917).
- **Ventilation, the car, air conditioning, night setback:** all listed (`_comfort`, `_unmodelled`; beads epc.2 to
  epc.5 for the structural ones).
- **Hot water:** every twin is `from_space_heating_cylinder`; other types are listed or approximated
  (translate.py:2486-2521).

## 2. The assemblies available today

The library is `energy_systems/assemblies/` (resolver default path, resolver.py:79-87). All of these are merged on
main. The gates are `tests/assemblies/test_twin_gates.py` over `COMPOSED_TWINS` (twins.py:93). Each gate checks:
- every component equals the twin under the rename map, apart from G7 and the buffer swap (twin_gate.py:160-178);
- the sequence (twin_gate.py:181-193);
- a one-day run in which every column and KPI is equal (twin_gate.py:141-158, :196-208).

### 2.1 What the switch needs

| Assembly | Parameters (range) | Interface | Gate |
|---|---|---|---|
| heating/gas_condensing_boiler | power_in_watt (5000-40000) | needs: surroundings, outside_air, heating_curve, dhw_temperature, fuel (natural_gas); provides: space_heating, dhw | gas |
| heating/oil_boiler | power_in_watt (10000-40000) | same, heating_oil | oil |
| heating/pellet_boiler | power_in_watt (8000-40000), minimum_runtime/resting | same, pellets | pellets |
| heating/wood_chip_boiler | power_in_watt (15000-60000), runtime/resting | same, wood_chips | wood chips |
| heating/hydrogen_boiler | power_in_watt (5000-40000) | same, hydrogen | hydrogen |
| heating/air_source_heat_pump | thermal_power_in_watt (2000-20000), scop w35 (2.5-6), w55 (2-4.5), buffer_volume_in_liter (50-1000) | + electricity, electricity_for_dhw; optional ems_modifier, ems_modifier_dhw | heat pump |
| heating/district_heating | power_in_watt (3000-30000) | heating_curve, distribution_temperature, dhw_temperature, fuel (district_heat); no buffer | district heating |
| heating/electric_resistive | power_in_watt (2000-20000) | heating_curve, dhw_temperature, building, electricity; dhw circuit only | electric |
| heating/solar_thermal | area_in_m2 (2-20) | weather, cylinder_temperature, electricity; provides solar_dhw | none (lt0b.23) |
| dhw/indirect_cylinder | volume_in_liter (100-1000) | surroundings, outside_air, hot_water_demand; dhw circuit end; **no solar_dhw end** | in all |
| pv/array | azimuth (0-360), tilt (0-90), power_in_watt (500-30000), share (0-1), inverter_location; `exactly_one_of [power, share]` | weather; provides production, fact peak_power | in all |
| storage/battery | capacity_in_kwh (1-30), power_in_watt (500-15000), location; `all_or_none_of` | **required** many fact pv_peak_power (battery.assembly.yaml:46) | in all |
| control/ems_self_consumption | three offsets | optional grid; flows; grid_balance | in all |
| supply/gas_connection, oil_tank, pellet_store, wood_chip_store, hydrogen_connection, district_heating_connection, electricity_grid | none | provider (+ meter) | in all |

`heating/air_source_heat_pump_space_heating_only` exists, but no twin uses it.

### 2.2 The site

There is no `energy_systems/site.energy_system.yaml`. Each composed file carries its site inline. Diffing the eight
sites gives three shapes:
- gas, oil, pellets, wood chips, hydrogen and heat pump are identical apart from one `order:` number;
- district heating has no buffer ports, and its HDS states `NO_STORAGE_MASS_FLOW_FIX`;
- electric has no HDS and no HDC, the curve uses the `direct_room_heating` preset, and the Building has a `heating`
  port to ElectricHeating.

Site ports that matter for the translator, in household_gas_building_sizer.composed.energy_system.yaml:
- `pv_heat: {partner: PVSystem}` is **required** (:41);
- `battery_heat` is optional (:42);
- `optional-bind: {temperature_modifier: control, battery_heat: battery}` is on Building (:45) and on
  HeatingCurveController (:81);
- the heat pump's `heating` import also has `optional-bind: {ems_modifier: control, ems_modifier_dhw: control}`
  (heat-pump composed file :97).

### 2.3 What I built and expanded (scripts `expand_try.py`, `metered_compare.py`)

| Variant of the gas composed file | Result |
|---|---|
| as committed | OK, 15 components |
| `battery`, `control` and their `optional-bind` lines removed | OK. Built and wired, it equals the grouped twin's `metered_directly` option under the gate rename, apart from the same buffer swap. Same result for heat pump, district heating, electric and wood chips. |
| two pv instances | **EF-7B** at Building: "required port 'pv_heat' (partner PVSystem) has 2 candidates … and no verb" |
| no pv import, battery kept | **EF-7A** pv_heat has no partner, and **EF-7A** battery pv_peak_power finds none |
| pv power 0 / 45 kW | **EF-76** outside [500, 30000] |
| boiler 60 kW | **EF-76** outside [5000, 40000] |
| battery 0.5 kWh / 250 W | **EF-76** twice |
| pv share 0 beside a battery of 5 kWh and 2500 W | OK; realized PV power 0.0, battery as stated |

### 2.4 Gaps: what the translator writes that no assembly takes

| Gap | Write site | Probes | Proposed parameter | Owner bead |
|---|---|---:|---|---|
| boiler `boiler_type` | 9 | 976 | `boiler_type: enum [CONDENSING, CONVENTIONAL]` on gas and oil (preset value as default, G9 writes no line) | none; new bead |
| boiler `installation_year` (picks the IWU efficiency row, generic_boiler.py:223, :453) | 16 | 987 | the **reserved** import field `installation_year` (imports_model.py:361-383), lowered into a member field of that name. A parameter of that name is refused by the library check, and D18 says no component reads it (decision D-5) | none; new bead |
| heat-pump flow temperature | 10 | 68 | `flow_temperature_in_celsius` on air_source_heat_pump (+ space-heating-only) | none |
| heat-pump heating rod (0 W when `electric_backup_heater: false`) | 14 | 4 | `heating_rod_power_in_watt`, default AUTO (9 kW or the rated output) | none |
| buffer volume beside boilers | 13 | 2 | `buffer_volume_in_liter` on the five boilers (AUTO, the gas or oil law) | none |
| cylinder insulation (heat-transfer coefficient halved) | 18 | 2 | `heat_transfer_coefficient_in_watt_per_m2_per_kelvin` on dhw/indirect_cylinder | none |
| collector plane | 32-35 | 28 | `azimuth_in_degree`, `tilt_in_degree` on heating/solar_thermal | lt0b.23 (its gate) |
| PV `location` label | 19 | 1153 | none: drop the write (G11, nothing reads `PVSystemConfig.location`) | decision D-10 |
| PV share beside a stated power | 23 | 1 | none: write the power only (the share has no effect when the power is pinned; config.py:131-134) | none |
| battery state of health | 30 | (24) | none: the translator keeps writing rated x SoH into `capacity_in_kwh`, whose description already says "usable". Needs the range's lower end | none |
| rated power per generator class | 11 | 10 | **not a gap**: every class's field is fed (`power_in_watt`, the heat pump's `thermal_power_in_watt`); only the table changes | none |
| ranges narrower than request bounds | 11-13, 15, 17, 24, 27-31 | 61 + 1141 at 0 W | see below and D-3 | none |
| Building `pv_heat` for N arrays | (3e71) | 0 today | `many: true` on a partner need, as on fact ports (binding.py:311, :646) | 3e71; new bead |
| cylinder `solar_dhw` circuit end | (solar) | 28 | an optional provided port (D20) on dhw/indirect_cylinder | lt0b.23 |

Side note: `maximal_thermal_power_in_watt` is the boiler's fuel input (hisim-component-physics-4g9.29, open), but the
translator writes the request's rated output there. This is unchanged by the switch.

**Values outside a range in the probes** (counted per write):

| Parameter | Values | Range | Writes |
|---|---|---|---:|
| heat-pump thermal power | 1 W, 40000 W | [2000, 20000] | 16 |
| battery capacity | 0.008, 0.2, 200 kWh | [1, 30] | 10 |
| heat-pump SCOP W35 | 1.009, 10 | [2.5, 6] | 8 |
| heat-pump SCOP W55 | 1.009, 10 | [2, 4.5] | 8 |
| battery power | 100 W, 100 kW | [500, 15000] | 8 |
| collector area | 0.1, 100 m² | [2, 20] | 4 |
| gas boiler power | 2000 W | min 5000 | 2 |
| district heating power | 2000 W | min 3000 | 2 |
| cylinder volume | 5 l | min 100 | 1 |
| PV power | 100 W | min 500 | 2 |

That is 61 writes, besides the 1141 zero-PV writes.

The request bounds behind these are request.py:1999-2024:
- PV arrays (0, 100 kW];
- battery capacity (0, 200 kWh], power (0, 100 kW];
- generator power (0, ∞);
- cylinder [5, 500] l;
- SCOP (1, 10];
- collector area (0, 100] m².

These are the edge probes; real requests in that band would fail at exit 5 after the switch.

## 3. Coverage

### 3.1 What maps fully onto assemblies today, gaps closed

Everything except solar thermal, by generator family:

| Generator(s) | Request share (probes) | Base after the switch | Extra parameters needed |
|---|---:|---|---|
| gas (condensing, conventional), LPG (approximated) | 958 | gas composed | boiler_type, installation_year, buffer volume |
| oil (conventional, condensing), HVO (approximated) | 26 | oil composed | same |
| pellet, biomass | 16 | pellets composed | installation_year, buffer volume |
| wood chips | 8 | wood chips composed | same |
| hydrogen | 8 | hydrogen composed | same |
| air-source, ground-source (approximated, as today), hybrid | 68 | heat-pump composed | flow temperature, rod |
| electric (and storage heater) | 28 | electric composed | none |
| district heating | 13 | district heating composed | none |

Each family works with or without a battery (the two `electricity_management` options), with zero or one PV array,
and with the cylinder.

**Ground source:** the bead says "no twin, so no assembly". The translator already runs ground source on the
air-source twin with an approximation note; it keeps doing that on `heating/air_source_heat_pump`, so its outputs
stay identical.

### 3.2 What still needs a twin

| Case | Why | Probes |
|---|---|---:|
| gas + collector | no composed file; cylinder lacks a `solar_dhw` end; collector plane gap | 28 |
| air-source heat pump + collector | same, and the twin needs its planned reorder and re-record first (§13 step 5: 55 of 127 weekly KPIs move) | 0 (no probe reaches it) |
| micro CHP, solid fuel, warm air | refused by validation, never translated | — |
| night setback, air conditioning, EMS without a battery, car, other hot-water types | not implemented in the twins either; listed | — |

### 3.3 One switch or per family

**One switch** (recommended):
- one writer, one base-file table and one rule check on main at every commit;
- it waits for lt0b.23. Hydronic stage C is closed, so lt0b.23 is unblocked;
- the refactor PR (§6, PR 7) makes the switch PR small, because it swaps a writer rather than rewriting 35 call sites.

**Per family, both paths living side by side:**
- the boiler families could switch a few weeks earlier, and solar thermal would stay on the twin path until lt0b.23;
- but translate.py, economics.py, emitters.py and result.py would carry two naming schemes (twin names and
  addresses), two diff rules and two base-file tables for that whole time;
- every PR touching the translator in that window has to be written and tested against both;
- this is the "two mechanisms" the owner avoids, and it buys little, since lt0b.23 is the only thing on the critical
  path.

**A third option, rejected:** switch everything and list solar thermal as not implemented until lt0b.23. It changes
28 probes' outputs (the collector disappears from the simulation), which breaks the bead's identity condition and
degrades a feature.

## 4. Verification

### 4.1 What is compared today

**`python -m hisim.renovisor verify`** (verify/__init__.py, runner.py:787-818) is not a regression check against a
baseline. It translates each probe and its base, and diffs request, mapping report and system as flat leaf tables
(verify/leaves.py). It checks that each probe moves what it announces. The output is a matrix of cell states; on
main: 1220 probes, 1214 translations, 107 s, 0 failures, 12 findings.

**The capability tests** build the capability document from the same probes (~100 s, `renovisor_probes` job) and
check its schema and the whitelist both ways. Again, no baseline.

**The twin gates** compare the built composed file with the twin under the rename map, plus a one-day run, bit for
bit (§2).

### 4.2 What "identical" can mean

| Criterion | Possible? | Cost |
|---|---|---|
| byte-identical YAML | no: imports instead of components | — |
| identical expanded, built system per probe | yes, under the rename map, with the gates' intended differences (G7, buffer swap, schema version) plus three of the switch's own (PV `location`, PV share beside a power, PV share 0 for "no PV") | build ~1.1 s per file (measured), about 45 min for all probes on both sides |
| identical realized configuration per probe (expanded and sized, not wired) | yes, the same rename and differences; the wiring (meter feeds) is covered per family by the gates | 25-30 ms per side with a warm resolver, about 1-2 min for all probes |
| identical simulation results per probe | yes in principle | about 4.5 s per one-day calculation (measured on the mockup), about 3 h for all 1153 probes on both sides; a stratified sample of about 24 takes about 4 min |
| identical mapping reports | after renaming targets and subjects; statuses, values and notes must match exactly | free beside the realized comparison |
| identical verify matrix | cell states and remarks per probe must match; diff paths are renamed | 107 s per side |
| identical capability document | identical apart from `hisim_targets` (documented "debugging only, consumers must not build logic on it", measure-capabilities.openapi.yaml:228-233) and the translator version | ~100 s per side |

### 4.3 Recommendation

**Structure per family: permanent, in CI.**
- The existing eight gates already prove structure and results for the `ems_with_battery` option.
- Add build-only gates for the `metered_directly` option of each family:
  - the composed file minus `battery` and `control` and their `optional-bind` lines;
  - compared with the grouped twin's option by `check_components` and `check_sequence`;
  - no run (about 2 s per gate, 8 gates).
- Rationale: the gates already show that the same structure and the same configuration give bit-identical runs.

**Values per probe: one-off, in the switch PR.** A comparison script (`scripts/renovisor_switch_compare.py`,
committed with the refactor PR and deleted in the cleanup PR) dumps, for every capability probe and every verify
base:
- the realized configuration of every component, renamed to twin names through `COMPOSED_TWINS[stem].rename`;
- the mapping report with targets and subjects renamed by one table;
- the verify cell states;
- the capability document without `hisim_targets`.

It runs once on main (old) and once on the branch (new), then diffs. Expected differences are listed by name in the
script, and anything else fails. About 10 minutes locally, the comparison report goes into the PR body.

**Sample runs: one-off.** About 24 one-day runs, old against new:
- 8 families x {no PV and no battery, PV, battery};
- each run compares every result column and KPI under the rename;
- about 4 minutes.

**Unchanged permanent CI:**
- tier-1 verify, which must keep 0 failures and the same findings;
- the capability tests;
- the twin gates.

**CI cost:** about +20 s in the `assemblies` job for the new gates, and no other permanent cost, provided the
translator reuses one `AssemblyResolver`. A fresh `AssemblyResolver.default()` per expansion costs 104 ms against
3 ms warm (script `timing2.py`). The translator calls `RealizedTwin.of` about twice per translation, so without
caching the probe jobs would go from ~100 s to ~5 min.

## 5. Several PV arrays (bead 3e71)

### 5.1 Today

`MeasureRegistry._arrays` (apply.py:1440-1466) sums the records:
- the power is the sum of the records' powers;
- the orientation is that of the largest record (`largest_array_index`, :1408-1437);
- for more than one record it reports `ARRAYS_SUMMED_NOTE` (:1358-1361) as approximated;
- `_report_arrays` (translate.py:2742-2774) reports each record.

The PV cost band (`min_in_euro_per_kwp`, `max_in_euro_per_kwp`, calculation-request.schema.json) is not read: it is
listed under `package.measures[].cost` (economics.py:1137-1144). No capability probe has more than one record.

### 5.2 Proposed

**Instances.** One `pv` instance per record:
- the instance parameters are power, azimuth and tilt;
- the record's `installation_year` goes into the instance's reserved `installation_year` field (D18), which dates its
  register entry;
- a record without a power cannot occur, since the validation requires one (request.py `_array_powers`);
- share-only (no records) stays one instance sized by share;
- "no PV" stays one instance at share 0 (D-4).

**Instance keys** (D-9). The contract's records carry no id: the v2 contract has none of §10.4's `id`, `replaces` or
`mounted_on`.
- The building's records in canonical order (the existing tie-break order) get `pv_system`, `pv_system_2`, …
- A single record keeps `pv_system`, so every one-array file stays as today.
- In a plan, the measure's `arrays` is the whole installation after the measure (its note: "the arrays it keeps and
  those it adds together").
- A planned record equal to a building record on (power, azimuth, tilt, installation_year) is **kept** and keeps
  that key.
- Every other planned record is **new**: `pv_added`, `pv_added_2`, … in canonical order.
- A building record the plan does not restate is **removed**.

**Site.** Building `pv_heat` needs several partners: a `many: true` partner need, lowered to one bare name per
partner in instance order (D-11). The battery's `pv_peak_power` already sums over the arrays (`Sum(Many)`, D10). The
EMS and grid meter observe every PV output by selector already.

**Economics.**
- `DeviceAssets`' single `PVSystem` device (economics.py:285-293) and `PHOTOVOLTAIC_COMPONENT` (:1300) become one
  subject per instance (`pv-<key>-PVSystem`), each bound to its own register entry: `ExistingAsset.subject`, and
  `own_register_entry` (hisim/economics/facts.py).
- A kept array stays a kept subject; a new one is bought; a removed one is replaced.
- The package's per-kWp band prices each **new** instance at band x `power_in_watt` / 1000 as a quoted purchase.
  The PV measure then leaves `UNREAD_COST_ITEM`: the cost block is read, and the not_implemented_yet entry narrows.
- Irish `IE_SEAI_SOLAR_PV` is per dwelling: kWp summed per stage, cap once, split pro rata (§10.4).

**Mapping report.**
- `arrays[i].{power_in_watt, azimuth_in_degree, tilt_in_degree}` lines become `used`, each with target
  `pv.<key>.<parameter>`;
- the summed note and `largest_array_index`'s orientation rule go;
- `_report_kept_orientation` stays for a plan with only a share (it keeps the building's largest array's orientation
  on the one instance);
- `economic_context.existing_assets.<subject>` gets one line per instance.

**Capability document.**
- The `arrays` option of `photovoltaic_system` loses its approximation;
- the measure's `cost` block is no longer listed;
- new probes for 2, 3 and 4 records, kept, added, removed and overfilled (§10.4) are added to `ProbeSet`;
- the `hisim_targets` name instance parameters.

**KPIs.** result.json reads KPIs by plain name and raises on a duplicate (kpis.py:115-133). PV has no component KPI
today (lt0b.19 moves them into PVSystem later): check then that N arrays do not duplicate a name result.json reads.

**Results move** only for requests with more than one record, and for PV costs priced from the band. No current
probe moves.

## 6. PR split

Rules for every PR:
- one fix per PR, stacked;
- each runs lint, mypy and the touched tests only;
- the assemblies job runs the gates and the harness;
- "goldens" means the golden gate.

| # | PR | Scope | Tests | Results / goldens | Size |
|---|---|---|---|---|---|
| 0 | (before the window) f3c5, f080, epc.32, c0e1 | already decided or open result-moving beads touching the generator, emitters or battery | theirs | yes, theirs | theirs |
| 1 | Boiler parameters | `boiler_type` on gas/oil; `buffer_volume_in_liter` on the 5 boilers; installation year per D-5 (if the reserved field: one lowering rule in the expansion plus the library check) | harness samples, a monotone on buffer volume, expansion tests for the year | none (defaults are the twins'; G9 writes no line) | M, 300-450 lines |
| 2 | Heat-pump parameters | `flow_temperature_in_celsius`, `heating_rod_power_in_watt` on both heat-pump assemblies | harness; expect or monotone on rod | none | S, 150 |
| 3 | Cylinder and collector parameters | cylinder heat-transfer coefficient; collector azimuth and tilt | harness | none | S, 120 |
| 4 | Ranges against request bounds (D-3) | widen ranges, or narrow `request.Bounds`, per parameter, measured at the new edges; one generic test that every request bound feeding an assembly parameter lies inside its range | harness PR tier at the new boundaries, the nightly hypercube | no twin; capability document bounds change if bounds narrow | M, 200-400 (+ fixes where a component fails at an edge) |
| 5 | Solar composed files (lt0b.23) | cylinder `solar_dhw` end (D20); `household_gas_solar_thermal_building_sizer.composed`; then the heat-pump+solar reorder and re-record and its composed file; gates; the collector sweep lt0b.23 asks for | twin gates | heat-pump+solar goldens move (re-record); the gas+solar golden does not | L; split 5a gas (M) and 5b heat pump (M, goldens) |
| 6 | `metered_directly` gates | build-only gates for every family | the gates themselves | none | S, 100 |
| 7 | Writer refactor, no behaviour change | one role-based writer: each of the 35 sites names a role (`site.Building.x`, `heating.power`, `pv[key].azimuth`, `battery.present`, …); one table maps roles to twin targets today; generator and subject names come from one names object instead of `BaseFiles.generator_component` and literal names in economics, emitters and result; commits `scripts/renovisor_switch_compare.py` | verify and capability document byte-identical against main (diff in the PR body); existing tests | none | M-L, 500-700 (translate.py, economics.py, emitters.py, result.py, apply.py target strings) |
| 8 | **The switch** | base files become the composed files; the writer writes site config, import parameters, pv instances and the presence of battery/control with their `optional-bind` lines; an import rule replaces `DiffRule` (only site values, constructor swaps, library parameters, instance sets, the two optional imports); `RealizedTwin.of` expands imports with one cached resolver; names become addresses (D-7); targets become import parameters; `TRANSLATOR_VERSION` 6.0.0; map regenerated; heads-up | the comparison of §4.3 (report in the PR body); tests/renovisor updated (~110 `Targets.` lines in 4 files, `base_file` 38 lines in 6 files) | values identical; names and targets change | L, 800-1200 |
| 9a | Many partner need (format) | `many: true` on a partner need; schema, docs, binding, tests; Building `pv_heat` in the composed files | assembly format tests; gates unchanged | none | M, 250 |
| 9b | Several PV arrays (3e71) | §5 | new probes; economics tests; report tests | yes, for multi-array requests only | L, 600-900 |
| 10 | Cleanup | delete the twin-target table, the twin half of `BaseFiles`, `DiffRule` and the comparison script; spec §10/§13/D17/D18 updated; close lt0b.24 (bead closure in this branch) | — | none | S, -300 |

Order: 0 → 1, 2, 3 (any order) → 4 → 5 → 6 → 7 → 8 → 9a → 9b → 10. Steps 1 to 6 do not touch translate.py; 7 and 8
do. No result-moving translator PR lands between 7 and 8 (D-13).

## 7. Decisions for the owner

### D-1 One switch, or per generator family with both paths for a while?

**Situation.** Every family except solar thermal has a gated composed file. Solar waits for lt0b.23, which hydronic
stage C no longer blocks.

**Options.**
- (a) One switch after lt0b.23.
- (b) Switch the boiler, heat-pump, electric and district-heating families now, and solar thermal later, with two
  writers, two naming schemes and two rule checks on main in between.
- (c) Switch everything and list solar thermal as not implemented until lt0b.23; 28 probes change and the collector
  stops being simulated.

**Recommendation: (a).** It keeps one mechanism, and only lt0b.23 sits on the critical path.

### D-2 What counts as "identical outputs"?

**Situation.** Byte-identical files are impossible: imports replace components, and member names become addresses.

**Options.**
- (a) Realized configurations per probe plus structure per family plus sampled runs (§4.3).
- (b) Full one-day runs of every probe, about 3 h one-off.
- (c) Built systems per probe, about 45 min.

**Recommendation: (a)**:
- permanent CI +20 s;
- one-off ~15 min;
- the expected differences named in the script: G7, the buffer swap, PV location, the share beside a power, and the
  zero-share PV.

### D-3 Ranges narrower than request bounds

**Situation.** Ranges are both the harness's test box (D24) and an import check (EF-76). After the switch, 61 probe
writes at the request bounds would be refused, ending at exit 5.

**Options.**
- (a) Widen ranges to the request bounds. Test boxes grow, and the harness may expose components failing at the
  edges (a 1 W heat pump, a 0.008 kWh battery).
- (b) Narrow `request.Bounds` to the ranges. This is a contract-visible change: the capability document publishes
  the bounds, and requests the frontend sends today would be refused.
- (c) Separate "accepted" from "tested" in the assembly format. This adds a concept, and values outside the tested
  box would contradict "may only pick tested assemblies" (§10.1).

**Recommendation:** (a) where the component holds at the new edge, (b) where it does not, decided per parameter in
PR 4 by measurement, and one test that pins request bounds inside ranges.

### D-4 How is "no PV" written?

**Situation.** Today the array is pinned at 0 W. 0 W lies outside the range, and dropping the import needs two
format changes (an optional `pv_heat`, and an optional battery `pv_peak_power` when the battery's sizes are stated).
It would also change columns and KPIs for 1141 probes.

**Options.**
- (a) Keep one instance at `share_of_maximum_pv_potential: 0`. Measured: power realizes to 0.0, a stated battery
  works, the outputs stay identical, and no format change is needed.
- (b) Drop the import (bead epc.2), with a measured result difference.

**Recommendation:** (a) in the switch, and (b) later as epc.2 with its own diff.

### D-5 Boiler installation year against D18

**Situation.** D18 says the installation year is a reserved import field "read by the economics … and never by a
component", and the library check refuses a parameter named `installation_year`. But `GenericBoilerConfig.installation_year`
picks the boiler's efficiency row (generic_boiler.py:223, :453).

**Options.**
- (a) Amend D18: the reserved field is the one source of the year, for the economics and for a member whose class
  declares an `installation_year` field.
- (b) A parameter with another name (`boiler_installation_year`). That gives two years for one boiler, which could
  disagree.
- (c) Drop the year's effect on efficiency. This is a result change and reverses a route-E decision.

**Recommendation: (a).**

### D-6 Boiler type

**Options.**
- (a) A `boiler_type` parameter on gas and oil.
- (b) Separate assemblies `gas_conventional_boiler` and `oil_condensing_boiler`.

**Recommendation: (a).** Only a config value differs, and D21's rule is "a choice is a parameter". D25 and D29 split
assemblies only where the structure differs.

### D-7 Names the outside sees

**Situation.** After the switch, cost subjects in `mapping_report.json` and in `economics_result.json`'s
`by_subject[].subject` become member addresses: `heating-HeatPump` instead of `MoreAdvancedHeatPumpHPLib`,
`pv-pv_system-PVSystem` instead of `PVSystem`. Report targets name import parameters, and one result.json provenance
sentence names the generator. D15 (how the frontend receives addresses) is still open (§14.2).

**Options.**
- (a) Accept the addresses, settle D15 first, and post a heads-up.
- (b) Keep twin names through a rename layer in the economics. The engine names subjects after simulated components,
  so the layer would have to rename its exports too; and 3e71 needs per-array names anyway.

**Recommendation: (a)**, with D15's option (b): separate fields per path element in the JSON documents.

### D-8 The recorded twins afterwards

**Situation.** The flat twins are the Python setups' records, the goldens' basis and the gates' reference. The
grouped twins are read by the HPC harness, the recording tools and about a dozen tests.

**Recommendation:** keep both, and only stop the translator from reading them. Retiring grouping is its own question
(D7: "revisited when no grouped twin is read").

### D-9 Several PV arrays: keys, "kept" and the price

**Recommended:**
- keys `pv_system`, `pv_system_2`, … for the building's records in canonical order, `pv_added`, … for new ones;
- a record is kept when power, azimuth, tilt and installation year are equal (shading and remaining performance do
  not make it new);
- a new array is priced at the band x kWp, using whichever band end the envelope subjects use today;
- the Irish grant is aggregated per dwelling.

**Alternative:** content-derived keys, which are stable without ordering rules but unreadable.

### D-10 The PV `location` label

**Options.**
- (a) Drop the write. G11 already dropped it from `pv/array`, nothing reads the field, and the file reads `AACHEN`
  for an Irish house.
- (b) Add a parameter.

**Recommendation: (a).** List it as an intended difference.

### D-11 Building `pv_heat` with several arrays

**Options.**
- (a) `many: true` on a partner need, mirroring fact ports.
- (b) A `bind:` list.
- (c) Remove the port and list PV systems some other way.

**Recommendation: (a).** One lowering rule, whatever the count (as G7 for facts).

### D-12 The spec's single site file against the code's three

**Situation.** §10.1 and D17 describe `energy_systems/site.energy_system.yaml`. The December code has three site
shapes, inline in eight composed files.

**Recommendation:** the composed files are the translator's base files (they are the gated ones), and §10.1 and D17
are amended. The spec's assembly names in §10.1 (`condensing_gas_boiler`, `electric_heating`,
`ground_source_heat_pump`) are amended to the library's.

### D-13 Freeze window

**Recommendation:** land result-moving translator or generator work before PR 7 or after PR 8, so the identity proof
is not mixed with intended changes. That covers f3c5/f080, which move 33 probes, epc.32 (P1), c0e1 (P1, battery
sizing) and 9c93.

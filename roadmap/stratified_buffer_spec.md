# Spec: the stratified space-heating buffer is a second component, interchangeable with `SimpleHotWaterStorage`, on the sub-stepped N-layer solver

Status: built (branch `bot/w3-eb26`, bead `hisim-stratified-buffer-eb26`), `StratifiedHotWaterStorage` implemented and measured; existing recorded twins remain on `SimpleHotWaterStorage`. Owner: Noah Pflugradt. Epic: `hisim-hydronics-fxix` (bead `hisim-stratified-buffer-eb26`). Builds on: `roadmap/stratified_water_storage_spec.md` (D1, D4, D5, D6, D7, D8, §4.1–§4.8), `roadmap/two_mode_buffer_spec.md`, `roadmap/hydronic_part_load_spec.md` (decisions 21–23), `roadmap/fluid_loops_spec.md`.

## 1. Problem

`SimpleHotWaterStorage` models the space-heating buffer as a single fully mixed water node (an iterated `MixedNode` in steps up to the run's part-load threshold, 600 s by default, and a `StartOfStepNode` in longer ones). Because all of the buffer water shares one temperature, the mixed model hides vertical thermal stratification:

- a heat generator sees the mixed temperature as its return instead of the colder water at the bottom of the buffer, reducing heat-pump COP;
- the heat distribution system draws the mixed temperature instead of the warmer water at the top of the buffer.

Decision D7 of `roadmap/stratified_water_storage_spec.md` deleted the non-conserving `heat_exchanger_is_present=False` mixing path from `SimpleHotWaterStorage` and deferred a physically conservative stratified space-heating buffer to a dedicated component class on the pattern of D5 (`StratifiedDHWStorage` beside `SimpleDHWStorage`).

## 2. Decisions

- **D1 — Separate interchangeable component `StratifiedHotWaterStorage` (`hisim.components.stratified_hot_water_storage.StratifiedHotWaterStorage`).** Follows D5 of `roadmap/stratified_water_storage_spec.md`: `SimpleHotWaterStorage` and all existing recorded twins and goldens remain untouched. `StratifiedHotWaterStorage` exposes exact interface parity (all inputs, outputs, fluid loops, energy ports, bidirectional default connections, `preset_buffer`, volume sizing law, `storage_heat_capacity_in_joule_per_kelvin` contribution, and economics facts `SPACE_HEATING_STORAGE`) so any energy-system YAML file switches by changing only the class path.
- **D2 — Direct (no-coil) hydraulic ports at top and bottom.** Unlike a coiled DHW cylinder, a parallel 4-pipe space-heating buffer connects hydraulically:
  - Primary and secondary heat generators inject supply at the top (`1.0`, layer `N`) and draw return from the bottom (`0.0`, layer `1`), driving downward through-flow during charging.
  - The heat distribution system draws supply from the top (`1.0`, layer `N`) and returns cooled water to the bottom (`0.0`, layer `1`), driving upward through-flow during discharge.
  - All port heights are configurable fractions in `[0, 1]`, with build-time refusals if a generator's outlet sits above its inlet or if the distribution's return inlet sits above its supply draw outlet.
  - Three diagnostic sensor pockets sit at `0.8` (upper), `0.5` (mid) and `0.2` (lower) of the tank height (`N = 10` layers, `lambda_eff = 1.0 W/(m K)`, `U` by `BufferHeatLoss.LAW` as in `SimpleHotWaterStorageConfig`, the largest loss of a new tank in the EU).
- **D3 — Reuse the pure sub-stepped N-layer solver under the D1 combined rule.** `StratifiedHotWaterStorage` reuses `StratifiedLayers` (`hisim/components/stratified_dhw_storage/layers.py`) generalized with `allow_upward_circuits=True` and zero tap draw (`demand_kg_per_s = 0.0`). Every pass runs `n = 1` when flow-free (all circuit flows zero) and otherwise `n = max(ceil(dt / 60 s), ceil(max_k Co_k), n_max)`, where `n_max` is reset to `1` in `i_save_state` and preserved across `i_restore_state`.
- **D4 — Heating and cooling flows with buoyancy inversion merging.** Because pipe ports do not move between heating and cooling, buoyancy merging (`StratifiedLayers.buoyancy_merge`, monotone non-decreasing bottom-to-top profile `T_1 <= ... <= T_N`) handles both modes identically: warm water entering at the bottom during cooling rises and mixes upward, chilled water entering at the top during cooling sinks and mixes downward, and total stored energy `sum_k C_k T_k` is conserved to float64 precision on every sub-step.
- **D5 — Smooth capacity-weighted mean temperature for control and part load in steps above the threshold.** Buoyancy merging breaks piecewise-linear single-layer end temperatures, and `MoreAdvancedHeatPumpHPLibControllerSpaceHeating` / `GenericBoilerController` / `HeatDistributionController` expect `WaterTemperatureAtStartOfStepInCelsius`, `WaterTemperatureAtEndOfStepInCelsius` and the three `WaterTemperatureAtEndOfStepWithout*` outputs to represent the same controlled buffer quantity (including for cooling-mode equilibrium inference and hysteresis-band cycle estimation on `storage_heat_capacity_in_joule_per_kelvin`). Because buoyancy merging conserves `sum_k T_k / N` identically, `StratifiedHotWaterStorage` publishes the equal-capacity mean across all `N` layers on `WaterMeanTemperatureInStorage`, `WaterTemperatureAtStartOfStepInCelsius` and `WaterTemperatureAtEndOfStepInCelsius`. Above the run's part-load threshold (`SimulationParameters.part_load_above_seconds`, 600 s by default), each `WaterTemperatureAtEndOfStepWithout<Circuit>InCelsius` output is the capacity-weighted mean end temperature of a counterfactual `StratifiedLayers.step` with that circuit's flow set to `0` (and repeats `WaterTemperatureAtEndOfStepInCelsius` when that circuit is already idle or in steps up to the threshold). Meanwhile, the hydraulic loop ports (`WaterTemperatureToHeatGenerator`, `WaterTemperatureToSecondaryHeatGenerator`, `WaterTemperatureToHeatDistribution`) publish the exact sub-step mean of the temperature at their configured outlet height (by default layer `1` for the generators and layer `N` for the heat distribution), delivering the full stratification effect while closing every fluid-loop and storage energy balance identically.

## 3. Terms

- **Direct hydraulic circuit**: a buffer circuit whose water enters at its inlet height and leaves at its outlet height, each divided between the two layers whose centres are next to it (`CoilPorts.inlet_weights`, `outlet_weights`), with no internal coil; its net heat into the buffer over the step is `m c (T_in - T_bar_out) dt`, positive for heating generators and negative for a heating distribution draw (positive for a cooling distribution return).
- **Sub-step mean outlet temperature `T_bar_out`**: `(1/n) sum_{i=1}^n T_{outlet,i}` over the `n` sub-steps of the pass; published as `WaterTemperatureToHeatGenerator` / `WaterTemperatureToSecondaryHeatGenerator` (by default the bottom layer `1`) and `WaterTemperatureToHeatDistribution` (by default the top layer `N`).
- **Capacity-weighted mean temperature**: `(1/N) sum_{k=1}^N T_k` over the `N` equal-volume layers; strictly invariant under buoyancy merging.

## 4. Design

### 4.1 Geometry and layer balance

The tank is the cylinder of `WaterVessel` (`hisim/components/shared/water_vessel.py`, `H = 4 R`), split into `N >= 2` equal-volume layers (`M_k = M / N`, `C_k = M_k c`, `UA_k` summing to the mixed buffer's `UA`, inter-layer conductance `UA_cond = lambda_eff A / (H / N)`).

In each sub-step of length `tau = dt / n`:

1. Upwind through-flows across internal boundaries `k / k+1` sum `-m_gen1 - m_gen2 + m_hds` (downward when generator flow exceeds load flow, upward when load flow exceeds generator flow, zero when balanced).
2. Explicit layer balance advances every layer with entering circuit streams, upwind through-flows, inter-layer conduction and standby loss.
3. Pool-adjacent-violators `buoyancy_merge` enforces `T_1 <= T_2 <= ... <= T_N` while conserving `sum_k C_k T_k`.

Summing over all `N` layers and all `n` sub-steps yields exact energy closure:

`sum_k C_k (T_end,k - T0_k) = Q_gen1 + Q_gen2 + Q_hds - Q_loss`

where each `Q_c = m_c c (T_in,c - T_bar_out,c) dt` matches the heat booked by the connected generator or heat distribution system bit-for-bit.

### 4.2 Ports, fluid loops and configuration

- `StratifiedHotWaterStorageConfig` carries every field, default, metadata entry, `VOLUME_LAW`, `SIZING_CONTRIBUTIONS` (`storage_heat_capacity_in_joule_per_kelvin`) and `preset_buffer` of `SimpleHotWaterStorageConfig`, plus `number_of_layers = 10`, direct port heights (`1.0`/`0.0` for primary and secondary generators; `0.0` return inlet / `1.0` supply outlet for heat distribution), diagnostic pocket heights (`0.8` / `0.5` / `0.2`), and `effective_vertical_conductivity_in_watt_per_meter_kelvin = 1.0`.
- Build-time refusals: `N < 2` or non-integer (`InvalidNumberOfLayersError`), any height outside `[0, 1]` (`PortHeightOutOfRangeError`), inverted generator or distribution ports (`InvertedCoilPortsError`), sensor pockets out of order (`InvertedSensorPocketsError`), steps above 600 s with a part-load threshold at or above the step (`WholeStepsTooLongError`: the circuits would run whole steps and overshoot, as in the mixed buffer), unstable explicit conduction `2 UA_cond dt / C_k > 1` (`ConductionStabilityError`), non-positive volume (`NonPositiveHeatCapacityError`), negative `U` or `lambda_eff` (`NegativeHeatLossCoefficientError`), any half-connected loop (`LoopConnectedByHalfError` in `i_prepare_simulation`), and no heat generator connected (`NoHeatGeneratorConnectedError` in `i_prepare_simulation`).
- Stratified-only diagnostic outputs: `WaterTemperatureOfLayer<1..N>AtStartOfStepInCelsius`, `{Upper,Mid,Lower}SensorWaterTemperatureAtStartOfStepInCelsius`, and `NumberOfSubsteps`.
- Registered in `hisim/economics/adapter.py` (`SPACE_HEATING_STORAGE`, sized in litres), `hisim/contracts/cost_facts.py` (`ADAPTER_PRICED_CLASS_NAMES`), `hisim/postprocessing/energy_balance/figure/sankey_style.yaml`, `hisim/renovisor/economics_assets.py`, `energy_systems/assemblies/test_partners.yaml`, `tests/default_connection_mapping.yaml`, `tests/test_config_contracts.py`, `tests/test_economics_adapter_contract.py`, `hisim/energy_system_v3.schema.json`, and bidirectional default connections on all buffer partners (`GenericBoiler`, `GenericBoilerController`, `HeatDistribution`, `HeatDistributionController`, `MoreAdvancedHeatPumpHPLib`, `MoreAdvancedHeatPumpHPLibControllerSpaceHeating`, `L1CHPController`).

## 5. What changes and what does not

- **Results**: zero changes to any existing recorded energy system, golden reference or `SimpleHotWaterStorage` run. Existing twins stay on `SimpleHotWaterStorage`.
- **Public interfaces**: adds `hisim.components.stratified_hot_water_storage.StratifiedHotWaterStorage` and `StratifiedHotWaterStorageConfig` (`preset: buffer`), adds `allow_upward_circuits: bool = False` (default unchanged) to `StratifiedLayers`, whose tap and mains temperatures are given by the caller, and adds `"StratifiedHotWaterStorage"` partner wiring and schema entries. The composed houses and RenoVisor's hydronic site name both buffer classes as the partner of their `buffer` port, so that the class path in the assembly is the only line that changes.

## 6. Verification

In `tests/test_stratified_buffer_storage.py` (`@pytest.mark.base`):

- Pure direct-port layer energy closure across heating, cooling, simultaneous and flow-free cases (`N in {2, 10, 20}`, `dt in {60, 900, 3600} s`), plug flow (upward and downward), balanced simultaneous flow, cooling-mode buoyancy merging, standby-loss/UA parity with `MixedNode`.
- Component save/restore D1 `n_max` lifecycle, buoyancy-invariant mean `T_end` and coarse-step counterfactual `Without...` temperatures, build-time refusals, `i_doublecheck` min/max layer checks, preset and sizing checks.
- Interface parity test via `ComponentSweep` asserting exact drop-in parity with `SimpleHotWaterStorage` on every input, output, fluid loop, energy port, bidirectional partner default connection, `cost_relevance`, economics facts, and shared config fields.
- Heat-pump twin swap test (`household_heatpump_building_sizer`, predefined occupancy, 2021-01-10 to 2021-01-17) at 60 s and 900 s verifying `balance_report.json` `verdict == "closes"`, 0 loop faults, 0 failing steps, lower HP return temperature, warmer HDS supply temperature, and D1 sub-step counts.
- The same house with the stratified buffer at 900 s and 3600 s: `Q_SH`, `E_SH` and `Q_HDS` within 1 % of the 60 s run.
- The part-load rule brings the end temperature into the target band within the passes before the first forced one.

In `tests/test_stratified_buffer_in_a_house.py`: every composed house and every house of RenoVisor with a buffer takes the stratified one by its class path alone.

## 7. Measured results

Measured on `household_heatpump_building_sizer.composed.energy_system.yaml` (Aachen TRY, floor heating, 386 l buffer at 50 l/kW, `N = 10`, `lambda_eff = 1.0 W/(m K)`, predefined occupancy) on the code of this change (2026-12-27), swapping `heating-Buffer` from `SimpleHotWaterStorage` (mixed) to `StratifiedHotWaterStorage` (stratified):

| Window & step | Buffer | Balance verdict | Loop faults | Buffer residual (kWh) | HP return `T_ret` (°C) | HP supply `T_sup` (°C) | HDS supply `T_sup` (°C) | `Q_SH` (kWh) | `E_SH` (kWh) | `SCOP_SH` | `Q_HDS` (kWh) | Buffer loss (kWh) | Avg / max passes | Steps with a forced pass (`> 12` passes) | Mean `n` (max) | Mean `T_10 - T_1` (K) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Jan 10–17, 60 s | Mixed | `closes` | 0 | `-3.13e-14` | 29.67 | 31.94 | 29.68 | 438.21 | 108.21 | 4.050 | 422.29 | 17.71 | 6.73 / 12 | 0 / 10,080 | — | — |
| Jan 10–17, 60 s | Stratified | `closes` | 0 | `6.35e-14` | 29.42 (−0.25 K) | 31.82 | 31.87 (+2.18 K) | 440.38 | 108.79 | 4.048 (−0.002) | 422.27 | 19.18 | 4.74 / 9 | 0 / 10,080 | 1.00 (1) | 2.70 |
| Jan 10–17, 900 s | Mixed | `closes` | 0 | `-4.48e-15` | 29.58 | 31.73 | 29.72 | 438.21 | 108.29 | 4.047 | 422.28 | 17.74 | 5.79 / 24 | 27 / 672 | — | — |
| Jan 10–17, 900 s | Stratified | `closes` | 0 | `6.65e-14` | 29.44 (−0.15 K) | 31.65 | 31.70 (+1.97 K) | 440.29 | 108.76 | 4.048 (+0.002) | 422.29 | 19.08 | 9.42 / 24 | 95 / 672 | 14.98 (15) | 2.62 |
| Jan 10–17, 3600 s | Mixed | `closes` | 0 | `1.50e-14` | 28.18 | 31.46 | 30.13 | 436.96 | 108.65 | 4.022 | 421.18 | 17.60 | 10.48 / 77 | 13 / 168 | — | — |
| Jan 10–17, 3600 s | Stratified | `closes` | 0 | `5.84e-14` | 29.20 (+1.02 K) | 31.55 | 31.44 (+1.31 K) | 439.94 | 108.44 | 4.057 (+0.035) | 422.40 | 18.62 | 14.65 / 77 | 57 / 168 | 59.65 (60) | 2.78 |
| Full year 2021, 60 s | Stratified | `closes` | 0 | `-1.72e-13` | 30.09 | 32.96 | 33.09 | 12,476.01 | 3,149.31 | 3.962 | 11,738.26 | 739.74 | 4.27 / 19 | 25 / 525,600 | 1.00 (1) | 3.32 |
| Full year 2021, 900 s | Mixed | `closes` | 0 | `-4.46e-14` | 30.43 | 33.00 | 30.61 | 12,427.62 | 3,143.88 | 3.953 | 11,730.90 | 699.37 | 5.31 / 34 | 1,345 / 35,040 | — | — |
| Full year 2021, 900 s | Stratified | `closes` | 0 | `1.26e-13` | 30.06 (−0.37 K) | 32.77 | 32.82 (+2.20 K) | 12,470.93 | 3,150.13 | 3.959 (+0.006) | 11,739.45 | 733.41 | 7.76 / 34 | 5,010 / 35,040 | 9.47 (15) | 2.65 |
| Full year 2021, 3600 s | Mixed | `closes` | 0 | `-7.53e-14` | 28.36 | 32.24 | 31.12 | 12,296.28 | 3,127.25 | 3.932 | 11,604.64 | 693.86 | 8.82 / 86 | 613 / 8,760 | — | — |
| Full year 2021, 3600 s | Stratified | `closes` | 0 | `1.79e-12` | 30.24 (+1.88 K) | 32.97 | 32.64 (+1.52 K) | 12,466.94 | 3,147.23 | 3.961 (+0.029) | 11,744.45 | 724.41 | 12.49 / 86 | 2,508 / 8,760 | 36.65 (60) | 2.65 |

Key observations:
- Every run closes the energy balance to float64 precision (at most `2e-12 kWh` residual over the run, `0` failing steps, `0` loop faults). At 60 s no step of the January week is forced and 25 of the year's 525,600 are. In longer steps, whose part load is iterated, more are forced than with the mixed buffer: 95 against 27 of 672 in the January week at 900 s, 5,010 against 1,345 of 35,040 in the year.
- On this low-temperature floor-heating twin (small 2–3 K emitter spread), stratification lowers the heat-weighted heat-pump return temperature by 0.25 K (January week, 60 s) and 0.37 K (full year, 900 s) and raises the heating-circuit supply temperature by 2.18 K and 2.20 K.
- The heat pump gains almost nothing from it here: its `SCOP_SH` is 4.048 instead of 4.050 in the January week at 60 s and 3.959 instead of 3.953 over the year at 900 s. Its electricity rises by 0.5 % in that week and by 0.2 % over the year, because the buffer loses more heat (34 kWh over the year) and the heating circuit takes a little more (9 kWh).
- Over the year the stratified buffer gives the same energies at every step length: against 60 s, `Q_SH`, `E_SH` and `Q_HDS` differ by at most 0.04 % at 900 s and 0.07 % at 3600 s. In the January week they differ by at most 0.03 % and 0.32 %; in the week of April 10–17 `E_SH` differs by 0.12 % and 1.09 %.
- At 3600 s the mixed buffer's return temperature is no reference: its start-of-step node gives the heat pump the temperature at the start of the hour, before the charge has warmed the water.

## 8. Open questions

- Whether any future heat-pump twin or assembly switches its default buffer from `SimpleHotWaterStorage` to `StratifiedHotWaterStorage` (and whether a dual-sensor hysteresis controller should read the upper/lower pockets) is left for a later owner decision (`hisim-heat-pump-buffer-plan-7e58`).

## 9. Beads

Epic `hisim-hydronics-fxix`.

| Bead | Content | PR |
|---|---|---|
| `hisim-stratified-buffer-eb26` (P2) | Spec, `StratifiedHotWaterStorage`, interface parity, tests and 60 s / 900 s measurements | `bot/w3-eb26` |

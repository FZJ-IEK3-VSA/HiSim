# Spec: the stratified space-heating buffer is a second component, interchangeable with `SimpleHotWaterStorage`, on the sub-stepped N-layer solver

Status: built (branch `bot/w3-eb26`, bead `hisim-stratified-buffer-eb26`), `StratifiedHotWaterStorage` implemented and measured; existing recorded twins remain on `SimpleHotWaterStorage`. Owner: Noah Pflugradt. Epic: `hisim-hydronics-fxix` (bead `hisim-stratified-buffer-eb26`). Builds on: `roadmap/stratified_water_storage_spec.md` (D1, D4, D5, D6, D7, D8, §4.1–§4.8), `roadmap/two_mode_buffer_spec.md`, `roadmap/hydronic_part_load_spec.md` (decisions 21–23), `roadmap/fluid_loops_spec.md`.

## 1. Problem

`SimpleHotWaterStorage` models the space-heating buffer as a single fully mixed water node (an iterated `MixedNode` at `dt <= 600 s` and a `StartOfStepNode` above `600 s`). Because all of the buffer water shares one temperature, the mixed model hides vertical thermal stratification:

- a heat generator sees the mixed temperature as its return instead of the colder water at the bottom of the buffer, reducing heat-pump COP;
- the heat distribution system draws the mixed temperature instead of the warmer water at the top of the buffer.

Decision D7 of `roadmap/stratified_water_storage_spec.md` deleted the non-conserving `heat_exchanger_is_present=False` mixing path from `SimpleHotWaterStorage` and deferred a physically conservative stratified space-heating buffer to a dedicated component class on the pattern of D5 (`StratifiedDHWStorage` beside `SimpleDHWStorage`).

## 2. Decisions

- **D1 — Separate interchangeable component `StratifiedHotWaterStorage` (`hisim.components.stratified_hot_water_storage.storage.StratifiedHotWaterStorage`).** Follows D5 of `roadmap/stratified_water_storage_spec.md`: `SimpleHotWaterStorage` and all existing recorded twins and goldens remain untouched. `StratifiedHotWaterStorage` exposes exact interface parity (all inputs, outputs, fluid loops, energy ports, bidirectional default connections, `preset_buffer`, volume sizing law, `storage_heat_capacity_in_joule_per_kelvin` contribution, and economics facts `SPACE_HEATING_STORAGE`) so any energy-system YAML file switches by changing only the class path.
- **D2 — Direct (no-coil) hydraulic ports at top and bottom.** Unlike a coiled DHW cylinder, a parallel 4-pipe space-heating buffer connects hydraulically:
  - Primary and secondary heat generators inject supply at the top (`1.0`, layer `N`) and draw return from the bottom (`0.0`, layer `1`), driving downward through-flow during charging.
  - The heat distribution system draws supply from the top (`1.0`, layer `N`) and returns cooled water to the bottom (`0.0`, layer `1`), driving upward through-flow during discharge.
  - All port heights are configurable fractions in `[0, 1]`, with build-time refusals if a generator's outlet sits above its inlet or if the distribution's return inlet sits above its supply draw outlet.
  - Three diagnostic sensor pockets sit at `0.8` (upper), `0.5` (mid) and `0.2` (lower) of the tank height (`N = 10` layers, `lambda_eff = 1.0 W/(m K)`, `U = 2.0 W/(m² K)` matching `SimpleHotWaterStorageConfig`).
- **D3 — Reuse the pure sub-stepped N-layer solver under the D1 combined rule.** `StratifiedHotWaterStorage` reuses `StratifiedLayers` (`hisim/components/stratified_dhw_storage/layers.py`) generalized with `allow_upward_circuits=True` and zero tap draw (`demand_kg_per_s = 0.0`). Every pass runs `n = 1` when flow-free (all circuit flows zero) and otherwise `n = max(ceil(dt / 60 s), ceil(max_k Co_k), n_max)`, where `n_max` is reset to `1` in `i_save_state` and preserved across `i_restore_state`.
- **D4 — Heating and cooling flows with buoyancy inversion merging.** Because pipe ports do not move between heating and cooling, buoyancy merging (`StratifiedLayers.buoyancy_merge`, monotone non-decreasing bottom-to-top profile `T_1 <= ... <= T_N`) handles both modes identically: warm water entering at the bottom during cooling rises and mixes upward, chilled water entering at the top during cooling sinks and mixes downward, and total stored energy `sum_k C_k T_k` is conserved to float64 precision on every sub-step.
- **D5 — Smooth capacity-weighted mean temperature for control and coarse-step (`dt > 600 s`) part load.** Buoyancy merging breaks piecewise-linear single-layer end temperatures, and `MoreAdvancedHeatPumpHPLibControllerSpaceHeating` / `GenericBoilerController` / `HeatDistributionController` expect `WaterTemperatureAtStartOfStepInCelsius`, `WaterTemperatureAtEndOfStepInCelsius` and the three `WaterTemperatureAtEndOfStepWithout*` outputs to represent the same controlled buffer quantity (including for cooling-mode equilibrium inference and hysteresis-band cycle estimation on `storage_heat_capacity_in_joule_per_kelvin`). Because buoyancy merging conserves `sum_k T_k / N` identically, `StratifiedHotWaterStorage` publishes the equal-capacity mean across all `N` layers on `WaterMeanTemperatureInStorage`, `WaterTemperatureAtStartOfStepInCelsius` and `WaterTemperatureAtEndOfStepInCelsius`. Above the part-load threshold (`dt > 600 s`), each `WaterTemperatureAtEndOfStepWithout<Circuit>InCelsius` output is the capacity-weighted mean end temperature of a counterfactual `StratifiedLayers.step` with that circuit's flow set to `0` (and repeats `WaterTemperatureAtEndOfStepInCelsius` when that circuit is already idle or when `dt <= 600 s`). Meanwhile, the hydraulic loop ports (`WaterTemperatureToHeatGenerator`, `WaterTemperatureToSecondaryHeatGenerator`, `WaterTemperatureToHeatDistribution`) publish the exact sub-step mean of their respective outlet layer (layer `1` for generators, layer `N` for heat distribution), delivering the full stratification effect while closing every fluid-loop and storage energy balance identically.

## 3. Terms

- **Direct hydraulic circuit**: a buffer circuit whose water enters at `inlet_layer` and leaves at `outlet_layer` with no internal coil; its net heat into the buffer over the step is `m c (T_in - T_bar_out) dt`, positive for heating generators and negative for a heating distribution draw (positive for a cooling distribution return).
- **Sub-step mean outlet temperature `T_bar_out`**: `(1/n) sum_{i=1}^n T_{outlet,i}` over the `n` sub-steps of the pass; published as `WaterTemperatureToHeatGenerator` / `WaterTemperatureToSecondaryHeatGenerator` (bottom layer `1`) and `WaterTemperatureToHeatDistribution` (top layer `N`).
- **Capacity-weighted mean temperature**: `(1/N) sum_{k=1}^N T_k` over the `N` equal-volume layers; strictly invariant under buoyancy merging.

## 4. Design

### 4.1 Geometry and layer balance

Cylinder geometry matches `SimpleWaterStorage.calculate_surface_area_of_storage` (`H = 4 R`), split into `N >= 2` equal-volume layers (`M_k = M / N`, `C_k = M_k c`, `UA_k` summing to the mixed buffer's `UA`, inter-layer conductance `UA_cond = lambda_eff A / (H / N)`).

In each sub-step of length `tau = dt / n`:

1. Upwind through-flows across internal boundaries `k / k+1` sum `-m_gen1 - m_gen2 + m_hds` (downward when generator flow exceeds load flow, upward when load flow exceeds generator flow, zero when balanced).
2. Explicit layer balance advances every layer with entering circuit streams, upwind through-flows, inter-layer conduction and standby loss.
3. Pool-adjacent-violators `buoyancy_merge` enforces `T_1 <= T_2 <= ... <= T_N` while conserving `sum_k C_k T_k`.

Summing over all `N` layers and all `n` sub-steps yields exact energy closure:

`sum_k C_k (T_end,k - T0_k) = Q_gen1 + Q_gen2 + Q_hds - Q_loss`

where each `Q_c = m_c c (T_in,c - T_bar_out,c) dt` matches the heat booked by the connected generator or heat distribution system bit-for-bit.

### 4.2 Ports, fluid loops and configuration

- `StratifiedHotWaterStorageConfig` carries every field, default, metadata entry, `VOLUME_LAW`, `SIZING_CONTRIBUTIONS` (`storage_heat_capacity_in_joule_per_kelvin`) and `preset_buffer` of `SimpleHotWaterStorageConfig`, plus `number_of_layers = 10`, direct port heights (`1.0`/`0.0` for primary and secondary generators; `0.0` return inlet / `1.0` supply outlet for heat distribution), diagnostic pocket heights (`0.8` / `0.5` / `0.2`), and `effective_vertical_conductivity_in_watt_per_meter_kelvin = 1.0`.
- Build-time refusals: `N < 2` or non-integer (`InvalidNumberOfLayersError`), any height outside `[0, 1]` (`PortHeightOutOfRangeError`), inverted generator or distribution ports (`InvertedCoilPortsError`), unstable explicit conduction `2 UA_cond dt / C_k > 1` (`ConductionStabilityError`), non-positive volume (`NonPositiveHeatCapacityError`), negative `U` or `lambda_eff` (`NegativeHeatLossCoefficientError`), and half-wired secondary generator circuit (`CoilWiredByHalfError` in `i_prepare_simulation`).
- Stratified-only diagnostic outputs: `WaterTemperatureOfLayer<1..N>AtStartOfStepInCelsius`, `{Upper,Mid,Lower}SensorWaterTemperatureAtStartOfStepInCelsius`, and `NumberOfSubsteps`.
- Registered in `hisim/economics/adapter.py` (`SPACE_HEATING_STORAGE`, sized in litres), `hisim/contracts/cost_facts.py` (`ADAPTER_PRICED_CLASS_NAMES`), `hisim/postprocessing/energy_balance/figure/sankey_style.yaml`, `hisim/renovisor/economics_assets.py`, `energy_systems/assemblies/test_partners.yaml`, `tests/default_connection_mapping.yaml`, `tests/test_config_contracts.py`, `tests/test_economics_adapter_contract.py`, `hisim/energy_system_v3.schema.json`, and bidirectional default connections on all buffer partners (`GenericBoiler`, `GenericBoilerController`, `HeatDistribution`, `HeatDistributionController`, `MoreAdvancedHeatPumpHPLib`, `MoreAdvancedHeatPumpHPLibControllerSpaceHeating`, `L1CHPController`).

## 5. What changes and what does not

- **Results**: zero changes to any existing recorded energy system, golden reference or `SimpleHotWaterStorage` run. Existing twins stay on `SimpleHotWaterStorage`.
- **Public interfaces**: adds `hisim.components.stratified_hot_water_storage.storage.StratifiedHotWaterStorage` and `StratifiedHotWaterStorageConfig` (`preset: buffer`), adds `allow_upward_circuits: bool = False` (default unchanged) to `StratifiedLayers`, and adds `"StratifiedHotWaterStorage"` partner wiring and schema entries.

## 6. Verification

In `tests/test_stratified_buffer_storage.py` (`@pytest.mark.base`):

- Pure direct-port layer energy closure across heating, cooling, simultaneous and flow-free cases (`N in {2, 5, 10, 20}`, `dt in {60, 900, 3600} s`), plug flow (upward and downward), balanced simultaneous flow, cooling-mode buoyancy merging, standby-loss/UA parity with `MixedNode`.
- Component save/restore D1 `n_max` lifecycle, buoyancy-invariant mean `T_end` and coarse-step counterfactual `Without...` temperatures, build-time refusals, series mode, `i_doublecheck` min/max layer checks, preset and sizing checks.
- Interface parity test via `ComponentSweep` asserting exact drop-in parity with `SimpleHotWaterStorage` on every input, output, fluid loop, energy port, bidirectional partner default connection, `cost_relevance`, economics facts, and shared config fields.
- Heat-pump twin swap test (`household_heatpump_building_sizer`, predefined occupancy, 2021-01-10 to 2021-01-17) at 60 s and 900 s verifying `balance_report.json` `verdict == "closes"`, 0 loop faults, 0 failing steps, lower HP return temperature, warmer HDS supply temperature, and D1 sub-step counts.

## 7. Measured results

Measured on `household_heatpump_building_sizer.composed.energy_system.yaml` (Aachen TRY, floor heating, 389 l buffer at 50 l/kW, `N = 10`, `lambda_eff = 1.0 W/(m K)`, predefined occupancy) on branch `bot/w3-eb26` (2026-12-26), swapping `heating-Buffer` from `SimpleHotWaterStorage` (mixed) to `StratifiedHotWaterStorage` (stratified):

| Window & step | Buffer | Balance verdict | Loop faults | Buffer residual (kWh) | HP return `T_ret` (°C) | HP supply `T_sup` (°C) | HDS supply `T_sup` (°C) | `Q_SH` (kWh) | `E_SH` (kWh) | `SCOP_SH` | `Q_HDS` (kWh) | Buffer loss (kWh) | Avg / max passes | Forced steps (`> 10`) | Mean `n` (max) | Mean `T_10 - T_1` (K) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Jan 10–17, 60 s | Mixed | `closes` | 0 | `1.11e-14` | 29.90 | 32.10 | 29.92 | 418.28 | 103.85 | 4.028 | 402.06 | 17.97 | 7.15 / 16 | 356 / 10,080 | — | — |
| Jan 10–17, 60 s | Stratified | `closes` | 0 | `-6.90e-15` | **29.60** (−0.30 K) | 31.93 | **32.01** (+2.09 K) | 420.25 | 104.30 | **4.029** (+0.001) | 402.02 | 19.31 | 4.82 / 12 | **4** / 10,080 | 1.00 (1) | 2.72 |
| Jan 10–17, 900 s | Mixed | `closes` | 0 | `9.01e-15` | 29.78 | 31.86 | 29.92 | 418.20 | 103.82 | 4.028 | 402.02 | 17.93 | 6.07 / 24 | 31 / 672 | — | — |
| Jan 10–17, 900 s | Stratified | `closes` | 0 | `3.74e-14` | **29.55** (−0.23 K) | 31.71 | **31.76** (+1.84 K) | 419.90 | 103.97 | **4.039** (+0.011) | 401.86 | 19.11 | 10.39 / 24 | 256 / 672 | 14.98 (15) | 2.61 |
| Full year 2021, 900 s | Mixed | `closes` | 0 | `6.60e-14` | 30.67 | 33.21 | 30.86 | 12,093.53 | 3,069.28 | 3.940 | 11,393.73 | 702.40 | 5.51 / 34 | 1,647 / 35,040 | — | — |
| Full year 2021, 900 s | Stratified | `closes` | 0 | `-1.93e-13` | **30.26** (−0.41 K) | 32.96 | **33.02** (+2.16 K) | 12,136.35 | 3,074.76 | **3.947** (+0.007) | 11,403.32 | 734.94 | 8.46 / 38 | 10,006 / 35,040 | 9.52 (15) | 2.69 |

Key observations:
- Every run closes the energy balance to float64 precision (`<= 2e-13 kWh` residual, `0` failing steps, `0` loop faults) and converges well below the pass limit (max 12 passes at 60 s, 24 on the January week at 900 s, 38 over the full year at 900 s).
- On this low-temperature floor-heating twin (small 2–3 K emitter spread), stratification lowers the heat-weighted heat-pump return temperature by **0.30 K** (60 s Jan week) / **0.41 K** (900 s full year), raises the heating-circuit supply temperature by **+2.09 K** (60 s) / **+2.16 K** (full year), and lifts `SCOP_SH` slightly (**4.028 → 4.029** at 60 s, **3.940 → 3.947** over the full year at 900 s).
- 900 s agrees closely with the 60 s reference on the stratified buffer: `T_ret` within `0.05 K`, `Q_SH` within `0.08 %`, `E_SH` within `0.32 %`, `SCOP_SH` within `0.25 %`, and `Q_HDS` within `0.04 %`.

## 8. Open questions

- Whether any future heat-pump twin or assembly switches its default buffer from `SimpleHotWaterStorage` to `StratifiedHotWaterStorage` (and whether a dual-sensor hysteresis controller should read the upper/lower pockets) is left for a later owner decision (`hisim-heat-pump-buffer-plan-7e58`).

## 9. Beads

Epic `hisim-hydronics-fxix`.

| Bead | Content | PR |
|---|---|---|
| `hisim-stratified-buffer-eb26` (P2) | Spec, `StratifiedHotWaterStorage`, interface parity, tests and 60 s / 900 s measurements | `bot/w3-eb26` |

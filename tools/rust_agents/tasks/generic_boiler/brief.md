# Task: the generic boiler, `GenericBoiler`, as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/generic_boiler/generic_boiler/` is a placeholder that refuses
every hand-over; write the component there as a **whole component** (D18 of the engine spec): built from the
component's interface alone, its configuration, the run's simulation parameters and its ports as wired, doing itself
what Python's `__init__` and `i_prepare_simulation` do, and then stepping, saving and restoring as Python's
`i_simulate`, `i_save_state` and `i_restore_state` do. Its results must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `GenericBoilerConfig` as realized for the run, every sized field resolved: `energy_carrier` (the
  fuel, a `LoadTypes` value such as `Gas`, `Oil`, `Pellets`, `WoodChips`, `Green Hydrogen`), `boiler_type`
  (`CONDENSING` or `CONVENTIONAL`), `minimal_thermal_power_in_watt` and `maximal_thermal_power_in_watt` (the burner's
  band on the boiler's curve basis), `seasonal_efficiency` and `installation_year` (each a number or null),
  `maximal_flow_temperature_in_celsius`, `minimal_lift_at_maximal_power_in_kelvin`, `pumps_space_heating_loop`, and
  fields only the reports read (costs, lifetime, `temperature_delta_in_celsius`, `consumption_in_kilowatt_hour`);
- `simulation_parameters`: the run's window, step length, year, number of timesteps, part-load threshold and the
  rest (`hisim_component::SimulationParameters`, read with `handover.parameters()?`);
- `input_names`, `connected_inputs`, `output_names`: its twelve inputs and fourteen outputs in the order `simulate`
  receives and answers them, and which inputs are wired;
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra. A read of any of them fails.

## What the component derives before its first step

Port `GenericBoiler.__init__` and `build` (`hisim/components/generic_boiler.py`), in their order:

1. **The efficiency curve** (`BoilerEfficiencySources.curve`): `unscaled_curve` takes the sourced test points of the
   fuel (hydrogen as gas), the boiler type and the vintage of the installation year (`BoilerVintage`,
   `InstallationYearBands`, `test_points`), adds the size law where the row follows it (`size_correction`:
   `SIZE_LAW_OFFSET + SIZE_LAW_SLOPE_PER_DECADE_OF_KILOWATT * log10(P_max / 1000)`), moves the points between the net
   and the gross calorific value (`gross_over_net`, `curve_basis`) and the condensing gain with them. A stated seasonal
   efficiency scales the curve (`highest_seasonal_efficiency`, `gross_to_curve_basis_factor`,
   `CombustionEfficiencyCurve.scaled`, `active_mode_seasonal_efficiency`, `highest_efficiency`). The heating values
   come from `PhysicsConfig.get_properties_for_energy_carrier` (`hisim/components/configuration.py`) and the reported
   basis from `CalorificBasis.reported_for` (`hisim/loadtypes.py`): port the numbers of the five fuels as constants and
   Python's arithmetic on them in its order (`higher / lower`, `18.89 / 17.52`, ...).
2. **The burner** (`BurnerModulation.on_reported_basis`): both powers times `reported_over_curve_basis`, the curve
   scaled by its inverse.
3. **The pump** (`ControllerLiftPump.sized_for`, `hisim/subcomponents/pumps.py`): its largest flow carries the
   maximal power times the curve's full-load efficiency over the minimal lift.
4. **The burner times** (`BurnerTimes.of_fuel`): pellets and wood chips keep a minimum firing time and pause, every
   other fuel none; counted in whole steps (`whole_steps`, `whole_steps_in_seconds`: `floor(seconds / step) * step`).
5. **The refusals of the construction**, each a `ValueError` with Python's message: a fuel without sourced test points
   (electricity, district heating, ...), a maximal power that is not finite and above 0, a seasonal efficiency above
   the boiler's ceiling, a pellet or wood-chip burner whose minimal power is not above 0. The warnings `build` logs for
   burner times shorter than a step are not part of the result.

The fuel constants `build` computes last (`heating_value_of_fuel_in_joule_per_m3`, `fuel_constants`) and
`fuel_consumption_in_liter`/`_kg` are for the reports; port them only where a refusal depends on them.

## The step

`i_simulate` and everything it calls: the operating mode (0 off, 1 space heating, 2 hot water; anything else, 3 the
parallel mode included, is refused with `ValueError`), the control signal (outside [0, 1], NaN included, refused),
`commanded_firing`, `space_heating_remainder_firing`, `whole_step_firing`, `fired_circuit`,
`fired_on_distribution_flow`, `part_loaded_firing_on_distribution_flow`, `BurnerTimes.burner_is_lit`,
`BurnerState.after_step`, `publish_firings`, `publish_firing`, `publish_idle_circuit`, and from `hisim/part_load.py`
`PartLoadCommand.requested_ratio` (an unwired requested ratio is 1.0; a wired one outside [0, 1] is refused with
`ValueError`) and `publish_actual_ratio`. From `hisim/hydronics.py`: `FluidStream`, `FluidStream.carrying`,
`at_part_load`, `throttled_supply_temperature_c`, `capped_hot_water_supply_temperature_c` (a hot-water set temperature
above the maximal flow temperature raises `SetTemperatureAboveMaximumError`, a `HydronicsError`; the refusal carries
that class name), `Water.SPECIFIC_HEAT_J_PER_KG_K` and `UnitConversion.JOULES_PER_WATT_HOUR`. The crate
`/workspace/rust/hydronics/` (`engine.rs`) is the accepted twin of `hisim/hydronics.py`: depend on it for those
functions rather than writing them again. Keep Python's order of reads: the control signal is checked before the mode,
and a requested ratio is read (and refused) only where Python reads it.

**The memory** is the burner's state, `committed_burner_state` and `burner_state` (`BurnerState`: lit or out, and
the seconds in that state; at the start out since `inf`). `i_save_state` commits the pass's state, `i_restore_state`
starts the pass from the committed one; `force_convergence` changes nothing in the step. `get_state`/`set_state` read
and write the two states for debugging; nothing checks them.

**What not to port.** The configuration is *realized*: Python's reader has decoded it, resolved every sized field and
validated it (`GenericBoilerConfig.__post_init__`: the seasonal efficiency's range, a whole installation year, a
positive flow temperature and minimal lift) before the hand-over is written, and the reader is where that belongs.
So do not re-implement the configuration's generic decoding and validation: no check of `component_id`, no
`ConfigSizingError`, no `__post_init__` check, no check of the simulation window. Read each field with
`hisim_component::Fields` as the type the configuration class declares, the enums with `Fields::wire_enum`. The sizing
(`scale_thermal_power`, `sizing_facts`, the presets), the reports and costs (`get_cost_capex`, `get_cost_opex`,
`get_component_kpi_entries`, `write_to_report`) and the default connections stay Python's.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18 and §4.9: what a whole component is and how it is
   checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item.
3. `/workspace/rust/component/src/` (`handover.rs`, `simulation_parameters.rs`, `numbers.rs` for Python's `min`/`max`,
   the `Twin` trait) and `/workspace/rust/hydronics/src/engine.rs`.
4. Accepted whole components to learn from: `/workspace/rust/components/more_advanced_heat_pump/heat_pump/` (a heat generator with a pump,
   `pumps.rs`) and `/workspace/rust/components/heat_distribution_system/heat_distribution/` (`part_load.rs`: `PartLoadCommand`).
5. The Python you port: `/workspace/hisim/components/generic_boiler.py` (from `BoilerType` to `GenericBoiler`'s
   `part_loaded_firing_on_distribution_flow`), `hisim/subcomponents/pumps.py` (`ControllerLiftPump`,
   `PumpOperatingPoint`, `PumpedWater`), `hisim/part_load.py` (`PartLoadCommand`, `PartLoadRule.validated_ratio`),
   `hisim/hydronics.py`, `hisim/loadtypes.py` (`CalorificBasis`) and `hisim/components/configuration.py`
   (`PhysicsConfig`).
6. `/workspace/tests/rust_twins/test_generic_boiler.py` and `harness.py`: the tests your crate must pass. A recorded
   trace is replayed **in order from the run's first timestep** on the component as built
   (`harness.replay_recorded_trace`, `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so
   a wrong constructor shows at the first call it changes. The construction refusals are checked by building the twin
   from a valid hand-over whose configuration is replaced by the refused one (`construction_refusal`).

## What to build

Change only `/workspace/rust/components/generic_boiler/generic_boiler/` (its `src/` and its `Cargo.toml`: add `hisim-hydronics` and what
else you need) and `Cargo.lock`. The Python module crate `rust/components/generic_boiler/generic_boiler/python/` is written and stays:
it exposes the type `GenericBoilerTwin` of your crate's root, so keep that name. Do not change the shared crates
(`hisim-component`, `hisim-python-bridge`, `hisim-hydronics`), another crate, `rust/Cargo.toml`, `rust/clippy.toml` or
`rust/rustfmt.toml`, and do not depend on another twin's crate (copy what you want from one); the gate refuses it. If a
shared crate lacks something, write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses
  a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra` or `check_state_kinds`.
- One Rust module per Python module: `generic_boiler.rs` (the configuration, the efficiency sources, the burner, the
  burner times and the component), `pumps.rs`, `part_load.rs`, `configuration.rs` (the fuels' properties),
  `loadtypes.rs` (the carriers and the calorific basis), `ports.rs`.
- Unit tests of what the harness does not show: the derived curve, burner band, pump flow and burner times of at least
  five configurations (each fuel, a vintage, a stated seasonal efficiency) as properties a reader can check
  (`system_docs/rust_coding_style.md` §7: round inputs, expected values that follow from the law the function
  implements, never a number copied from Python's output; agreement with Python is the harness's), and every refusal of
  the construction with Python's message. Build the tests' hand-overs from `/task/handover_example.json`'s shape.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/generic_boiler/generic_boiler/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_generic_boiler-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_generic_boiler.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=generic_boiler python scripts/golden_check.py --pairs household_gas_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ; the first is where your component and Python part.
To see what Python computes in its constructor, build the component from a hand-over:
`hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it (its
`efficiency_curve`, `burner`, `pump` and `burner_times`).

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected: the size law's `log10` is the one library function, and Python's
`math.log10` and Rust's `f64::log10` both call the C library's), full-year runs of the five boiler setups (gas, oil, pellets, wood chips, hydrogen) with this component
in mixed mode at 900 s and 60 s against their goldens, clippy clean, and no read of Python's internals.

## When you are done

Finish with a short report: what the component derives at construction, and from which Python it is ported; the last
results of the checks above; anything you could not make identical and why; anything the guidelines, `hisim-component` or
`hisim-hydronics` made hard, missed or got wrong; and the clippy result.

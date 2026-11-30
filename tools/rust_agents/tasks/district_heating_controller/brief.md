# Task: the district heating substation's controller, `DistrictHeatingController`, as a whole Rust component

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/generic_district_heating/district_heating_controller/` is a placeholder
that refuses every hand-over; write the component there as a **whole component** (D18 of the engine spec): built from
the component's interface alone, its configuration, the run's simulation parameters and its ports as wired, doing
itself what Python's `__init__` and `i_prepare_simulation` do, and then stepping, saving and restoring as Python's
`i_simulate`, `i_save_state` and `i_restore_state` do. Its results must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `DistrictHeatingControllerConfig` as realized for the run;
- `simulation_parameters`: the run's window, step length, year, number of timesteps and the rest
  (`hisim_component::SimulationParameters`, read with `handover.parameters()?`);
- `input_names`, `connected_inputs`, `output_names`: its ports as wired, in the order `simulate` receives and answers.
  Which ports exist depends on the configuration (`with_domestic_hot_water_preparation` adds the tank's temperature
  input and the hot-water set-temperature output); bind each port by its name, once;
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra. A read of any of them fails.

## What the controller does

**Construction.** `DistrictHeatingController.__init__` and `build` (`hisim/components/generic_district_heating.py`)
set the warm-water aim, 60 °C, refuse a hysteresis (`hysteresis_water_temperature_offset_in_celsius`) that is not a
finite number above 0 K and below that aim (`DiverterValve.require_valid_hysteresis` in
`hisim/components/dual_circuit_system.py`: a `ValueError` with Python's message, naming the field and "The district
heating controller"), and start in the mode `OFF`, saved as the previous mode.

**State.** The controller's whole memory is its mode, `controller_mode`: `i_save_state` copies it into
`previous_controller_mode`, `i_restore_state` copies it back. The simulator saves once per timestep and restores before
every pass, so every pass of a timestep decides from the mode the timestep began with.

**The step** (`i_simulate` and `determine_operating_mode`, in Python's order):

1. Under `force_convergence` it returns at once: it publishes nothing (every output `None`) and keeps its mode.
2. It reads the distribution water's temperature, the heating curve's set temperature and, with hot water, the tank's
   start-of-step temperature; the season is `HeatingSeason > 0.5` (a NaN is not the season).
3. The new mode is `DiverterValve.determine_operating_mode` from the mode before: space heating is needed in the season
   while the distribution water is below the set temperature plus the hysteresis (`space_heating_needed`); a hot-water
   charge (`hot_water_charge_needed`) starts below the aim less the hysteresis and, while the mode before is a charging
   mode (`CHARGING_MODES`: hot water alone or in parallel), goes on below the aim. Without the parallel option hot water
   has priority; with it, both needs give the parallel mode. A NaN fails every comparison.
4. The lifts: space heating asks for `float(max(set - water, 0.0))` (Python's `max`, so a NaN difference gives the NaN
   or 0 as Python's argument order has it), hot water for `DualCircuitHotWater.lift_in_kelvin`
   (`max(aim - tank, 0.0) + hysteresis`); a mode not asking for a circuit gives that circuit 0.
5. It publishes the two lifts, with hot water the hot-water supply set temperature (the tank's temperature plus the
   hot-water lift), and the mode's value (0 to 3) as a float.

`determine_operating_mode`'s last `else` (an unknown mode) cannot be reached from the four modes; port it as the
`ValueError` it raises if you keep the branch.

**What not to port.** The configuration is *realized*: Python's reader has decoded it and validated it before the
hand-over is written. Do not re-implement the configuration's generic decoding and validation: no check of
`component_id` or its names, no Python `float()` of a string, no check of the simulation window. Read each field with
`hisim_component::Fields` as the type the configuration class declares. Port the check the component's own `build` makes
(the hysteresis), and nothing above it. The reports (`get_cost_opex`, `get_cost_capex`, `get_component_kpi_entries`,
`write_to_report`) stay Python's.

`get_state` and `set_state` are in the `Twin` trait for debugging; make them read and write the mode (as Python's
snapshot names it, `controller_mode` and `previous_controller_mode`, an int), but nothing checks them.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18 and §4.9: what a whole component is and how it is
   checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item.
3. `/workspace/rust/component/src/`: the shared crate, in particular `handover.rs`, `simulation_parameters.rs`,
   `numbers.rs` (`py_max`, `py_float_repr`) and the `Twin` trait.
4. `/workspace/rust/components/heat_distribution_system/heat_distribution_controller/` and `/workspace/rust/components/more_advanced_heat_pump/controller_dhw/`
   (which ports part of `dual_circuit_system.py` into its own `dual_circuit_system.rs`): accepted controllers.
5. The Python you port: `/workspace/hisim/components/generic_district_heating.py` (the controller's configuration
   class, `__init__`, `build`, `i_simulate`, `determine_operating_mode`, `i_save_state`, `i_restore_state`) and
   `dual_circuit_system.py` (`HeatingMode`, `SetTemperatureConfig`, `DiverterValve`, `DualCircuitHotWater.lift_in_kelvin`).
6. `/workspace/tests/rust_twins/test_district_heating_controller.py` and `harness.py`: the tests your crate must pass. A
   recorded trace is replayed **in order from the run's first timestep** on the component as built
   (`replay_recorded_trace`, `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so a
   wrong mode shows at the first call it changes.

## What to build

Change only `/workspace/rust/components/generic_district_heating/district_heating_controller/` (its `src/` and, if you need them, dependencies in its
`Cargo.toml`, and `Cargo.lock`). The Python module crate `rust/components/generic_district_heating/district_heating_controller/python/` is written
and stays: it exposes the type `DistrictHeatingControllerTwin` of your crate's root, so keep that name. Do not change the
shared crates, another crate, `rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If a
shared crate lacks something, write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses
  a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra` or `check_state_kinds`.
- One Rust module per Python module: `generic_district_heating.rs` for the configuration, `__init__`, `build` and the
  step, `dual_circuit_system.rs` for the diverter valve and the hot-water lift, and a `ports.rs` binding the ports by
  name.
- Unit tests of what the harness does not show: the modes and lifts of a few operating points around the thresholds as
  properties a reader can check (`system_docs/rust_coding_style.md` §7: round inputs, expected values that follow from
  the law the function implements, never a number copied from Python's output; agreement with Python is the harness's),
  and every refusal of the hysteresis, with Python's message. Build the tests' hand-overs from
  `/task/handover_example.json`'s shape.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/generic_district_heating/district_heating_controller/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_district_heating_controller-*.whl
cd /workspace

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_district_heating_controller.py

# a year of the district-heated house in mixed mode against its golden (about a minute)
HISIM_TWINS=district_heating_controller python scripts/golden_check.py \
    --pairs household_district_heating_building_sizer:full_year_900s --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ; the first is where your component and Python part.
To see what Python computes in its constructor, build the component from a hand-over's configuration:
`hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected), the goldens of `household_district_heating_building_sizer` (a full year at
900 s and 60 s, the July week at 60 s, the first week at 900 s and 60 s) with this component in mixed mode, clippy
clean, and no read of Python's internals.

## When you are done

Finish with a short report: what the component derives at construction, and from which Python it is ported; the last
results of the checks above; anything you could not make identical and why; anything the guidelines or `hisim-component`
made hard, missed or got wrong; and the clippy result.

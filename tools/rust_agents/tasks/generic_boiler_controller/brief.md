# Task: the generic boiler's controller, `GenericBoilerController`, as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/generic_boiler/generic_boiler_controller/` is a placeholder
that refuses every hand-over; write the component there as a **whole component** (D18 of the engine spec): built from
the component's interface alone, its configuration, the run's simulation parameters and its ports as wired, doing
itself what Python's `__init__` and `i_prepare_simulation` do, and then stepping, saving and restoring as Python's
`i_simulate`, `i_save_state` and `i_restore_state` do. Its results must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `GenericBoilerControllerConfig` as realized for the run, every sized field resolved: `is_modulating`,
  `minimal_thermal_power_in_watt` and `maximal_thermal_power_in_watt` (copied from its boiler by the sizing),
  `set_temperature_difference_for_full_power`, `minimum_runtime_in_seconds`, `minimum_resting_time_in_seconds`,
  `with_domestic_hot_water_preparation`, `secondary_mode` (no step reads it), `hysteresis_water_temperature_offset`,
  `maximum_hot_water_priority_time_in_seconds` and `space_heating_interval_after_hot_water_priority_in_seconds`;
- `simulation_parameters`: the run's window, step length, part-load threshold and the rest
  (`hisim_component::SimulationParameters`, read with `handover.parameters()?`; `runs_part_load()` is Python's
  `SimulationParameters.runs_part_load`);
- `input_names`, `connected_inputs`, `output_names`: its ports in the order `simulate` receives and answers them, and
  which inputs are wired. The inputs differ with the configuration: the tank's start temperature
  (`WaterTemperatureInputFromDHWStorage`) exists only with hot water; whether the buffer's two end temperatures are
  wired decides whether the space-heating charge runs fractions of a step (`StartOfStepPartLoadControl.store_is_wired`);
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra. A read of any of them fails.

## What the component derives before its first step

Port `GenericBoilerController.__init__` (`hisim/components/generic_boiler.py`) in its order: the warm-water aim
(60 °C); the hysteresis check (`DiverterValve.require_valid_hysteresis`, `hisim/components/dual_circuit_system.py`: a
hysteresis that is not finite, above 0 K and below the aim is refused with Python's `ValueError` and message); the
hot-water supply set temperature (aim plus hysteresis); the minimum run and rest times in whole steps
(`whole_timesteps`, `BurnerTimes.whole_steps`: `floor(seconds / step)`; the warning for a time shorter than a step is
not part of the result); the two part-load parts of `hisim/part_load.py`, `PartLoadControl` for the hot-water charge
and `StartOfStepPartLoadControl` for the space-heating charge, with whether the run runs part load and whether the
buffer is wired; and `initial_state`.

## The step

The controller is an `ExplicitStateController` (`hisim/explicit_state_controller.py`): an unforced pass decides a new
state from the state at the step's start and publishes it, a forced pass republishes the last unforced pass's state
(`publish_forced`: with both requested ratios held at the boiler's actual ones by `publish_held` above the part-load
threshold), saving commits it, restoring does nothing. `hisim_component::explicit_state_controller` is the accepted Rust of
that lifecycle: implement its `Controller` trait. Its state record is `GenericBoilerControllerState`, the priority
timer (`HotWaterPriorityTimer`) inside it.

Port `decide`, `publish`, `publish_forced`, `space_heating_charge`, `determine_operating_mode`, `burner_command`,
`limit_hot_water_priority`, `enforce_minimum_run_and_idle_times` and `modulate_power`, and what they call:
`DiverterValve.determine_operating_mode` (with `parallel_space_heating_and_dhw_option` false), `space_heating_needed`,
`hot_water_charge_needed`, `HotWaterPriorityLimit.decide`; `PartLoadControl.next_requested_ratio`, `publish_held` and
`actual_ratio`, `PartLoadRule.next_part_load_ratio`, `aim_temperature_in_celsius` and `validated_ratio`;
`StartOfStepPartLoadControl.runs_fractions`, `next_requested_raising_ratio` (with its budget), `publish_held` and
`actual_ratio`, `StartOfStepPartLoadRule.raising_ratio`. An actual ratio outside [0, 1] is refused with `ValueError`
where Python reads it, and only there. The operating mode is published as its number (0 off, 1 space heating, 2 hot
water).

**What not to port.** The configuration is *realized*: Python's reader has decoded it, resolved every sized field and
validated it (`GenericBoilerControllerConfig.__post_init__`: the minimum times and the priority times,
`HotWaterPriorityLimit.require_valid_times`) before the hand-over is written, and the reader is where that belongs. So
do not re-implement the configuration's generic decoding and validation: no check of `component_id`, no
`ConfigSizingError`, no `__post_init__` check, no check of the simulation window. Read each field with
`hisim_component::Fields` as the type the configuration class declares. The hysteresis check is the component's own
(`__init__`), so port it. The reports and costs (`get_cost_opex`, `get_cost_capex`, `get_component_kpi_entries`,
`write_to_report`) and the default connections stay Python's.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18 and §4.9: what a whole component is and how it is
   checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item.
3. `/workspace/rust/component/src/` (`handover.rs`, `simulation_parameters.rs`, `explicit_state_controller.rs`,
   `numbers.rs` for Python's `min`/`max`, the `Twin` trait).
4. Accepted controllers to learn from: `/workspace/rust/components/more_advanced_heat_pump/controller_dhw/` (`dual_circuit_system.rs`:
   the priority limit and timer) and `/workspace/rust/components/more_advanced_heat_pump/controller_space_heating/` and
   `/workspace/rust/components/heat_distribution_system/heat_distribution_controller/` (`part_load.rs`). Copy what you need into your crate; do not
   depend on them.
5. The Python you port: `/workspace/hisim/components/generic_boiler.py` (`GenericBoilerControllerConfig`,
   `GenericBoilerControllerState`, `GenericBoilerController`; `BurnerTimes.whole_steps`),
   `hisim/explicit_state_controller.py`, `hisim/components/dual_circuit_system.py` and `hisim/part_load.py`.
6. `/workspace/tests/rust_twins/test_generic_boiler_controller.py` and `harness.py`: the tests your crate must pass. A
   recorded trace is replayed **in order from the run's first timestep** on the component as built
   (`harness.replay_recorded_trace`, `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so
   a wrong constructor shows at the first call it changes. The construction refusals are checked by building the twin
   from a valid hand-over whose configuration is replaced by the refused one (`construction_refusal`).

## What to build

Change only `/workspace/rust/components/generic_boiler/generic_boiler_controller/` (its `src/` and, if you need them, dependencies in its
`Cargo.toml`) and `Cargo.lock`. The Python module crate `rust/components/generic_boiler/generic_boiler_controller/python/` is written
and stays: it exposes the type `GenericBoilerControllerTwin` of your crate's root, so keep that name. Do not change the
shared crates (`hisim-component`, `hisim-python-bridge`, `hisim-hydronics`), another crate, `rust/Cargo.toml`, `rust/clippy.toml`
or `rust/rustfmt.toml`, and do not depend on another twin's crate; the gate refuses it. If a shared crate lacks
something, write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses
  a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra` or `check_state_kinds`.
- One Rust module per Python module: `generic_boiler.rs` (the configuration, the state record and the controller),
  `dual_circuit_system.rs`, `part_load.rs`, `ports.rs`.
- Unit tests of what the harness does not show: the derived values (supply set temperature, minimum times in steps,
  whether each part runs part load or fractions) of at least four configurations as properties a reader can check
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
(cd components/generic_boiler/generic_boiler_controller/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_generic_boiler_controller-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_generic_boiler_controller.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=generic_boiler_controller python scripts/golden_check.py \
    --pairs household_pellets_building_sizer:full_year_900s --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ; the first is where your component and Python part.
To see what Python computes in its constructor, build the component from a hand-over:
`hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected), full-year runs of the five boiler setups (gas, oil, pellets, wood chips,
hydrogen) with this component in mixed mode at 900 s and 60 s against their goldens, clippy clean, and no read of
Python's internals.

## When you are done

Finish with a short report: what the component derives at construction, and from which Python it is ported; the last
results of the checks above; anything you could not make identical and why; anything the guidelines or `hisim-component`
made hard, missed or got wrong; and the clippy result.

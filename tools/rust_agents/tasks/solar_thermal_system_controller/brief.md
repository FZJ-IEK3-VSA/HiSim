# Task: the solar thermal system's controller, `SolarThermalSystemController`, as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate
`/workspace/rust/components/solar_thermal_system/solar_thermal_system_controller/` is a placeholder that refuses every
hand-over; write the component there as a **whole component** (D18 of the engine spec): built from the component's
interface alone, its configuration, the run's simulation parameters and its ports as wired, doing itself what Python's
`__init__` and `i_prepare_simulation` do, and then stepping, saving and restoring as Python's `i_simulate`,
`i_save_state` and `i_restore_state` do. Its results must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `SolarThermalSystemControllerConfig` as realized for the run: its `component_id` and nothing else; every
  number the controller uses is a constant of its class;
- `simulation_parameters`: the run's window, step length, part-load threshold and the rest
  (`hisim_component::SimulationParameters`, read with `handover.parameters()?`; `runs_part_load()` is Python's
  `SimulationParameters.runs_part_load`);
- `input_names`, `connected_inputs`, `output_names`: its ports in the order `simulate` receives and answers them, and
  which inputs are wired (an unwired input reads 0.0);
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra, and its `repository` is empty: it reads and publishes nothing in the simulation repository (D20). A read of
  any of them fails.

## What the component derives before its first step

Port `SolarThermalSystemController.__init__` (`hisim/components/solar_thermal_system.py`) in its order: the part-load
control (`PartLoadControl` of `hisim/part_load.py`, with whether the run runs part load) on the tank's end temperature
and the collector's actual ratio, and the state (`SolarThermalSystemControllerState`: the pump did not run, the
full-storage stop does not hold) in both references. `i_prepare_simulation` does nothing.

## The step

Port `i_simulate`, `full_storage_stop_holds`, `pump_runs` and `pump_ran_as_reported`, and what they call, in their
order: the full-storage stop (above 80 °C it holds; held in the saved state, it holds until the tank falls 3 K below);
a forced pass republishes what the collector reported (the signal from the actual ratio, `PartLoadControl.publish_held`
above the threshold, nothing below it); an unforced pass switches the pump with the saved state choosing the 7 K
switch-on or the 3 K switch-off difference, publishes the signal (1 or 0) and the requested ratio
(`PartLoadControl.publish`: the 80 °C target first, then `next_requested_ratio`, `PartLoadRule.next_part_load_ratio`,
`aim_temperature_in_celsius`, `validated_ratio`); the state records whether the pump ran (running and a ratio above 0)
and whether the stop holds. An actual ratio outside [0, 1] is refused with Python's `ValueError` where Python reads it,
and only there. Saving copies the state into the saved one; restoring does nothing, as Python's does: the step reads
only the saved state.

**What not to port.** The configuration is *realized* and has nothing to check: no check of `component_id`, no
`ConfigSizingError`, no check of the simulation window. The reports and costs (`get_cost_opex`, `get_cost_capex`,
`get_component_kpi_entries`, `write_to_report`) and the default connections stay Python's.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18, D20 and §4.9: what a whole component is and how
   it is checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item, and §7 for unit tests.
3. `/workspace/rust/component/src/` (`handover.rs`, `simulation_parameters.rs`, `numbers.rs` for Python's `min`/`max`,
   the `Component` trait).
4. Accepted controllers to learn from: `/workspace/rust/components/generic_boiler/generic_boiler_controller/` and
   `/workspace/rust/components/heat_distribution_system/heat_distribution_controller/` (`part_load.rs`). Copy what you
   need into your crate; do not depend on them.
5. The Python you port: `/workspace/hisim/components/solar_thermal_system.py` (`SolarThermalSystemControllerConfig`,
   `SolarThermalSystemController`, `SolarThermalSystemControllerState`) and `hisim/part_load.py`.
6. `/workspace/tests/rust_twins/test_solar_thermal_system_controller.py` and `harness.py`: the tests your crate must
   pass. A recorded trace is replayed **in order from the run's first timestep** on the component as built
   (`harness.replay_recorded_trace`, `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so
   a wrong constructor shows at the first call it changes.

## What to build

Change only `/workspace/rust/components/solar_thermal_system/solar_thermal_system_controller/` (its `src/` and, if you
need them, dependencies in its `Cargo.toml`) and `Cargo.lock`. The Python module crate in its `python/` folder is
written and stays: it exposes the type `SolarThermalSystemControllerTwin` of your crate's root, so keep that name. Do
not change the shared crates (`hisim-component`, `hisim-python-bridge`), another crate, `rust/Cargo.toml`,
`rust/clippy.toml` or `rust/rustfmt.toml`, and do not depend on another component's crate; the gate refuses it. If a
shared crate lacks something, write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses
  a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra` or `check_state_kinds`.
- One Rust module per Python module: `solar_thermal_system.rs` (the state and the controller), `part_load.rs`,
  `ports.rs`.
- Unit tests of what the harness does not show, as properties a reader can check (`system_docs/rust_coding_style.md`
  §7: round inputs, expected values that follow from the law, never a number copied from Python's output; agreement
  with Python is the harness's): the switch-on and switch-off differences as hysteresis (a pump that ran keeps running
  down to 3 K, one that did not starts only above 7 K); the full-storage stop holding from above 80 °C down to 77 °C and
  not below; the requested ratio 1 at and below the part-load threshold; a forced pass following the reported ratio;
  and every refusal with Python's class.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/solar_thermal_system/solar_thermal_system_controller/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_solar_thermal_system_controller-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_solar_thermal_system_controller.py

# a full year of a real household in mixed mode against its golden (about two minutes)
HISIM_TWINS=solar_thermal_system_controller python scripts/golden_check.py \
    --pairs household_heatpump_solar_thermal_building_sizer:full_year_900s --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ; the first is where your component and Python part.
To see what Python computes in its constructor, build the component from a hand-over:
`hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected), full-year runs of the three setups with a solar thermal system (the gas
and the heat-pump building sizers, the gas household) with this component in mixed mode at 900 s and 60 s against their
goldens, clippy clean, and no read of Python's internals.

## When you are done

Finish with a short report: what the component derives at construction, and from which Python it is ported; the last
results of the checks above; anything you could not make identical and why; anything the guidelines or
`hisim-component` made hard, missed or got wrong; and the clippy result.

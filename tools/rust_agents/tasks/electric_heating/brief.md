# Task: the direct electric heater, `ElectricHeating`, as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/generic_electric_heating/electric_heating/` is a placeholder that refuses
every hand-over; write the component there as a **whole component** (D18 of the engine spec): built from the
component's interface alone, its configuration, the run's simulation parameters and its ports as wired, doing itself
what Python's `__init__` and `i_prepare_simulation` do, and then stepping, saving and restoring as Python's
`i_simulate`, `i_save_state` and `i_restore_state` do. Its results must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `ElectricHeatingConfig` as realized for the run, every sized field resolved (`maximum_electric_power_w`,
  the building's heating load, is a number);
- `simulation_parameters`: the run's window, step length, year, number of timesteps and the rest
  (`hisim_component::SimulationParameters`, read with `handover.parameters()?`);
- `input_names`, `connected_inputs`, `output_names`: its ports as wired, in the order `simulate` receives and answers.
  Which ports exist depends on the configuration (`with_domestic_hot_water_preparation` adds three inputs); bind each
  port by its name, once;
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra. A read of any of them fails.

## What the heater does

**Construction.** `ElectricHeating.__init__` (`hisim/components/generic_electric_heating.py`) builds the hot-water
circuit's pump, a `ControllerLiftPump` (`hisim/subcomponents/pumps.py`) with no smallest and no largest flow; it
refuses nothing of its own. The heater keeps **no state** between steps: `i_save_state` and `i_restore_state` do
nothing, and `i_prepare_simulation` is Python's `pass`.

**The step** (`i_simulate` and every helper it calls, in Python's order):

1. Under `force_convergence` it returns at once and publishes nothing (every output `None`).
2. It reads the controller's mode as `HeatingMode(value)` (`hisim/components/dual_circuit_system.py`): an input equal to
   0, 1, 2 or 3 (as a float; `-0.0` is 0) is that mode, anything else (`2.5`, `4.0`, `-1.0`, a NaN) is Python's
   `ValueError` from the enum.
3. In a hot-water mode (`DiverterValve.CHARGING_MODES`: hot water alone, or in parallel with space heating) it runs the
   hot-water circuit (`hot_water_circuit_of_step`): it reads the lift, refuses a negative one or one above
   `REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN` (100 K) with a `ValueError` naming the timestep (`_check_delta_temperature`;
   a NaN fails both comparisons and passes), reads the return (`DualCircuitHotWater.return_temperature_in_celsius`: the
   tank's temperature input, or 0 °C for a heater without that input) and the controller's set temperature, and
   computes `hot_water_circuit`: no flow for a lift of 0 or less; else the power regulated by the lift
   (`min(P_max * lift / 100, P_max)`), the pump's operating point for that power and lift, the supply capped at the
   lower of the configuration's `maximal_dhw_supply_temperature_in_celsius` and the set temperature
   (`hydronics.capped_hot_water_supply_temperature_c`, which refuses a set temperature above the maximum with
   `SetTemperatureAboveMaximumError`) and the heat the water carries (`FluidStream.carrying`). A heater **without
   hot-water preparation** has no set-temperature input, so a hot-water mode raises Python's `AttributeError` once the
   lift passed its check: refuse with `Refusal::new("AttributeError", ...)` there. In the space-heating and the off mode
   the hot-water circuit idles at its return.
4. It computes what the rooms get (`space_heating_delivery`): nothing outside the space-heating and the parallel mode,
   nothing for a negative demand (checked before anything else of the parallel mode); in space-heating mode the
   building's demand, power and energy as they are; in parallel mode the maximal power less the hot water's, refused
   with a `ValueError` when that is 0 or less, and the demand's power and energy each limited by it (the energy by that
   power over the step, `power * seconds / 3600`).
5. It publishes the heat (`publish_heat`): the hot water's power and energy, its supply temperature and flow, the
   rooms' power and energy, and the same four numbers again as electricity, since the heater turns its electricity into
   heat one to one.

**Python's arithmetic.** Keep every operation in Python's order and Python's `min`/`max` of a NaN
(`hisim_component::numbers::py_min`, `py_max`). The water's specific heat is `hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K`
(4180), the pump's the same constant through `PumpedWater`; a pump with no largest flow divides by an infinite flow.
`/workspace/rust/hydronics/` (accepted, shared) holds `hisim/hydronics.py`'s circuits already:
`fluid_stream_idle`, `fluid_stream_carrying` (with its `NegativeMassFlowError`), `capped_hot_water_supply_temperature_c`
(with its `SetTemperatureAboveMaximumError`), the constants; depend on it (it is in the crate's `Cargo.toml` already)
instead of porting them again. The pump (`ControllerLiftPump.operating_point`) and the hot-water rules of
`dual_circuit_system.py` this component calls are yours to port, one module per Python module.

**What not to port.** The configuration is *realized*: Python's reader has decoded it, resolved every sized field
and validated it before the hand-over is written. Do not re-implement the configuration's generic decoding and
validation: no check of `component_id` or its names, no `ConfigSizingError` for a field left `AUTO`, no Python
`float()` of a string, no check of the simulation window. Read each field with `hisim_component::Fields` as the type the
configuration class declares. The fluid loop and the energy ports describe the wiring for the energy balance and are
checked before the hand-over is written; the step does not read them. The reports (`get_cost_opex`, `get_cost_capex`,
`get_component_kpi_entries`, `write_to_report`) stay Python's. `logging.debug` is not ported.

`get_state` and `set_state` are in the `Twin` trait for debugging; with no state they return nothing and ignore what
they are given.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18 and §4.9: what a whole component is and how it is
   checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item.
3. `/workspace/rust/component/src/`: the shared crate, in particular `handover.rs`, `simulation_parameters.rs`,
   `numbers.rs` and the `Twin` trait; `/workspace/rust/hydronics/`.
4. `/workspace/rust/components/heat_distribution_system/heat_distribution/`: an accepted whole component of a hydronic chain.
5. The Python you port: `/workspace/hisim/components/generic_electric_heating.py` (the configuration class,
   `ElectricHeating.__init__`, `i_simulate` and every helper it calls), `dual_circuit_system.py` (`HeatingMode`,
   `DiverterValve.CHARGING_MODES`, `DualCircuitHotWater.return_temperature_in_celsius`),
   `hisim/subcomponents/pumps.py` (`ControllerLiftPump`, `PumpedWater`) and `hisim/hydronics.py`.
6. `/workspace/tests/rust_twins/test_electric_heating.py` and `harness.py`: the tests your crate must pass. A recorded
   trace is replayed **in order from the run's first timestep** on the component as built (`replay_recorded_trace`,
   `hisim.rust_engine.trace.replay_in_order`).

## What to build

Change only `/workspace/rust/components/generic_electric_heating/electric_heating/` (its `src/` and, if you need them, dependencies in its
`Cargo.toml`, and `Cargo.lock`). The Python module crate `rust/components/generic_electric_heating/electric_heating/python/` is written and
stays: it exposes the type `ElectricHeatingTwin` of your crate's root, so keep that name. Do not change the shared
crates (`hisim-component`, `hisim-python-bridge`, `hisim-hydronics`), another crate, `rust/Cargo.toml`, `rust/clippy.toml` or
`rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something, write it in your crate and say so in your
report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses
  a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra` or `check_state_kinds`.
- One Rust module per Python module: `generic_electric_heating.rs` for the configuration, `__init__` and the step,
  `dual_circuit_system.rs`, `pumps.rs`, and a `ports.rs` binding the ports by name.
- Unit tests of what the harness does not show: the regulated power, the pump's flow and the circuit of at least two
  operating points as properties a reader can check (`system_docs/rust_coding_style.md` §7: round inputs, expected
  values that follow from the law the function implements, never a number copied from Python's output; agreement with
  Python is the harness's), and every refusal of a step, with Python's class and message. Build the tests' hand-overs
  from `/task/handover_example.json`'s shape.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/generic_electric_heating/electric_heating/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_electric_heating-*.whl
cd /workspace

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_electric_heating.py

# a year of the electrically heated house in mixed mode against its golden (about a minute)
HISIM_TWINS=electric_heating python scripts/golden_check.py \
    --pairs household_electric_heating_building_sizer:full_year_900s --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ; the first is where your component and Python part.
To see what Python computes in its constructor, build the component from a hand-over's configuration:
`hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected), the goldens of `household_electric_heating_building_sizer` (a full year at
900 s and 60 s, the July week at 60 s, the first week at 900 s and 60 s) with this component in mixed mode, clippy
clean, and no read of Python's internals.

## When you are done

Finish with a short report: what the component derives at construction, and from which Python it is ported; the last
results of the checks above; anything you could not make identical and why; anything the guidelines, `hisim-component` or
`hisim-hydronics` made hard, missed or got wrong; and the clippy result.

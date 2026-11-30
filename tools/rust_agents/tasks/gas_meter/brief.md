# Task: the gas meter, `GasMeter`, as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/gas_meter/` is a placeholder that refuses every
hand-over; write the component there as a **whole component** (D18 of the engine spec): built from the component's
interface alone, its configuration, the run's simulation parameters and its ports as wired, doing itself what Python's
`__init__` and `i_prepare_simulation` do, and then stepping, saving and restoring as Python's `i_simulate`,
`i_save_state` and `i_restore_state` do. Its results must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the component's configuration as realized for the run, every sized field resolved;
- `simulation_parameters`: the run's window, step length, year, number of timesteps, country, weather year,
  part-load threshold and two switches (`hisim_component::SimulationParameters`, read with `handover.parameters()?`);
- `input_names`, `connected_inputs`, `output_names`: its ports as wired, in the order `simulate` receives and answers;
- `dynamic_inputs`, `dynamic_outputs` and `input_sources`, the ports as wired of a dynamic component
  (`hisim.rust_engine.twins.ports_as_wired`), which `handover.dynamic_ports()?` reads typed
  (`hisim_component::dynamic_component`): the grown inputs in the order they were created, each with its own load type and
  unit (the `ComponentInput`'s), its source component and output, its weight and its tags (spelled
  `InandOutputType.GAS_PRODUCTION`), and for every input what it reads: the source's names and that output's load
  type, unit and energy port, or nulls for an input wired to nothing;
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra. A read of any of them fails.

**What the gas meter does.** `GasMeter.__init__` reads the gas it measures from the configuration (`gas_loadtype`,
natural gas or green hydrogen; any other refuses with a `ValueError`), the step length, and from both the factor
`watt_hours_per_step_of_one_kilogram_per_second`: `1e3 * EnergyPort.kilowatt_hours_per_step(KG_PER_SEC, step,
EnergyPort.carrier_of_fuel(gas_loadtype))`, the Wh one step of 1 kg/s of that gas carries by its lower heating value
(`hisim/energy_port.py`, which reads it from `PhysicsConfig` in `hisim/components/configuration.py`); port that
arithmetic in its order, for the two gases. Its state is the two cumulative totals, both starting at 0. Its first step
(`sort_inputs_by_channel`) sorts the grown inputs into four channels by their tags: gas burned and gas produced, each
as an energy per step in Wh or as a mass flow in kg/s; an input of a mass-flow channel also carries the plain
consumption or production tag, so it is taken out of the plain channel. An input whose own unit is not its channel's
unit is refused with a `ValueError` (that is why the grown inputs carry their unit). Every step then sums each channel,
converts the two mass-flow sums with the factor (only when that channel has inputs, as Python's `if` does), and writes
the balance, the gas from and to the grid and the cumulative totals.

**The channels.** Everything the component derives from its wiring follows from the ports as wired: port
`DynamicComponent.get_channel`, `get_channel_inputs` and `get_dynamic_inputs` (`hisim/dynamic_component.py`) with
the order they return, and the class's `CHANNELS` declaration, into the crate's `dynamic_component.rs` (one module per
Python module). The order matters for the bits: `get_dynamic_inputs` sorts a channel's inputs by
`ResolvedDynamicConnection.order_key` (weight, then the source component's name, an unnamed one as the empty string,
then the source output's name), stably, and the step sums them in that order. `rust/components/electricity_meter` and
`rust/components/controller_l2_energy_management_system` (`src/dynamic_component.rs`) are accepted whole dynamic components; read how they do it. Python
derives the wiring at its first step, not in `__init__`; derive it in the constructor if you like, but a refusal of the
wiring comes where Python raises it, at the step, with Python's class and message.

**Python's `sum`.** The step sums with the built-in `sum` over a list. The image's Python is 3.11, whose `sum` adds
from the integer 0 left to right in plain floating point (3.12 changed a float `sum` to compensated summation): mirror
that, `0.0` plus each value in the channel's order. An empty channel sums to 0.

**What not to port.** The configuration is *realized*: Python's reader has decoded it, resolved every sized field
and validated it before the hand-over is written, and the reader is where that belongs, not each component. So do not
re-implement the configuration's generic decoding and validation: no check of `component_id` or its names, no
`ConfigSizingError` for a field left `AUTO`, no Python `float()` of a string, no `repr` of a JSON value for an error
message, no check of the simulation window. Read each field with `hisim_component::Fields` (`f64_or_nan`, `str`, `bool`,
...) as the type the configuration class declares, and an enum with `Fields::wire_enum` (`hisim_component::WireEnum`).
Port the checks the component's own `__init__` and `i_prepare_simulation` make, and nothing above them; the wiring
stage's checks (`resolve_dynamic_connections` and its carrier check) ran before the hand-over was written and are not
the component's step either. The reports (`get_cost_opex`, `get_component_kpi_entries`, `get_cost_capex`,
`metered_exchanges`, `write_to_report`) stay Python's. `hisim-component` has what the accepted whole components share:
`Memento::from_initial_state` for the state `__init__` sets, `WireEnum`, and `ComponentInput` for an input's full
name; use them rather than writing your own.

`get_state` and `set_state` are in the `Twin` trait for debugging; make them read and write the state record, but
nothing checks them. The Rust state record states the int or float kind each field of the Python state dataclass
holds.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18 and §4.9: what a whole component is and how it is
   checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item.
3. `/workspace/rust/component/src/`: the shared crate, in particular `handover.rs`, `dynamic_component.rs`,
   `simulation_parameters.rs` and the `Twin` trait.
4. `/workspace/rust/components/electricity_meter/`: an accepted whole meter, the closest relative of this one.
5. The Python you port: `/workspace/hisim/components/gas_meter.py`, the configuration class, `GasMeter.__init__`, `i_simulate`,
   `i_save_state`, `i_restore_state` and every helper they call (follow them into other modules).
6. `/workspace/tests/rust_twins/test_gas_meter.py` and `harness.py`: the tests your crate must pass. A recorded trace is
   replayed **in order from the run's first timestep** on the component as built (`replay_recorded_trace`,
   `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so a wrong constructor shows at the
   first call it changes.

## What to build

Change only `/workspace/rust/components/gas_meter/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and
`Cargo.lock`). The Python module crate `rust/components/gas_meter/python/` is written and stays: it exposes the type
`GasMeterTwin` of your crate's root, so keep that name. Do not change the shared crates, another crate,
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If the shared crate lacks
something, write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses
  a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra` or `check_state_kinds`.
- One Rust module per Python module: the component's module for `__init__` and the step, `dynamic_component.rs` for
  the channel lookups, and a module per other Python module you port from (for example `energy_port.rs`).
- Unit tests of what the harness does not show: the derived values of at least two configurations as properties a reader
  can check (`system_docs/rust_coding_style.md` §7: round inputs, expected values that follow from the law the function
  implements, never a number copied from Python's output; agreement with Python is the harness's), every refusal of a
  configuration and of a wiring, with Python's message. Build the tests' hand-overs from `/task/handover_example.json`'s
  shape.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/gas_meter/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_gas_meter-*.whl
cd /workspace

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_gas_meter.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=gas_meter python scripts/golden_check.py --pairs household_gas_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ; the first is where your component and Python part.
To see what Python computes in its constructor, build the component from a hand-over's configuration:
`hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected), full-year runs of four golden setups with this component in mixed mode
at 900 s and 60 s against their goldens, clippy clean, and no read of Python's internals.

## When you are done

Finish with a short report: what the component derives at construction and at its first step, and from which Python
it is ported; the last results of the checks above; anything you could not make identical and why; anything the
guidelines or `hisim-component` made hard, missed or got wrong; and the clippy result.

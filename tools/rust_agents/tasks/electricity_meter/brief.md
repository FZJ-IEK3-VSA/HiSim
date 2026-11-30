# Task: the electricity meter, `ElectricityMeter` as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. Its step already runs in Rust: the crate `/workspace/rust/components/electricity_meter/` is an
accepted *twin of the step*, which Python builds, prepares and then hands its internals (the attributes after
preparation, the state's dotted paths and kinds, a hand-written extra). Your task is to make it a **whole component**:
built from the component's interface alone, its configuration, the run's simulation parameters and its ports, doing
itself what Python's `__init__` and `i_prepare_simulation` do. The step's results must stay the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What changes

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the component's configuration as realized for the run, every sized field resolved;
- `simulation_parameters`: the run's window, step length, year, number of timesteps, country, weather year,
  part-load threshold and two switches (`hisim_component::SimulationParameters`, read with `handover.parameters()?`);
- `input_names`, `connected_inputs`, `output_names`: its ports as wired, in the order `simulate` receives and answers;
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra. A read of any of them fails.

Today the crate reads `seconds_per_timestep` from the attributes, its state record with `from_attributes`, and from the extra what its first step derives from the wiring: the inputs of its two channels each with the factor it is read with (`production_readings`, `consumption_readings`), the building-tagged inputs a district meter sums (`production_inputs_building`, `consumption_inputs_building`), `is_district` and `wiring_refusal`: `ElectricityMeter.__init__` sets the step length and the initial state, `lt.DistrictNames.is_district` of the configuration's `component_id.building` decides the district outputs (reading the building for that is the component's own derivation, not a check of the identity), and the first step (`readings_sorted` false) reads `readings_of_channel` from the energy port of each input's source and the building-tagged inputs with `get_dynamic_inputs`; a wiring it refuses raises at every step, as the Python step does, since `readings_sorted` stays false. Port that derivation: whatever the step needs, the constructor computes from
`config` and the simulation parameters the way the Python `__init__` and `i_prepare_simulation` of `ElectricityMeter` do, in
the same order and with the same arithmetic, including the checks that refuse a configuration (a refusal carries the
Python exception's class). The step, save and restore stay as they are unless the change needs otherwise.

**What not to port.** The configuration is *realized*: Python's reader has decoded it, resolved every sized field
and validated it before the hand-over is written, and the reader is where that belongs, not each component. So do not
re-implement the configuration's generic decoding and validation: no check of `component_id` or its names, no
`ConfigSizingError` for a field left `AUTO`, no Python `float()` of a string, no `repr` of a JSON value for an error
message, no check of the simulation window. Read each field with `hisim_component::Fields` (`f64_or_nan`, `str`, `bool`,
...) as the type the configuration class declares, and an enum with `Fields::wire_enum` (`hisim_component::WireEnum`).
Port the checks the component's own `__init__`, `build()` and `i_prepare_simulation` make, and nothing above them.
`hisim-component` has what the accepted whole components share: `Memento::from_initial_state` and
`ExplicitStateController::from_initial_state` for the state `__init__` sets, `WireEnum`, and `ComponentInput` for an
input's full name; use them rather than writing your own. The eight whole components already accepted (for example
`rust/components/advanced_battery_bslib`, `hisim-hot-water-storage`, `hisim-heat-distribution-controller`) show the intended size.

**The ports as wired.** A dynamic component's ports grow with the wiring, so its whole hand-over also carries `dynamic_inputs`, `dynamic_outputs` and `input_sources` (`hisim.rust_engine.twins.ports_as_wired`), which `handover.dynamic_ports()?` reads typed (`hisim_component::dynamic_component`): the grown inputs and outputs in the order they were created, each with its tags (spelled `ComponentType.BATTERY`, `InandOutputType.ELECTRICITY_PRODUCTION`) and weight, and for every input, declared or grown, what it reads: the source's component and output names and that output's load type, unit and energy port (role, carrier, negated), or nulls for an input wired to nothing. Everything the component derives from its wiring follows from these: port `DynamicComponent.get_dynamic_inputs`, `get_channel_inputs` and `get_all_dynamic_outputs` (`hisim/dynamic_component.py`) with the order they return, and the class's `CHANNELS` declaration, into the crate's `dynamic_component.rs` (one module per Python module). Python derives the wiring at its first step, not in `__init__`; derive it in the constructor if you like, but a refusal of the wiring comes where Python raises it, at the step, with Python's class and message.

`get_state` and `set_state` stay in the `Twin` trait for debugging; keep them working, but nothing checks them any
more. Where the crate used `state_types` to know a field's int or float kind, the Rust state record states the kind the
Python dataclass declares.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18 and §4.9: what a whole component is and how it is
   checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item.
3. `/workspace/rust/component/src/`: the shared crate, in particular `handover.rs` and `simulation_parameters.rs`.
4. Your crate, `/workspace/rust/components/electricity_meter/src/`: its `from_handover` and everything it reads from the hand-over.
5. The Python you port: `/workspace/hisim/components/electricity_meter.py`, `ElectricityMeter.__init__`, `i_prepare_simulation` and every helper they call
   (follow them into other modules), and the configuration class.
6. `/workspace/tests/rust_twins/test_electricity_meter.py` and `harness.py`: the tests your crate must pass. A recorded trace is
   now replayed **in order from the run's first timestep** on the component as built (`replay_recorded_trace`,
   `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so a wrong constructor shows at the
   first call it changes.

## What to build

Change only `/workspace/rust/components/electricity_meter/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and
`Cargo.lock`). The Python module crate `rust/components/electricity_meter/python/` is written and stays. Do not change the
shared crates, another crate, `rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If
the shared crate lacks something, write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses
  a crate whose source still reads `attributes`, `state_types`, `state_paths`, `extra` or `check_state_kinds`.
- One Rust module per Python module, as the crate has it: the construction goes where its Python is (a configuration
  module if the configuration class does work, the component's module for `__init__`).
- Unit tests of what the harness does not show: the derived values of at least two configurations as properties a reader
  can check (`system_docs/rust_coding_style.md` §7: round inputs, expected values that follow from the law the function
  implements, never a number copied from Python's output; agreement with Python is the harness's), and every refusal of
  a configuration. Build the tests' hand-overs from `/task/handover_example.json`'s shape.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/electricity_meter/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_electricity_meter-*.whl
cd /workspace

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_electricity_meter.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=electricity_meter python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ; the first is where your component and Python part.
To see what Python computes in its constructor, build the component from a hand-over's configuration:
`hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected), full-year runs of four golden setups with this component in mixed mode
at 900 s and 60 s against their goldens, clippy clean, and no read of Python's internals.

## When you are done

Finish with a short report: what the constructor now derives and from which Python it is ported; the last results of
the checks above; anything you could not make identical and why; anything the guidelines or `hisim-component` made hard,
missed or got wrong; and the clippy result.

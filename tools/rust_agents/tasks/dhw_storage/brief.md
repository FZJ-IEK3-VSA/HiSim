# Task: the hot-water storage, `SimpleDHWStorage` as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. Its step already runs in Rust: the crate `/workspace/rust/components/simple_water_storage/simple_dhw_storage/` is an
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

Today the crate reads `seconds_per_timestep`, the tank's constants (`tank.heat_capacity_in_joule_per_kelvin`, `tank.loss_coefficient_in_watt_per_kelvin`, `tank.mains_water_temperature_in_celsius`, `tank.tap_temperature_in_celsius`, `tank.seconds_per_timestep`), `installation_location`, and the name of the surrounding-temperature input that the extra `surrounding_temperature_input` carries today: `SimpleDHWStorage.__init__` computes them from the configuration and the run's parameters, and `add_surrounding_temperature_inputs` names the input by the installation location. Port that derivation: whatever the step needs, the constructor computes from
`config` and the simulation parameters the way the Python `__init__` and `i_prepare_simulation` of `SimpleDHWStorage` do, in
the same order and with the same arithmetic, including the checks that refuse a configuration (a refusal carries the
Python exception's class). The step, save and restore stay as they are unless the change needs otherwise.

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
4. Your crate, `/workspace/rust/components/simple_water_storage/simple_dhw_storage/src/`: its `from_handover` and everything it reads from the hand-over.
5. The Python you port: `/workspace/hisim/components/simple_water_storage.py`, `SimpleDHWStorage.__init__`, `i_prepare_simulation` and every helper they call
   (follow them into other modules), and the configuration class.
6. `/workspace/tests/rust_twins/test_dhw_storage.py` and `harness.py`: the tests your crate must pass. A recorded trace is
   now replayed **in order from the run's first timestep** on the component as built (`replay_recorded_trace`,
   `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so a wrong constructor shows at the
   first call it changes.

## What to build

Change only `/workspace/rust/components/simple_water_storage/simple_dhw_storage/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and
`Cargo.lock`). The Python module crate `rust/components/simple_water_storage/simple_dhw_storage/python/` is written and stays. Do not change the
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
(cd components/simple_water_storage/simple_dhw_storage/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_dhw_storage-*.whl
cd /workspace

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_dhw_storage.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=dhw_storage python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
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

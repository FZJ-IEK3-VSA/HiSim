# Task: the hplib heat pump, `MoreAdvancedHeatPumpHPLib` as a whole Rust component, built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. Its step already runs in Rust: the crate `/workspace/rust/components/more_advanced_heat_pump/heat_pump/` is an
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

Today the crate reads hplib's model (`heatpump.hplib_heat_pump.*`: the fitted coefficients and reference powers hplib's `HeatPump` holds after `__init__`), the initial state and its kinds, every value `__init__` takes from the configuration, and the extra `scop_calibration_factors`: `MoreAdvancedHeatPumpHPLib.__init__` calls `hpl.get_parameters(model, group_id, t_in, t_out, p_th)` with four whole numbers, builds `CarnotCopHeatPump(hpl.HeatPump(parameters))`, and calibrates the SCOP by `calibration_of` (`seasonal_cop.py`, `ScopCalibration.of`, HiSim's own Newton and bisection). Port that derivation: whatever the step needs, the constructor computes from
`config` and the simulation parameters the way the Python `__init__` and `i_prepare_simulation` of `MoreAdvancedHeatPumpHPLib` do, in
the same order and with the same arithmetic, including the checks that refuse a configuration (a refusal carries the
Python exception's class). The step, save and restore stay as they are unless the change needs otherwise.

**What not to port.** The configuration is *realized*: Python's reader has decoded it, resolved every sized field
and validated it before the hand-over is written, and the reader is where that belongs, not each component. So do not
re-implement the configuration's generic decoding and validation: no check of `component_id` or its names, no
`ConfigSizingError` for a field left `AUTO`, no Python `float()` of a string, no `repr` of a JSON value for an error
message. Read each field with `hisim_component::Fields` (`f64_or_nan`, `str`, `bool`, ...) as the type the configuration
class declares, and map an enum's wire spelling to a Rust enum, refusing an unknown one with a `ValueError`. Port the
checks the component's own `__init__`, `build()` and `i_prepare_simulation` make, and nothing above them; the four
whole components already accepted (`rust/components/heating_curve`, `hisim-heat-distribution`,
`hisim-heat-pump-controller-dhw`, `hisim-dhw-storage`) carry such generic decoding and are not the pattern to copy
for it. Where the shared crate has no initial-state constructor for a `state_record!` (it has `from_attributes`, which
reads the internals), build the `Memento` directly from the values `__init__` sets.

**hplib.** The crate carries hplib 1.9's `hplib_database.csv` itself: copy it from the installed package (`python -c 'import hplib, os; print(os.path.dirname(hplib.__file__))'`) unchanged to `rust/components/more_advanced_heat_pump/heat_pump/data/hplib_database.csv` and read it with `include_str!`, as `pd.read_csv` does (the first row of a model that appears twice, the NaN of an empty cell). Port `hplib.get_parameters` for a named model and for `"Generic"`. The generic model fits its reference thermal power with `scipy.optimize.leastsq(fit_func_p_th_ref, [1000], args=...)`: MINPACK's `lmdif` with its forward-difference Jacobian, over hplib's module-level `simulate` and `get_parameters_fit`. leastsq stops at a relative tolerance of about 1.5e-8, not at the exact root, so a closed-form solution gives other bits: port the iteration scipy runs, for one parameter and one residual, operation for operation (scipy's C translation of MINPACK: `lmdif`, `fdjac2`, `qrfac`, `lmpar`, `qrsolv`, `enorm`, with `epsfcn` 0, `ftol`/`xtol` 1.49012e-08, `maxfev` 400 and `factor` 100), then `get_parameters`' derived reference COP, electrical power and, for group 1, the cooling reference, and its refusal `COP too low!`. `/task/hplib_cases.json` holds what hplib returns for 4000 generic cases (every group, the household band, the edges, random cases; a third refused) and the fields of all 505 named models, as `float.hex`; `/task/make_hplib_cases.py` wrote it. Copy it unchanged to `rust/components/more_advanced_heat_pump/heat_pump/tests/data/hplib_cases.json` and write the integration test `rust/components/more_advanced_heat_pump/heat_pump/tests/hplib_get_parameters.rs`, which checks every case bit for bit (and every refusal's class and message). The gate checks both copies against the installed hplib 1.9 and `/task/hplib_cases.json` and runs that test.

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
4. Your crate, `/workspace/rust/components/more_advanced_heat_pump/heat_pump/src/`: its `from_handover` and everything it reads from the hand-over.
5. The Python you port: `/workspace/hisim/components/more_advanced_heat_pump/heat_pump.py`, `MoreAdvancedHeatPumpHPLib.__init__`, `i_prepare_simulation` and every helper they call
   (follow them into other modules), and the configuration class.
6. `/workspace/tests/rust_twins/test_more_advanced_heat_pump.py` and `harness.py`: the tests your crate must pass. A recorded trace is
   now replayed **in order from the run's first timestep** on the component as built (`replay_recorded_trace`,
   `hisim.rust_engine.trace.replay_in_order`): nothing is set from Python's state, so a wrong constructor shows at the
   first call it changes.

## What to build

Change only `/workspace/rust/components/more_advanced_heat_pump/heat_pump/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and
`Cargo.lock`). The Python module crate `rust/components/more_advanced_heat_pump/heat_pump/python/` is written and stays. Do not change the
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
(cd components/more_advanced_heat_pump/heat_pump/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_pump-*.whl
cd /workspace

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_more_advanced_heat_pump.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=heat_pump python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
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

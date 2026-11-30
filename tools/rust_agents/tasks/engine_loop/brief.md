# Task: HiSim's timestep loop in Rust, calling back into Python every component it does not run natively

You are writing the Rust loop of HiSim, a household energy simulator: the fixed-point iteration that runs every time
step of a simulation. Python stays the master. Python builds a *loop plan* once and hands it over; your loop runs
every time step, calls each component back into Python once per pass (or runs it natively when it is a Rust twin),
and returns the result rows once. It must give the Python loop's results **bit for bit**.

`/workspace` is the repository, read-only except `/workspace/rust/`, and there you write only two crates:
`rust/simulator/` and `rust/simulator/python/`. Write nothing anywhere else. The internet is reachable
(crates.io, documentation, source code you want to read).

## What the loop is

A simulation is a list of components wired together through *step values*, one float per output of the run (a
*slot*). Every time step, the components are evaluated pass after pass until no value moves by more than 1e-4. Each
component keeps a state it saves once per step and restores before every pass, so a pass is a pure function of the
state saved at the start of the step and the values of that pass. The loop has a pass limit, forces convergence after
some passes, starts every step from the values the step before converged to, and checks the converged values once
per step.

## What to read first

1. `/workspace/hisim/rust_engine/rust_loop.py`, **the contract**: the module docstring states the engine module's API
   (`native_twins`, `Loop`, `Loop.run`), the loop plan and every rule of one time step. The rest of the file is the
   Python half that calls your module: `plan_of` builds the plan, `CallbackComponent` and `LoopHooks` are what you
   call back, `RustLoop.run` reads what you return.
2. `/workspace/hisim/rust_engine/engine_standin.py`, **the reference implementation**: the same contract in about 100
   lines of Python. The tests compare your module with it call by call. Mirror its order of operations exactly.
3. `/workspace/hisim/simulator.py`: `run_timestep_loop` and `process_one_timestep`, the Python loop both implement.
4. `/workspace/tests/test_rust_loop.py`: the tests your module must pass (below).
5. `/workspace/rust/component/` (all of `src/`): the `Twin` trait, `Handover`, `Outputs`, `Step`, `Refusal`. A
   native twin is a type implementing `Twin`; `/workspace/rust/components/more_advanced_heat_pump/heat_pump/` is one (`HeatPumpTwin`).
   `/workspace/rust/python_bridge/src/lib.rs` turns a twin into a Python module: read how it gathers and scatters, and
   how a `Refusal` becomes a Python `ValueError` (`to_py_error`); reuse that function.
6. `/workspace/hisim/rust_engine/twins.py`, `MixedModeShim`: how a twin's inputs are gathered (0.0 for an unconnected
   input) and its outputs scattered (only the outputs it sets) in mixed mode; a native twin in your loop does the same.
7. `/workspace/system_docs/rust_coding_style.md`: written for twins, but its Rust rules hold here too: the lints, no
   `unwrap`/`expect` outside tests, functions of at most 100 code lines and 6 arguments (pass a struct), doc comments
   on every item, errors that name what was wrong.

## What to build

**`rust/simulator/`** (its `Cargo.toml` exists; write `src/`): the loop in plain Rust, **without pyo3**, so that it
can be tested and later run without Python.

- The loop plan, deserialized from the plan JSON (serde; `native` carries the twin's name and its hand-over as JSON).
- The loop itself, generic over what it calls: a callback component (Python, in the other crate; fakes in your
  tests) and the hooks (`progress`, `pass_limit`, `doublecheck`), behind traits with an error type the caller
  chooses, so a Python exception passes through unchanged.
- Native twins: a dyn-compatible wrapper over `hisim_component::Twin` (the trait itself is `Sized`) and a registry from a
  twin's name to its constructor. Register `heat_pump` (`hisim_heat_pump::HeatPumpTwin`). A refusal of a native twin
  is an error the Python crate raises as `to_py_error` does.
- Unit tests with fake components: the warm start, the save order (order added) against the pass order (evaluation
  order), the gathered slots, the convergence test with NaN and -0.0, forced convergence, the pass limit, an error in
  the middle of a pass, a native twin's unset outputs keeping their values.

**`rust/simulator/python/`** (its `Cargo.toml` and `pyproject.toml` exist; write `src/lib.rs`): the Python
module `hisim_rust_engine` with `native_twins()` and the class `Loop(plan_json, components, hooks)` with `run()`, as
the contract states. Here the callback component and the hooks are Python objects. Hold the GIL for the whole run.
Keep per-pass work small: precompute every component's gathered slots once, write them with `PyList` set-item, read
the output slots back as `f64`, allocate nothing per pass that can be allocated once. Check for Ctrl-C once per step
(`Python::check_signals`). Return the rows as one `bytes` object (native-endian `f64`, row-major) and the pass counts
as a list of ints.

You may add dependencies to the two crates' `Cargo.toml`. Do not change any other file: the gate refuses it. If the
shared crates lack something you need, write it in your crates and say so in your report.

## Getting it exactly right

The tests compare with the stand-in **call by call**: every `save_state`, `restore_state` and `simulate` of every
callback component, with the timestep, the force flag and the values it sees in its gathered slots; every hook call
with its arguments; the result rows by their bits; the pass counts; the error raised. Traps:

- **The order within a pass's end**: converged is computed first; then the force flag (if the pass counter, 0 for the
  first pass, exceeds `forced_after_passes`); then the pass limit (if it exceeds `maximum_passes`), *also on a pass
  that converged*; then the current values become the previous ones and the counter grows; then a converged pass ends
  the step. The step's pass count is the counter after it grew.
- **The convergence test** is `abs(previous - current) > threshold` for no slot: a NaN compares false and counts as
  converged. Compare with the threshold from the plan, not a constant of your own.
- **The warm start**: step 0 starts from 0.0 everywhere; every later step from a copy of the row the step before
  converged to, and so do the previous values.
- **Gathering**: before each call of a callback component, write the values of its gathered slots (its connected
  input sources and its own output slots) into its `values` list; leave every other entry of that list alone. After
  the call read back only its output slots.
- **A native twin**: per call, `restore_state` then `simulate` with its inputs in `input_sources` order (0.0 for
  `null`); write every output it sets into its slot, keep the slot's value for an output it leaves unset. Its
  `save_state` happens with everyone else's, in the order added.
- **The hooks** get copies: `pass_limit(timestep, current, previous)` and `doublecheck(timestep, row)` as Python lists
  of floats. `pass_limit` raises the simulator's error; if it returns, raise a `RuntimeError`.
- **Progress**: after a step, if more than 5 s of wall time passed since the loop started or since the last message
  and the step is not step 0, `progress(step, passes since the last message, step of the last message, force flag of
  this step)`; then reset the count and the clock.
- **Errors at construction** are `ValueError`s: a plan that is no valid JSON or lacks a field, a slot out of range, an
  evaluation order that is not a permutation of the components, a `components` list of the wrong length or with
  `None` where the plan does not run the component natively (or a callback where it does), an unknown native twin.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd simulator/python && maturin build --release --out /tmp/wheels)
(cd components/more_advanced_heat_pump/heat_pump/python && maturin build --release --out /tmp/wheels)   # for the mixed mode the native test starts from
pip install --user --force-reinstall --no-deps /tmp/wheels/*.whl
cd /workspace

# the protocol on generated plans, and real energy systems over a winter day, your module only
HISIM_ENGINE_IMPLEMENTATIONS=rust HISIM_ENGINE_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 \
    -m "base or extendedbase" tests/test_rust_loop.py

# a full year of a real household on your loop against its golden (about 1 minute), then with the heat pump native
HISIM_ENGINE=rust python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
HISIM_ENGINE=rust HISIM_TWINS=heat_pump python scripts/golden_check.py \
    --pairs household_heatpump_building_sizer:full_year_900s --mode yaml --results-root /tmp/golden_native
```

A failing protocol case prints the plan; run the stand-in and your module on it side by side and compare the logs
(`run_toy` in the test file returns them). Iterate until all pass and clippy is clean.

**What passes:** clippy and the tests clean; every case of `tests/test_rust_loop.py` (the gate runs ten times as many
generated plans); the full-year 900 s goldens of all 23 golden setups on your loop with every component called back;
and the full-year goldens of the heat-pump setups with the heat pump running natively in your loop.

## When you are done

Finish with a short report: the crates' modules and what each holds; the last results of the checks above; the time
`household_heatpump_building_sizer:full_year_900s` took on the Python loop, on your loop, and on your loop with the
heat pump native (the "Simulation took" line of each run's log); anything the contract, the stand-in or the shared
crates made hard, left open or got wrong; and the clippy result.

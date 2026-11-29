# Task: a Rust twin of HiSim's heat distribution controller, `HeatDistributionController`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The L1 controller of the heat distribution circuit (radiators or floor heating). It opens the circuit's valve for
heating or cooling, or closes it, from the building's theoretical demand, and publishes `State`: 1 heating, -1 cooling,
0 for a closed valve or a valve open for heating outside the heating season. Behind a space-heating buffer, at steps
longer than the part-load threshold, it also sets the fraction of the step the circuit runs while it heats,
`RequestedPartLoadRatio`, by the floor rule: the largest fraction that keeps the buffer's end temperature at or above
the room's start-of-step temperature. Otherwise that ratio is 1 while the valve heats or cools and 0 while it is shut.

It is simulated in timesteps (60 s, 600 s, 900 s or 3600 s). Every timestep the simulator calls `i_save_state()` once,
then repeats `i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole
system stop changing; only the pass that ends the step counts. After ten passes the simulator forces the step
(`force_convergence`): the controller then decides nothing and publishes again the state of its last unforced pass.

The controller is an `ExplicitStateController` (`hisim/explicit_state_controller.py`): its whole memory is one state
record, `HeatDistributionControllerState` (the valve's mode and the published state), held in two references, the state
every unforced pass of a step decides from (`state_at_step_start`) and the state of the last unforced pass
(`state_of_last_free_pass`), which a forced pass republishes and `i_save_state` commits. `i_restore_state` does
nothing. The base class's `i_simulate`, `i_save_state` and `i_restore_state` are the lifecycle your twin mirrors; the
controller supplies `initial_state`, `decide` and `publish`.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, NaN-preserving comparisons, the lints. `/workspace/system_docs/coding_style.md` is the Python original
   it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `Refusal`,
   `numbers` (Python's `min`/`max`, float `repr`).
3. `/workspace/rust/hisim-heat-pump-controller-sh/`: **a converted controller on the same base class** with the same
   part-load control (`StartOfStepPartLoadControl`). See how it holds its two state references, how its
   `get_state`/`set_state` name them, and how it ports `hisim/part_load.py`; mirror that, do not depend on its crate.
4. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over
   (`TwinSpec.handover`), `explicit_state_paths` and what this controller's hand-over adds
   (`heat_distribution_controller_extra`, `HEAT_DISTRIBUTION_CONTROLLER_STATE_FIELDS`). `/task/handover_example.json`
   is a real hand-over of this component (a January week at 900 s, behind a buffer).
5. The Python you convert:
   - `/workspace/hisim/components/heat_distribution_system.py`: `HeatDistributionValveMode`,
     `HeatDistributionControllerState`, and in `HeatDistributionController` `initial_state`, `decide`, `publish`,
     `publish_fraction`, `next_valve_mode`, `valve_state` and the port declarations in `__init__`;
   - `/workspace/hisim/explicit_state_controller.py`: the lifecycle (`i_simulate`, `i_save_state`, `i_restore_state`,
     `publish_forced`, which this controller does not override);
   - `/workspace/hisim/part_load.py`: `PartLoadRule.validated_ratio`, `StartOfStepPartLoadRule.lowering_ratio`, and in
     `StartOfStepPartLoadControl` `store_is_wired`, `runs_fractions`, `publish_lowering` and `actual_ratio`.
   The rest stays Python: the configuration, `__init__`, the wiring, and the cost, KPI and report code.
6. `/workspace/tests/rust_twins/test_heat_distribution_controller.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-heat-distribution-controller/` exists with its `Cargo.toml` and no source. Write its
`src/`:

- `lib.rs` exporting **`HeatDistributionControllerTwin`** at the crate root, a type implementing `hisim_twin::Twin`.
  The Python module crate `/workspace/rust/python/hisim-rust-heat-distribution-controller/` is already written (one
  line, `python_twin!`) and builds the extension module `hisim_rust_heat_distribution_controller` from it.
- One module per Python module the step uses (the guidelines, §2): `heat_distribution_system.rs` with the controller,
  its state record and the valve's mode; `explicit_state_controller.rs` with the lifecycle; `part_load.rs` with the
  parts of `hisim/part_load.py` the step calls; a `ports.rs` with the component's ports; and unit tests for what you
  port beyond the harness: at least the refusal of an actual ratio outside [0, 1] with its class name and the port it
  names, the refusal of a valve open for cooling where cooling is not enabled (a state only `set_state` can give), the
  state paths and kinds of `get_state`, and a forced pass that republishes the last unforced pass's state.

You may add dependencies to `rust/hisim-heat-distribution-controller/Cargo.toml`. Change nothing else under `rust/` but
your two crates (and `Cargo.lock`): not the shared crates, not another twin, not `rust/Cargo.toml`, `rust/clippy.toml`
or `rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something you need, write it in your crate and say
so in your report. Do not depend on pyo3 or call into Python.

## The hand-over and the state

Besides the common fields, `heat_distribution_controller_extra` adds `actual_ratio_input_fullname`, the full name of
the actual-ratio input that the refusal of an actual ratio outside [0, 1] names. Whether the step runs part load is in
the attributes (`part_load.runs_part_load`: the step is longer than the part-load threshold); whether the buffer is
wired is in `connected_inputs` (both end-temperature inputs connected); `cooling_enabled` is in the configuration.
Read them there; do not recompute them from the step length.

The state paths are `state_at_step_start.valve_mode`, `state_at_step_start.state`, `state_of_last_free_pass.valve_mode`
and `state_of_last_free_pass.state`; `state_types` gives their kinds: the mode is a `str` (`"off"`, `"heating"`,
`"cooling"`, the enum's values), the state an `int`. `get_state` returns all four with those kinds, and `set_state`
accepts them (a trace replay sets the state before every call); refuse a mode string that is none of the three. The
initial state, before the first step, is a closed valve publishing 0, in both references.

## Getting the same numbers

Reproduce the Python operation by operation, in the same order:

- **An unforced pass** decides from `state_at_step_start`: the valve's next mode from its mode and the demand
  (`next_valve_mode`: an open valve closes on a demand `== 0`, so on `-0.0` too; a closed valve opens for heating on
  `> 0` and for cooling on `< 0` where cooling is enabled; a NaN demand fails every comparison), then the published
  state (`valve_state`, with the season `> 0.5`). It stores the new state as `state_of_last_free_pass` and publishes it.
- **A forced pass** publishes `state_of_last_free_pass` through the same `publish`, reading the inputs of this pass:
  the floor rule still runs.
- **`publish`** sets `State` to the state (as a float) and then the requested ratio: 1.0 for -1; otherwise
  `publish_lowering` with the device running exactly when the state is 1 and the floor the room's start temperature:
  0.0 while it does not run, 1.0 while it runs without fractions (at or below the threshold, or a buffer not wired),
  else `lowering_ratio`. `actual_ratio` validates the ratio once, and `lowering_ratio` validates it again; keep both,
  and Python's comparisons as written (`not 0.0 <= ratio <= 1.0` refuses a NaN; `min(1.0, max(0.0, ...))` with
  Python's `min`/`max` from `hisim_twin::numbers`).
- **Refusals**: an actual ratio outside [0, 1] or NaN is `Refusal::value_error` with Python's message (the port's full
  name from the hand-over, then `(actual ratio): a part-load ratio is a fraction from 0 to 1, not <repr>.`); a valve
  open for cooling without cooling enabled is `Refusal::value_error` too. Never panic.
- The harness puts NaN, infinite, huge, subnormal and negative values and zeros of both signs into the inputs: keep
  IEEE semantics. Do not clamp, round or check anything Python does not.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with a heat distribution controller in mixed mode whose KPIs match the committed
goldens at the same tolerance. Nothing here needs an approximation: the twin should be bit-identical.

Under the `python` case the harness covers every line and branch of the step code but the refusal of a valve open for
cooling without cooling enabled (only a restored state reaches it) and the two `assert_never` branches.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-heat-distribution-controller && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_distribution_controller-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heat_distribution_controller.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_heat_distribution_controller --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=heat_distribution_controller python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

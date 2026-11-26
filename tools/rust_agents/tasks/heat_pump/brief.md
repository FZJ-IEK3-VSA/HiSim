# Task: a Rust twin of HiSim's heat pump, `MoreAdvancedHeatPumpHPLib`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

A heat pump simulated in timesteps (60 s or 900 s). Every timestep the simulator calls `i_save_state()` once, then
repeats `i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system
stop changing (a fixed-point iteration, often 2–10 passes, up to ~30). So `i_simulate` must be a pure function of
(state saved at the start of the step, inputs of this pass, `force_convergence`); only the pass that ends the step
counts. The component reads its inputs and writes its outputs through `stsv`.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers`,
   `Refusal`. `/workspace/rust/hisim-hydronics/` is a finished crate on it (the arithmetic of `hisim/hydronics.py`);
   use it for the water arithmetic instead of rewriting it.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring) and the hand-over
   (`TwinSpec.handover`). `/task/handover_example.json` is a real hand-over of this component.
4. The Python you convert, `/workspace/hisim/components/more_advanced_heat_pump/`:
   - `heat_pump.py`, the code a step runs: from `i_save_state` (~line 1416) to the end of `publish_operation`
     (~line 2465), and the hplib cache from `get_cached_results_or_run_hplib_simulation` (~line 2570) to the end of
     `hplib_result_computed` (~line 2708). The rest of the file (configuration, `__init__`, KPI and cost code) stays
     Python; `__init__` tells you how the hand-over's attributes were derived and which ports exist in which
     configuration.
   - what that code calls: `hplib_operation.py`, `backup_rod.py`, `carnot_cop.py`, and `ScopCalibration.factor` /
     `ScopCalibration.apply` in `seasonal_cop.py`; `hisim/part_load.py`, `hisim/subcomponents/pumps.py`,
     `hisim/hydronics.py`.
5. hplib, the heat-pump model library: `/usr/local/lib/python3.11/site-packages/hplib/hplib.py`, class `HeatPump`
   (`__init__` from the parameter row, `simulate`). Its coefficients are in the hand-over's attributes, as the
   `HeatPump` object holds them after `__init__` (`heatpump.hplib_heat_pump.*`).
6. `/workspace/tests/rust_twins/test_more_advanced_heat_pump.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-heat-pump/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`HeatPumpTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python module
  crate `/workspace/rust/python/hisim-rust-heat-pump/` is already written (one line, `python_twin!`) and builds the
  extension module `hisim_rust_heat_pump` from it.
- One module per Python module the step uses (the guidelines, §2), a `ports.rs` with the component's ports, and
  unit tests for what you port beyond the harness.

You may add dependencies to `rust/hisim-heat-pump/Cargo.toml`. Do not change `rust/hisim-twin`, `rust/hisim-twin-py`,
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`: the gate refuses it. If the shared crate lacks
something you need, write it in your crate and say so in your report. Do not depend on pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps in this code:

- **Python's `round(x, n)`** (the hplib grid, `round(..., GRID_INDEX_ROUNDING_DECIMALS)` before `math.floor`):
  `hisim_twin::numbers::py_round`, not `f64::round`.
- **The hplib cache** (`cached_hplib_result_at_grid_point`): its key is the rounded source, return and ambient
  temperatures, the mode and the operation mode — **not** the minimal thermal power. So a grid point's answer is the
  one computed first; reproduce the cache with exactly this key, in the twin's own state that lives for the run (it
  is not saved or restored).
- **`space_heating_power_range_memo`**: a one-entry memo with the same semantics as in Python.
- **`np.exp`** in the start-up ramp (`fixed_flow_operating_point`): numpy's `exp` differs from the C library's `exp`
  (which `f64::exp` calls) in the last bit for about 5 % of inputs. Use `f64::exp`; the tolerance below covers it.
- **`np.interp`** in `ScopCalibration.factor`: `hisim_twin::numbers::np_interp_two_points`.
- **The lift `heatpump.hplib_heat_pump.delta_t`** lives on hplib's object, outside the state dataclass: no
  save/restore touches it, and Python holds it as the int `5` until a step sets a float. It is a state path of the
  hand-over (`state_paths`, `state_types`) and must appear in `get_state` with Python's kind.
- The state's timers are Python ints; `on_off` values are floats (1 space heating, 2 hot water, -1 cooling, 0 off).

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of the heat-pump setups in mixed mode whose KPIs match the committed goldens at the same tolerance.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-heat-pump && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_pump-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_more_advanced_heat_pump.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/jan_week_900.jsonl.gz --twin hisim_rust_heat_pump --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=heat_pump python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crate made hard, missed or got wrong; and the clippy result.

# Task: a Rust twin of HiSim's heat pump, `MoreAdvancedHeatPumpHPLib`

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin is a Python extension module; HiSim runs it in
place of the Python component's step ("mixed mode") and checks that every result is the same.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. There is no git
in this container. The internet is reachable (crates.io, source code you want to read).

## What the component is

A heat pump simulated in timesteps (60 s or 900 s). Every timestep the simulator calls `i_save_state()` once, then
repeats `i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system
stop changing (a fixed-point iteration, often 2–10 passes, up to ~30). So `i_simulate` must be a pure function of
(state saved at the start of the step, inputs of this pass, `force_convergence`); only the pass that ends the step
counts. The component reads its inputs and writes its outputs through `stsv`.

## What to read (in this order)

1. `/workspace/hisim/rust_engine/twins.py`: **the twin contract** (module docstring) and the hand-over
   (`TwinSpec.handover`). `/workspace/hisim/rust_engine/standin.py` implements the contract in Python on top of the
   Python component: your Rust module must behave exactly like it. `/task/handover_example.json` is a real hand-over.
2. `/workspace/hisim/components/more_advanced_heat_pump/heat_pump.py`, the code a step runs: from `i_save_state`
   (~line 1416) to the end of `publish_operation` (~line 2465), and the hplib cache from
   `get_cached_results_or_run_hplib_simulation` (~line 2570) to `hplib_result_computed` (~line 2708). The rest of the
   file (configuration, `__init__`, KPI and cost code) stays Python and is not part of the twin; `__init__` tells you
   how the attributes in the hand-over were derived.
3. What that code calls: `carnot_cop.py`, `backup_rod.py`, `hplib_operation.py` and `ScopCalibration.factor` /
   `ScopCalibration.apply` in `seasonal_cop.py` (same directory); `hisim/part_load.py` (`PartLoadCommand`);
   `hisim/subcomponents/pumps.py` (`ConstantFlowPump`); `hisim/hydronics.py`.
4. hplib, the heat-pump model library: `/usr/local/lib/python3.11/site-packages/hplib/hplib.py`, class `HeatPump`
   (`__init__` from the parameter row, `simulate`). Its parameters are in the hand-over (`hplib_parameters`).
5. `/workspace/tests/rust_twins/test_more_advanced_heat_pump.py` and `harness.py`: the tests your twin must pass.

## What you start with

`/workspace/rust/hydronics/` is a finished, verified Rust twin of `hisim/hydronics.py` (plain Rust functions
in `src/engine.rs`, a PyO3 layer in `src/lib.rs`, an exact `fsum`). Use it as a path dependency instead of
rewriting hydronics; you may change its `Cargo.toml` (for example `crate-type = ["cdylib", "rlib"]`) but not its
arithmetic.

## What to build

A Cargo crate `/workspace/rust/components/more_advanced_heat_pump/heat_pump/`, built with maturin (`pyproject.toml` with
`build-backend = "maturin"`) into the Python extension module **`hisim_rust_heat_pump`** (PyO3), holding a class
**`Twin`**:

- `Twin(handover_json: str)` — parse the hand-over (`serde_json`). Use its `attributes` (the Python component's
  attributes after `__init__`, as dotted paths) rather than re-deriving them, `config` for the configuration,
  `hplib_parameters` for hplib, `scop_calibration_factors` for the calibration (empty: no calibration),
  `seconds_per_timestep`, and `connected_inputs` (an unconnected input reads 0.0, but the component may branch on
  whether an input is connected: `source_output is not None`). Initial state: the `state.*` and `previous_state.*`
  entries of `attributes`.
- `simulate(timestep: int, inputs: list[float], force_convergence: bool) -> list[float | None]` — inputs in the
  order of `input_names`, outputs in the order of `output_names`, `None` for an output the Python step does not set
  in that call (the trace records which ones it sets: `"set"`).
- `save_state()`, `restore_state()` — as `i_save_state` / `i_restore_state`.
- `get_state() -> dict` and `set_state(state: dict)` — the state under the snapshot's dotted paths:
  `state.<field>` for every field of `MoreAdvancedHeatPumpHPLibState`, `previous_state.<field>`, and
  `heatpump.hplib_heat_pump.delta_t`; `set_state` ignores paths it does not know. Integers stay ints.
- Refusals: where Python raises, raise a Python `ValueError` whose message starts with the Python exception's class
  name and a colon (`ValueError: Unknown mode for Advanced HPLib On_Off.`), in the same cases.

Keep the arithmetic in plain Rust (structs and functions with no PyO3 types) and the PyO3 layer thin: a later Rust
engine will call the plain Rust directly. Do not call into Python from Rust: no `PyModule::import`, no `hisim`, no
hplib from Python. No `unsafe`.

## Getting the same numbers

The goal is bit-identical results: reproduce the Python arithmetic operation by operation, in the same order. Known
traps in this code:

- **Python's `round(x, n)`** (the hplib grid, `round(..., GRID_INDEX_ROUNDING_DECIMALS)` before `math.floor`) rounds
  the exact binary value to the nearest `n`-decimal number and returns the float closest to that decimal; it is not
  `(x * 10^n).round() / 10^n`. Formatting with `n` decimals and parsing back reproduces it; verify on many values.
- **The hplib cache** (`cached_hplib_result_at_grid_point`): its key is the rounded source, return and ambient
  temperatures, the mode and the operation mode — **not** the minimal thermal power. So a grid point's answer is the
  one computed first; reproduce the cache with exactly this key, in the twin's own state that lives for the run (it is
  not saved or restored).
- **`space_heating_power_range_memo`**: a one-entry memo with the same semantics as in Python.
- **`np.exp`** in the start-up ramp (`fixed_flow_operating_point`): numpy's `exp` differs from the C library's
  `exp` (which `f64::exp` calls) in the last bit for about 5 % of inputs. Use `f64::exp`; the tolerance below covers
  it. Everything else should be bit-identical.
- **`np.interp`** in `ScopCalibration.factor`: reproduce numpy's formula exactly (numpy's `compiled_base.c`,
  `arr_interp`: the slope between the two points, then `slope * (x - xp[j]) + fp[j]`, and its handling of the end
  points and of `x` outside the range); check numpy's source for the exact expression.
- hplib's parameters are numpy float64 scalars; their arithmetic is plain IEEE `f64`. Python's `int` and `float`
  mixing, `min`/`max` (the first argument on a tie, no NaN handling), `math.floor`, exact `==` comparisons: keep them
  exactly as written.
- The state's timers are Python ints; `on_off` values are floats (1 space heating, 2 hot water, -1 cooling, 0 off).

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12
(D7 of `roadmap/rust_ideas/renovisor_rust_engine_spec.md`), and full-year runs of the heat-pump setups in mixed mode
whose KPIs match the committed goldens at the same tolerance.

## How to build and check

```bash
cd /workspace/rust/components/more_advanced_heat_pump/heat_pump
export CARGO_TARGET_DIR=/tmp/target
maturin build --release --out /tmp/wheels
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_pump-*.whl
cargo clippy --all-targets -- -D warnings
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_more_advanced_heat_pump.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/jan_week_900.jsonl.gz --twin hisim_rust_heat_pump --rel-tol 1e-9 --abs-tol 1e-12

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=heat_pump python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all three pass and clippy is clean.
Write Rust unit tests (`cargo test`) for the parts you port (hplib's `simulate`, the rounding, the cache).

## When you are done

Finish with a short report: the crate's structure, the last results of the three checks above (how many harness
cases passed, how many replayed calls agreed bit-identically and how many only within the tolerance), anything you
could not make identical and why, and the clippy result.

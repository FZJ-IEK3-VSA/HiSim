# Task: a Rust twin of HiSim's weather, `Weather`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The data source of the weather. Before the run, `i_prepare_simulation` reads the weather file (or its cache) into
twelve series over the source's year, one value per timestep, and finds the row the run's first timestep reads
(`window_offset_in_timesteps`). **That stays Python**: the hand-over carries the twelve series over the run's window,
starting at that row. The step looks up its timestep and publishes twelve outputs: the outside temperature, the direct
normal, extraterrestrial direct normal, diffuse horizontal and global horizontal irradiance, the sun's altitude,
azimuth and apparent zenith, the wind speed, the pressure (the series is in hPa, the output in Pa: times 100), the
day's mean outside temperature and the relative humidity. It has no inputs.

It is simulated in timesteps (60 s or 900 s). Every timestep the simulator calls `i_save_state()` once, then repeats
`i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop
changing; only the pass that ends the step counts. Save and restore do nothing. The step publishes **once per
timestep**: it remembers the timestep it last published (`last_timestep_with_update`, starting at -1, an attribute
outside any state record, which the hand-over names in `state_paths`), and a pass at that same timestep sets no output;
neither does a pass under `force_convergence`, which also leaves the remembered timestep as it was. Set no output means
the twin contract's unset output (the simulator keeps the value the first pass wrote).

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `Refusal`, and how a twin's `get_state`/`set_state`
   expose a state path.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over (`TwinSpec.handover`)
   and what the weather's adds (`weather_extra`, `WEATHER_SERIES`). `/task/handover_example.json` is a real hand-over
   of this component (a June week at 900 s).
4. The Python you convert, `/workspace/hisim/components/weather/weather.py`: in `Weather` `i_simulate` (up to the
   predictive-control branch), `i_save_state`, `i_restore_state`, and the output declarations in `__init__`. The rest
   stays Python: the configuration, `__init__`, `i_prepare_simulation`, `read_series`, `run_window_of` and the producer
   (`calculation.py`), and the cost and KPI code.
5. `/workspace/tests/rust_twins/test_weather.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-weather/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`WeatherTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python module
  crate `/workspace/rust/python/hisim-rust-weather/` is already written (one line, `python_twin!`) and builds the
  extension module `hisim_rust_weather` from it.
- One module per Python module the step uses (the guidelines, §2): `weather.rs` with the step, a `ports.rs` with the
  component's ports, and unit tests for what you port beyond the harness, at least the second pass of a timestep and
  a forced pass setting nothing, a null in a series read as NaN, a timestep past the window refused, and the refusal
  of a hand-over that publishes a forecast.

You may add dependencies to `rust/hisim-weather/Cargo.toml`. Change nothing else under `rust/` but your two crates
(and `Cargo.lock`): not the shared crates, not another twin, not `rust/Cargo.toml`, `rust/clippy.toml` or
`rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something you need, write it in your crate and say
so in your report. Do not depend on pyo3 or call into Python.

## The hand-over

Besides the common fields, `weather_extra` adds:

- the twelve series, named by the Python attribute each fills (`WEATHER_SERIES`: `temperature_list`, `dni_list`,
  `dniextra_list`, `dhi_list`, `ghi_list`, `altitude_list`, `azimuth_list`, `apparent_zenith_list`,
  `wind_speed_list`, `pressure_list`, `daily_average_outside_temperature_list_in_celsius`,
  `relative_humidity_list_in_percent`), each over the run's window: **row `timestep` of the window is what Python reads
  at row `window_offset_in_timesteps + timestep`** of its whole series, so the twin needs no offset (the attributes
  leave it out). Which output each series goes to is in `i_simulate`; the output order is the hand-over's
  `output_names`. The hand-over is strict JSON: a NaN in a series is `null`; read it as NaN.
- `publishes_a_forecast`: true when predictive control writes the 24 h temperature forecast into the simulation
  repository every step, which a twin cannot reach. **Refuse such a hand-over** at construction with
  `Refusal::new("NotImplementedError", ...)`. No recorded system sets it.

The attribute `last_timestep_with_update` (an integer, -1 before the first step) is the one state path: the twin
starts from the hand-over's value and exposes it through `get_state`/`set_state` (a trace replay sets it before a call
and reads it after).

## Getting the same numbers

Reproduce the Python step in the same order:

- First `if last_timestep_with_update == timestep: set nothing`, then `if force_convergence: set nothing`; only then
  publish all twelve, and set `last_timestep_with_update = timestep`. Timesteps may come in any order in the harness.
- The pressure is `pressure_list[t] * 100` (a float times the integer 100, which Python converts exactly: multiply by
  `100.0`). Every other output is its series' value as it is.
- **A timestep past the window** raises `IndexError` in Python (in the harness the window ends where the series ends):
  refuse the step with `Refusal::new("IndexError", ...)`, never panic. The refused step publishes nothing and leaves
  the remembered timestep as it was.
- The harness puts NaN, huge, subnormal and negative values and zeros of both signs into some series: pass them on
  unchanged (`1.7e308 * 100` overflows to an infinity, as in Python). Do not clamp, round or check anything Python
  does not.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups in mixed mode whose KPIs match the committed goldens at the same tolerance.
Nothing here needs an approximation: the twin should be bit-identical. A full year at 60 s hands over twelve series of
525 600 values; build the twin from it without copying a series more often than needed.

Under the `python` case the harness covers every line and branch of the step code; the predictive-control branch runs
only in Python and the stand-in, since the twin refuses it.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-weather && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_weather-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_weather.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jun_week_900.jsonl.gz --twin hisim_rust_weather --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=weather python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

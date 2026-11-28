# Task: a Rust twin of HiSim's heating curve, `HeatingCurveController`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The L2 controller of space heating. Each step it reads the day's mean outside temperature
(`DailyAverageOutsideTemperature`, °C, from the weather) and the energy manager's raise of the room set temperature
(`BuildingTemperatureModifierInKelvin`, K, optional: 0.0 when unconnected), and publishes two values:

- `SpaceHeatingSupplyTemperatureSetInCelsius`: the supply temperature of the heating curve (DIN/TS 18599-12 eq. 127):
  the room set temperature at no load, rising along the emitter's exponent to the emitter's design supply temperature
  on the design day. On a day warmer than the room set temperature it is the room set temperature, but at least
  19 °C.
- `HeatingSeason`: 1.0 on a day whose mean is at or below the heating threshold, else 0.0.

It is simulated in timesteps (60 s or 900 s). Every timestep the simulator calls `i_save_state()` once, then repeats
`i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop
changing (often 2–10 passes; after 10 passes `force_convergence` is true); only the pass that ends the step counts.
The curve **holds no state**: save and restore do nothing. Under `force_convergence` it **sets no output** at all, so
the simulator keeps the values of the last free pass: return `None` for both outputs (the twin contract: an output a
step does not set).

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `numbers` (Python's `max` as `py_max`), `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring) and the hand-over
   (`TwinSpec.handover`; this component adds nothing, `heating_curve_extra`). `/task/handover_example.json` is a real
   hand-over of this component.
4. The Python you convert, `/workspace/hisim/components/heating_curve.py`: in `HeatingCurveController`
   `is_heating_season`, `supply_temperature_set_in_celsius`, `i_simulate` and the class constant
   `MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS`; `EmitterDesign` (its three fields). The rest stays Python: the
   configuration and its sizing laws, `EmitterDesign.for_type`, `__init__` and its checks, the wiring and the KPI and
   cost code. The resolved values the step reads are in the hand-over's attributes: `room_set_temperature_in_celsius`,
   `heating_reference_temperature_in_celsius`, `heating_threshold_in_celsius` and `emitter_design.*`. Read them as
   given; do not derive them from the configuration.
5. `/workspace/tests/rust_twins/test_heating_curve.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-heating-curve/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`HeatingCurveTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python module
  crate `/workspace/rust/python/hisim-rust-heating-curve/` is already written (one line, `python_twin!`) and builds the
  extension module `hisim_rust_heating_curve` from it.
- One module per Python module the step uses (the guidelines, §2): `heating_curve.rs` with the controller's step and
  `EmitterDesign`, a `ports.rs` with the component's ports, and unit tests for what you port beyond the harness, at
  least both branches of `supply_temperature_set_in_celsius` and both of its refusals, and `is_heating_season` at the
  threshold.

You may add dependencies to `rust/hisim-heating-curve/Cargo.toml`. Change nothing else under `rust/` but your two
crates (and `Cargo.lock`): not the shared crates, not another twin, not `rust/Cargo.toml`, `rust/clippy.toml` or
`rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something you need, write it in your crate and say
so in your report. Do not depend on pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps:

- **The branch order.** First the cooling branch: `room < day_mean` (strict) returns `max(room, 19.0)` and ignores the
  raise. Only then `raised = room + raise`. A NaN day mean fails `room < day_mean` and takes the heating branch.
- **The two refusals are written as negations**: `if not raised > design_day` and `if not load_fraction >= 0.0`. With
  NaN both comparisons are false, so a NaN raise or a NaN day mean is refused; write them the same way in Rust
  (`!(raised > design_day)`), not as `raised <= design_day`, which lets NaN through. A refusal is a `ValueError`
  (`Refusal::new("ValueError", ...)`); the message text need not match.
- **The load fraction** is `(raised - day_mean) / (raised - design_day)`; the supply is
  `raised + load_fraction ** (1 / exponent) * (max_supply - raised)`. Python's `**` on two floats is the C library's
  `pow`, as is Rust's `f64::powf`; `1 / exponent` is a float division. Keep the operand order.
- **Python's `max`** in the cooling branch: use the shared crate's `py_max`, whose result for a tie and for NaN is
  Python's.
- **The heating season** is `day_mean <= threshold` as 1.0 or 0.0; a NaN day mean gives 0.0, but the supply's refusal
  comes first in `i_simulate`, so a NaN day mean refuses the step.
- **Infinite and huge inputs** are in the harness: `+inf` takes the cooling branch, `-inf` gives an infinite load
  fraction and an infinite supply. Do not clamp or check anything Python does not.
- **Forced passes** set nothing (both outputs `None`), whatever the inputs; a free pass sets both.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with a heating curve in mixed mode whose KPIs match the committed goldens at the
same tolerance. Nothing here needs an approximation: the twin should be bit-identical.

The harness covers every line and branch of the step code under the `python` case.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-heating-curve && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heating_curve-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heating_curve.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_heating_curve --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=heating_curve python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

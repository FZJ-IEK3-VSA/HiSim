# Task: a Rust twin of HiSim's PV system, `PVSystem`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

A rooftop PV array with its inverter. Before the run, `i_prepare_simulation` computes with pvlib (or reads from a
cache) three series over every timestep of the run: the AC power, the DC power and the solar power on the modules,
each as a ratio to the array's peak power. **That stays Python**: the hand-over carries the three series. The step
then only looks up its timestep and multiplies by the peak power, and publishes seven outputs: the AC power
(`ElectricityOutput`, W) and its energy over the step (`ElectricityEnergyOutput`, Wh), the solar power on the modules,
the DC power, the modules' loss (solar minus DC), and the inverter's loss (DC minus AC) on one of two outputs, by where
the inverter stands: `HeatToHeatedZoneInWatt` in the heated zone, `HeatLossInWatt` elsewhere; the other is 0.0. Its
eight inputs (weather) are wired but **not read**.

It is simulated in timesteps (60 s or 900 s). Every timestep the simulator calls `i_save_state()` once, then repeats
`i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop
changing; only the pass that ends the step counts. The step holds no state and ignores `force_convergence`: every pass
sets all seven outputs from the timestep alone.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/component/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over (`TwinSpec.handover`)
   and what the PV system's adds (`pv_system_extra`, `PV_SYSTEM_SERIES`). `/task/handover_example.json` is a real
   hand-over of this component (a June week at 900 s).
4. The Python you convert, `/workspace/hisim/components/generic_pv_system/pv_system.py`: in `PVSystem` `i_simulate`
   (up to the predictive-control branch), `released_heat_in_watt`, `i_save_state`, `i_restore_state`. The rest stays
   Python: the configuration, `__init__`, `i_prepare_simulation` and pvlib (`calculation.py`), the wiring and the KPI
   and cost code.
5. `/workspace/tests/rust_twins/test_pv_system.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/components/generic_pv_system/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`PvSystemTwin`** at the crate root, a type implementing `hisim_component::Twin`. The Python module
  crate `/workspace/rust/components/generic_pv_system/python/` is already written (one line, `python_twin!`) and builds the
  extension module `hisim_rust_pv_system` from it.
- One module per Python module the step uses (the guidelines, §2): `pv_system.rs` with the step and
  `released_heat_in_watt`, a `ports.rs` with the component's ports, and unit tests for what you port beyond the
  harness, at least `released_heat_in_watt` for both answers, a null in a series read as NaN, and the refusal of a
  hand-over that publishes a forecast.

You may add dependencies to `rust/components/generic_pv_system/Cargo.toml`. Change nothing else under `rust/` but your two crates
(and `Cargo.lock`): not the shared crates, not another twin, not `rust/Cargo.toml`, `rust/clippy.toml` or
`rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something you need, write it in your crate and say
so in your report. Do not depend on pyo3 or call into Python.

## The hand-over

Besides the common fields, `pv_system_extra` adds:

- `ac_power_ratios_for_all_timesteps_output`, `dc_power_ratios_for_all_timesteps`,
  `solar_power_ratios_for_all_timesteps`: the three series, one number per timestep of the run, indexed by the
  `timestep` the step gets (0 is the run's first step). The hand-over is strict JSON: a NaN in a series is `null`;
  read it as NaN.
- `releases_into_heated_zone`: whether the inverter's loss goes on `HeatToHeatedZoneInWatt` (true) or `HeatLossInWatt`.
- `publishes_a_forecast`: true when predictive control publishes a forecast into the simulation repository every step,
  which a twin cannot reach. **Refuse such a hand-over** at construction with `Refusal::new("NotImplementedError",
  ...)`. No recorded system sets it.

The peak power is the attribute `peak_power_in_watt` (W), as `i_prepare_simulation` resolved it; the step length is
`seconds_per_timestep` (an integer; use it as `f64`).

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order:

- `ac = ac_ratio[t] * peak`, `dc = dc_ratio[t] * peak`, `solar = solar_ratio[t] * peak`, `inverter_loss = dc - ac`;
  the module loss is `solar - dc`; the energy is `ac * seconds_per_timestep / 3600` (multiply first, then divide).
- The released heat: `(inverter_loss, 0.0)` or `(0.0, inverter_loss)`; the other output is the float `0.0`.
- **A timestep past the series' end** raises `IndexError` in Python: refuse the step with
  `Refusal::new("IndexError", ...)`, never panic.
- The harness puts NaN, huge and subnormal ratios and negative zeros into some series: the products and differences
  must keep IEEE semantics (overflow to infinity, `-0.0` where Python gives it). Do not clamp, round or check anything
  Python does not.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with a PV system in mixed mode whose KPIs match the committed goldens at the same
tolerance. Nothing here needs an approximation: the twin should be bit-identical.

Under the `python` case the harness covers every line and branch of the step code but the predictive-control branch,
which the twin refuses.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/generic_pv_system/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_pv_system-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_pv_system.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jun_week_900.jsonl.gz --twin hisim_rust_pv_system --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=pv_system python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

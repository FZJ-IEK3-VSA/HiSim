# Task: a Rust twin of HiSim's occupancy, `UtspLpgConnector`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The household's occupancy: the residents and their appliances, as the LoadProfileGenerator (LPG) computed them. When it
is built, the component reads the LPG's minute profiles (from a shipped file, a cache, the local LPG or a server) and
cuts five series to the run, one value per timestep: the number of residents, their body heat, the appliances' heat,
the electricity consumption and the water consumption. **That stays Python**: the hand-over carries the five series.
The step publishes eight outputs from the series' values of its timestep: the five themselves, the body heat once more
(`BodyHeatToBuildingInWatt`), the electricity's energy over the step (`ElectricalEnergyConsumption`, Wh) and the
appliance electricity not released indoors (electricity minus the appliances' heat).

Where its optional input `WarmWaterMassInput` is wired, the step first runs a **warm-water branch**. It publishes
nothing; it computes the warm water's energy demand and, where that is positive, the mass flow the storage must send,
dividing by the difference between the storage's supply temperature (`WarmWaterTemperatureInput`) and the return. Where
the two are equal, Python raises `ZeroDivisionError`, and so must the twin. No recorded system wires it; the harness
does.

It is simulated in timesteps (60 s, 900 s or 3600 s). Every timestep the simulator calls `i_save_state()` once, then
repeats `i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop
changing; only the pass that ends the step counts. The step holds no state and ignores `force_convergence`: every pass
sets all eight outputs from the timestep alone.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over (`TwinSpec.handover`)
   and what the occupancy's adds (`utsp_connector_extra`, `UTSP_CONNECTOR_SERIES`). `/task/handover_example.json` is a
   real hand-over of this component (a January week at 900 s).
4. The Python you convert, `/workspace/hisim/components/loadprofilegenerator_utsp_connector.py`: in `UtspLpgConnector`
   `i_simulate` (up to the predictive-control branch), `i_save_state`, `i_restore_state`, and the output declarations
   in `__init__`; the constants `DEFAULT_WW_TEMPERATURE_INPUT`, `DEFAULT_WW_MASS_INPUT` and
   `HouseholdWarmWaterDemandConfig` (`hisim/components/configuration.py`), which the hand-over carries. The rest stays
   Python: the configuration, `__init__`, `build` and everything that fetches, caches and cuts the profiles, the car
   profiles `i_prepare_simulation` publishes, and the cost and KPI code.
5. `/workspace/tests/rust_twins/test_utsp_connector.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-utsp-connector/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`UtspConnectorTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python
  module crate `/workspace/rust/python/hisim-rust-utsp-connector/` is already written (one line, `python_twin!`) and
  builds the extension module `hisim_rust_utsp_connector` from it.
- One module per Python module the step uses (the guidelines, §2): `loadprofilegenerator_utsp_connector.rs` with the
  step and its warm-water branch, a `ports.rs` with the component's ports, and unit tests for what you port beyond the
  harness, at least the warm-water branch's refusal and its placeholder, a null in a series read as NaN, a timestep
  past the series refused, and the refusal of a hand-over that publishes a forecast.

You may add dependencies to `rust/hisim-utsp-connector/Cargo.toml`. Change nothing else under `rust/` but your two
crates (and `Cargo.lock`): not the shared crates, not another twin, not `rust/Cargo.toml`, `rust/clippy.toml` or
`rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something you need, write it in your crate and say
so in your report. Do not depend on pyo3 or call into Python.

## The hand-over

Besides the common fields, `utsp_connector_extra` adds:

- `number_of_residents`, `heating_by_residents`, `heating_by_devices`, `electricity_consumption`, `water_consumption`:
  the five series, one number per timestep of the run, indexed by the `timestep` the step gets (0 is the run's first
  step). The hand-over is strict JSON: a NaN in a series is `null`; read it as NaN.
- `warm_water`: the constants of the warm-water branch, each a float: `ww_temperature_demand_in_celsius` (45),
  `freshwater_temperature_in_celsius` (10), `temperature_difference_cold_in_kelvin` (6),
  `default_ww_temperature_input_in_celsius` and `default_ww_mass_input_in_kg_per_second` (the placeholder), and
  `specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin`. Read them from the hand-over; do not repeat them.
- `publishes_a_forecast`: true when predictive control writes the 24 h electricity forecast into the simulation
  repository every step, which a twin cannot reach. **Refuse such a hand-over** at construction with
  `Refusal::new("NotImplementedError", ...)`. No recorded system sets it.

`connected_inputs` says whether `WarmWaterMassInput` is wired (the branch runs) and whether `WarmWaterTemperatureInput`
is (an unwired input reads 0.0, the twin contract). The step length is `seconds_per_timestep` (an integer; use it as
`f64`).

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order:

- **The warm-water branch**, only where `WarmWaterMassInput` is wired, before any output: `specific_heat = 4180 / 3600`
  (a float division of two integers: `4180.0 / 3600.0`); `demand = specific_heat * water[t] * (ww_demand - fresh)`.
  If `demand > 0 and (mass == 0 and temperature == 0)`, the temperature becomes the placeholder. If `demand > 0`:
  `return = fresh + cold`; `mass = (demand + 0) / (cp * (temperature - return))`, and a divisor equal to zero (either
  sign) refuses the step with `Refusal::new("ZeroDivisionError", ...)`. Nothing the branch computes is published; a
  NaN or infinite divisor is not a refusal. `water[t]` past the series' end refuses as below.
- The outputs: the five series' values, `heating_by_residents[t]` again for the body heat,
  `electricity[t] - heating_by_devices[t]`, and the energy `electricity[t] * seconds_per_timestep / 3600` (multiply
  first, then divide).
- **A timestep past the series' end** raises `IndexError` in Python: refuse the step with
  `Refusal::new("IndexError", ...)`, never panic.
- The harness puts NaN, huge, subnormal and negative values and zeros of both signs into some series and inputs: keep
  IEEE semantics (overflow to infinity, `-0.0` where Python gives it). Do not clamp, round or check anything Python
  does not.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with an occupancy in mixed mode whose KPIs match the committed goldens at the same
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
(cd python/hisim-rust-utsp-connector && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_utsp_connector-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_utsp_connector.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_utsp_connector --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=utsp_connector python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

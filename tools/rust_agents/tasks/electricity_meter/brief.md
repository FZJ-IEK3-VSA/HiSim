# Task: a Rust twin of HiSim's electricity meter, `ElectricityMeter`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The household's electricity meter. Every pass it adds up what the electricity ports of the house give out
(production: PV, a battery discharging, a CHP) and take in (consumption: residents, heat pump, a battery charging, a
car), and publishes the grid import and export in W and in Wh, the two totals and two cumulative totals. A district
meter also sums its buildings' feeds into two extra outputs. It is simulated in timesteps (60 s, 900 s, up to 3600 s).
Every timestep the simulator calls `i_save_state()` once, then repeats `i_restore_state()` +
`i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop changing (a fixed-point
iteration, often 2–10 passes, up to ~30). So `i_simulate` must be a pure function of (state saved at the start of the
step, inputs of this pass); only the pass that ends the step counts. The component reads its inputs and writes its
outputs through `stsv`.

The meter's inputs are grown by the wiring (it is a dynamic component): every input is named by the wiring, and the
factor each is read with depends on the energy port of the output feeding it (-1 for a port published with the
opposite sign of its role, the battery's `DischargingPower`, which is <= 0). **The twin never derives them.** The
hand-over carries them by name, in summation order, with their factors (below).

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers` (in
   particular `numbers::fsum`, CPython's `math.fsum` with its refusals), `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over
   (`TwinSpec.handover`) and what the meter's adds (`meter_extra`, `meter_wiring`). `/task/handover_example.json`
   is a real hand-over of this component (a heat pump household with PV and a battery).
4. The Python you convert, `/workspace/hisim/components/electricity_meter.py`:
   - `ElectricityMeterState` (the end of the file) and the output names (the class constants);
   - the step: `i_simulate` (~line 468), and `i_save_state`, `i_restore_state`.

   The rest stays Python: `__init__`, the default connections, `readings_of_channel` (its result is in the
   hand-over), the cost, KPI and energy-flow code (which read the results and the configuration only, never the
   step's state), `i_doublecheck` (empty).
5. `/workspace/tests/rust_twins/test_electricity_meter.py` and `harness.py`: the tests your twin must pass, with the
   wirings they build.

## The hand-over's extra

Every name is an input or output name of the hand-over's `input_names` / `output_names`.

- `wiring_refusal`: `null`, or the error the Python step raises because the wiring does not fit (an input that reads
  a loss port, or a production port fed as consumption), for example `"ValueError: The electricity meter ... reads
  ..."`. Then the twin builds, and **every** `simulate` refuses with exactly that class and message (the Python step
  raises on every call, since it never gets past reading its channels). The lists below are empty then.
- `production_readings` and `consumption_readings`: lists of `{"input": name, "factor": 1.0 | -1.0}`, in the order
  the step sums them. An input whose source declares no port has the factor 1.0, and so does an unconnected one.
- `production_inputs_building` and `consumption_inputs_building`: the inputs a district meter sums into its two
  building outputs, in summation order.
- `is_district`: whether the meter's building is a district; then the outputs `SurplusUnusedFromBuildingEMSOutput`
  and `ElectricityConsumptionOfBuildingsInWatt` exist (they are in `output_names` only then) and are written.
- `dynamic_inputs`: how the inputs were grown, for the Python stand-in; the twin does not need it.
- `attributes.seconds_per_timestep`: the step length (also the hand-over's `seconds_per_timestep`).

## What to build

The crate `/workspace/rust/hisim-electricity-meter/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`ElectricityMeterTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The
  Python module crate `/workspace/rust/python/hisim-rust-electricity-meter/` is already written (one line,
  `python_twin!`) and builds the extension module `hisim_rust_electricity_meter` from it.
- One module per Python module the step uses (the guidelines, §2), a `ports.rs` with the component's fixed outputs,
  and unit tests for what you port beyond the harness.
- The meter has **no fixed inputs**: every input is named by the hand-over. The shared crate's `InputPort::bind`
  takes only a `&'static str` (bead 4fhq.40 will change that), so resolve each named input to its position in
  `input_names` once, at construction, and read `inputs[position]` in the step. Do not leak strings
  (`Box::leak`) to get `'static` names. The outputs are fixed names; the two district outputs exist only when
  `is_district` is true.

You may add dependencies to `rust/hisim-electricity-meter/Cargo.toml` (keep `serde_json`'s `float_roundtrip`: without
it a long decimal of the hand-over can read one bit low, bead 4fhq.30). Do not change anything else under `rust/`:
the shared crates, the other twins, `rust/Cargo.toml`, `rust/clippy.toml`, `rust/rustfmt.toml`; the gate refuses it.
If the shared crate lacks something you need, write it in your crate and say so in your report. Do not depend on
pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps in this code:

- **The two totals are `math.fsum`**, not a running sum: `production = fsum(factor * value for each reading)`, the
  same for consumption. Use `numbers::fsum` on the products `factor * value`; it is exactly rounded, so `-1.0 * 0.0`
  (a battery not discharging) gives `-0.0`, which `fsum` turns into `+0.0` as CPython does. `fsum` refuses `inf +
  -inf` (`ValueError`) and an intermediate overflow of finite values (`OverflowError`); the twin refuses the same, with
  the same class. A NaN reading makes the total NaN.
- **The district sums are Python's `sum`**, which starts from the int `0` and adds left to right in the hand-over's
  order (start from `+0.0`: `0 + -0.0` is `+0.0`, as in Python); an empty list publishes `0.0`.
- **Two different differences.** The W outputs use `difference = production - consumption`. The Wh outputs use
  `production_wh - consumption_wh`, where each is `value * seconds_per_timestep / 3600` (multiply first, then divide,
  left to right): **not** `difference * seconds / 3600`, which rounds differently.
- **The grid outputs in W**: `ElectricityToGridInWatt = difference if difference > 0 else 0`, `ElectricityFromGridInWatt
  = -difference if difference < 0 else 0` (the int `0` is published as `0.0`; a NaN difference gives `0.0` on both).
- **The grid outputs in Wh** follow an `if / elif / else` on the Wh difference: `< 0` import `-difference_wh` and
  export `0.0`; `> 0` export `difference_wh` and import `0.0`; else (zero or NaN) both `0.0`.
- **The cumulative totals.** `cumulative = state.cumulative_* + this step's Wh`, published, and written into `state`
  at the end of the step. `ElectricityMeterState` is a mutable dataclass with `cumulative_production_in_watt_hour` and
  `cumulative_consumption_in_watt_hour` under `state.` and `previous_state.` (they start as the int `0`; the dataclass
  declares `float`, and `state_types` in the hand-over gives the kinds). `i_save_state` copies `state` into
  `previous_state`, `i_restore_state` copies `previous_state` into `state`. `force_convergence` changes nothing.
- **Every output is written every pass** (the district ones only in a district meter); none stays unset.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with an electricity meter in mixed mode whose KPIs match the committed goldens
at the same tolerance. The step has only additions, multiplications, one division and comparisons: aim for
bit-identical.

The harness covers 100 % of the lines and branches of the step code (`i_simulate`, `readings_of_channel`,
`i_save_state`, `i_restore_state`, the state's copy) under its `python` case, measured with coverage.py.

## How to build and check

```bash
export HISIM_CACHE_DIR=   # retired: HISIM_CACHE_DIRECTORIES alone names the cache; a set value fails every run
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-electricity-meter && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_electricity_meter-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_electricity_meter.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_electricity_meter --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=electricity_meter python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crate made hard, missed or got wrong; and the clippy result.

# Task: a Rust twin of HiSim's heat distribution system, `HeatDistribution`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The water circuit between a heat generator (or a buffer) and the rooms: underfloor heating or radiators. Each step it
reads its controller's valve state (`State`: 1 heating, -1 cooling, 0 shut), the building's demand
(`TheoreticalThermalBuildingDemand`, W, negative for cooling), the room temperature, the supply temperature
(`WaterTemperatureInput`), the generator's mass flow (`WaterMassFlowInput`, read only where the circuit does not pump
itself) and its controller's requested part-load ratio, and publishes the inlet and return temperatures, their
difference, the thermal power delivered (signed) and its heating and cooling parts, the mass flow and the actual
part-load ratio.

How it works depends on the **position** (`position_hot_water_storage_in_system`): `PARALLEL` (behind a buffer) and
`NO_STORAGE_MASS_FLOW_FIX` pump the circuit's own design flow with a constant pump, which stands while the valve is
shut; `SERIES` and `NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR` run on the generator's flow. While no water moves, the
circuit's water relaxes towards the room by free convection from its last state (an exponential decay). Behind a buffer
the circuit publishes this step's values and runs the requested ratio; in every other position it publishes **the
state of the step before** (its outputs lag one step), except the mass flow, which is this pass's.

It is simulated in timesteps (60 s, 900 s or 3600 s). Every timestep the simulator calls `i_save_state()` once, then
repeats `i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop
changing; only the pass that ends the step counts. The state record (`HeatDistributionSystemState`: the inlet and
return temperatures and the power delivered) is changed in place by every pass and copied by save and restore. The step
ignores `force_convergence`.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `numbers` (Python's `max` and `min` as `py_max` and
   `py_min`), `Refusal`, and how state paths are exposed. Other twins show how a state record with save and restore is
   written (`rust/hisim-hot-water-storage`, `rust/hisim-dhw-storage`) and how a requested part-load ratio is read and
   checked (`rust/hisim-heat-pump`); read them, do not depend on them.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring) and the hand-over
   (`TwinSpec.handover`; this component adds nothing, `heat_distribution_extra`, whose docstring lists the attributes
   the step reads). `/task/handover_example.json` is a real hand-over of this component (a January week at 900 s,
   behind a buffer).
4. The Python you convert, `/workspace/hisim/components/heat_distribution_system.py`: in `HeatDistribution`
   `i_simulate`, `pump_stopped_by_the_valve`,
   `determine_water_temperature_input_output_effective_thermal_power_without_mass_flow`,
   `determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power`,
   `i_save_state`, `i_restore_state`, `HeatDistributionSystemState`, `PositionHotWaterStorageInSystemSetup`; and in
   `/workspace/hisim/part_load.py` `PartLoadCommand.requested_ratio`, `PartLoadCommand.publish_actual_ratio` and
   `PartLoadRule.validated_ratio`. The rest stays Python: the configuration and its sizing, `__init__` and its
   refusals, the wiring, the fluid loop and the KPI and cost code, and `HeatDistributionController`, which has its own
   task.
5. `/workspace/tests/rust_twins/test_heat_distribution.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-heat-distribution/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`HeatDistributionTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python
  module crate `/workspace/rust/python/hisim-rust-heat-distribution/` is already written (one line, `python_twin!`)
  and builds the extension module `hisim_rust_heat_distribution` from it.
- One module per Python module the step uses (the guidelines, §2): `heat_distribution_system.rs` with the step, the
  state record and the two heat-exchange functions, `part_load.rs` with what the step uses of `part_load.py`, a
  `ports.rs` with the component's ports, and unit tests for what you port beyond the harness, at least both
  heat-exchange functions in every branch, `validated_ratio` at 0, 1, just outside and NaN, and each refusal.

You may add dependencies to `rust/hisim-heat-distribution/Cargo.toml`. Change nothing else under `rust/` but your two
crates (and `Cargo.lock`): not the shared crates, not another twin, not `rust/Cargo.toml`, `rust/clippy.toml` or
`rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something you need, write it in your crate and say
so in your report. Do not depend on pyo3 or call into Python.

## The hand-over

The attributes hold everything the step reads: `position_hot_water_storage_in_system` (the member's name, a string),
`pumps_its_design_flow`, `heating_distribution_system_water_mass_flow_rate_in_kg_per_second` (the pump's design flow,
also `pump.design_mass_flow_in_kg_per_second` where there is a pump), `cooling_enabled`,
`absolute_conditioned_floor_area_in_m2`, `specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius`,
`density_of_water_in_kg_per_m3`, and the state record `state.*` and `previous_state.*`. Read them as given; do not
derive them from the configuration. `connected_inputs` says which inputs are wired: an unwired
`RequestedPartLoadRatio` reads as 1.0 (`PartLoadCommand.requested_ratio`), and an unwired input that the step reads
reads 0.0 (the twin contract). A state value may be recorded as an integer (`thermal_power_delivered_in_watt` starts as
the integer 0); read it as `f64`.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps:

- **The branch order of `i_simulate`.** First the cooling refusal (`state == -1 and not cooling_enabled`), then the
  pump (`pump_stands` only with a pump and `state == 0`), then the flow, then: pump standing; else
  **`flow == 0`** (exact, so `-0.0` takes it too) → free convection; else read the supply and `state in (1, -1)` →
  heat exchange, `state == 0` → the 1 % drift towards the room, anything else (0.5, NaN) → refuse. A NaN state or an
  unknown one is **not** refused while no water moves.
- **Refusals** are `ValueError`s (`Refusal::new("ValueError", ...)`; the message text need not match): cooling while not
  enabled, an unknown valve state, a demand that is none of `> 0`, `< 0`, `== 0` (NaN), and a requested ratio that is
  not `0.0 <= r <= 1.0` (NaN too), written as a negation as Python writes it. The ratio is read only behind a buffer and
  only while water moves (`flow > 0`).
- **Free convection uses numpy**: `np.pi`, `x ** 2` and `np.exp`. Use `std::f64::consts::PI`, `x * x` for the square
  (Python's float `** 2` is the C library's `pow`, which is exact for a square) and `f64::exp`; the gate's tolerance
  (relative 1e-9) absorbs a last-bit difference of `exp`, and there should be none in practice. Keep the operand
  order: `(np.pi / 4) * (d ** 2) * length`, `-(seconds_per_timestep) / time_constant` (negate the integer, then divide).
- **The clamp** of the return at the room is Python's `max` while heating and `min` while cooling: use `py_max` and
  `py_min`. `max(0.0, power)` and `max(0.0, -power)` for the heating and cooling parts likewise.
- **The ratio** multiplies the flow and the power (`*=`) only behind a buffer with `flow > 0`; elsewhere the actual
  ratio is `1.0 if flow > 0 else 0.0`.
- **The published values** behind a buffer are this pass's; elsewhere the state record as the pass found it (before
  this pass writes it), while the mass flow is this pass's. Then the pass writes its three values into the state record.
- **Extreme inputs** are in the harness: infinite, NaN and huge temperatures and demands, negative, subnormal and huge
  flows. Do not clamp or check anything Python does not.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with a heat distribution system (two behind a buffer, two pumping without one) in
mixed mode whose KPIs match the committed goldens at the same tolerance.

Under the `python` case the harness covers every line and branch of the step code.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-heat-distribution && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_distribution-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heat_distribution.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_heat_distribution --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=heat_distribution python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

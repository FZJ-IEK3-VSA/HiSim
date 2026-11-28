# Task: a Rust twin of HiSim's hot-water tank, `SimpleDHWStorage`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

A household's domestic-hot-water tank: one fully mixed node of water with up to two charging coils (a boiler's or a
heat pump's, and a solar collector's), a tap with a thermostatic mixing valve that the mains water refills, and a
standby loss to the temperature of where it stands. It is simulated in timesteps (60 s or 900 s). Every timestep the
simulator calls `i_save_state()` once, then repeats `i_restore_state()` + `i_simulate(timestep, stsv,
force_convergence)` until all outputs of the whole system stop changing (a fixed-point iteration, often 2–10 passes);
only the pass that ends the step counts. So `i_simulate` must be a pure function of (state saved at the start of the
step, inputs of this pass). The tank ignores `force_convergence`. It reads its inputs and writes its outputs through
`stsv`.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers`,
   `Refusal`.
3. `/workspace/rust/hisim-hydronics/`: **the Rust twin of `hisim/hydronics.py`**, already converted and checked bit
   for bit against Python. The tank's node step is `mixed_node_step` (Python's `MixedNode.step`), its circuit heat
   `circuit_power_w`, its water constants `WATER_DENSITY_KG_PER_LITER`, `WATER_SPECIFIC_HEAT_J_PER_KG_K` and
   `JOULES_PER_WATT_HOUR`. Depend on it (it is already in your crate's `Cargo.toml`); do not copy it.
4. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over
   (`TwinSpec.handover`) and what the tank's adds (`dhw_storage_extra`). `/task/handover_example.json` is a real
   hand-over of this component.
5. The Python you convert, `/workspace/hisim/components/simple_water_storage.py`:
   - from `class ValveDraw` (~line 2236) to the end of `DhwTankState`: the value objects of the step;
   - in `SimpleDHWStorage` (~line 2380): `i_save_state`, `i_restore_state`, `mixing_valve_draw`,
     `solve_bracketed_fixed_point`, `solve_tank_step`, `i_simulate` and `publish_tank_step`;
   - in the base class `SimpleWaterStorage`: `publish_surroundings` and `SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION`;
   - the exceptions at the top of the file (`ValveTemperatureOrderError`, `NegativeDemandError`,
     `FixedPointNotFoundError`).

   The rest stays Python: the configuration, `__init__` and `build()` (which compute the tank's constants; the
   hand-over's attributes hold them as `tank.*`), `i_prepare_simulation`, `i_doublecheck`, the wiring, and the KPI
   and cost code. `SimpleHotWaterStorage`, the space-heating buffer in the same file, is another component: leave it.
6. `/workspace/tests/rust_twins/test_dhw_storage.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-dhw-storage/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`DhwStorageTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python module
  crate `/workspace/rust/python/hisim-rust-dhw-storage/` is already written (one line, `python_twin!`) and builds the
  extension module `hisim_rust_dhw_storage` from it.
- One module per Python module the step uses (the guidelines, §2; the hydronics come from `hisim-hydronics`), a
  `ports.rs` with the component's ports, and unit tests for what you port beyond the harness, at least
  `mixing_valve_draw`'s three branches and `solve_bracketed_fixed_point`'s early returns and Illinois halving.

You may add dependencies to `rust/hisim-dhw-storage/Cargo.toml`. Change nothing else under `rust/` but your two
crates (and `Cargo.lock`): not the shared crates `hisim-twin`, `hisim-twin-py` and `hisim-hydronics`, not another
twin, not `rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks
something you need, write it in your crate and say so in your report. Do not depend on pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps in this code:

- **The surrounding temperature** is the input the hand-over's `surrounding_temperature_input` names (the one of
  `IndoorAirTemperatureInCelsius`, `UnheatedCellarTemperatureInCelsius` and `OutsideAirTemperatureInCelsius` that the
  installation location picks). The loss goes to `HeatToHeatedZoneInWatt` when the attribute `installation_location`
  is `heated_zone` (`InstallationLocation.releases_into_heated_zone` in `hisim/loadtypes.py`), else to
  `HeatLossInWatt`; the other output gets `0.0`.
- **The demand** is `WaterConsumption` (litres per step) `* WATER_DENSITY_KG_PER_LITER / seconds_per_timestep`, in
  that order. The inflows are the primary coil, then the secondary coil, and in the node step the mains refill last.
  An unconnected input reads 0.0, so an open coil is an inflow of no water.
- **The tap solve.** Without a demand (`demand <= 0.0`) the node step runs once with no hot water and unmet `0.0`.
  Otherwise the bracket is the min and max of `[T0, T_mains, T_surrounding]` followed by the temperatures of the
  coils whose flow is `> 0.0` (`TemperatureRange.of_node`), and `solve_bracketed_fixed_point` runs exactly as written:
  both ends evaluated first, the two early returns (low first), then the Illinois regula falsi with its halving, its
  two stopping tests and its limit of 200 evaluations (`FixedPointNotFoundError`). The tolerance is
  `TAP_SOLVE_TOLERANCE_IN_KELVIN = 1e-10`. A single evaluation is `mixing_valve_draw` at the assumed mean, then the
  node step; the fixed point's image is the node step's `t_mean_c`.
- **The tank's constants** come from the attributes `tank.heat_capacity_in_joule_per_kelvin`,
  `tank.loss_coefficient_in_watt_per_kelvin`, `tank.tap_temperature_in_celsius`, `tank.mains_water_temperature_in_celsius`
  and `tank.seconds_per_timestep`; the tap and mains temperatures are JSON integers (40 and 10), read them as `f64`.
- **The published heats.** `ThermalEnergyConsumptionDHW` and `ThermalPowerConsumptionDHW` are the refill's heat with
  its sign turned; the unmet heat is `unmet_fraction * demand_heat / JOULES_PER_WATT_HOUR`, with `demand_heat =
  circuit_power_w(demand, tap temperature, mains temperature) * dt`. The coils' flows and supply temperatures pass
  through to their outputs unchanged. Every output is set in every step.
- **The refusals.** A negative coil flow is refused by the node step (`NegativeMassFlowError`); a negative draw skips
  the solve (`demand <= 0.0`) and is refused by `circuit_power_w` when the demand's heat is computed. The twin refuses
  in the same place with the same class name.
- **The state** is `DhwTankState`, one float: the tank's temperature at the start of the step, 50.0 before the first
  step. The step's end temperature becomes the next step's start temperature; save and restore copy it whole. Use
  Python's paths, `state.temperature_at_start_of_step_in_celsius` and `previous_state.temperature_at_start_of_step_in_celsius`.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with a hot-water tank in mixed mode whose KPIs match the committed goldens at the
same tolerance. `relaxation_mean_factor` in the hydronics crate calls `exp_m1` (Python's `math.expm1`), whose last bit
may differ from the C library's; everything else should be bit-identical.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-dhw-storage && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_dhw_storage-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_dhw_storage.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_dhw_storage --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=dhw_storage python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

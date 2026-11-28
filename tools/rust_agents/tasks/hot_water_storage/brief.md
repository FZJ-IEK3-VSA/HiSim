# Task: a Rust twin of HiSim's space-heating buffer, `SimpleHotWaterStorage`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The buffer vessel between a household's heat generators (a heat pump, a boiler, optionally a second generator) and
its heat distribution system: one fully mixed water node, simulated in timesteps (60 s or 900 s). Every timestep the
simulator calls `i_save_state()` once, then repeats `i_restore_state()` + `i_simulate(timestep, stsv,
force_convergence)` until all outputs of the whole system stop changing (a fixed-point iteration, often 2–10 passes,
up to ~30). So `i_simulate` must be a pure function of (state saved at the start of the step, inputs of this pass,
`force_convergence`); only the pass that ends the step counts. The component reads its inputs and writes its outputs
through `stsv`.

It runs one of three models, chosen once when it is built:

- **with its heat exchanger** (the default, and every recorded energy system) at and below the part-load threshold
  (60 s): an **iterated mixed node**, `hisim.hydronics.MixedNode.step`, publishing the step mean on the circuit ports;
- with its heat exchanger above the threshold (900 s): a **start-of-step node**, `start_of_step_node_step`,
  publishing the start temperature on the circuit ports;
- **without** the heat exchanger: the older **mass-mixing path**, `simulate_stratification_path`, whose outlets depend
  on the controller state input.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers` (`fsum`
   is Python's `math.fsum`), `Refusal`.
3. `/workspace/rust/hisim-hydronics/`: **the Rust twin of `hisim/hydronics.py`**, already verified against it.
   Depend on it (`hisim-hydronics = { path = "../hisim-hydronics" }`) for `mixed_node_step`, `circuit_power_w` and the
   constants instead of porting them again; `rust/hisim-heat-pump` does the same. Do not change it: the gate refuses
   it.
4. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over
   (`TwinSpec.handover`) and what the buffer's adds (`hot_water_storage_extra`). `/task/handover_example.json` is a
   real hand-over of this component.
5. The Python you convert, `/workspace/hisim/components/simple_water_storage.py`:
   - `SimpleWaterStorageState` and the base class `SimpleWaterStorage` (~line 366 to ~910): the surroundings
     (`publish_surroundings`) and the calculation helpers the mass-mixing path calls (`calculate_*`);
   - `StartOfStepNodeStep` and `SimpleHotWaterStorage` (~line 914): from `i_save_state` (~line 1518) through
     `simulate_stratification_path` to the end of the class.

   The rest stays Python: the configuration and its sizing law, `__init__` and `build()` (which compute the mass,
   surface, loss coefficient and heat capacity the step reads; the hand-over's attributes hold their results), the
   wiring, `i_prepare_simulation`, `i_doublecheck`, the KPI and cost code, and `SimpleDHWStorage`.
6. `/workspace/tests/rust_twins/test_hot_water_storage.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-hot-water-storage/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`HotWaterStorageTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python
  module crate `/workspace/rust/python/hisim-rust-hot-water-storage/` is already written (one line, `python_twin!`)
  and builds the extension module `hisim_rust_hot_water_storage` from it.
- One module per Python module the step uses (the guidelines, §2), a `ports.rs` with the component's ports, and
  unit tests for what you port beyond the harness.

You may add dependencies to `rust/hisim-hot-water-storage/Cargo.toml`. Do not change `rust/hisim-twin`,
`rust/hisim-twin-py`, `rust/hisim-hydronics`, `rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`: the gate
refuses it. If a shared crate lacks something you need, write it in your crate and say so in your report. Do not
depend on pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps in this code:

- **The inputs depend on the wiring.** A buffer parallel to its heat source has four generator inputs; one in series
  has none, its generator streams are `(0.0, 0.0)` and it publishes `0.0` as both generator flows. The hand-over's
  `input_names` say which inputs exist and `config.position_hot_water_storage_in_system` which case it is. The
  secondary generator's two inputs and `State` are optional; an unconnected input reads `0.0`.
- **The flows first.** Every model starts with `pass_the_flows_on`: each loop's flow out is the flow in.
- **The surroundings.** The standby loss is computed against the temperature input the installation location picks:
  the hand-over's `surrounding_temperature_input_name`. The loss goes on `HeatToHeatedZoneInWatt` with `0.0` on
  `HeatLossInWatt` when `releases_into_heated_zone`, the other way round otherwise (`publish_surroundings`).
- **The model** is the attribute `runs_start_of_step_node` and `heat_exchanger_is_present`; never decide it from the
  step length yourself.
- **The start-of-step node** sums its heats with `math.fsum` over `(heat_in..., -loss, -drawn)` in that order;
  `heat_drawn_w` is `0.0` for this buffer. Its end temperatures without a circuit are `t_end - heat_in / C` per
  circuit.
- **`publish_node_step`** divides by `UnitConversion.JOULES_PER_WATT_HOUR` and by the step length exactly where
  Python does, and publishes the distribution's heat with its sign flipped where Python flips it.
- **The mass-mixing path** compares the `State` input with `== 1` and `== 0` and raises
  `ValueError("unknown storage controller state.")` for anything else; the twin refuses in the same place with the
  same class. It publishes the start temperature on `WaterTemperatureAtStartOfStepInCelsius` and its new state's
  mean temperature on the end-of-step outputs, after it set the state.
- **The state.** `SimpleWaterStorageState` is a dataclass of three floats, but `temperature_loss_in_celsius_per_timestep`
  starts as the int `0`; `state_types` says `float`, and `get_state` reports it as a float. The step also sets
  `mean_water_temperature_in_water_storage_in_celsius` outside `state` and `previous_state` (the hand-over's
  `state_paths`); the replay compares every attribute a trace sees change, so `get_state` and `set_state` cover it.
- **Diverging buffers stay diverging.** A small vessel at 900 s with large flows runs away (the start-of-step node
  neither clips nor refuses); the harness has such a case, and the twin must give the same huge numbers.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with a space-heating buffer in mixed mode whose KPIs match the committed goldens
at the same tolerance. The mixed node calls `exp` (through `hisim-hydronics`), whose last bit may differ between
platforms; everything else should be bit-identical.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-hot-water-storage && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_hot_water_storage-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_hot_water_storage.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_hot_water_storage \
    --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=hot_water_storage python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

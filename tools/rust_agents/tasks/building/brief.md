# Task: a Rust twin of HiSim's building, `Building`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

A building's thermal zone after EN ISO 13790 (the 5R1C model: thermal mass, internal surface and indoor air nodes),
simulated in timesteps (60 s or 900 s). Every timestep the simulator calls `i_save_state()` once, then repeats
`i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop
changing (a fixed-point iteration, often 2–10 passes, up to ~30). So `i_simulate` must be a pure function of (state
saved at the start of the step, inputs of this pass, `force_convergence`); only the pass that ends the step counts. The
component reads its inputs and writes its outputs through `stsv`.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/component/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers`,
   `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over
   (`TwinSpec.handover`) and what the building's adds (`building_extra`). `/task/handover_example.json` is a real
   hand-over of this component.
4. The Python you convert, `/workspace/hisim/components/building/building.py`:
   - `BuildingHeatLossesInWatt` and `BuildingState` (the top of the file);
   - the step: `i_simulate` (~line 933) to `occupants_open_the_windows`, `i_save_state` and `i_restore_state`;
   - the physics the step calls, from `calc_internal_heat_flows_from_internal_gains_and_solar_gains` (~line 2136)
     to the end of the file.

   The rest stays Python: the configuration, `__init__` and `build()` (which compute the conductances, areas and
   capacities the step reads; the hand-over's attributes hold their results), the solar-gain production and its
   cache (`fetch_solar_heat_gains_through_windows` and below; the hand-over carries the series), the wiring, and the
   KPI and cost code. `hisim/components/building/information.py` is where `my_building_information.*` comes from.
5. `/workspace/hisim/dynamic_component.py`, `get_channel_inputs` and `get_dynamic_inputs`: the building is a dynamic
   component, and the heat devices release into the zone arrives on inputs the wiring grows.
6. `/workspace/tests/rust_twins/test_building.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/components/building/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`BuildingTwin`** at the crate root, a type implementing `hisim_component::Twin`. The Python module
  crate `/workspace/rust/components/building/python/` is already written (one line, `python_twin!`) and builds the
  extension module `hisim_rust_building` from it.
- One module per Python module the step uses (the guidelines, §2), a `ports.rs` with the component's ports, and
  unit tests for what you port beyond the harness.

You may add dependencies to `rust/components/building/Cargo.toml`. Do not change `rust/component`, `rust/python_bridge`,
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`: the gate refuses it. If the shared crate lacks
something you need, write it in your crate and say so in your report. Do not depend on pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps in this code:

- **The sums of the gains.** The internal gains are `occupancy + devices + heat released by devices`, in that order,
  and the heat released by devices starts at `0.0` and adds the device-heat inputs one by one in the order of the
  hand-over's `device_heat_input_names` (the channel's summation order). The delivered thermal power starts at `0.0`
  and adds `ThermalPowerDelivered` and `ThermalPowerCHP` only when that input is connected (`connected_inputs`).
- **The solar gains** are the hand-over's `solar_heat_gain_through_windows_in_watt`, indexed by the timestep; the twin
  never computes them.
- **The airing.** When the configuration enables opening windows and `occupants_open_the_windows` says so, the indoor
  air temperature becomes `max(initial temperature, outside temperature)` with Python's `max` (first argument on a
  tie), after the losses were computed from the solved node temperatures, and `window_open` becomes the int 1.
- **The theoretical demand** splits into heating (`demand if demand > 0 else 0`) and cooling (`demand if demand < 0
  else 0`); the step publishes every output as a float.
- **The state.** `BuildingState` is a plain class, not a dataclass: its kinds in the hand-over's `state_types` come
  from its values. The step also changes two attributes outside `state` and `previous_state`, which the hand-over
  lists in `state_paths`: `internal_heat_gain_inputs_checked` (the bool the first step sets) and `window_open` (the
  int 0 or 1). The replay compares every attribute a trace sees change, so `get_state` and `set_state` cover them with
  Python's paths and kinds.
- **The cellar** (`unheated_cellar_temperature_in_celsius`) raises a `ValueError` for an adjustment factor outside
  `[0, 1]`; the twin refuses in the same place with the same class.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with a building in mixed mode whose KPIs match the committed goldens at the same
tolerance. The building has no `exp` or other library call whose last bit could differ: aim for bit-identical.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/building/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_building-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_building.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/jan_week_900.jsonl.gz --twin hisim_rust_building --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=building python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crate made hard, missed or got wrong; and the clippy result.

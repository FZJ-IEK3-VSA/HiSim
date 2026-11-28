# Task: a Rust twin of the heat pump's hot-water controller, `MoreAdvancedHeatPumpHPLibControllerDHW`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The L1 controller in front of the heat pump's hot-water side. Each step it decides, with a hysteresis on the hot-water
tank's start-of-step temperature, whether the heat pump charges the tank; it lets the energy manager raise the target
(and start a charge with the raise), keeps a second decision without the raise (its own need), and applies the
hot-water priority limit: a charge that has had priority for its maximum time while space heating asks for heat yields
the heat pump to space heating for an interval, then resumes. It publishes the commanded charge (2 or 0), the supply
temperature it aims at and whether the charge is its own need. It is simulated in timesteps (60 s or 900 s). Every
timestep the simulator calls `i_save_state()` once, then repeats `i_restore_state()` + `i_simulate(timestep, stsv,
force_convergence)` until all outputs of the whole system stop changing (a fixed-point iteration, often 2–10 passes;
after 10 passes `force_convergence` is true); only the pass that ends the step counts.

The controller is an **explicit-state controller**: `hisim/explicit_state_controller.py`'s `ExplicitStateController`
owns its `i_simulate`, `i_save_state` and `i_restore_state`, and the controller only implements `initial_state`,
`decide` and `publish` (its forced pass is the base class's `publish_forced`, which publishes). Its whole memory is one
immutable record, `HeatPumpDhwControllerState` (a `NamedTuple` holding a frozen dataclass, the priority timer), held by
two references: `state_at_step_start`, which every unforced pass decides from, and `state_of_last_free_pass`, the
state the last unforced pass decided, which a forced pass republishes and the next `i_save_state` commits. **Mirror
that base logic inside your crate** (a module `explicit_state_controller.rs` mirroring the Python module): there is no
shared Rust crate for it, and the gate refuses changes outside your two crates. The space-heating controller beside it
is converted in a separate task with its own copy.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers` (Python's
   `max` as `py_max`), `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over
   (`TwinSpec.handover`; this controller adds nothing, `heat_pump_controller_dhw_extra`) and its state paths
   (`explicit_state_paths`, `HEAT_PUMP_CONTROLLER_DHW_STATE_FIELDS`). `/task/handover_example.json` is a real hand-over
   of this component.
4. The Python you convert:
   - `/workspace/hisim/explicit_state_controller.py`: `i_simulate`, `i_save_state`, `i_restore_state`, `publish_forced`;
   - `/workspace/hisim/components/more_advanced_heat_pump/controller_dhw.py`: `HeatPumpDhwState`,
     `HeatPumpDhwControllerState`, and in the controller `initial_state`, `next_state`, `decide`, `publish`;
   - `/workspace/hisim/components/dual_circuit_system.py`: `HotWaterPriorityTimer` and `HotWaterPriorityLimit.decide`.

   The rest stays Python: the configuration and its validation (`__post_init__`, `require_valid_times`), `__init__`,
   `i_prepare_simulation`, `i_doublecheck`, the wiring and the KPI and cost code. The configuration's fields
   (`t_min_dhw_storage_in_celsius`, `t_max_dhw_storage_in_celsius`, `charge_end_below_target_in_kelvin`,
   `maximum_hot_water_priority_time_in_seconds`, `space_heating_interval_after_hot_water_priority_in_seconds`) are in
   the hand-over's `config`, the step length in `seconds_per_timestep` (an integer; use it as `f64`). The other classes
   of `dual_circuit_system.py` belong to other components: leave them.
5. `/workspace/tests/rust_twins/test_heat_pump_controller_dhw.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-heat-pump-controller-dhw/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`HeatPumpControllerDhwTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The
  Python module crate `/workspace/rust/python/hisim-rust-heat-pump-controller-dhw/` is already written (one line,
  `python_twin!`) and builds the extension module `hisim_rust_heat_pump_controller_dhw` from it.
- One module per Python module the step uses (the guidelines, §2), a `ports.rs` with the component's ports, and unit
  tests for what you port beyond the harness, at least `next_state`'s three transitions and their order, every rule of
  `HotWaterPriorityLimit.decide`, and a forced pass republishing the last free decision.

You may add dependencies to `rust/hisim-heat-pump-controller-dhw/Cargo.toml` (it enables serde_json's
`float_roundtrip`, which parses the hand-over's floats exactly; keep it). Change nothing else under `rust/` but your
two crates (and `Cargo.lock`): not the shared crates `hisim-twin` and `hisim-twin-py`, not another twin, not
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something
you need, write it in your crate and say so in your report. Do not depend on pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps in this code:

- **The lifecycle** (`ExplicitStateController`): an unforced pass sets `state_of_last_free_pass = decide(state =
  state_at_step_start)` and publishes it; a forced pass decides nothing and publishes `state_of_last_free_pass` again;
  `i_save_state` sets `state_at_step_start = state_of_last_free_pass`; `i_restore_state` does nothing. A step forced
  from its first pass republishes the state the step before committed.
- **The state** has five fields, one of them the timer: `charge`, `commanded_charge` and `charge_without_raise` are
  ints (`OFF = 0`, `ON = 2`), `hot_water_priority_timer.charge_time_in_seconds` and
  `hot_water_priority_timer.space_heating_interval_left_in_seconds` floats, `hot_water_priority_timer.charge_interrupted`
  a bool, `supply_temperature_set_for_dhw_in_celsius` a float. The initial state is OFF, OFF, the idle timer (0.0, 0.0,
  false), `t_max`, OFF (both references). `get_state` returns all fourteen paths, `state_at_step_start.<field>` and
  `state_of_last_free_pass.<field>`, with the kinds of `state_types`; `set_state` sets one path (the replay may set
  only the `state_at_step_start` ones).
- **`decide`, in this order**: read the raise (`DHWStorageTemperatureModifier`) and the tank temperature; `charge =
  next_state(state.charge, tank, raise)`; `charge_without_raise = next_state(state.charge_without_raise, tank, 0.0)`;
  the priority limit with `charge_requested = charge == ON` and `space_heating_requested = SpaceHeatingStateFromController
  == 1` (exactly 1.0; an unconnected input reads 0.0); `commanded_charge = charge` if the charge runs, else OFF; the set
  temperature `t_max + raise`.
- **`next_state`** applies three transitions in this order, the last that applies winning: below `t_min` (strictly) ON;
  at or above `t_max + raise - charge_end` (left to right) OFF; with a raise `> 0` and below `t_max - charge_end` ON.
- **`HotWaterPriorityLimit.decide`**, the first rule that applies winning: a maximum time `<= 0` or no charge requested
  gives (requested, the idle timer); space heating asks and (an interval is running, `interval_left > 0`, or the charge
  has had its maximum time, `charge_time >= maximum`) gives (false, a timer with `charge_time = 0.0`,
  `interval_left = py_max(left - dt, 0.0)` where `left` is the running interval or a fresh one, interrupted); otherwise
  (true, `charge_time + dt`, 0.0, not interrupted).
- **`publish`** sets all three outputs: `StateDHW` the commanded charge as a float (0.0 or 2.0), the set temperature,
  and `ChargesWithoutRaise` 1.0 when the commanded charge and the charge without the raise are both ON, else 0.0.
- The step refuses nothing (the configuration is validated when Python builds it).

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12 (the step
needs only `+ -`, comparisons and `max`, so expect bit-identical), and full-year runs of the four heat-pump golden
setups in mixed mode whose KPIs match the committed goldens at the same tolerance.

**The harness's quality bar** (protocol §4.4): under the `python` case it covers 100 % of the lines and 100 % of the
branches of this step code.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-heat-pump-controller-dhw && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_pump_controller_dhw-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heat_pump_controller_dhw.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_heat_pump_controller_dhw \
    --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=heat_pump_controller_dhw python scripts/golden_check.py \
    --pairs household_heatpump_building_sizer:full_year_900s --mode yaml --results-root /tmp/golden
```

The visible traces are a January week at 900 s (interrupted charges, forced passes, the energy manager's raise), two
January days at 60 s and a June week at 900 s. The harness prints, for a disagreeing case, the step, its inputs and
every output that differs. A replay prints the first disagreeing calls with the recorded and the twin's values.
Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

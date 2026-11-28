# Task: a Rust twin of the heat pump's space-heating controller, `MoreAdvancedHeatPumpHPLibControllerSpaceHeating`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The L1 controller in front of the heat pump's space-heating side. Each step it decides heating, off (and, in control
mode 2, cooling) with a hysteresis band around the flow temperature the heating curve asks for, on the space-heating
buffer's start-of-step temperature; it commands how much of the step the heat pump runs (the requested part-load
ratio, from the buffer's end temperatures with and without the heat pump), the buffer temperature the charge aims at,
and the electricity the heat pump would draw for the controller's own need, without the energy manager's raise (PV
mode). It is simulated in timesteps (60 s or 900 s). Every timestep the simulator calls `i_save_state()` once, then
repeats `i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop
changing (a fixed-point iteration, often 2–10 passes; after 10 passes `force_convergence` is true); only the pass that
ends the step counts.

The controller is an **explicit-state controller**: `hisim/explicit_state_controller.py`'s `ExplicitStateController`
owns its `i_simulate`, `i_save_state` and `i_restore_state`, and the controller only implements `initial_state`,
`decide`, `publish` and `publish_forced`. Its whole memory is one immutable record, `HeatPumpSpaceHeatingControllerState`
(a `NamedTuple`), held by two references: `state_at_step_start`, which every unforced pass decides from, and
`state_of_last_free_pass`, the state the last unforced pass decided, which a forced pass republishes and the next
`i_save_state` commits. **Mirror that base logic inside your crate** (a module `explicit_state_controller.rs` mirroring
the Python module): there is no shared Rust crate for it, and the gate refuses changes outside your two crates.
The hot-water controller beside it is converted in a separate task with its own copy.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers` (Python's
   `min`/`max` as `py_min`/`py_max`, float `repr` as `py_float_repr`), `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over
   (`TwinSpec.handover`), what the controller's adds (`heat_pump_controller_sh_extra`) and its state paths
   (`explicit_state_paths`, `HEAT_PUMP_CONTROLLER_SH_STATE_FIELDS`). `/task/handover_example.json` is a real hand-over
   of this component.
4. The Python you convert:
   - `/workspace/hisim/explicit_state_controller.py`: `i_simulate`, `i_save_state`, `i_restore_state`, `publish_forced`;
   - `/workspace/hisim/components/more_advanced_heat_pump/controller_space_heating.py`: `HeatPumpSpaceHeatingMode`,
     `HeatPumpSpaceHeatingControllerState`, and in the controller `initial_state`, `decide`, `mode_after_decision`,
     `pv_mode_part_load_ratio`, `publish`, `publish_forced`, `space_heating_target_temperature_in_celsius`,
     `conditions_on_off`, `heating_switch_temperatures_in_celsius`, `heating_is_due`,
     `conditions_heating_cooling_off`, `summer_cooling_condition`;
   - `/workspace/hisim/part_load.py`: `PartLoadRule.aim_temperature_in_celsius` and `validated_ratio`,
     `StartOfStepPartLoadRule.raising_ratio`, and in `StartOfStepPartLoadControl` `store_is_wired`, `runs_fractions`,
     `next_requested_raising_ratio`, `publish_held`, `actual_ratio`.

   The rest stays Python: the configuration, `__init__` and `build()` (whose attributes the hand-over carries:
   `mode`, `upper_temperature_offset_for_state_conditions_in_celsius`,
   `lower_temperature_offset_for_state_conditions_in_celsius`, `set_heating_temperature_for_building_in_celsius`,
   `space_heating_part_load.runs_part_load`; the cooling threshold is the configuration's
   `set_cooling_threshold_outside_temperature_in_celsius`, possibly `null`), `i_prepare_simulation`, `i_doublecheck`,
   the wiring and the KPI and cost code. The other classes of `part_load.py` belong to other controllers: leave them.
5. `/workspace/tests/rust_twins/test_heat_pump_controller_sh.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-heat-pump-controller-sh/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`HeatPumpControllerShTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python
  module crate `/workspace/rust/python/hisim-rust-heat-pump-controller-sh/` is already written (one line,
  `python_twin!`) and builds the extension module `hisim_rust_heat_pump_controller_sh` from it.
- One module per Python module the step uses (the guidelines, §2), a `ports.rs` with the component's ports, and unit
  tests for what you port beyond the harness, at least the band's switch points (`heating_switch_temperatures_in_celsius`
  with the building's floor), every case of `raising_ratio`, `pv_mode_part_load_ratio`'s three outcomes and refusals,
  and a forced pass republishing the last free decision.

You may add dependencies to `rust/hisim-heat-pump-controller-sh/Cargo.toml` (it enables serde_json's
`float_roundtrip`, which parses the hand-over's floats exactly; keep it). Change nothing else under `rust/` but your
two crates (and `Cargo.lock`): not the shared crates `hisim-twin` and `hisim-twin-py`, not another twin, not
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something
you need, write it in your crate and say so in your report. Do not depend on pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps in this code:

- **The lifecycle** (`ExplicitStateController`): an unforced pass sets `state_of_last_free_pass = decide(state =
  state_at_step_start)` and publishes it; a forced pass decides nothing and calls `publish_forced(state_of_last_free_pass)`;
  `i_save_state` sets `state_at_step_start = state_of_last_free_pass`; `i_restore_state` does nothing. A step forced
  from its first pass republishes the state the step before committed.
- **The state** has six fields; the modes are ints (`COOLING = -1`, `OFF = 0`, `HEATING = 1`), the rest floats. The
  initial state is OFF, 0.0, 0.0, OFF, 1.0, 0.0 (both references). `get_state` returns all twelve paths,
  `state_at_step_start.<field>` and `state_of_last_free_pass.<field>`, with the kinds of `state_types`; `set_state`
  sets one path (the replay may set only the `state_at_step_start` ones).
- **`decide`, in this order**: read the buffer temperature, the supply temperature and the modifier; the mode after
  one decision with the modifier, then without it (`storage_temperature_modifier = 0.0`, from `mode_without_raise`);
  the target `supply + modifier + 0.5 * upper_offset` (left to right); the requested ratio
  (`next_requested_raising_ratio`, the device runs when the mode is HEATING); the own ratio (the state's
  `part_load_ratio_without_raise_sh` when the mode without the raise is HEATING, else 0.0); the full-load electricity;
  in HEATING `pv_mode_part_load_ratio`; the target without the raise `supply + 0.0 + 0.5 * upper_offset`; the ratio
  without the raise (`next_requested_raising_ratio` with the device running, at that target); the own need `own_ratio
  * full_load`. Every input is read through its port; an unconnected one reads 0.0.
- **The heating season** is on when the input is `> 0.5`. **The band**: `switch_on = py_max(supply - lower,
  building_set)`, `switch_off = py_max(supply, switch_on) + upper`, both plus the modifier. Mode 1 ends heating at
  `water > switch_off` (strictly) or out of season and starts it at `water < switch_on` in season; mode 2 ends heating
  at `water >= switch_off`, ends cooling at `water <= supply - lower` or when cooling is off, starts heating as mode 1,
  else starts cooling at `water > supply + upper` when cooling is on. Mode 2 asks `summer_cooling_condition` in every
  decision (with and without the raise): no threshold is on, a day above it on, below it off, and a day equal to it (or
  NaN) is a `ValueError`.
- **The part-load rule** runs fractions only when `space_heating_part_load.runs_part_load` is true **and** both
  end-temperature inputs are connected (`connected_inputs` of the hand-over); otherwise a running device asks for 1.0.
  `raising_ratio`'s cases are taken in order, the first deciding; `aim = target + 0.05 / 2.0`; the result is
  `py_min(1.0, py_max(0.0, actual * needed / rise))`; the requested ratio is then `py_min(ratio, 1.0)` (the budget).
- **The actual ratio** is validated twice when the rule runs (`actual_ratio()`, then inside `raising_ratio`), each
  outside [0, 1] or NaN a `ValueError`; the first message names the input by the hand-over's
  `actual_ratio_input_fullname`: `"<fullname> (actual ratio): a part-load ratio is a fraction from 0 to 1, not
  <repr>."`. The ratio without the raise runs the rule with the device running, so an invalid actual ratio is refused
  even while the controller is off.
- **PV mode**: validate both ratios, refuse a negative target, return the raised ratio for a target of exactly 0.0,
  refuse a target with a full load `<= 0.0`, else `py_max(own, py_min(target / full_load, raised))`.
- **`publish`** sets all four outputs (the mode as a float). **`publish_forced`** publishes, then, when the rule runs
  fractions, overwrites `RequestedPartLoadRatioSh` with the validated actual ratio of this pass.
- **Refusals** are `ValueError`; the harness compares the class name, the replay the outputs.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12 (nothing in
this step needs more than `+ - * /`, comparisons, `min`/`max`, so expect bit-identical), and full-year runs of the four
heat-pump golden setups in mixed mode whose KPIs match the committed goldens at the same tolerance.

**The harness's quality bar** (protocol §4.4): under the `python` case it covers 100 of the 103 lines and 43 of the 46
branches of this step code (96.0 % combined, 93.5 % of the branches). What it does not reach cannot be reached: a
control mode other than 1 or 2 (refused by `build()`), a missing target output (this controller always has one),
cooling under mode 1, and the base class's `publish_forced`, which this controller overrides.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-heat-pump-controller-sh && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_pump_controller_sh-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heat_pump_controller_sh.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_heat_pump_controller_sh \
    --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=heat_pump_controller_sh python scripts/golden_check.py \
    --pairs household_heatpump_building_sizer:full_year_900s --mode yaml --results-root /tmp/golden
```

The visible traces are a January week at 900 s (part load, forced passes, PV mode), two January days at 60 s and a
June week at 900 s outside the heating season. The harness prints, for a disagreeing case, the step, its inputs and
every output that differs. A replay prints the first disagreeing calls with the recorded and the twin's values.
Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.
